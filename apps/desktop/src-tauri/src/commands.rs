//! Tauri commands exposed to the frontend (`window.__TAURI__.core.invoke`).
//!
//! The React frontend adopts these incrementally; the commands are the
//! contract. Queue/replay commands are the only way the frontend drives
//! the offline queue — the queue core itself (`offline_queue`) is fully
//! implemented and tested regardless of frontend adoption.
//!
//! Replay transport: `LocalApiReplayTarget` speaks plain HTTP to the
//! local API on `127.0.0.1` (std only, no extra HTTP dependency) with
//! the per-install token. It maps only routes verified to exist in
//! `apps/api/src/routers/`; anything unmapped fails loudly with
//! `no replay endpoint for …` and stays visible in the queue instead of
//! being silently dropped. `updated_at` is the version used for
//! conflict detection (models carry `updated_at`; some also carry an
//! integer `version`).

use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindowBuilder};

use crate::backend::{probe_api, BackendManager, BackendStatus, ProbeResult};
use crate::data_dirs::{CiosDataDirs, DataLocations};
use crate::offline_queue::{
    auto_apply_allowed, ConflictEntry, EnqueueOutcome, OfflineQueue, QueueStatus, QueuedChange,
    ReplayTarget,
};
use crate::plugins::{self, DesktopPlugin, PluginError, Runtime};
use crate::updater::{
    extract_expected_sha256, pubkey_configured, record_pre_update_snapshot, rollback_plan,
    run_startup_self_check, verify_artifact_hash, RollbackOutcome, SelfCheck, UpdaterState,
    UpdaterStatus,
};

/// Shared mutable state for the app.
pub struct AppState {
    pub dirs: CiosDataDirs,
    pub backend: Mutex<Option<BackendManager>>,
    pub queue: Mutex<OfflineQueue>,
    pub updater: Mutex<UpdaterState>,
    /// Resolved loopback port the local API is bound to (may differ from 8000 on automatic fallback).
    pub api_port: u16,
    pub install_token: String,
    /// Why the backend is not running, when it is not (`BackendError` text).
    pub backend_detail: String,
}

impl AppState {
    /// Is the local API reachable right now? "Online" for the desktop
    /// app means the local server answers — there is no cloud in v1.
    pub fn online(&self) -> bool {
        matches!(probe_api(self.api_port), ProbeResult::CiosApi { .. })
    }
}

// ---------------------------------------------------------------------------
// Backend status
// ---------------------------------------------------------------------------

#[tauri::command]
pub fn backend_status(state: State<'_, AppState>) -> BackendStatus {
    match state
        .backend
        .lock()
        .ok()
        .and_then(|b| b.as_ref().map(|m| m.status()))
    {
        Some(s) => s,
        None => BackendStatus {
            mode: crate::backend::BackendMode::Unavailable,
            port: state.api_port,
            url: format!("http://127.0.0.1:{}", state.api_port),
            pid: None,
            healthy: false,
            detail: if state.backend_detail.is_empty() {
                "Local API is not running.".to_string()
            } else {
                state.backend_detail.clone()
            },
        },
    }
}

#[tauri::command]
pub fn desktop_data_locations(state: State<'_, AppState>) -> DataLocations {
    state.dirs.describe()
}

// ---------------------------------------------------------------------------
// Offline queue
// ---------------------------------------------------------------------------

#[tauri::command]
pub fn queue_status(state: State<'_, AppState>) -> Result<QueueStatus, String> {
    let online = state.online();
    state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .status(online)
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn enqueue_offline_change(
    state: State<'_, AppState>,
    entity_type: String,
    entity_id: String,
    operation: String,
    payload_json: String,
    base_version: Option<String>,
) -> Result<EnqueueOutcome, String> {
    let online = state.online();
    state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .enqueue_change(
            &entity_type,
            &entity_id,
            &operation,
            &payload_json,
            base_version.as_deref(),
            online,
        )
        .map_err(|e| e.to_string())
}

/// Attempt an auto-apply. Enforces the hard rule: while offline this
/// always fails with `AutoApplyDisabledOffline` — the caller must not
/// proceed. While online it returns `allowed: true` and the caller
/// performs the normal (online) apply path.
#[tauri::command]
pub fn auto_apply_status(state: State<'_, AppState>) -> AutoApplyStatus {
    let online = state.online();
    AutoApplyStatus {
        online,
        allowed: auto_apply_allowed(online),
        reason: if online {
            None
        } else {
            Some(
                "Auto-apply is disabled while offline. The change can be saved as a pending-approval draft for review on reconnect.".to_string(),
            )
        },
    }
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AutoApplyStatus {
    pub online: bool,
    pub allowed: bool,
    pub reason: Option<String>,
}

#[tauri::command]
pub fn list_conflicts(state: State<'_, AppState>) -> Result<Vec<ConflictEntry>, String> {
    state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .list_conflicts()
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn list_pending_changes(state: State<'_, AppState>) -> Result<Vec<QueuedChange>, String> {
    state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .pending()
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn retry_offline_queue(state: State<'_, AppState>) -> Result<ReplayReport, String> {
    let online = state.online();
    if !online {
        return Err("local API is unreachable; queue stays pending".to_string());
    }
    let port = state.api_port;
    let mut target = LocalApiReplayTarget::new(port, state.install_token.clone());
    let (applied, conflicts, failed) = state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .replay(&mut target)
        .map_err(|e| e.to_string())?;
    Ok(ReplayReport {
        applied,
        conflicts,
        failed,
    })
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ReplayReport {
    pub applied: usize,
    pub conflicts: usize,
    pub failed: usize,
}

#[tauri::command]
pub fn resolve_conflict(
    state: State<'_, AppState>,
    conflict_id: i64,
    choice: String,
) -> Result<String, String> {
    let port = state.api_port;
    let mut target = LocalApiReplayTarget::new(port, state.install_token.clone());
    state
        .queue
        .lock()
        .map_err(|e| e.to_string())?
        .resolve_conflict(conflict_id, &choice, &mut target)
        .map_err(|e| e.to_string())
}

// ---------------------------------------------------------------------------
// Local-API replay target (verified routes only)
// ---------------------------------------------------------------------------

/// Minimal std-only HTTP client for the local API.
struct LocalApiReplayTarget {
    port: u16,
    install_token: String,
}

impl LocalApiReplayTarget {
    fn new(port: u16, install_token: String) -> Self {
        Self {
            port,
            install_token,
        }
    }

    /// One HTTP request to the local API. Returns `(status, body)`.
    fn request(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
    ) -> Result<(u16, String), String> {
        self.request_with_timeout(method, path, body, Duration::from_secs(10))
    }

    fn request_with_timeout(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
        io_timeout: Duration,
    ) -> Result<(u16, String), String> {
        if !path.starts_with('/')
            || path.contains("..")
            || path.bytes().any(|b| b < 0x20 || b == b' ' || b == b'\\')
        {
            return Err("invalid request path".to_string());
        }
        if self
            .install_token
            .bytes()
            .any(|b| b == b'\r' || b == b'\n' || b == b'\0')
        {
            return Err("invalid install token".to_string());
        }
        let mut stream = TcpStream::connect_timeout(
            &format!("127.0.0.1:{}", self.port)
                .parse()
                .map_err(|e| format!("bad address: {e}"))?,
            Duration::from_secs(5),
        )
        .map_err(|e| format!("local API unreachable: {e}"))?;
        let _ = stream.set_read_timeout(Some(io_timeout));
        let _ = stream.set_write_timeout(Some(io_timeout));
        let body = body.unwrap_or("");
        let req = format!(
            "{method} {path} HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nX-CIOS-Install-Token: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            self.install_token,
            body.len()
        );
        stream
            .write_all(req.as_bytes())
            .map_err(|e| e.to_string())?;
        let mut buf = Vec::new();
        stream.read_to_end(&mut buf).map_err(|e| e.to_string())?;
        let text = String::from_utf8_lossy(&buf).into_owned();
        let status: u16 = text
            .lines()
            .next()
            .and_then(|l| l.split_whitespace().nth(1))
            .and_then(|s| s.parse().ok())
            .unwrap_or(0);
        let body = text
            .split_once("\r\n\r\n")
            .map(|(_, b)| b)
            .unwrap_or("")
            .to_string();
        Ok((status, body))
    }

    fn get_json(&self, path: &str) -> Option<String> {
        self.request("GET", path, None)
            .ok()
            .filter(|(s, _)| (200..300).contains(s))
            .map(|(_, b)| b)
    }

    /// Extract `updatedAt` (FastAPI camelCase) or `updated_at` from a JSON body.
    fn version_of(body: &str) -> Option<String> {
        let parsed: serde_json::Value = serde_json::from_str(body).ok()?;
        parsed
            .get("updatedAt")
            .or_else(|| parsed.get("updated_at"))
            .and_then(|v| v.as_str())
            .map(ToString::to_string)
    }

    /// Find the `updatedAt` / `updated_at` of one entry in a JSON list body
    /// (or `{ "items": [...] }` page), matched by its `"id"` value.
    fn version_of_list_entry(body: &str, entity_id: &str) -> Option<String> {
        let parsed: serde_json::Value = serde_json::from_str(body).ok()?;
        let entries = parsed
            .as_array()
            .or_else(|| parsed.get("items").and_then(|v| v.as_array()))?;
        for entry in entries {
            if entry.get("id").and_then(|v| v.as_str()) == Some(entity_id) {
                return entry
                    .get("updatedAt")
                    .or_else(|| entry.get("updated_at"))
                    .and_then(|v| v.as_str())
                    .map(ToString::to_string);
            }
        }
        None
    }
}

impl ReplayTarget for LocalApiReplayTarget {
    fn current_version(&self, entity_type: &str, entity_id: &str) -> Option<String> {
        if !OfflineQueue::is_valid_entity_id(entity_id) {
            return None;
        }
        let path = match entity_type {
            "applications" => format!("/api/v1/applications/{entity_id}"),
            "jobs" => format!("/api/v1/jobs/{entity_id}"),
            "resumes" => "/api/v1/resumes/master".to_string(),
            "settings" => "/api/v1/settings".to_string(),
            "saved_searches" => "/api/v1/saved-searches".to_string(),
            _ => return None,
        };
        let body = self.get_json(&path)?;
        if entity_type == "saved_searches" {
            // List endpoint: find the entry by id.
            return Self::version_of_list_entry(&body, entity_id);
        }
        Self::version_of(&body)
    }

    fn apply(&mut self, change: &QueuedChange) -> Result<(), String> {
        if !OfflineQueue::is_valid_entity_id(&change.entity_id) {
            return Err("invalid entity_id".to_string());
        }
        let (method, path): (&str, String) =
            match (change.entity_type.as_str(), change.operation.as_str()) {
                ("applications", "update") => (
                    "PATCH",
                    format!("/api/v1/applications/{}/status", change.entity_id),
                ),
                ("settings", "update") => ("PATCH", "/api/v1/settings".to_string()),
                ("resumes", "update") => ("PUT", "/api/v1/resumes/master".to_string()),
                ("saved_searches", "create") => ("POST", "/api/v1/saved-searches".to_string()),
                ("jobs", "save") => ("POST", format!("/api/v1/jobs/{}/save", change.entity_id)),
                (entity, op) => {
                    return Err(format!(
                    "no replay endpoint for {entity}/{op}; change stays queued for manual review"
                ))
                }
            };
        let (status, body) = self.request(method, &path, Some(&change.payload_json))?;
        if (200..300).contains(&status) {
            Ok(())
        } else {
            Err(format!(
                "local API answered {status}: {}",
                body.chars().take(200).collect::<String>()
            ))
        }
    }
}

// ---------------------------------------------------------------------------
// Updater
// ---------------------------------------------------------------------------

/// The updater public key from `tauri.conf.json` (the same file the
/// build embeds). Empty means "not configured" — the updater stays
/// disabled (fail-closed) when no signing key or update endpoint is
/// configured in `tauri.conf.json` (`plugins.updater`). The `pubkey`
/// field must remain present (empty) because the Tauri updater plugin
/// schema requires it at startup.
fn updater_pubkey() -> String {
    const CONF: &str = include_str!("../tauri.conf.json");
    serde_json::from_str::<serde_json::Value>(CONF)
        .ok()
        .and_then(|v| {
            v.get("plugins")?
                .get("updater")?
                .get("pubkey")?
                .as_str()
                .map(|s| s.to_string())
        })
        .unwrap_or_default()
}

#[tauri::command]
pub fn updater_status(state: State<'_, AppState>) -> UpdaterStatus {
    let enabled = pubkey_configured(&updater_pubkey());
    state
        .updater
        .lock()
        .map(|u| u.status(enabled))
        .unwrap_or_else(|_| UpdaterState::default().status(enabled))
}

#[tauri::command]
pub async fn check_for_update(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<UpdateCheck, String> {
    use tauri_plugin_updater::UpdaterExt;
    if !pubkey_configured(&updater_pubkey()) {
        return Ok(UpdateCheck::Disabled {
            reason: "The auto-updater is disabled in this build because no updater public key or update endpoint is configured in tauri.conf.json (plugins.updater). Configure a signing key pair and update endpoint when packaging custom releases.".to_string(),
        });
    }
    let update = app
        .updater()
        .map_err(|e| e.to_string())?
        .check()
        .await
        .map_err(|e| e.to_string())?;
    let mut guard = state.updater.lock().map_err(|e| e.to_string())?;
    guard.last_check = Some(now_unix_secs());
    let _ = guard.save(&state.dirs.updater_state_path);
    match update {
        Some(u) => Ok(UpdateCheck::Available {
            version: u.version.clone(),
            current_version: u.current_version.clone(),
            body: u.body.clone(),
        }),
        None => Ok(UpdateCheck::UpToDate {
            current_version: guard.current_version.clone(),
        }),
    }
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase", tag = "kind")]
pub enum UpdateCheck {
    Disabled {
        reason: String,
    },
    UpToDate {
        current_version: String,
    },
    Available {
        version: String,
        current_version: String,
        body: Option<String>,
    },
}

#[tauri::command]
pub async fn install_update(app: AppHandle, state: State<'_, AppState>) -> Result<String, String> {
    use tauri_plugin_updater::UpdaterExt;
    if !pubkey_configured(&updater_pubkey()) {
        return Err("updater is disabled: no public key configured".to_string());
    }
    // 1. Snapshot first: record the previous version + copy the DB.
    {
        let mut guard = state.updater.lock().map_err(|e| e.to_string())?;
        record_pre_update_snapshot(&mut guard, &state.dirs.backups_dir, &state.dirs.db_path)
            .map_err(|e| format!("pre-update snapshot failed, update aborted: {e}"))?;
        guard
            .save(&state.dirs.updater_state_path)
            .map_err(|e| e.to_string())?;
    }
    // 2. Download, verify optional manifest SHA-256, then install
    //    (minisign signature verification is always enforced by update.install).
    let update = app
        .updater()
        .map_err(|e| e.to_string())?
        .check()
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "no update available".to_string())?;
    let bytes = update
        .download(|_, _| {}, || {})
        .await
        .map_err(|e| e.to_string())?;
    if let Some(expected_sha256) = extract_expected_sha256(&update.raw_json) {
        if !verify_artifact_hash(&bytes, &expected_sha256) {
            return Err("update aborted: artifact SHA-256 mismatch".to_string());
        }
    } else {
        eprintln!(
            "CIOS: update manifest has no sha256 field; proceeding with minisign signature verification"
        );
    }
    update.install(bytes).map_err(|e| e.to_string())?;
    // 3. Restart into the new version; the startup self-check runs there.
    app.restart();
}

#[tauri::command]
pub fn rollback_to_previous(state: State<'_, AppState>) -> Result<RollbackOutcome, String> {
    let guard = state.updater.lock().map_err(|e| e.to_string())?;
    Ok(rollback_plan(&guard, &state.dirs.backups_dir))
}

/// Run the post-update self-check. Called from `main.rs` on startup;
/// also exposed so Settings can re-run it.
pub fn startup_self_check(state: &AppState) -> SelfCheck {
    let api_healthy = state.online();
    let mut guard = match state.updater.lock() {
        Ok(g) => g,
        Err(e) => {
            return SelfCheck::Failed {
                reason: format!("updater state poisoned: {e}"),
            }
        }
    };
    let check = run_startup_self_check(
        &mut guard,
        api_healthy,
        &state.dirs.db_path,
        &state.dirs.queue_db_path,
    );
    let _ = guard.save(&state.dirs.updater_state_path);
    check
}

fn now_unix_secs() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

// ---------------------------------------------------------------------------
// Desktop-only plugins (headed browser)
// ---------------------------------------------------------------------------

/// Persisted per-plugin toggles, stored in the desktop config file
/// (`config.json`) as `{"plugins": {"<id>": {"enabled": bool}}}`.
/// The search plugin's own `ENABLED` flag is a separate gate — the
/// shell never enables a source the search service has gated off.
fn plugin_overrides(dirs: &CiosDataDirs) -> serde_json::Map<String, serde_json::Value> {
    std::fs::read_to_string(&dirs.config_path)
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.get("plugins").cloned())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

fn effective_plugins(dirs: &CiosDataDirs) -> Vec<DesktopPlugin> {
    let overrides = plugin_overrides(dirs);
    plugins::registry()
        .into_iter()
        .map(|mut p| {
            if let Some(entry) = overrides.get(&p.id) {
                if let Some(enabled) = entry.get("enabled").and_then(|v| v.as_bool()) {
                    p.enabled = enabled;
                }
                if let Some(for_testing) = entry.get("for_testing").and_then(|v| v.as_bool()) {
                    p.enabled_for_testing = for_testing;
                }
            }
            p
        })
        .collect()
}

#[tauri::command]
pub fn list_desktop_plugins(state: State<'_, AppState>) -> Vec<DesktopPlugin> {
    effective_plugins(&state.dirs)
}

/// Enable or disable a desktop plugin. `for_testing` + `reason`
/// records an audited test-only enable (permitted without a recorded
/// lawful basis, persisted with the reason and timestamp). A production
/// enable (`for_testing = false`) requires a recorded lawful basis.
#[tauri::command]
pub fn set_desktop_plugin_enabled(
    state: State<'_, AppState>,
    plugin_id: String,
    enabled: bool,
    for_testing: bool,
    reason: Option<String>,
) -> Result<String, String> {
    let plugin = plugins::find_plugin(&plugin_id)
        .ok_or_else(|| PluginError::UnknownPlugin(plugin_id.clone()).to_string())?;
    if enabled && for_testing {
        plugins::assert_test_enableable(&plugin, reason.as_deref()).map_err(|e| e.to_string())?;
    } else if enabled {
        plugins::assert_enableable(&plugin).map_err(|e| e.to_string())?;
    }
    let now_unix = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let mut overrides = plugin_overrides(&state.dirs);
    overrides.insert(
        plugin_id.clone(),
        serde_json::json!({
            "enabled": enabled && !for_testing,
            "for_testing": enabled && for_testing,
            "reason": if enabled { reason.clone() } else { None },
            "enabled_at_unix": if enabled { Some(now_unix) } else { None },
        }),
    );
    let mut config: serde_json::Value = std::fs::read_to_string(&state.dirs.config_path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| serde_json::json!({}));
    config
        .as_object_mut()
        .ok_or_else(|| "desktop config is not a JSON object".to_string())?
        .insert("plugins".to_string(), serde_json::Value::Object(overrides));
    std::fs::write(
        &state.dirs.config_path,
        serde_json::to_string_pretty(&config).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    Ok(if !enabled {
        format!("plugin {plugin_id} disabled (desktop toggle persisted; the search plugin's own gate still applies)")
    } else if for_testing {
        format!("plugin {plugin_id} enabled FOR TESTING ONLY (reason recorded: {}); no lawful basis is recorded, so this is not a production enable", reason.unwrap_or_default())
    } else {
        format!("plugin {plugin_id} enabled (desktop toggle persisted; the search plugin's own gate still applies)")
    })
}

fn ensure_headed_plugin_window(
    app: &AppHandle,
    dirs: &CiosDataDirs,
    plugin_id: &str,
    query: &str,
    location: &str,
) -> Result<(DesktopPlugin, String), String> {
    let plugin = effective_plugins(dirs)
        .into_iter()
        .find(|p| p.id == plugin_id)
        .ok_or_else(|| PluginError::UnknownPlugin(plugin_id.to_string()).to_string())?;
    plugins::assert_launchable(&plugin, Runtime::Desktop).map_err(|e| e.to_string())?;
    if !plugins::is_effectively_enabled(&plugin) {
        return Err(format!(
            "plugin {plugin_id} is disabled (no lawful basis recorded yet); enable it for testing with a recorded reason, or for production once a lawful basis is recorded"
        ));
    }
    let label = plugins::window_label(&plugin);
    if let Some(window) = app.get_webview_window(&label) {
        let _ = window.set_focus();
        return Ok((plugin, format!("plugin window {label} already open")));
    }
    let url = plugins::launch_target(&plugin, query, location);
    let parsed: tauri::Url = url.parse().map_err(|e| format!("bad plugin URL: {e}"))?;
    WebviewWindowBuilder::new(app, &label, WebviewUrl::External(parsed))
        .title(format!("{} — CIOS", plugin.name))
        .inner_size(1200.0, 800.0)
        .visible(true)
        .build()
        .map_err(|e| PluginError::Window(e.to_string()).to_string())?;
    Ok((plugin, format!("opened headed window for {plugin_id} at {url}")))
}

fn trigger_local_headed_discovery(
    port: u16,
    install_token: &str,
    online: bool,
    plugin: &DesktopPlugin,
    query: &str,
    location: &str,
    window_status: &str,
) -> Result<String, String> {
    if !online {
        return Ok(format!(
            "{window_status}; local API is offline on 127.0.0.1:{port} — headed discovery was not run"
        ));
    }
    let payload = serde_json::to_string(&plugins::headed_discover_payload(plugin, query, location))
        .map_err(|e| format!("failed to serialize headed discovery payload: {e}"))?;
    let client = LocalApiReplayTarget::new(port, install_token.to_string());
    match client.request_with_timeout(
        "POST",
        "/api/v1/jobs/discover",
        Some(&payload),
        Duration::from_secs(30),
    ) {
        Ok((status, body)) if (200..300).contains(&status) => {
            let summary: String = body.chars().take(300).collect();
            Ok(format!(
                "{window_status}; local headed discovery succeeded (HTTP {status}): {summary}"
            ))
        }
        Ok((status, body)) => {
            let summary: String = body.chars().take(300).collect();
            Err(format!(
                "{window_status}; local headed discovery failed (HTTP {status}): {summary}"
            ))
        }
        Err(err) => Ok(format!(
            "{window_status}; local API is offline ({err}) — headed discovery was not run"
        )),
    }
}

/// Open the headed browser window for a desktop-only plugin (e.g.
/// Bayt). The window is a real, visible window — the thing a headless
/// server cannot provide. `query` / `location` are the user's own
/// search inputs; when empty they are omitted (no default location).
#[tauri::command]
pub fn launch_desktop_plugin(
    app: AppHandle,
    state: State<'_, AppState>,
    plugin_id: String,
    query: Option<String>,
    location: Option<String>,
) -> Result<String, String> {
    let (_, window_status) = ensure_headed_plugin_window(
        &app,
        &state.dirs,
        &plugin_id,
        query.as_deref().unwrap_or(""),
        location.as_deref().unwrap_or(""),
    )?;
    Ok(window_status)
}

/// Open or focus the headed browser window for an enabled desktop-only
/// plugin and trigger local headed discovery (`POST /api/v1/jobs/discover`)
/// against the loopback API with `headedSources: [plugin.id]`.
#[tauri::command]
pub fn trigger_headed_desktop_plugin(
    app: AppHandle,
    state: State<'_, AppState>,
    plugin_id: String,
    query: Option<String>,
    location: Option<String>,
) -> Result<String, String> {
    let q = query.as_deref().unwrap_or("");
    let loc = location.as_deref().unwrap_or("");
    let (plugin, window_status) =
        ensure_headed_plugin_window(&app, &state.dirs, &plugin_id, q, loc)?;
    trigger_local_headed_discovery(
        state.api_port,
        &state.install_token,
        state.online(),
        &plugin,
        q,
        loc,
        &window_status,
    )
}

#[tauri::command]
pub fn close_desktop_plugin(app: AppHandle, plugin_id: String) -> Result<String, String> {
    let plugin = plugins::find_plugin(&plugin_id)
        .ok_or_else(|| PluginError::UnknownPlugin(plugin_id.clone()).to_string())?;
    let label = plugins::window_label(&plugin);
    match app.get_webview_window(&label) {
        Some(w) => {
            w.close().map_err(|e| e.to_string())?;
            Ok(format!("closed {label}"))
        }
        None => Ok(format!("{label} is not open")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::sync::mpsc;
    use std::thread;

    #[test]
    fn trigger_local_headed_discovery_reports_honest_offline_outcome() {
        let bayt = plugins::find_plugin("bayt").unwrap();
        let outcome = trigger_local_headed_discovery(
            8000,
            "tok-test",
            false,
            &bayt,
            "",
            "",
            "opened headed window for bayt at https://www.bayt.com/en/jobs/",
        )
        .expect("offline local API should return honest outcome string");
        assert!(outcome.contains("local API is offline"), "{outcome}");
        assert!(outcome.contains("headed discovery was not run"), "{outcome}");
    }

    #[test]
    fn trigger_local_headed_discovery_posts_headed_sources_and_install_token() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 4096];
                let n = stream.read(&mut buf).unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]).into_owned();
                let _ = tx.send(req);
                let _ = stream.write_all(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ingestedNew\":2,\"sourcesRun\":[\"bayt\"]}",
                );
                let _ = stream.flush();
            }
        });

        let bayt = plugins::find_plugin("bayt").unwrap();
        let outcome = trigger_local_headed_discovery(
            port,
            "tok-xyz",
            true,
            &bayt,
            "nurse",
            "Dubai",
            "opened headed window for bayt at https://www.bayt.com/en/jobs/?q=nurse&location=Dubai",
        )
        .expect("200 OK should succeed");

        let raw_req = rx.recv().expect("mock API should receive POST request");
        assert!(raw_req.starts_with("POST /api/v1/jobs/discover HTTP/1.0\r\n"));
        assert!(raw_req.contains("X-CIOS-Install-Token: tok-xyz\r\n"));
        assert!(raw_req.contains("Content-Type: application/json\r\n"));
        let (_, body) = raw_req.split_once("\r\n\r\n").unwrap();
        let parsed: serde_json::Value = serde_json::from_str(body).unwrap();
        assert_eq!(
            parsed,
            serde_json::json!({
                "query": "nurse",
                "location": "Dubai",
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            })
        );
        assert!(outcome.contains("HTTP 200"), "{outcome}");
    }

    #[test]
    fn version_of_reads_fastapi_camel_case_updated_at_and_list_entries() {
        let single = r#"{"id":"app-1","status":"applied","updatedAt":"2026-12-08T01:00:00Z"}"#;
        assert_eq!(
            LocalApiReplayTarget::version_of(single).as_deref(),
            Some("2026-12-08T01:00:00Z")
        );
        let legacy = r#"{"id":"app-1","updated_at":"2026-12-07T00:00:00Z"}"#;
        assert_eq!(
            LocalApiReplayTarget::version_of(legacy).as_deref(),
            Some("2026-12-07T00:00:00Z")
        );
        let list = r#"[{"id":"s-1","updatedAt":"2026-12-08T02:00:00Z"},{"id":"s-2","updatedAt":"2026-12-08T03:00:00Z"}]"#;
        assert_eq!(
            LocalApiReplayTarget::version_of_list_entry(list, "s-2").as_deref(),
            Some("2026-12-08T03:00:00Z")
        );
    }
}

// (end of commands)

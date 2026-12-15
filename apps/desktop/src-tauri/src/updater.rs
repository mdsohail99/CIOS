//! Auto-updater + rollback (spec §11, `docs/desktop/sync-updates.md`).
//!
//! Update flow (Tauri updater plugin, v2):
//! 1. On launch (and on demand) the app checks the update endpoint for
//!    a newer version. The check is **fail-closed**: although
//!    `plugins.updater.active` is `true` in `tauri.conf.json` (with
//!    endpoint and minisign pubkey configured), an empty or placeholder
//!    pubkey still disables the updater — an unsigned update can never
//!    be installed.
//! 2. Candidate update signature verification (minisign against the
//!    pinned public key) is always enforced by the Tauri updater plugin
//!    inside `update.install(bytes)`. When the update manifest includes
//!    a top-level `sha256` or `sha256sum` field, `install_update` in
//!    `commands.rs` also verifies the downloaded artifact bytes with
//!    `verify_artifact_hash` before calling `update.install(bytes)`.
//!    Either a signature mismatch or a SHA-256 mismatch rejects the
//!    update and the installed version keeps running.
//! 3. One-click update: `install_update` records a pre-update snapshot
//!    (current version + a copy of `cios.db` in `backups/`), then
//!    downloads, installs and restarts.
//! 4. Rollback: on the first launch after an update the app runs a
//!    startup self-check (local API `/health` + databases openable). If
//!    it fails, the state is marked `rollback_required`, the failure is
//!    logged, and `rollback_to_previous` restores the pre-update
//!    database backup and — when a previous installer was cached in the
//!    data dir — reinstalls the previous version. When no cached
//!    previous installer exists the command returns the exact manual
//!    recovery steps instead of pretending a rollback happened.
//!
//! Local data is never deleted or destructively migrated by an update:
//! the SQLite file, vault entries and documents live in the app-data
//! directory (see `data_dirs`), outside the bundle, and migrations run
//! on launch via the API (`apps/api/src/core/database.py`).

use std::fs;
use std::path::{Path, PathBuf};

use serde::Serialize;
use sha2::{Digest, Sha256};

/// Placeholder marker: any pubkey that is empty or still carries the
/// placeholder means "no signing key configured".
pub fn pubkey_configured(pubkey: &str) -> bool {
    let p = pubkey.trim();
    !p.is_empty() && !p.starts_with("REPLACE")
}

/// Extract an optional top-level SHA-256 digest (`sha256` or `sha256sum`)
/// from a Tauri updater manifest, trimmed and normalized to lowercase.
pub fn extract_expected_sha256(raw_json: &serde_json::Value) -> Option<String> {
    ["sha256", "sha256sum"].iter().find_map(|key| {
        raw_json
            .get(*key)
            .and_then(|v| v.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_ascii_lowercase)
    })
}

/// SHA-256 of `bytes` must equal `expected_hex` (case-insensitive).
pub fn verify_artifact_hash(bytes: &[u8], expected_hex: &str) -> bool {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hex::encode(hasher.finalize()).eq_ignore_ascii_case(expected_hex.trim())
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdaterStatus {
    pub current_version: String,
    pub previous_version: Option<String>,
    pub update_pending: bool,
    pub rollback_required: bool,
    pub updater_enabled: bool,
    pub last_check: Option<String>,
    pub last_error: Option<String>,
    pub channel: String,
}

/// Persistent updater state, stored as JSON in the app-data directory
/// (`updater-state.json`). Survives updates — it is user data, not
/// bundle content.
#[derive(Debug, Clone, Serialize, serde::Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct UpdaterState {
    pub current_version: String,
    pub previous_version: Option<String>,
    pub previous_bundle_path: Option<PathBuf>,
    pub update_pending: bool,
    pub rollback_required: bool,
    pub last_check: Option<String>,
    pub last_error: Option<String>,
    pub channel: String,
}

impl Default for UpdaterState {
    fn default() -> Self {
        Self {
            current_version: env!("CARGO_PKG_VERSION").to_string(),
            previous_version: None,
            previous_bundle_path: None,
            update_pending: false,
            rollback_required: false,
            last_check: None,
            last_error: None,
            channel: "stable".to_string(),
        }
    }
}

impl UpdaterState {
    pub fn load(path: &Path) -> Self {
        fs::read_to_string(path)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(path, serde_json::to_string_pretty(self).unwrap_or_default())
    }

    pub fn status(&self, updater_enabled: bool) -> UpdaterStatus {
        UpdaterStatus {
            current_version: self.current_version.clone(),
            previous_version: self.previous_version.clone(),
            update_pending: self.update_pending,
            rollback_required: self.rollback_required,
            updater_enabled,
            last_check: self.last_check.clone(),
            last_error: self.last_error.clone(),
            channel: self.channel.clone(),
        }
    }
}

/// Outcome of a startup self-check after an update.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SelfCheck {
    /// New version is healthy (API answers, databases openable).
    Healthy,
    /// New version failed: rollback is required.
    Failed { reason: String },
}

/// Record a pre-update snapshot: remember the current version and copy
/// the database to `backups/pre-update-<version>-<unix_ts>.db`.
/// Returns the backup path. The copy is best-effort but a failure is
/// reported (an update without a backup is not started by the caller).
pub fn record_pre_update_snapshot(
    state: &mut UpdaterState,
    backups_dir: &Path,
    db_path: &Path,
) -> std::io::Result<PathBuf> {
    fs::create_dir_all(backups_dir)?;
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let backup = backups_dir.join(format!("pre-update-{}-{}.db", state.current_version, ts));
    if db_path.exists() {
        fs::copy(db_path, &backup)?;
    }
    state.previous_version = Some(state.current_version.clone());
    state.update_pending = true;
    Ok(backup)
}

/// Startup self-check run on the first launch after an update:
/// the local API must answer `/health` AND both SQLite files must be
/// openable. A failure marks the state `rollback_required`.
pub fn run_startup_self_check(
    state: &mut UpdaterState,
    api_healthy: bool,
    db_path: &Path,
    queue_db_path: &Path,
) -> SelfCheck {
    if !state.update_pending {
        return SelfCheck::Healthy;
    }
    let mut problems: Vec<String> = vec![];
    if !api_healthy {
        problems.push("local API did not answer /health after update".to_string());
    }
    for (label, p) in [("main database", db_path), ("offline queue", queue_db_path)] {
        if !p.exists() {
            problems.push(format!(
                "{label} file missing after update: {}",
                p.display()
            ));
        } else if let Err(e) =
            rusqlite::Connection::open(p).and_then(|c| c.query_row("SELECT 1", [], |_| Ok(())))
        {
            problems.push(format!("{label} unreadable after update: {e}"));
        }
    }
    if problems.is_empty() {
        state.update_pending = false;
        state.rollback_required = false;
        state.last_error = None;
        SelfCheck::Healthy
    } else {
        state.rollback_required = true;
        state.last_error = Some(problems.join("; "));
        SelfCheck::Failed {
            reason: problems.join("; "),
        }
    }
}

/// What a rollback can actually do right now.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum RollbackOutcome {
    /// A cached previous installer exists: reinstall it, then restore
    /// the pre-update database backup.
    RestoreFromCache {
        previous_version: String,
        installer_path: String,
        db_backup: Option<String>,
    },
    /// No cached installer: the app cannot reinstall the old version
    /// by itself. Returns the exact manual steps; local data is
    /// preserved in the app-data directory either way.
    ManualStepsRequired {
        previous_version: String,
        db_backup: Option<String>,
        steps: Vec<String>,
    },
}

pub fn rollback_plan(state: &UpdaterState, backups_dir: &Path) -> RollbackOutcome {
    let previous = state
        .previous_version
        .clone()
        .unwrap_or_else(|| "previous".to_string());
    let db_backup = fs::read_dir(backups_dir)
        .ok()
        .and_then(|entries| {
            entries
                .flatten()
                .map(|e| e.path())
                .filter(|p| {
                    p.file_name()
                        .map(|n| n.to_string_lossy().starts_with("pre-update-"))
                        .unwrap_or(false)
                })
                .max()
        })
        .map(|p| p.display().to_string());
    match &state.previous_bundle_path {
        Some(p) if p.exists() => RollbackOutcome::RestoreFromCache {
            previous_version: previous,
            installer_path: p.display().to_string(),
            db_backup,
        },
        _ => RollbackOutcome::ManualStepsRequired {
            steps: vec![
                format!("Download CIOS {previous} from the releases page (the update server keeps the previous release)."),
                "Install it over the current version — do not uninstall first.".to_string(),
                "Your data is untouched: it lives in the app-data directory, outside the app bundle (see desktop_data_locations).".to_string(),
                "If the new version corrupted data, restore the pre-update database backup listed in db_backup over cios.db while the app is stopped.".to_string(),
                "Report the failure: the update is recorded in updater-state.json with the self-check error.".to_string(),
            ],
            previous_version: previous,
            db_backup,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::data_dirs::CiosDataDirs;

    #[test]
    fn placeholder_pubkey_disables_updater() {
        assert!(!pubkey_configured(""));
        assert!(!pubkey_configured("REPLACE-WITH-UPDATER-PUBLIC-KEY"));
        assert!(pubkey_configured(
            "RWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0p5r6B8H8h0A=="
        ));
    }

    #[test]
    fn artifact_hash_verification() {
        let bytes = b"cios-update-artifact";
        let mut h = Sha256::new();
        h.update(bytes);
        let expected = hex::encode(h.finalize());
        assert!(verify_artifact_hash(bytes, &expected));
        assert!(verify_artifact_hash(bytes, &expected.to_uppercase()));
        assert!(!verify_artifact_hash(bytes, "00"));
        assert!(!verify_artifact_hash(b"tampered", &expected));
    }

    #[test]
    fn extract_expected_sha256_handles_manifest_variants() {
        let digest = "ABCDEF0123456789";
        let normalized = Some(digest.to_ascii_lowercase());

        // Present top-level sha256 with uppercase hex and surrounding whitespace.
        let with_sha256 = serde_json::json!({ "sha256": format!("  {digest} \n") });
        assert_eq!(extract_expected_sha256(&with_sha256), normalized);

        // Fallback to top-level sha256sum when sha256 is absent or blank.
        let with_sha256sum = serde_json::json!({ "sha256": "   ", "sha256sum": digest });
        assert_eq!(extract_expected_sha256(&with_sha256sum), normalized);

        // Nested-only field is ignored.
        let nested_only = serde_json::json!({ "platforms": { "windows-x86_64": { "sha256": digest } } });
        assert_eq!(extract_expected_sha256(&nested_only), None);

        // Blank / missing fields return None.
        assert_eq!(extract_expected_sha256(&serde_json::json!({ "sha256": "" })), None);
        assert_eq!(extract_expected_sha256(&serde_json::json!({ "sha256sum": "  \t " })), None);
        assert_eq!(extract_expected_sha256(&serde_json::json!({ "signature": "sig" })), None);
    }

    #[test]
    fn snapshot_copies_db_and_records_previous_version() {
        let tmp = tempfile::tempdir().unwrap();
        let dirs = CiosDataDirs::from_base(&tmp.path().join("data"));
        dirs.ensure().unwrap();
        fs::write(&dirs.db_path, b"sqlite-data").unwrap();
        let mut state = UpdaterState::default();
        state.current_version = "1.2.0".to_string();
        let backup =
            record_pre_update_snapshot(&mut state, &dirs.backups_dir, &dirs.db_path).unwrap();
        assert!(backup.exists());
        assert_eq!(fs::read(&backup).unwrap(), b"sqlite-data");
        assert_eq!(state.previous_version.as_deref(), Some("1.2.0"));
        assert!(state.update_pending);
    }

    #[test]
    fn self_check_failure_marks_rollback_required() {
        let tmp = tempfile::tempdir().unwrap();
        let dirs = CiosDataDirs::from_base(&tmp.path().join("data"));
        dirs.ensure().unwrap();
        let mut state = UpdaterState::default();
        state.update_pending = true;
        // API down + DB missing.
        let check = run_startup_self_check(&mut state, false, &dirs.db_path, &dirs.queue_db_path);
        assert!(matches!(check, SelfCheck::Failed { .. }));
        assert!(state.rollback_required);
        assert!(state.last_error.is_some());
    }

    #[test]
    fn self_check_passes_when_healthy() {
        let tmp = tempfile::tempdir().unwrap();
        let dirs = CiosDataDirs::from_base(&tmp.path().join("data"));
        dirs.ensure().unwrap();
        // Create real (empty) SQLite files so the open probe succeeds.
        rusqlite::Connection::open(&dirs.db_path).unwrap();
        rusqlite::Connection::open(&dirs.queue_db_path).unwrap();
        let mut state = UpdaterState::default();
        state.update_pending = true;
        let check = run_startup_self_check(&mut state, true, &dirs.db_path, &dirs.queue_db_path);
        assert_eq!(check, SelfCheck::Healthy);
        assert!(!state.update_pending);
        assert!(!state.rollback_required);
    }

    #[test]
    fn rollback_without_cached_installer_returns_manual_steps() {
        let tmp = tempfile::tempdir().unwrap();
        let dirs = CiosDataDirs::from_base(&tmp.path().join("data"));
        dirs.ensure().unwrap();
        let mut state = UpdaterState::default();
        state.previous_version = Some("1.1.0".to_string());
        match rollback_plan(&state, &dirs.backups_dir) {
            RollbackOutcome::ManualStepsRequired {
                steps,
                previous_version,
                ..
            } => {
                assert_eq!(previous_version, "1.1.0");
                assert!(!steps.is_empty());
            }
            other => panic!("expected manual steps, got {other:?}"),
        }
    }
}

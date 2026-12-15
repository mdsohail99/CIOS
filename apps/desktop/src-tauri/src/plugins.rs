//! Desktop-only plugin slot (headed-browser plugins).
//!
//! Background: some job sources can only be reached from a browser
//! with a **visible window** (a headed browser). A server has no
//! window, so those sources cannot run there — this is a technical
//! constraint, not a judgement about the source. The Tauri desktop app
//! *does* have a visible window, so it hosts a plugin slot for them.
//!
//! The first such plugin is **Bayt** (`services/search/cios_search/plugins/bayt/`):
//! its HTTP path exists alongside the desktop shell's headed-window
//! trigger (`trigger_headed_desktop_plugin`), while the plugin remains
//! `ENABLED = False` pending a recorded lawful basis. This slot provides
//! the visible headed window and discovery trigger without bypassing
//! either gate:
//!
//! * `requires_headed_browser = true`, `runs_on_server = false`:
//!   the plugin can only be launched from the desktop shell.
//! * Enabling for production still requires a recorded lawful basis
//!   (`legal_basis_recorded`). Bayt has none recorded yet, so a
//!   production enable is refused.
//! * **Audited test-only opt-in:** `set_desktop_plugin_enabled(...,
//!   for_testing = true, reason = "...")` allows enabling a gated plugin
//!   for local testing with a recorded reason and timestamp, while
//!   keeping `legal_basis_recorded: false` so a test enable is never
//!   mistaken for a production enable. The shell never mutates the search
//!   plugin's own `ENABLED` flag.
//! * The headed window is a real, visible `WebviewWindow` (label
//!   `plugin-<id>`) pointed at the source's list page. When enabled,
//!   `trigger_headed_desktop_plugin` opens or focuses this window and
//!   dispatches local discovery (`/api/v1/jobs/discover`) with
//!   `headedSources: [plugin.id]`.
//!
//! Only headed-browser sources belong in this registry. Standard HTTP
//! sources (Idealist, TheMuse, BuiltIn, YCombinator, etc.) run directly
//! in the search service and do not require a desktop window.
//!
//! Location is a user input, nothing more: `launch_target` takes the
//! query/location the user typed (if any) and passes them through to
//! the source. There is no default location anywhere in this module.

use serde::Serialize;
use thiserror::Error;

/// Where code is running. Server builds have no visible window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Runtime {
    Desktop,
    Server,
}

#[derive(Debug, Error)]
pub enum PluginError {
    #[error("unknown desktop plugin: {0}")]
    UnknownPlugin(String),
    #[error(
        "plugin {0} requires a headed browser with a visible window and cannot run on a server"
    )]
    RequiresHeadedBrowser(String),
    #[error("plugin {0} cannot be enabled for production: no lawful basis has been recorded for it yet (a test-only enable with a recorded reason is still possible)")]
    NoLawfulBasis(String),
    #[error("enabling plugin {0} for testing requires a recorded reason")]
    TestEnableNeedsReason(String),
    #[error("plugin window error: {0}")]
    Window(String),
}

/// A plugin the desktop shell can host.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DesktopPlugin {
    /// Registry id — matches the search plugin name (`bayt`).
    pub id: String,
    pub name: String,
    /// Human-readable description of what the plugin does.
    pub description: String,
    /// True when the plugin needs a browser with a visible window.
    pub requires_headed_browser: bool,
    /// False when the plugin cannot run on a headless server.
    pub runs_on_server: bool,
    /// Whether the plugin is currently enabled in the desktop shell
    /// (production enable — requires a recorded lawful basis).
    pub enabled: bool,
    /// Whether the plugin is enabled **for local testing only** via an
    /// audited test-only opt-in. A test enable is recorded with its reason
    /// and never implies a lawful basis; `legal_basis_recorded` stays false.
    pub enabled_for_testing: bool,
    /// Whether a lawful basis for this source has been recorded
    /// (see `docs/scraping/sources.md`). A production enable is refused
    /// until set.
    pub legal_basis_recorded: bool,
    /// Regions the source covers, as declared by the source plugin
    /// itself — coverage information, not a default or a filter.
    pub regions: Vec<String>,
    /// The source's public list page (headed window target).
    pub list_url: String,
    /// The source's search API, when it has one (HTTP path).
    pub api_url: Option<String>,
}

/// The registry of desktop-hostable plugins. Bayt is the first entry;
/// further headed-browser sources are added here, one entry each, with
/// their own `requires_headed_browser` / `legal_basis_recorded` flags.
pub fn registry() -> Vec<DesktopPlugin> {
    vec![DesktopPlugin {
        id: "bayt".to_string(),
        name: "Bayt".to_string(),
        description: "Bayt job source (Tier E, HTTP JSON/HTML path + desktop headed-window trigger). Disabled by default pending a recorded lawful basis; an audited test-only opt-in is available with a recorded reason.".to_string(),
        requires_headed_browser: true,
        runs_on_server: false,
        enabled: false,
        enabled_for_testing: false,
        legal_basis_recorded: false,
        regions: ["AE", "SA", "QA", "KW", "ME"]
            .iter()
            .map(|s| s.to_string())
            .collect(),
        list_url: "https://www.bayt.com/en/jobs/".to_string(),
        api_url: Some("https://www.bayt.com/en/jobs/api/search/".to_string()),
    }]
}

pub fn find_plugin(id: &str) -> Option<DesktopPlugin> {
    registry().into_iter().find(|p| p.id == id)
}

/// Can this plugin run on this runtime? Desktop-only plugins
/// (headed browser) can never run on a server.
pub fn can_run_here(plugin: &DesktopPlugin, runtime: Runtime) -> bool {
    match runtime {
        Runtime::Desktop => true,
        Runtime::Server => plugin.runs_on_server,
    }
}

/// Guard a launch: refuse server runtimes for headed plugins.
pub fn assert_launchable(plugin: &DesktopPlugin, runtime: Runtime) -> Result<(), PluginError> {
    if !can_run_here(plugin, runtime) {
        return Err(PluginError::RequiresHeadedBrowser(plugin.id.clone()));
    }
    Ok(())
}

/// Guard a production enable: refuse while no lawful basis is recorded.
pub fn assert_enableable(plugin: &DesktopPlugin) -> Result<(), PluginError> {
    if !plugin.legal_basis_recorded {
        return Err(PluginError::NoLawfulBasis(plugin.id.clone()));
    }
    Ok(())
}

/// Guard a test-only enable. Allowed without a lawful basis, but only
/// with a recorded reason — the reason is persisted with the toggle so
/// a test enable is always auditable and never looks like a production
/// enable.
pub fn assert_test_enableable(
    plugin: &DesktopPlugin,
    reason: Option<&str>,
) -> Result<(), PluginError> {
    match reason {
        Some(r) if !r.trim().is_empty() => Ok(()),
        _ => Err(PluginError::TestEnableNeedsReason(plugin.id.clone())),
    }
}

/// True when the plugin may be launched (production enable or an
/// audited test-only enable).
pub fn is_effectively_enabled(plugin: &DesktopPlugin) -> bool {
    plugin.enabled || plugin.enabled_for_testing
}

/// URL-encode one query value (`application/x-www-form-urlencoded`).
fn encode(value: &str) -> String {
    let mut out = String::new();
    for b in value.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char)
            }
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// Build the headed window's target URL from the user's own search
/// inputs. `query` / `location` are passed through exactly as typed;
/// when either is empty it is omitted — there is no default location,
/// no default query, and no test-scope value substituted.
pub fn launch_target(plugin: &DesktopPlugin, query: &str, location: &str) -> String {
    let mut params: Vec<String> = vec![];
    if !query.trim().is_empty() {
        params.push(format!("keywords={}", encode(query.trim())));
    }
    if !location.trim().is_empty() {
        params.push(format!("location={}", encode(location.trim())));
    }
    if params.is_empty() {
        plugin.list_url.clone()
    } else {
        format!("{}?{}", plugin.list_url, params.join("&"))
    }
}

/// Build the `/api/v1/jobs/discover` JSON payload for a headed desktop
/// plugin trigger. Always sets `"sources"` and `"headedSources"` to
/// `[plugin.id]`, and includes `"query"` / `"location"` only when the
/// user supplied a non-empty value — never invents or injects a
/// default location or city.
pub fn headed_discover_payload(
    plugin: &DesktopPlugin,
    query: &str,
    location: &str,
) -> serde_json::Value {
    let mut map = serde_json::Map::new();
    let trimmed_query = query.trim();
    if !trimmed_query.is_empty() {
        map.insert(
            "query".to_string(),
            serde_json::Value::String(trimmed_query.to_string()),
        );
    }
    let trimmed_location = location.trim();
    if !trimmed_location.is_empty() {
        map.insert(
            "location".to_string(),
            serde_json::Value::String(trimmed_location.to_string()),
        );
    }
    let sources = serde_json::json!([plugin.id]);
    map.insert("sources".to_string(), sources.clone());
    map.insert("headedSources".to_string(), sources);
    serde_json::Value::Object(map)
}

/// Label of the headed window for a plugin.
pub fn window_label(plugin: &DesktopPlugin) -> String {
    format!("plugin-{}", plugin.id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bayt_is_registered_as_desktop_only_headed_plugin() {
        let bayt = find_plugin("bayt").expect("bayt must be registered");
        assert!(bayt.requires_headed_browser);
        assert!(!bayt.runs_on_server);
        assert!(!bayt.enabled, "Bayt stays disabled by default");
        assert!(!bayt.legal_basis_recorded);
        assert!(can_run_here(&bayt, Runtime::Desktop));
        assert!(!can_run_here(&bayt, Runtime::Server));
        assert!(matches!(
            assert_launchable(&bayt, Runtime::Server),
            Err(PluginError::RequiresHeadedBrowser(_))
        ));
    }

    #[test]
    fn enabling_bayt_for_production_is_refused_without_a_recorded_lawful_basis() {
        let bayt = find_plugin("bayt").unwrap();
        assert!(matches!(
            assert_enableable(&bayt),
            Err(PluginError::NoLawfulBasis(_))
        ));
    }

    #[test]
    fn enabling_bayt_for_testing_needs_a_recorded_reason() {
        let bayt = find_plugin("bayt").unwrap();
        assert!(matches!(
            assert_test_enableable(&bayt, None),
            Err(PluginError::TestEnableNeedsReason(_))
        ));
        assert!(matches!(
            assert_test_enableable(&bayt, Some("  ")),
            Err(PluginError::TestEnableNeedsReason(_))
        ));
        assert!(assert_test_enableable(
            &bayt,
            Some("local integration testing of headed browser discovery")
        )
        .is_ok());
    }

    #[test]
    fn effectively_enabled_covers_test_enables() {
        let mut bayt = find_plugin("bayt").unwrap();
        assert!(!is_effectively_enabled(&bayt));
        bayt.enabled_for_testing = true;
        assert!(is_effectively_enabled(&bayt));
    }

    #[test]
    fn launch_target_passes_through_user_input_only() {
        let bayt = find_plugin("bayt").unwrap();
        // No inputs -> bare list page, no location smuggled in.
        assert_eq!(
            launch_target(&bayt, "", ""),
            "https://www.bayt.com/en/jobs/"
        );
        // User-supplied inputs are passed through verbatim (encoded).
        let url = launch_target(&bayt, "nurse", "Dubai");
        assert!(url.contains("keywords=nurse"), "{url}");
        assert!(url.contains("location=Dubai"), "{url}");
    }

    #[test]
    fn bayt_search_url_param_check() {
        let bayt = find_plugin("bayt").unwrap();
        assert_eq!(
            launch_target(&bayt, "", ""),
            "https://www.bayt.com/en/jobs/"
        );
        assert_eq!(
            launch_target(&bayt, "nurse", "Dubai"),
            "https://www.bayt.com/en/jobs/?keywords=nurse&location=Dubai"
        );
        assert!(!launch_target(&bayt, "nurse", "").contains("location="));
    }

    #[test]
    fn headed_discover_payload_omits_empty_inputs_and_passes_user_inputs() {
        let bayt = find_plugin("bayt").unwrap();
        assert_eq!(
            headed_discover_payload(&bayt, "", ""),
            serde_json::json!({
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            })
        );
        assert_eq!(
            headed_discover_payload(&bayt, "  ", "\t"),
            serde_json::json!({
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            })
        );
        assert_eq!(
            headed_discover_payload(&bayt, "nurse", "Dubai"),
            serde_json::json!({
                "query": "nurse",
                "location": "Dubai",
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            })
        );
        let query_only = headed_discover_payload(&bayt, "nurse", "");
        assert_eq!(
            query_only,
            serde_json::json!({
                "query": "nurse",
                "sources": ["bayt"],
                "headedSources": ["bayt"],
            })
        );
        assert!(query_only.get("location").is_none());
    }

    #[test]
    fn unknown_plugin_is_not_found() {
        assert!(find_plugin("no-such-plugin").is_none());
    }
}

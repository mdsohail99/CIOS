//! Runtime API discovery for the desktop frontend (Wave 1 fix,
//! production-readiness audit §D).
//!
//! The shipped frontend must NOT carry a baked API base URL: the
//! desktop API port is chosen at runtime (`CIOS_DESKTOP_API_PORT`
//! overrides the 8000 default, see `backend::api_port`), and the old
//! build (`VITE_API_URL=http://127.0.0.1:8000` in `package.json`)
//! pointed the shipped app at a dead port whenever the port differed
//! — the backend even documented that "the frontend must then be
//! rebuilt with the same port". That is no longer true.
//!
//! How it works, without touching the shared web app (`apps/web`):
//!
//! 1. The shell starts (or reuses) the local API and learns the real
//!    port (`lib.rs`, setup).
//! 2. The main window is created from the `tauri.conf.json` template
//!    with `"create": false` (Tauri does not auto-create it before
//!    setup runs) and this module's initialization script attached.
//!    The script runs after the global object is created but before
//!    the HTML document is parsed or any frontend script executes, so
//!    it is in place before the first API call.
//! 3. The script publishes the contract `window.__CIOS_RUNTIME__ =
//!    { apiUrl, apiPort, backendAvailable }` (a future one-line change
//!    in `apps/web/src/lib/api.ts` can read it directly instead of
//!    the fetch shim below) and wraps `window.fetch` so relative
//!    `/api/…` and `/auth/…` requests — which is every call the
//!    frontend makes when no `VITE_API_URL` is baked in — are routed
//!    to the loopback API at the runtime port.
//!
//! Invariants:
//! * Loopback only: the target is always `http://127.0.0.1:<port>`.
//!   The API binds `127.0.0.1` and is never exposed on the network.
//! * No baked port anywhere: the script is built from the port the
//!   shell actually started (or reused) the API on.
//! * No backend, honest failure: when the shell could not start the
//!   API the script still rewrites to the configured port, so the
//!   request is refused by the loopback stack and `fetch` rejects —
//!   the frontend's existing `BACKEND_UNAVAILABLE` path — instead
//!   of silently hitting another service or the asset protocol.
//! * The shim touches only relative `/api/` and `/auth/` URLs.
//!   Absolute URLs, asset loads and anything else pass through
//!   untouched.
//! * CSP: the shipped CSP allows `connect-src http://127.0.0.1:*`
//!   (any loopback port, no hardcoded port, no update domain) — see
//!   `tauri.conf.json`. The port is written as an explicit `:*`
//!   wildcard, not omitted: this WebKitGTK treats an omitted port as
//!   the scheme's default port (80) only, so `http://127.0.0.1`
//!   would block every API call (verified by isolated WebKit probe
//!   2026-12-01 — see the Wave 1-A report). The `:*` form is valid
//!   CSP3 and works in this WebKitGTK as well as in Chromium-based
//!   and Firefox webviews.

/// Build the initialization script injected into the main window
/// before the frontend loads. `port` is the loopback port the local
/// API is (or should be) listening on; `backend_available` says
/// whether the shell actually has a healthy API on that port, and
/// `detail` is the shell's own error text when it does not (e.g. the
/// `PortConflict` remedy) so the offline screen can show something
/// the user can act on instead of "start the backend".
pub fn initialization_script(port: u16, backend_available: bool, detail: &str) -> String {
    INIT_SCRIPT_TEMPLATE
        .replace("__CIOS_API_PORT__", &port.to_string())
        .replace(
            "__CIOS_BACKEND_AVAILABLE__",
            if backend_available { "true" } else { "false" },
        )
        // serde_json renders a valid JS string literal, so quotes and
        // backslashes in the error text cannot break out of the script.
        .replace(
            "__CIOS_BACKEND_DETAIL__",
            &serde_json::to_string(detail).unwrap_or_else(|_| "''".to_string()),
        )
}

/// The script template. `__CIOS_API_PORT__` and
/// `__CIOS_BACKEND_AVAILABLE__` are substituted by
/// [`initialization_script`]; both are plain identifiers inside the
/// script, so the template is valid JavaScript as written.
const INIT_SCRIPT_TEMPLATE: &str = r#"(function () {
  var apiUrl = 'http://127.0.0.1:__CIOS_API_PORT__';
  window.__CIOS_RUNTIME__ = {
    apiUrl: apiUrl,
    apiPort: __CIOS_API_PORT__,
    backendAvailable: __CIOS_BACKEND_AVAILABLE__,
    backendDetail: __CIOS_BACKEND_DETAIL__
  };
  if (typeof window.fetch !== 'function') return;
  var originalFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    if (url.indexOf('/api/') === 0 || url.indexOf('/auth/') === 0) {
      var target = apiUrl + url;
      if (typeof input === 'string') return originalFetch(target, init);
      return originalFetch(new Request(target, input), init);
    }
    return originalFetch(input, init);
  };
})();"#;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn script_carries_the_runtime_port_not_the_default() {
        let script = initialization_script(8123, true, "");
        assert!(script.contains("http://127.0.0.1:8123"));
        assert!(script.contains("apiPort: 8123"));
        // No trace of the old baked default.
        assert!(!script.contains("8000"));
        assert!(!script.contains("__CIOS_API_PORT__"));
        assert!(!script.contains("__CIOS_BACKEND_AVAILABLE__"));
    }

    #[test]
    fn script_reports_backend_availability() {
        assert!(initialization_script(8000, true, "").contains("backendAvailable: true"));
        assert!(initialization_script(8000, false, "").contains("backendAvailable: false"));
    }

    #[test]
    fn script_carries_the_backend_detail_and_escapes_it() {
        // A quote in the detail must not break out of the JS string literal.
        let script = initialization_script(8000, false, "port 8000 is \"in use\"");
        assert!(script.contains(r#"backendDetail: "port 8000 is \"in use\"""#));
    }

    #[test]
    fn script_only_rewrites_api_and_auth_paths() {
        let script = initialization_script(8000, true, "");
        assert!(script.contains("url.indexOf('/api/') === 0"));
        assert!(script.contains("url.indexOf('/auth/') === 0"));
        assert!(script.contains("window.__CIOS_RUNTIME__"));
    }

    #[test]
    fn script_stays_loopback_only() {
        let script = initialization_script(8123, true, "");
        assert!(!script.contains("https://"));
        assert!(!script.contains("0.0.0.0"));
        // The only host the script ever targets is loopback.
        assert!(script.contains("http://127.0.0.1:"));
    }
}

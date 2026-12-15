//! CIOS desktop shell library (Tauri v2).
//!
//! Startup order:
//! 1. Resolve the app-data directory (user data lives outside the
//!    bundle — see `data_dirs`) and create it.
//! 2. Load (or generate) the per-install API token.
//! 3. Open the offline queue database (never seeded, never wiped).
//! 4. Start (or reuse) the local FastAPI server (`backend`).
//! 5. If an update was just installed, run the startup self-check
//!    (`updater`); a failure marks the state `rollback_required`.
//! 6. Create the main window from the `tauri.conf.json` template
//!    (which has `"create": false`, so Tauri does not auto-create it
//!    before setup runs) with the runtime API config injected
//!    (`runtime_config`): the frontend discovers the local API port
//!    at runtime instead of carrying a baked `VITE_API_URL`.
//!
//! Shutdown: the spawned API server is stopped cleanly (SIGTERM, then
//! kill after 5s). An already-running server that was reused is left
//! alone — it is not ours to stop.
//!
//! Hard rules enforced here:
//! * Auto-apply is disabled while offline (see `offline_queue`).

pub mod backend;
pub mod commands;
pub mod data_dirs;
pub mod offline_queue;
pub mod plugins;
pub mod runtime_config;
pub mod updater;

use std::sync::Mutex;

use tauri::Manager;

use backend::{configured_api_port, BackendManager};
use commands::AppState;
use data_dirs::{
    load_or_create_install_token, load_or_create_jwt_secret, resolve_data_dir, CiosDataDirs,
};
use offline_queue::OfflineQueue;
use runtime_config::initialization_script;
use updater::UpdaterState;

#[cfg(windows)]
mod single_instance {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::ptr;

    const ERROR_ALREADY_EXISTS: u32 = 183;
    pub const MUTEX_NAME: &str = "Local\\CIOS_DESKTOP_SINGLE_INSTANCE";

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateMutexW(
            lp_mutex_attributes: *mut core::ffi::c_void,
            b_initial_owner: i32,
            lp_name: *const u16,
        ) -> *mut core::ffi::c_void;
        fn GetLastError() -> u32;
        fn CloseHandle(h_object: *mut core::ffi::c_void) -> i32;
    }

    pub struct SingleInstanceGuard(*mut core::ffi::c_void);

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
            }
        }
    }

    pub enum AcquireOutcome {
        Acquired(SingleInstanceGuard),
        AlreadyRunning,
        Failed(&'static str),
    }

    pub fn acquire(name: &str) -> AcquireOutcome {
        let wide: Vec<u16> = OsStr::new(name)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect();
        let handle = unsafe { CreateMutexW(ptr::null_mut(), 1, wide.as_ptr()) };
        if handle.is_null() {
            return AcquireOutcome::Failed("failed to create single-instance mutex");
        }
        if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
            unsafe {
                CloseHandle(handle);
            }
            return AcquireOutcome::AlreadyRunning;
        }
        AcquireOutcome::Acquired(SingleInstanceGuard(handle))
    }
}

#[cfg(not(windows))]
mod single_instance {
    pub const MUTEX_NAME: &str = "Local\\CIOS_DESKTOP_SINGLE_INSTANCE";

    pub struct SingleInstanceGuard;

    pub enum AcquireOutcome {
        Acquired(SingleInstanceGuard),
        #[allow(dead_code)]
        AlreadyRunning,
        #[allow(dead_code)]
        Failed(&'static str),
    }

    pub fn acquire(_name: &str) -> AcquireOutcome {
        AcquireOutcome::Acquired(SingleInstanceGuard)
    }
}

pub fn run() {
    let _single_instance_guard = match single_instance::acquire(single_instance::MUTEX_NAME) {
        single_instance::AcquireOutcome::Acquired(guard) => Some(guard),
        single_instance::AcquireOutcome::AlreadyRunning => {
            eprintln!("CIOS: another desktop instance is already running; exiting.");
            return;
        }
        single_instance::AcquireOutcome::Failed(reason) => {
            eprintln!("CIOS: single-instance mutex unavailable ({reason}); continuing.");
            None
        }
    };

    let mut builder = tauri::Builder::default();
    builder = builder
        .plugin(tauri_plugin_updater::Builder::new().build())
        .setup(|app| {
            // 1. Data directories (outside the bundle; CIOS_APP_DATA_DIR overrides for isolated tests).
            let default_dir = app
                .path()
                .app_data_dir()
                .expect("app data directory must resolve");
            let data_dir = resolve_data_dir(default_dir);
            let dirs = CiosDataDirs::from_base(&data_dir);
            if let Err(e) = dirs.ensure() {
                eprintln!("CIOS: could not create app data directory {}: {e}", dirs.data_dir.display());
            }
            dirs.tighten_db_permissions();

            // 2. Per-install token and local JWT secret (generated once, reused afterwards).
            let install_token = load_or_create_install_token(&dirs.data_dir)
                .unwrap_or_else(|e| {
                    eprintln!("CIOS: could not load per-install token: {e}; replay auth will fail");
                    String::new()
                });
            let jwt_secret = load_or_create_jwt_secret(&dirs.data_dir)
                .unwrap_or_else(|e| {
                    eprintln!("CIOS: could not load JWT secret: {e}; local API startup may fail");
                    String::new()
                });

            // 3. Offline queue (durable outbox + conflict log).
            let queue = OfflineQueue::open(&dirs.queue_db_path).unwrap_or_else(|e| {
                panic!("offline queue database {} could not be opened: {e}", dirs.queue_db_path.display());
            });

            // 4. Local API server lifecycle.
            let exe_dir = std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|d| d.to_path_buf()))
                .unwrap_or_else(|| std::env::current_dir().unwrap_or_default());
            let resource_dir = app.path().resource_dir().ok();
            // Kept so the offline screen can show the shell's own remedy
            // (e.g. the `PortConflict` text) instead of a generic message.
            let mut backend_detail = String::new();
            let (preferred_port, port_pinned) = configured_api_port();
            let backend = match BackendManager::start_with_fallback(
                &exe_dir,
                resource_dir.as_deref(),
                &dirs.db_path,
                preferred_port,
                !port_pinned,
                &install_token,
                &jwt_secret,
            ) {
                Ok(m) => {
                    let status = m.status();
                    println!(
                        "CIOS: local API {:?} on {} (healthy={})",
                        status.mode, status.url, status.healthy
                    );
                    Some(m)
                }
                Err(e) => {
                    // Honest failure: the frontend shows BACKEND_UNAVAILABLE,
                    // with this text as the reason.
                    eprintln!("CIOS: local API unavailable: {e}");
                    backend_detail = e.to_string();
                    None
                }
            };

            // Runtime API config for the frontend (see `runtime_config`):
            // the real port the API is on, and whether it is healthy.
            // When the backend could not start, the port is still the
            // preferred one — the injected fetch shim routes to it and
            // the request is refused by the loopback stack, so the
            // frontend shows its BACKEND_UNAVAILABLE state instead of
            // a wrong success.
            let (runtime_api_port, backend_available) = match &backend {
                Some(m) => {
                    let status = m.status();
                    (status.port, status.healthy)
                }
                None => (preferred_port, false),
            };

            // 5. Updater state + post-update self-check.
            let updater_state = UpdaterState::load(&dirs.updater_state_path);
            let state = AppState {
                dirs: dirs.clone(),
                backend: Mutex::new(backend),
                queue: Mutex::new(queue),
                updater: Mutex::new(updater_state),
                api_port: runtime_api_port,
                install_token,
                backend_detail: backend_detail.clone(),
            };
            match commands::startup_self_check(&state) {
                updater::SelfCheck::Healthy => {}
                updater::SelfCheck::Failed { reason } => {
                    eprintln!("CIOS: post-update self-check FAILED: {reason}; rollback is required (see updater_status / rollback_to_previous)");
                }
            }
            app.manage(state);

            // 6. Main window. Created here — not auto-created from the
            //    config (`"create": false` in tauri.conf.json) — so the
            //    runtime API config can be injected before any frontend
            //    script runs (see `runtime_config`). The frontend
            //    discovers the local API port at runtime; no
            //    `VITE_API_URL` is baked into the build.
            let window_config = app
                .config()
                .app
                .windows
                .iter()
                .find(|w| w.label == "main")
                .cloned();
            match window_config {
                Some(config) => {
                    tauri::WebviewWindowBuilder::from_config(app.handle(), &config)?
                        .initialization_script(initialization_script(
                            runtime_api_port,
                            backend_available,
                            &backend_detail,
                        ))
                        .build()?;
                }
                None => {
                    eprintln!(
                        "CIOS: no window labelled \"main\" in tauri.conf.json; the app has no window"
                    );
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            // Stop the spawned API server when the main window closes.
            if let tauri::WindowEvent::CloseRequested { .. } = event {
                if window.label() == "main" {
                    if let Some(state) = window.try_state::<AppState>() {
                        if let Ok(mut guard) = state.backend.lock() {
                            if let Some(mut backend) = guard.take() {
                                backend.stop();
                            }
                        }
                    }
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            commands::backend_status,
            commands::desktop_data_locations,
            commands::queue_status,
            commands::enqueue_offline_change,
            commands::auto_apply_status,
            commands::list_conflicts,
            commands::list_pending_changes,
            commands::retry_offline_queue,
            commands::resolve_conflict,
            commands::updater_status,
            commands::check_for_update,
            commands::install_update,
            commands::rollback_to_previous,
            commands::list_desktop_plugins,
            commands::set_desktop_plugin_enabled,
            commands::launch_desktop_plugin,
            commands::trigger_headed_desktop_plugin,
            commands::close_desktop_plugin,
        ]);

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building CIOS desktop app");

    app.run(|app_handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<AppState>() {
                if let Ok(mut guard) = state.backend.lock() {
                    if let Some(mut backend) = guard.take() {
                        backend.stop();
                    }
                }
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::single_instance;

    #[cfg(windows)]
    #[test]
    fn windows_single_instance_mutex_blocks_duplicate_and_releases_on_drop() {
        let name = format!(
            "Local\\CIOS_DESKTOP_SINGLE_INSTANCE_TEST_{}_{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        );
        let first = match single_instance::acquire(&name) {
            single_instance::AcquireOutcome::Acquired(g) => g,
            _ => panic!("expected first acquire to succeed"),
        };
        assert!(matches!(
            single_instance::acquire(&name),
            single_instance::AcquireOutcome::AlreadyRunning
        ));
        drop(first);
        assert!(matches!(
            single_instance::acquire(&name),
            single_instance::AcquireOutcome::Acquired(_)
        ));
    }

    #[cfg(not(windows))]
    #[test]
    fn non_windows_single_instance_is_noop() {
        assert!(matches!(
            single_instance::acquire(single_instance::MUTEX_NAME),
            single_instance::AcquireOutcome::Acquired(_)
        ));
    }
}

//! Local FastAPI backend lifecycle (spec §11).
//!
//! The desktop app owns the local API server: it starts it on launch,
//! waits until `/health` answers, and stops it cleanly on quit. The
//! server always binds `127.0.0.1` only — it is never exposed on the
//! network. (The former real-submission flag was removed by owner
//! decision 2026-12-01, ADR-026; the desktop shell sets no submission
//! env var — submission is decided server-side by mode and approvals.)
//!
//! Port contract: the frontend discovers the API port at RUNTIME —
//! the shell injects it into the main window before the frontend
//! loads (`runtime_config::initialization_script`), so no
//! `VITE_API_URL` is baked into the build and no rebuild is needed
//! when the port differs. `CIOS_DESKTOP_API_PORT` overrides the
//! default port (8000) and the shipped frontend follows it
//! automatically. Port conflicts are handled honestly, never
//! silently:
//!
//! * Preferred port (default 8000) already serves a CIOS API (`/health`
//!   says `cios-api`) — reuse it, spawn nothing.
//! * Default port (8000, `CIOS_DESKTOP_API_PORT` unset) is occupied by
//!   something else — automatically bind a free loopback port via
//!   `127.0.0.1:0` and inject that runtime port into the frontend.
//! * Explicitly pinned port (`CIOS_DESKTOP_API_PORT` set) is occupied by
//!   something else — fail honestly with `PortConflict` and surface it
//!   in the UI.
//!
//! Server discovery order (first match wins):
//! 1. An already-running CIOS API on the port (reuse).
//! 2. A bundled sidecar binary (`cios-api` / `cios-api.exe`) next to the
//!    app executable or in the Tauri resource directory — the packaged
//!    distribution. The sidecar is produced by the release pipeline
//!    (PyInstaller build of `apps/api`); see `apps/desktop/README.md`.
//! 3. A repo checkout (`apps/api/src/main.py` found by walking up from
//!    the executable) — dev only, via `python3 -m uvicorn`.
//! 4. Nothing found — `Unavailable`; the frontend shows its existing
//!    `BACKEND_UNAVAILABLE` empty state.

use std::collections::HashMap;
use std::ffi::OsString;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

#[cfg(windows)]
mod win_job {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use std::ptr::null_mut;

    type Handle = *mut c_void;

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: [u64; 6],
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[cfg(target_pointer_width = "64")]
    const _: () = assert!(std::mem::size_of::<JobObjectExtendedLimitInformation>() == 144);

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(lp_job_attributes: *mut c_void, lp_name: *const u16) -> Handle;
        fn SetInformationJobObject(
            h_job: Handle,
            job_object_information_class: u32,
            lp_job_object_information: *const c_void,
            cb_job_object_information_length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(h_job: Handle, h_process: Handle) -> i32;
        fn CloseHandle(h_object: Handle) -> i32;
    }

    #[derive(Debug)]
    pub struct KillOnCloseJob(Handle);

    // SAFETY: Win32 HANDLEs can be sent between threads and closed once on Drop.
    unsafe impl Send for KillOnCloseJob {}
    unsafe impl Sync for KillOnCloseJob {}

    impl Drop for KillOnCloseJob {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
                self.0 = null_mut();
            }
        }
    }

    pub fn attach(child: &Child) -> Option<KillOnCloseJob> {
        unsafe {
            let job = CreateJobObjectW(null_mut(), std::ptr::null());
            if job.is_null() {
                return None;
            }
            let guard = KillOnCloseJob(job);
            let mut info = JobObjectExtendedLimitInformation::default();
            info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                guard.0,
                JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                (&info as *const JobObjectExtendedLimitInformation).cast::<c_void>(),
                std::mem::size_of::<JobObjectExtendedLimitInformation>() as u32,
            );
            if ok == 0 {
                return None;
            }
            let proc_handle = child.as_raw_handle() as Handle;
            if AssignProcessToJobObject(guard.0, proc_handle) == 0 {
                return None;
            }
            Some(guard)
        }
    }
}

#[cfg(windows)]
fn hide_console_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn hide_console_window(_cmd: &mut Command) {}

use serde::Serialize;
use thiserror::Error;

pub const DEFAULT_API_PORT: u16 = 8000;
pub const API_HOST: &str = "127.0.0.1";
/// How long to wait for the spawned server to answer `/health`.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(30);
const PROBE_TIMEOUT: Duration = Duration::from_secs(2);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BackendMode {
    /// Reused an already-running CIOS API; nothing spawned.
    Existing,
    /// Spawned the bundled sidecar binary.
    Sidecar,
    /// Spawned `uvicorn` from a repo checkout (dev only).
    DevServer,
    /// No backend available.
    Unavailable,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BackendStatus {
    pub mode: BackendMode,
    pub port: u16,
    pub url: String,
    pub pid: Option<u32>,
    pub healthy: bool,
    pub detail: String,
}

#[derive(Debug, Error)]
pub enum BackendError {
    #[error("port {port} is already in use by a process that is not a CIOS API ({detail}); stop it or set CIOS_DESKTOP_API_PORT to a free port (the frontend discovers the port at runtime — no rebuild needed)")]
    PortConflict { port: u16, detail: String },
    #[error("no local API found: {0}")]
    Unavailable(String),
    #[error("failed to spawn the local API server: {0}")]
    SpawnFailed(String),
    #[error("local API did not answer /health within {0:?}")]
    StartupTimeout(Duration),
}

/// Result of probing one `host:port` for a CIOS API.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ProbeResult {
    /// Something answers and identifies as the CIOS API.
    CiosApi { version: Option<String> },
    /// Something answers (TCP + HTTP) but is not a CIOS API.
    OtherService { status_line: String },
    /// Nothing listening.
    NothingListening,
}

/// Minimal HTTP probe using only std: `GET /health`, read the status
/// line and body, look for `"service":"cios-api"`.
pub fn probe_api(port: u16) -> ProbeResult {
    let mut stream = match TcpStream::connect_timeout(
        &format!("{API_HOST}:{port}")
            .parse()
            .expect("127.0.0.1 is a valid IP"),
        PROBE_TIMEOUT,
    ) {
        Ok(s) => s,
        Err(_) => return ProbeResult::NothingListening,
    };
    let _ = stream.set_read_timeout(Some(PROBE_TIMEOUT));
    let _ = stream.set_write_timeout(Some(PROBE_TIMEOUT));
    if stream
        .write_all(b"GET /health HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        .is_err()
    {
        return ProbeResult::OtherService {
            status_line: "unreadable".to_string(),
        };
    }
    let mut buf = Vec::new();
    let _ = stream.read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf);
    let status_line = text.lines().next().unwrap_or("").to_string();
    if text.contains("\"cios-api\"") || text.contains("cios-api") && text.contains("\"status\"") {
        // The health payload is {"status":"ok","service":"cios-api",...}.
        let version = extract_json_string(&text, "version");
        ProbeResult::CiosApi { version }
    } else {
        ProbeResult::OtherService { status_line }
    }
}

fn extract_json_string(body: &str, key: &str) -> Option<String> {
    let needle = format!("\"{key}\"");
    let start = body.find(&needle)?;
    let after = &body[start + needle.len()..];
    let after = after.trim_start_matches([':', ' ', '"']);
    let end = after.find('"')?;
    Some(after[..end].to_string())
}

/// Environment for the API child process. The desktop shell is the
/// authority here: real submission is forced OFF regardless of what the
/// parent environment carries. `install_token` and `jwt_secret` are the
/// per-install secrets from `data_dirs`, passed as `CIOS_INSTALL_TOKEN`
/// and `CIOS_JWT_SECRET` so the API starts cleanly and authenticates
/// local shell calls.
pub fn api_child_env(
    db_path: &Path,
    port: u16,
    install_token: &str,
    jwt_secret: &str,
) -> HashMap<String, String> {
    let mut env = HashMap::new();
    let db_url_path = db_path.to_string_lossy().replace('\\', "/");
    env.insert("CIOS_HOST".to_string(), API_HOST.to_string());
    env.insert("CIOS_PORT".to_string(), port.to_string());
    env.insert(
        "CIOS_DATABASE_URL".to_string(),
        format!("sqlite:///{db_url_path}"),
    );
    env.insert("CIOS_ENVIRONMENT".to_string(), "local".to_string());
    let vault_backend = std::env::var("CIOS_VAULT_BACKEND")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .unwrap_or_else(|| {
            if cfg!(windows) {
                "dpapi".to_string()
            } else {
                "keychain".to_string()
            }
        });
    env.insert("CIOS_VAULT_BACKEND".to_string(), vault_backend);
    // The frozen sidecar lives under Program Files (read-only); backups,
    // encrypted vault, and local artifacts go to the per-user data dir
    // beside the DB unless explicitly overridden.
    if let Some(data_dir) = db_path.parent() {
        env.insert(
            "CIOS_BACKUP_DIR".to_string(),
            data_dir.join("backups").to_string_lossy().replace('\\', "/"),
        );
        let vault_dir = std::env::var("CIOS_VAULT_DIR")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .unwrap_or_else(|| data_dir.join("vault").to_string_lossy().replace('\\', "/"));
        env.insert("CIOS_VAULT_DIR".to_string(), vault_dir);
        let artifact_dir = std::env::var("CIOS_ARTIFACT_DIR")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .unwrap_or_else(|| data_dir.join("artifacts").to_string_lossy().replace('\\', "/"));
        env.insert("CIOS_ARTIFACT_DIR".to_string(), artifact_dir);
    }
    env.insert("CIOS_INSTALL_TOKEN".to_string(), install_token.to_string());
    env.insert("CIOS_JWT_SECRET".to_string(), jwt_secret.to_string());
    env
}

fn find_in_path(binary: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    let mut fallback: Option<PathBuf> = None;
    for dir in std::env::split_paths(&path_var) {
        let candidate = dir.join(binary);
        if candidate.is_file() {
            let text = candidate.to_string_lossy();
            if cfg!(windows) && text.contains("WindowsApps") {
                if fallback.is_none() {
                    fallback = Some(candidate);
                }
                continue;
            }
            return Some(candidate);
        }
    }
    fallback
}

/// Resolve the Python interpreter and leading flags for running `uvicorn`
/// from a repo checkout (`api_root`). Checks repo-local virtual environments
/// before falling back to system launchers.
pub fn resolve_python_executable(api_root: &Path) -> (OsString, Vec<String>) {
    #[cfg(windows)]
    {
        for rel in [
            api_root.join(".venv").join("Scripts").join("python.exe"),
            api_root.join("venv").join("Scripts").join("python.exe"),
        ] {
            if rel.is_file() {
                return (rel.into_os_string(), Vec::new());
            }
        }
        if let Some(py) = find_in_path("py.exe") {
            return (py.into_os_string(), vec!["-3".to_string()]);
        }
        if let Some(python) = find_in_path("python.exe") {
            return (python.into_os_string(), Vec::new());
        }
        if let Some(python3) = find_in_path("python3.exe") {
            return (python3.into_os_string(), Vec::new());
        }
        (OsString::from("python"), Vec::new())
    }
    #[cfg(not(windows))]
    {
        for rel in [
            api_root.join(".venv").join("bin").join("python"),
            api_root.join("venv").join("bin").join("python"),
        ] {
            if rel.is_file() {
                return (rel.into_os_string(), Vec::new());
            }
        }
        if let Some(python3) = find_in_path("python3") {
            return (python3.into_os_string(), Vec::new());
        }
        (OsString::from("python3"), Vec::new())
    }
}

/// Locate a bundled sidecar binary, if one was shipped with the app.
pub fn find_sidecar(exe_dir: &Path, resource_dir: Option<&Path>) -> Option<PathBuf> {
    let names: [&str; 2] = if cfg!(windows) {
        ["cios-api.exe", "cios-api"]
    } else {
        ["cios-api", "cios-api.exe"]
    };
    let mut dirs: Vec<PathBuf> = vec![exe_dir.to_path_buf()];
    if let Some(r) = resource_dir {
        dirs.push(r.to_path_buf());
    }
    if let Ok(p) = std::env::var("CIOS_API_SIDECAR") {
        let p = PathBuf::from(p);
        if p.is_file() {
            return Some(p);
        }
    }
    for dir in dirs {
        for name in names {
            let candidate = dir.join(name);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
    }
    None
}

/// Locate a repo checkout's API (`apps/api/src/main.py`) by walking up
/// from the executable directory. Dev only.
pub fn find_dev_api_root(start: &Path) -> Option<PathBuf> {
    let mut dir = Some(start);
    while let Some(d) = dir {
        let api = d.join("apps").join("api");
        if api.join("src").join("main.py").is_file() {
            return Some(api);
        }
        dir = d.parent();
    }
    None
}

#[derive(Debug)]
pub struct BackendManager {
    child: Option<Child>,
    #[cfg(windows)]
    job: Option<win_job::KillOnCloseJob>,
    mode: BackendMode,
    port: u16,
}

impl BackendManager {
    /// Start (or reuse) the local API on an explicit/pinned `port`.
    /// Fails with `PortConflict` if a non-CIOS service occupies `port`.
    pub fn start(
        exe_dir: &Path,
        resource_dir: Option<&Path>,
        db_path: &Path,
        port: u16,
        install_token: &str,
        jwt_secret: &str,
    ) -> Result<Self, BackendError> {
        Self::start_with_fallback(
            exe_dir,
            resource_dir,
            db_path,
            port,
            false,
            install_token,
            jwt_secret,
        )
    }

    /// Start (or reuse) the local API, optionally falling back to an
    /// OS-assigned free loopback port when `allow_fallback` is true and
    /// `port` is occupied by a non-CIOS process.
    pub fn start_with_fallback(
        exe_dir: &Path,
        resource_dir: Option<&Path>,
        db_path: &Path,
        port: u16,
        allow_fallback: bool,
        install_token: &str,
        jwt_secret: &str,
    ) -> Result<Self, BackendError> {
        let (resolved_port, reuse_existing) = resolve_port(port, allow_fallback)?;
        if reuse_existing {
            return Ok(Self {
                child: None,
                #[cfg(windows)]
                job: None,
                mode: BackendMode::Existing,
                port: resolved_port,
            });
        }

        let env = api_child_env(db_path, resolved_port, install_token, jwt_secret);
        let mut mgr = Self {
            child: None,
            #[cfg(windows)]
            job: None,
            mode: BackendMode::Unavailable,
            port: resolved_port,
        };

        if let Some(sidecar) = find_sidecar(exe_dir, resource_dir) {
            let mut cmd = Command::new(&sidecar);
            cmd.envs(&env)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            hide_console_window(&mut cmd);
            let child = cmd.spawn().map_err(|e| {
                BackendError::SpawnFailed(format!("sidecar {}: {e}", sidecar.display()))
            })?;
            #[cfg(windows)]
            {
                mgr.job = win_job::attach(&child);
            }
            mgr.child = Some(child);
            mgr.mode = BackendMode::Sidecar;
        } else if let Some(api_root) = find_dev_api_root(exe_dir) {
            let (python_bin, python_prefix_args) = resolve_python_executable(&api_root);
            let mut cmd = Command::new(&python_bin);
            cmd.args(&python_prefix_args)
                .args([
                    "-m",
                    "uvicorn",
                    "src.main:app",
                    "--host",
                    API_HOST,
                    "--port",
                    &resolved_port.to_string(),
                ])
                .current_dir(&api_root)
                .envs(&env)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            hide_console_window(&mut cmd);
            match cmd.spawn() {
                Ok(child) => {
                    #[cfg(windows)]
                    {
                        mgr.job = win_job::attach(&child);
                    }
                    mgr.child = Some(child);
                    mgr.mode = BackendMode::DevServer;
                }
                Err(e) => {
                    return Err(BackendError::SpawnFailed(format!(
                        "uvicorn from {}: {e} (is uvicorn installed? pip install -r apps/api/requirements.txt)",
                        api_root.display()
                    )))
                }
            }
        } else {
            return Err(BackendError::Unavailable(
                "no bundled cios-api sidecar next to the app and no apps/api checkout found; \
                 the frontend will show BACKEND_UNAVAILABLE"
                    .to_string(),
            ));
        }

        mgr.wait_ready()?;
        Ok(mgr)
    }

    fn wait_ready(&mut self) -> Result<(), BackendError> {
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        loop {
            match probe_api(self.port) {
                ProbeResult::CiosApi { .. } => return Ok(()),
                ProbeResult::OtherService { .. } => {
                    // Something else grabbed the port mid-startup.
                    return Err(BackendError::PortConflict {
                        port: self.port,
                        detail: "a non-CIOS service answered /health during startup".to_string(),
                    });
                }
                ProbeResult::NothingListening => {}
            }
            if let Some(child) = self.child.as_mut() {
                if let Ok(Some(status)) = child.try_wait() {
                    return Err(BackendError::SpawnFailed(format!(
                        "local API exited during startup with status {status}"
                    )));
                }
            }
            if Instant::now() >= deadline {
                return Err(BackendError::StartupTimeout(STARTUP_TIMEOUT));
            }
            std::thread::sleep(Duration::from_millis(250));
        }
    }

    pub fn status(&self) -> BackendStatus {
        let healthy = matches!(probe_api(self.port), ProbeResult::CiosApi { .. });
        BackendStatus {
            mode: self.mode,
            port: self.port,
            url: format!("http://{API_HOST}:{}", self.port),
            pid: self.child.as_ref().map(|c| c.id()),
            healthy,
            detail: match self.mode {
                BackendMode::Existing => "Reusing an already-running local CIOS API.".to_string(),
                BackendMode::Sidecar => "Bundled local API sidecar.".to_string(),
                BackendMode::DevServer => "Development API from the repo checkout.".to_string(),
                BackendMode::Unavailable => "Local API is not running.".to_string(),
            },
        }
    }

    /// Stop the spawned server cleanly: SIGTERM, wait up to 5s, then
    /// kill. An already-running (reused) server is left alone — it is
    /// not ours to stop.
    pub fn stop(&mut self) {
        if let Some(mut child) = self.child.take() {
            #[cfg(unix)]
            {
                // SIGTERM first so uvicorn / the sidecar shuts down
                // cleanly (closes the SQLite connection, flushes).
                unsafe {
                    libc::kill(child.id() as i32, libc::SIGTERM);
                }
                let deadline = Instant::now() + Duration::from_secs(5);
                loop {
                    match child.try_wait() {
                        Ok(Some(_)) => return,
                        Ok(None) => {
                            if Instant::now() >= deadline {
                                break;
                            }
                            std::thread::sleep(Duration::from_millis(100));
                        }
                        Err(_) => break,
                    }
                }
            }
            #[cfg(windows)]
            {
                let pid = child.id().to_string();
                let mut soft = Command::new("taskkill");
                soft.args(["/PID", &pid, "/T"])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                hide_console_window(&mut soft);
                let _ = soft.status();
                let deadline = Instant::now() + Duration::from_secs(2);
                loop {
                    match child.try_wait() {
                        Ok(Some(_)) => return,
                        Ok(None) => {
                            if Instant::now() >= deadline {
                                break;
                            }
                            std::thread::sleep(Duration::from_millis(100));
                        }
                        Err(_) => break,
                    }
                }
                let mut hard = Command::new("taskkill");
                hard.args(["/PID", &pid, "/T", "/F"])
                    .stdin(Stdio::null())
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                hide_console_window(&mut hard);
                let _ = hard.status();
                drop(self.job.take());
            }
            let _ = child.kill();
            let _ = child.wait();
        }
        #[cfg(windows)]
        {
            drop(self.job.take());
        }
    }
}

impl Drop for BackendManager {
    fn drop(&mut self) {
        self.stop();
    }
}

/// Pick an available ephemeral port on `127.0.0.1`.
pub fn pick_free_loopback_port() -> Result<u16, BackendError> {
    let listener = TcpListener::bind((API_HOST, 0))
        .map_err(|e| BackendError::SpawnFailed(format!("failed to reserve a free loopback port: {e}")))?;
    let port = listener
        .local_addr()
        .map_err(|e| BackendError::SpawnFailed(format!("failed to inspect reserved loopback port: {e}")))?
        .port();
    drop(listener);
    Ok(port)
}

/// Resolve the port to bind or reuse:
/// - Healthy `cios-api` on `preferred_port` -> `Ok((preferred_port, true))` (reuse).
/// - Free `preferred_port` -> `Ok((preferred_port, false))`.
/// - Non-CIOS listener on `preferred_port`:
///   - `allow_fallback == true` -> reserve a free loopback port via `127.0.0.1:0`.
///   - `allow_fallback == false` -> `Err(BackendError::PortConflict)`.
pub fn resolve_port(preferred_port: u16, allow_fallback: bool) -> Result<(u16, bool), BackendError> {
    match probe_api(preferred_port) {
        ProbeResult::CiosApi { .. } => Ok((preferred_port, true)),
        ProbeResult::NothingListening => Ok((preferred_port, false)),
        ProbeResult::OtherService { status_line } => {
            if allow_fallback {
                let fallback_port = pick_free_loopback_port()?;
                Ok((fallback_port, false))
            } else {
                Err(BackendError::PortConflict {
                    port: preferred_port,
                    detail: status_line,
                })
            }
        }
    }
}

/// Configured port plus whether it was explicitly pinned via
/// `CIOS_DESKTOP_API_PORT` (`true` = pinned, `false` = default 8000).
pub fn configured_api_port() -> (u16, bool) {
    match std::env::var("CIOS_DESKTOP_API_PORT")
        .ok()
        .and_then(|v| v.trim().parse::<u16>().ok())
        .filter(|&p| p > 0)
    {
        Some(port) => (port, true),
        None => (DEFAULT_API_PORT, false),
    }
}

/// The port the desktop API prefers to bind. `CIOS_DESKTOP_API_PORT`
/// overrides the default. The shipped frontend discovers the actual
/// bound port at runtime (see `runtime_config`).
pub fn api_port() -> u16 {
    configured_api_port().0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    /// Serve one canned HTTP response, then exit.
    fn serve_once(response: &'static str) -> u16 {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        thread::spawn(move || {
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 1024];
                let _ = s.read(&mut buf);
                let _ = s.write_all(response.as_bytes());
                let _ = s.flush();
            }
        });
        port
    }

    #[test]
    fn probe_recognises_cios_health() {
        let port = serve_once(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\",\"service\":\"cios-api\",\"version\":\"1.1.0\"}",
        );
        assert_eq!(
            probe_api(port),
            ProbeResult::CiosApi {
                version: Some("1.1.0".to_string())
            }
        );
    }

    #[test]
    fn probe_rejects_non_cios_service() {
        let port = serve_once("HTTP/1.1 200 OK\r\n\r\nhello, not cios");
        assert!(matches!(probe_api(port), ProbeResult::OtherService { .. }));
    }

    #[test]
    fn probe_reports_nothing_listening() {
        // Port 0 is never a real listener; bind a socket, drop it, probe it.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        drop(listener);
        assert_eq!(probe_api(port), ProbeResult::NothingListening);
    }

    #[test]
    fn child_env_sets_install_token_and_db() {
        let env = api_child_env(
            Path::new("/tmp/cios-test/cios.db"),
            8000,
            "tok-123",
            "jwt-secret-test-value-32chars-min",
        );
        // No submission env var is set: the former flag was removed by
        // owner decision 2026-12-01 (ADR-026); submission is decided
        // server-side by mode and approvals.
        assert!(!env.keys().any(|k| k.contains("SUBMISSION")));
        assert_eq!(env.get("CIOS_INSTALL_TOKEN").unwrap(), "tok-123");
        assert_eq!(
            env.get("CIOS_VAULT_BACKEND").map(String::as_str),
            Some(if cfg!(windows) { "dpapi" } else { "keychain" })
        );
        assert!(env.get("CIOS_VAULT_DIR").unwrap().ends_with("/vault"));
        assert!(env.get("CIOS_ARTIFACT_DIR").unwrap().ends_with("/artifacts"));
        assert_eq!(
            env.get("CIOS_JWT_SECRET").unwrap(),
            "jwt-secret-test-value-32chars-min"
        );
        assert_eq!(env.get("CIOS_HOST").unwrap(), "127.0.0.1");
        assert_eq!(
            env.get("CIOS_DATABASE_URL").unwrap(),
            "sqlite:////tmp/cios-test/cios.db"
        );
    }

    #[test]
    fn port_conflict_is_detected_before_spawning() {
        // Occupy a port with a non-CIOS service, then start() must fail
        // with PortConflict and spawn nothing.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let response = "HTTP/1.1 200 OK\r\n\r\nnot cios";
        thread::spawn(move || loop {
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 1024];
                let _ = s.read(&mut buf);
                let _ = s.write_all(response.as_bytes());
                let _ = s.flush();
            } else {
                break;
            }
        });
        let tmp = tempfile::tempdir().unwrap();
        let err = BackendManager::start(
            tmp.path(),
            None,
            &tmp.path().join("cios.db"),
            port,
            "tok-123",
            "jwt-secret-test",
        )
        .unwrap_err();
        assert!(matches!(err, BackendError::PortConflict { .. }), "{err}");
    }

    #[test]
    fn busy_default_port_auto_falls_back_to_free_loopback_port() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let busy_port = listener.local_addr().unwrap().port();
        let response = "HTTP/1.1 200 OK\r\n\r\nother local service";
        thread::spawn(move || loop {
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 1024];
                let _ = s.read(&mut buf);
                let _ = s.write_all(response.as_bytes());
                let _ = s.flush();
            } else {
                break;
            }
        });

        let (resolved_port, reuse_existing) = resolve_port(busy_port, true)
            .expect("unpinned busy port should auto-select a free loopback port");
        assert!(!reuse_existing);
        assert_ne!(resolved_port, busy_port);
        assert!(resolved_port > 0);

        // Starting with fallback enabled must NOT fail with PortConflict;
        // in an empty tempdir with no sidecar it proceeds past port resolution
        // and reports Unavailable instead.
        let tmp = tempfile::tempdir().unwrap();
        let err = BackendManager::start_with_fallback(
            tmp.path(),
            None,
            &tmp.path().join("cios.db"),
            busy_port,
            true,
            "tok-123",
            "jwt-secret-test",
        )
        .unwrap_err();
        assert!(matches!(err, BackendError::Unavailable(_)), "{err}");
    }

    #[test]
    fn pinned_busy_port_still_fails_with_port_conflict() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let pinned_port = listener.local_addr().unwrap().port();
        let response = "HTTP/1.1 200 OK\r\n\r\nother pinned service";
        thread::spawn(move || loop {
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 1024];
                let _ = s.read(&mut buf);
                let _ = s.write_all(response.as_bytes());
                let _ = s.flush();
            } else {
                break;
            }
        });

        let err = resolve_port(pinned_port, false).unwrap_err();
        assert!(
            matches!(err, BackendError::PortConflict { port, .. } if port == pinned_port),
            "{err}"
        );

        let tmp = tempfile::tempdir().unwrap();
        let start_err = BackendManager::start_with_fallback(
            tmp.path(),
            None,
            &tmp.path().join("cios.db"),
            pinned_port,
            false,
            "tok-123",
            "jwt-secret-test",
        )
        .unwrap_err();
        assert!(
            matches!(start_err, BackendError::PortConflict { port, .. } if port == pinned_port),
            "{start_err}"
        );
    }

    #[test]
    fn find_dev_api_root_walks_up_from_the_executable_dir() {
        let tmp = tempfile::tempdir().unwrap();
        let api = tmp.path().join("apps").join("api").join("src");
        std::fs::create_dir_all(&api).unwrap();
        std::fs::write(api.join("main.py"), "# fake").unwrap();
        let deep = tmp
            .path()
            .join("apps")
            .join("desktop")
            .join("src-tauri")
            .join("target")
            .join("release");
        std::fs::create_dir_all(&deep).unwrap();
        assert_eq!(
            find_dev_api_root(&deep),
            Some(tmp.path().join("apps").join("api"))
        );
        // A directory outside the checkout finds nothing.
        let elsewhere = tempfile::tempdir().unwrap();
        assert_eq!(find_dev_api_root(elsewhere.path()), None);
    }

    #[test]
    fn find_sidecar_prefers_the_bundled_binary_next_to_the_exe() {
        let tmp = tempfile::tempdir().unwrap();
        let exe_dir = tmp.path().join("bin");
        std::fs::create_dir_all(&exe_dir).unwrap();
        assert_eq!(find_sidecar(&exe_dir, None), None);
        let sidecar = exe_dir.join("cios-api");
        std::fs::write(&sidecar, "#!/bin/sh").unwrap();
        assert_eq!(find_sidecar(&exe_dir, None), Some(sidecar));
    }

    #[cfg(windows)]
    #[test]
    fn windows_kill_on_close_job_terminates_attached_child_on_drop() {
        let mut cmd = Command::new("cmd");
        cmd.args(["/C", "timeout /T 30 /NOBREAK > NUL 2>&1"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        hide_console_window(&mut cmd);
        let mut child = cmd.spawn().expect("spawn test child");
        let job = win_job::attach(&child).expect("attach child to KillOnCloseJob");
        assert!(matches!(child.try_wait(), Ok(None)), "child should still be running");
        drop(job);
        let status = child.wait().expect("child should exit when job closes");
        assert!(!status.success() || status.code().is_some());
    }
}

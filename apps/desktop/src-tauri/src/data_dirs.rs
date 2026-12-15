//! User-data locations for the CIOS desktop app (spec §11).
//!
//! All user data lives in the OS app-data directory — **outside the app
//! bundle** — so an update, reinstall or rollback can never delete it:
//!
//! * Linux:   `~/.local/share/app.cios.desktop/`
//! * macOS:   `~/Library/Application Support/app.cios.desktop/`
//! * Windows: `%APPDATA%\app.cios.desktop\`
//!
//! The app bundle itself lives elsewhere (`/usr/share`, `/Applications`,
//! `Program Files`, or the AppImage mount). Updates replace the bundle
//! only; the data directory is never touched by the installer/updater.
//! The SQLite database, the offline-queue database, the vault pointer
//! and the updater state all live here. Secrets themselves live in the
//! OS keychain, never in these files.

use std::path::{Path, PathBuf};

use serde::Serialize;

/// Everything the desktop app stores, resolved from one base directory.
/// Environment override for test/isolated app runs; when unset, callers pass
/// OS `app_data_dir()` as the fallback base.
pub fn resolve_data_dir(default_base: PathBuf) -> PathBuf {
    std::env::var_os("CIOS_APP_DATA_DIR")
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or(default_base)
}

#[derive(Debug, Clone)]
pub struct CiosDataDirs {
    /// OS app-data directory for `app.cios.desktop`.
    pub data_dir: PathBuf,
    /// Main local database (the API's SQLite file when launched by the
    /// desktop shell). The dev checkout's `apps/api/cios.db` is NOT used
    /// by a packaged install.
    pub db_path: PathBuf,
    /// Offline outbox + conflict log (see `offline_queue`).
    pub queue_db_path: PathBuf,
    /// Desktop settings (channel, update deferrals, plugin toggles).
    pub config_path: PathBuf,
    /// Updater state machine (see `updater`).
    pub updater_state_path: PathBuf,
    /// Pre-update database backups (`pre-update-<version>-<unix_ts>.db`).
    pub backups_dir: PathBuf,
    /// Cached installer artifacts, used for rollback.
    pub update_cache_dir: PathBuf,
}

impl CiosDataDirs {
    pub fn from_base(base: &Path) -> Self {
        Self {
            data_dir: base.to_path_buf(),
            db_path: base.join("cios.db"),
            queue_db_path: base.join("offline-queue.db"),
            config_path: base.join("config.json"),
            updater_state_path: base.join("updater-state.json"),
            backups_dir: base.join("backups"),
            update_cache_dir: base.join("updates").join("cache"),
        }
    }

    /// Create the directories (and the backups / cache subdirectories).
    /// Does not create, seed or wipe any database file.
    pub fn ensure(&self) -> std::io::Result<()> {
        for dir in [&self.data_dir, &self.backups_dir, &self.update_cache_dir] {
            std::fs::create_dir_all(dir)?;
        }
        Ok(())
    }

    /// Restrict the database files to owner-only access (0600 on Unix,
    /// owner-only ACL on Windows) where they already exist. The API
    /// creates the DB itself on first run; this only tightens
    /// permissions, never content.
    pub fn tighten_db_permissions(&self) {
        for path in [&self.db_path, &self.queue_db_path] {
            if path.exists() {
                let _ = restrict_owner_only(path);
            }
        }
    }

    /// True when `path` is inside this data directory.
    pub fn contains(&self, path: &Path) -> bool {
        path.starts_with(&self.data_dir)
    }

    /// Serializable summary for diagnostics / the Settings screen.
    pub fn describe(&self) -> DataLocations {
        DataLocations {
            data_dir: self.data_dir.display().to_string(),
            db_path: self.db_path.display().to_string(),
            queue_db_path: self.queue_db_path.display().to_string(),
            config_path: self.config_path.display().to_string(),
            updater_state_path: self.updater_state_path.display().to_string(),
            backups_dir: self.backups_dir.display().to_string(),
            update_cache_dir: self.update_cache_dir.display().to_string(),
            note: "User data lives outside the app bundle and is preserved across updates, reinstalls and rollbacks."
                .to_string(),
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DataLocations {
    pub data_dir: String,
    pub db_path: String,
    pub queue_db_path: String,
    pub config_path: String,
    pub updater_state_path: String,
    pub backups_dir: String,
    pub update_cache_dir: String,
    pub note: String,
}

#[cfg(unix)]
pub fn restrict_owner_only(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let mode = if path.is_dir() { 0o700 } else { 0o600 };
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode))
}

#[cfg(windows)]
pub fn restrict_owner_only(path: &Path) -> std::io::Result<()> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let whoami = Command::new("whoami")
        .args(["/user", "/fo", "csv", "/nh"])
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .output()?;
    if !whoami.status.success() {
        return Err(std::io::Error::other(format!(
            "whoami /user failed with status {}",
            whoami.status
        )));
    }
    let stdout = String::from_utf8_lossy(&whoami.stdout);
    let sid = stdout
        .split(['"', ',', '\r', '\n', ' '])
        .find(|part| part.starts_with("S-1-"))
        .ok_or_else(|| std::io::Error::other("could not determine current Windows user SID"))?;
    let grant = if path.is_dir() {
        format!("*{sid}:(OI)(CI)(F)")
    } else {
        format!("*{sid}:(F)")
    };
    let path_str = path.as_os_str();
    let status = Command::new("icacls")
        .arg(path_str)
        .args(["/inheritance:r", "/grant:r", &grant])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .creation_flags(CREATE_NO_WINDOW)
        .output()?;
    if !status.status.success() {
        let stderr = String::from_utf8_lossy(&status.stderr);
        return Err(std::io::Error::other(format!(
            "icacls failed for {}: {}",
            path.display(),
            stderr.trim()
        )));
    }
    Ok(())
}

#[cfg(not(any(unix, windows)))]
pub fn restrict_owner_only(_path: &Path) -> std::io::Result<()> {
    Ok(())
}

fn load_or_create_secret_file(data_dir: &Path, filename: &str) -> std::io::Result<String> {
    let path = data_dir.join(filename);
    if let Ok(existing) = std::fs::read_to_string(&path) {
        let secret = existing.trim().to_string();
        if secret.len() >= 32 {
            // A file written by an older build may carry inherited ACLs;
            // re-tighten on reuse (best-effort, like `tighten_db_permissions`).
            let _ = restrict_owner_only(&path);
            return Ok(secret);
        }
    }
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes)
        .map_err(|e| std::io::Error::other(format!("could not generate {filename}: {e}")))?;
    let secret = hex::encode(bytes);
    std::fs::create_dir_all(data_dir)?;
    std::fs::write(&path, &secret)?;
    restrict_owner_only(&path)?;
    Ok(secret)
}

/// Per-install API token (local-first auth, see
/// `apps/api/src/core/security.py`).
///
/// The desktop shell generates one random token on first run, stores it
/// in `<data>/install-token` (owner-only), passes it to the API child
/// as `CIOS_INSTALL_TOKEN`, and uses the same token for its own local
/// API calls (offline-queue replay). The token never leaves the
/// machine: it is only ever sent to `127.0.0.1`. If the file already
/// exists its value is reused — reinstalls keep the same token.
pub fn load_or_create_install_token(data_dir: &Path) -> std::io::Result<String> {
    load_or_create_secret_file(data_dir, "install-token")
}

/// Persistent local JWT signing secret (see `apps/api/src/core/config.py`).
///
/// Generated once on first run into `<data>/jwt-secret` (owner-only) and
/// injected into the spawned API child as `CIOS_JWT_SECRET` so restarts keep
/// issued tokens valid and startup never fails closed.
pub fn load_or_create_jwt_secret(data_dir: &Path) -> std::io::Result<String> {
    load_or_create_secret_file(data_dir, "jwt-secret")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn data_dir_layout_is_stable() {
        let dirs = CiosDataDirs::from_base(Path::new("/tmp/cios-test-data"));
        assert_eq!(dirs.db_path, PathBuf::from("/tmp/cios-test-data/cios.db"));
        assert_eq!(
            dirs.queue_db_path,
            PathBuf::from("/tmp/cios-test-data/offline-queue.db")
        );
        assert!(dirs.contains(&dirs.db_path));
        assert!(!dirs.contains(Path::new("/usr/share/cios/CIOS")));
    }

    #[test]
    fn install_token_is_stable_across_loads() {
        let tmp = tempfile::tempdir().unwrap();
        let first = load_or_create_install_token(tmp.path()).unwrap();
        assert!(first.len() >= 32);
        let second = load_or_create_install_token(tmp.path()).unwrap();
        assert_eq!(first, second, "reinstalls keep the same token");
    }

    #[test]
    fn ensure_creates_directories_without_touching_databases() {
        let tmp = tempfile::tempdir().unwrap();
        let dirs = CiosDataDirs::from_base(&tmp.path().join("app-data"));
        dirs.ensure().unwrap();
        assert!(dirs.backups_dir.is_dir());
        assert!(dirs.update_cache_dir.is_dir());
        assert!(
            !dirs.db_path.exists(),
            "ensure() must never create/seed a DB"
        );
    }

    #[test]
    fn resolve_data_dir_honors_override_when_non_empty() {
        let fallback = PathBuf::from("/default/app-data");
        std::env::remove_var("CIOS_APP_DATA_DIR");
        assert_eq!(resolve_data_dir(fallback.clone()), fallback);
        std::env::set_var("CIOS_APP_DATA_DIR", "");
        assert_eq!(resolve_data_dir(fallback.clone()), fallback);
        std::env::set_var("CIOS_APP_DATA_DIR", "/tmp/isolated-cios-app");
        assert_eq!(
            resolve_data_dir(fallback),
            PathBuf::from("/tmp/isolated-cios-app")
        );
        std::env::remove_var("CIOS_APP_DATA_DIR");
    }
}

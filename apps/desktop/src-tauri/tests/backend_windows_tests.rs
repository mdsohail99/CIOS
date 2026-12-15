use std::path::Path;

use cios_desktop::backend::{api_child_env, resolve_python_executable};
use cios_desktop::data_dirs::{load_or_create_install_token, load_or_create_jwt_secret};

#[test]
fn windows_backslash_db_path_normalizes_to_forward_slash_sqlite_url() {
    let win_path = Path::new(r"C:\Users\Test User\AppData\Local\CIOS\cios.db");
    let env = api_child_env(
        win_path,
        8015,
        "install-token-test-32-characters-ok",
        "jwt-secret-test-32-characters-minimum",
    );
    assert_eq!(
        env.get("CIOS_DATABASE_URL").map(String::as_str),
        Some("sqlite:///C:/Users/Test User/AppData/Local/CIOS/cios.db")
    );
    assert_eq!(env.get("CIOS_HOST").map(String::as_str), Some("127.0.0.1"));
    assert_eq!(env.get("CIOS_PORT").map(String::as_str), Some("8015"));
    assert_eq!(
        env.get("CIOS_JWT_SECRET").map(String::as_str),
        Some("jwt-secret-test-32-characters-minimum")
    );
    assert_eq!(
        env.get("CIOS_INSTALL_TOKEN").map(String::as_str),
        Some("install-token-test-32-characters-ok")
    );
    // The frozen sidecar lives under Program Files (read-only): backups must
    // go to the per-user data dir beside the DB, never the install dir.
    assert_eq!(
        env.get("CIOS_BACKUP_DIR").map(String::as_str),
        Some("C:/Users/Test User/AppData/Local/CIOS/backups")
    );
}

#[test]
fn jwt_secret_persists_across_loads_and_differs_from_install_token() {
    let dir = tempfile::tempdir().unwrap();
    let install_token = load_or_create_install_token(dir.path()).unwrap();
    let first_jwt = load_or_create_jwt_secret(dir.path()).unwrap();
    let second_jwt = load_or_create_jwt_secret(dir.path()).unwrap();
    assert!(first_jwt.len() >= 32);
    assert_eq!(first_jwt, second_jwt);
    assert_ne!(first_jwt, install_token);
}

#[cfg(windows)]
#[test]
fn windows_venv_python_resolution_prefers_dot_venv_then_venv() {
    let dir = tempfile::tempdir().unwrap();
    let venv_py = dir.path().join("venv").join("Scripts").join("python.exe");
    std::fs::create_dir_all(venv_py.parent().unwrap()).unwrap();
    std::fs::write(&venv_py, b"stub").unwrap();

    let (bin_venv, args_venv) = resolve_python_executable(dir.path());
    assert_eq!(bin_venv, venv_py.as_os_str());
    assert!(args_venv.is_empty());

    let dot_venv_py = dir.path().join(".venv").join("Scripts").join("python.exe");
    std::fs::create_dir_all(dot_venv_py.parent().unwrap()).unwrap();
    std::fs::write(&dot_venv_py, b"stub").unwrap();

    let (bin_dot, args_dot) = resolve_python_executable(dir.path());
    assert_eq!(bin_dot, dot_venv_py.as_os_str());
    assert!(args_dot.is_empty());
}

#[cfg(not(windows))]
#[test]
fn posix_venv_python_resolution_prefers_dot_venv_then_venv() {
    let dir = tempfile::tempdir().unwrap();
    let venv_py = dir.path().join("venv").join("bin").join("python");
    std::fs::create_dir_all(venv_py.parent().unwrap()).unwrap();
    std::fs::write(&venv_py, b"stub").unwrap();

    let (bin_venv, args_venv) = resolve_python_executable(dir.path());
    assert_eq!(bin_venv, venv_py.as_os_str());
    assert!(args_venv.is_empty());

    let dot_venv_py = dir.path().join(".venv").join("bin").join("python");
    std::fs::create_dir_all(dot_venv_py.parent().unwrap()).unwrap();
    std::fs::write(&dot_venv_py, b"stub").unwrap();

    let (bin_dot, args_dot) = resolve_python_executable(dir.path());
    assert_eq!(bin_dot, dot_venv_py.as_os_str());
    assert!(args_dot.is_empty());
}

#[cfg(windows)]
#[test]
fn windows_secret_files_restrict_acls_to_owner() {
    let dir = tempfile::tempdir().unwrap();
    let _ = load_or_create_jwt_secret(dir.path()).unwrap();
    let secret_path = dir.path().join("jwt-secret");
    let out = std::process::Command::new("icacls")
        .arg(&secret_path)
        .output()
        .unwrap();
    assert!(out.status.success());
    let acl = String::from_utf8_lossy(&out.stdout);
    assert!(
        !acl.contains("Everyone") && !acl.contains("BUILTIN\\Users"),
        "unexpected non-owner ACE in icacls output: {acl}"
    );
}

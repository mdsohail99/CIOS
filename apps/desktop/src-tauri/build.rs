fn main() {
    // `tauri-build` copies `bundle.resources` on every build — `cargo build`,
    // `cargo test` and `tauri dev` included — and exits(1) when a source path
    // is missing. The sidecar is a 440 MB PyInstaller output that only
    // `npm run build:sidecar` produces, so a fresh clone would fail to
    // compile at all. Drop the resource map when the sidecar is absent:
    // `TAURI_CONFIG` is merged with `json_patch::merge`, which deletes a key
    // whose value is `null`.
    let sidecar = std::path::Path::new("sidecar/cios-api");
    if !sidecar.join("cios-api.exe").exists() && !sidecar.join("cios-api").exists() {
        println!(
            "cargo:warning=sidecar/cios-api is not built; bundling without the local API. \
             Run `npm run build:sidecar --prefix apps/desktop` before `tauri build`."
        );
        let mut config: serde_json::Value = std::env::var("TAURI_CONFIG")
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_else(|| serde_json::json!({}));
        if let Some(bundle) = config
            .as_object_mut()
            .map(|o| o.entry("bundle").or_insert_with(|| serde_json::json!({})))
            .and_then(|b| b.as_object_mut())
        {
            bundle.insert("resources".into(), serde_json::Value::Null);
        }
        std::env::set_var("TAURI_CONFIG", config.to_string());
    }
    println!("cargo:rerun-if-changed=sidecar/cios-api");
    tauri_build::build()
}

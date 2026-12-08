use std::env;
use std::fs;
use std::path::PathBuf;

/// 本卡最小类型化命令白名单（V39Q-15）：
/// - `desktop_*` 仅在运行期经 CapabilityBuilder 对单一已确认商衡 HTTPS 来源放行；
/// - `settings_*` 仅通过 capabilities/local-settings.json 对本地可信小窗放行。
const ALLOWED_COMMANDS: &[&str] = &[
    "desktop_get_app_info",
    "desktop_get_server_info",
    "desktop_open_server_settings",
    "desktop_bind_device",
    "desktop_request_resume_ticket",
    "desktop_clear_device_credential",
    "desktop_get_autostart",
    "desktop_set_autostart",
    "desktop_save_file",
    "desktop_print_window",
    "desktop_open_url",
    "desktop_notify",
    "settings_get_state",
    "settings_preview_cert",
    "settings_save_server",
    "settings_reset_default",
];

fn main() {
    // 出包构建参数注入默认企业 HTTPS 地址与公开 root.crt（源码仓库绝不写死真实企业 IP 或证书）
    println!("cargo:rerun-if-env-changed=SHANGHENG_DEFAULT_SERVER_URL");
    println!("cargo:rerun-if-env-changed=SHANGHENG_SITE_CA_PATH");

    let default_url = env::var("SHANGHENG_DEFAULT_SERVER_URL")
        .unwrap_or_default()
        .trim()
        .to_string();

    let default_ca_pem = match env::var("SHANGHENG_SITE_CA_PATH") {
        Ok(path) if !path.trim().is_empty() => {
            println!("cargo:rerun-if-changed={}", path.trim());
            fs::read_to_string(path.trim()).unwrap_or_else(|e| {
                panic!("无法读取构建参数 SHANGHENG_SITE_CA_PATH 指定的公开根证书 {path}: {e}")
            })
        }
        _ => String::new(),
    };

    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("missing OUT_DIR"));
    let generated = format!(
        "pub const EMBEDDED_DEFAULT_SERVER_URL: &str = {:?};\npub const EMBEDDED_SITE_CA_PEM: &str = {:?};\n",
        default_url, default_ca_pem
    );
    fs::write(out_dir.join("embedded_defaults.rs"), generated)
        .expect("write embedded_defaults.rs");

    let attrs = tauri_build::Attributes::new()
        .app_manifest(tauri_build::AppManifest::new().commands(ALLOWED_COMMANDS));
    tauri_build::try_build(attrs).expect("failed to run tauri-build");
}

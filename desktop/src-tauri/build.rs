mod enterprise_url;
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
    "desktop_set_login_state",
    "desktop_frontend_ready",
    "desktop_request_resume_ticket",
    "desktop_clear_device_credential",
    "desktop_get_autostart",
    "desktop_set_autostart",
    "desktop_save_file",
    "desktop_save_new_file",
    "desktop_save_beside_original",
    "desktop_print_window",
    "desktop_list_printers",
    "desktop_print_pdf",
    "desktop_open_url",
    "desktop_notify",
    "desktop_check_update",
    "desktop_release_pick",
    "desktop_release_publish",
    "settings_import_release_key",
    "desktop_install_update",
    "desktop_update_ack",
    "desktop_set_busy_guard",
    "desktop_report_route",
    "desktop_binding_preference",
    "desktop_binding_upload",
    "desktop_binding_action",
    "desktop_invoice_status",
    "desktop_invoice_ledger",
    "desktop_invoice_bind",
    "desktop_invoice_pause",
    "desktop_invoice_take_notification",
    "desktop_assist_status",
    "desktop_assist_confirm_invite",
    "desktop_assist_end_session",
    "settings_get_state",
    "settings_preview_cert",
    "settings_save_server",
    "settings_reset_default",
];

fn main() {
    // 出包构建参数注入默认企业 HTTPS 地址、公开 root.crt 与更新验签公钥（源码仓库绝不写死真实企业 IP、证书或任何私钥）
    println!("cargo:rerun-if-env-changed=SHANGHENG_DEFAULT_SERVER_URL");
    println!("cargo:rerun-if-env-changed=SHANGHENG_SITE_CA_PATH");
    println!("cargo:rerun-if-env-changed=SHANGHENG_UPDATER_PUBKEY_PATH");
    println!("cargo:rerun-if-env-changed=SHANGHENG_UPDATER_PUBKEY_PEM");

    let default_url = env::var("SHANGHENG_DEFAULT_SERVER_URL")
        .unwrap_or_default()
        .trim()
        .to_string();

    let enterprise = env::var_os("CARGO_FEATURE_ENTERPRISE_DEFAULTS").is_some();
    let default_url = if enterprise {
        enterprise_url::enterprise_origin(&default_url)
            .expect("企业安装包必须明确设置合法的 SHANGHENG_DEFAULT_SERVER_URL（HTTPS 根地址）")
    } else {
        default_url
    };

    let default_ca_pem = match env::var("SHANGHENG_SITE_CA_PATH") {
        Ok(path) if !path.trim().is_empty() => {
            println!("cargo:rerun-if-changed={}", path.trim());
            fs::read_to_string(path.trim()).unwrap_or_else(|e| {
                panic!("无法读取构建参数 SHANGHENG_SITE_CA_PATH 指定的公开根证书 {path}: {e}")
            })
        }
        _ => String::new(),
    };

    if enterprise && default_ca_pem.contains("PRIVATE KEY") {
        panic!("企业根仅允许公开证书");
    }
    if !default_ca_pem.trim().is_empty() {
        let begin = "-----BEGIN CERTIFICATE-----";
        let end = "-----END CERTIFICATE-----";
        let Some(start) = default_ca_pem.find(begin) else {
            panic!("SHANGHENG_SITE_CA_PATH 不是合法的 X.509 PEM 证书（缺少 BEGIN CERTIFICATE）");
        };
        let after = &default_ca_pem[start + begin.len()..];
        let Some(stop) = after.find(end) else {
            panic!("SHANGHENG_SITE_CA_PATH 不是合法的 X.509 PEM 证书（缺少 END CERTIFICATE）");
        };
        if after[..stop].trim().is_empty() {
            panic!("SHANGHENG_SITE_CA_PATH 证书内容为空");
        }
    }

    let updater_pubkey_pem = match env::var("SHANGHENG_UPDATER_PUBKEY_PATH") {
        Ok(path) if !path.trim().is_empty() => {
            println!("cargo:rerun-if-changed={}", path.trim());
            fs::read_to_string(path.trim()).unwrap_or_else(|e| {
                panic!("无法读取构建参数 SHANGHENG_UPDATER_PUBKEY_PATH 指定的更新公钥 {path}: {e}")
            })
        }
        _ => env::var("SHANGHENG_UPDATER_PUBKEY_PEM")
            .unwrap_or_default()
            .trim()
            .to_string(),
    };
    if enterprise && !updater_pubkey_pem.contains("-----BEGIN PUBLIC KEY-----") {
        panic!("企业安装包必须保留原更新验签公钥");
    }
    if updater_pubkey_pem.contains("PRIVATE KEY") {
        panic!("禁止将更新签名私钥打入客户端，请仅通过 SHANGHENG_UPDATER_PUBKEY_PATH 注入公开公钥");
    }

    let out_dir = PathBuf::from(env::var("OUT_DIR").expect("missing OUT_DIR"));
    let generated = format!(
        "pub const EMBEDDED_DEFAULT_SERVER_URL: &str = {:?};\npub const EMBEDDED_SITE_CA_PEM: &str = {:?};\npub const EMBEDDED_UPDATER_PUBKEY_PEM: &str = {:?};\n",
        default_url, default_ca_pem, updater_pubkey_pem
    );
    fs::write(out_dir.join("embedded_defaults.rs"), generated)
        .expect("write embedded_defaults.rs");

    #[cfg(target_os = "windows")]
    {
        println!("cargo:rerun-if-changed=src/seh_wrapper.c");
        cc::Build::new()
            .file("src/seh_wrapper.c")
            .compile("seh_wrapper");
    }

    let attrs = tauri_build::Attributes::new()
        .app_manifest(tauri_build::AppManifest::new().commands(ALLOWED_COMMANDS));
    tauri_build::try_build(attrs).expect("failed to run tauri-build");
}

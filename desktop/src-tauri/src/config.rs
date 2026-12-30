use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use url::Url;

include!(concat!(env!("OUT_DIR"), "/embedded_defaults.rs"));

/// 持久化到本地应用数据目录的服务器覆写配置与本地偏好（不包含密码或设备令牌）。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct StoredConfig {
    pub server_url: Option<String>,
    pub ca_pem: Option<String>,
    /// 首次关闭主窗口最小化到托盘后置为 true，避免每次关闭重复打扰。
    #[serde(default)]
    pub tray_hint_shown: bool,
}

/// 当前生效的单一锁定商衡服务器配置。
#[derive(Debug, Clone)]
pub struct EffectiveConfig {
    /// 规范化后的 HTTPS 根地址（不含末尾斜杠，如 `https://192.0.2.10` 或 `https://localhost:8443`）
    pub server_url: String,
    /// 锁定的单一来源（与 server_url 等价）
    pub origin: String,
    /// 目标主机名或 IP（用于 SAN 校验）
    pub host: String,
    /// 目标 HTTPS 端口（默认 443）
    pub port: u16,
    /// 公司公开根证书 PEM（纯公钥，不含私钥）
    pub ca_pem: String,
    /// 根证书 SHA-256 指纹（冒号分隔大写十六进制）
    pub cert_sha256: String,
    /// 是否正在使用出包默认配置
    pub is_default: bool,
}

impl EffectiveConfig {
    /// 按 `origin + cert_sha256` 派生 WebView2 隔离缓存子目录名，切换服务器或证书时彻底隔离缓存。
    pub fn webview_profile_key(&self) -> String {
        let mut h = Sha256::new();
        h.update(self.origin.as_bytes());
        h.update(b"|");
        h.update(self.cert_sha256.as_bytes());
        // 企业 CA 允许一组根：首张相同但后续根更换时也必须隔离旧例外/会话缓存。
        if let Ok(roots)=crate::cert::parse_pem_certs(&self.ca_pem){
            for root in roots{h.update((root.len() as u64).to_be_bytes());h.update(root);}
        }
        let digest = hex::encode(h.finalize());
        format!("profile-{}", &digest[..16])
    }

    pub fn login_url(&self) -> Result<Url, String> {
        Url::parse(&format!("{}/", self.origin)).map_err(|e| format!("构造登录地址失败: {e}"))
    }
}

pub fn has_embedded_default() -> bool {
    !EMBEDDED_DEFAULT_SERVER_URL.trim().is_empty()
}

/// 规范化并严格校验商衡服务器 HTTPS 地址：
/// - 仅允许 `https://`；
/// - 禁止内嵌用户名/密码、路径、查询参数或片段；
/// - 返回 `(normalized_origin, host, port)`。
pub fn normalize_server_url(raw: &str) -> Result<(String, String, u16), String> {
    let trimmed = raw.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        return Err("请输入商衡服务器 HTTPS 地址".into());
    }
    let parsed = Url::parse(trimmed).map_err(|_| "服务器地址格式无效，请以 https:// 开头".to_string())?;
    if parsed.scheme() != "https" {
        return Err("仅允许使用 HTTPS 协议连接商衡服务器".into());
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("服务器地址不得包含用户名或密码".into());
    }
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err("服务器地址不得包含查询参数或锚点".into());
    }
    if !parsed.path().is_empty() && parsed.path() != "/" {
        return Err("请仅填写协议、主机和端口，不要包含子路径".into());
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "服务器地址缺少有效主机名或 IP".to_string())?
        .to_string();
    let port = parsed.port_or_known_default().unwrap_or(443);
    let origin = if let Some(explicit_port) = parsed.port() {
        format!("https://{host}:{explicit_port}")
    } else {
        format!("https://{host}")
    };
    Ok((origin, host, port))
}

/// 校验任意 URL 是否严格属于锁定的单一 HTTPS origin。
pub fn is_same_origin(url_str: &str, locked_origin: &str) -> bool {
    let Ok(u) = Url::parse(url_str) else {
        return false;
    };
    if u.scheme() != "https" {
        return false;
    }
    let Some(host) = u.host_str() else {
        return false;
    };
    let actual = if let Some(port) = u.port() {
        format!("https://{host}:{port}")
    } else {
        format!("https://{host}")
    };
    actual.eq_ignore_ascii_case(locked_origin)
}

pub fn config_file_path(app_local_data_dir: &Path) -> PathBuf {
    app_local_data_dir.join("server-config.json")
}

pub fn load_stored_config(app_local_data_dir: &Path) -> StoredConfig {
    let path = config_file_path(app_local_data_dir);
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

pub fn save_stored_config(app_local_data_dir: &Path, cfg: &StoredConfig) -> Result<(), String> {
    fs::create_dir_all(app_local_data_dir).map_err(|e| format!("创建配置目录失败: {e}"))?;
    let path = config_file_path(app_local_data_dir);
    let text = serde_json::to_string_pretty(cfg).map_err(|e| format!("序列化配置失败: {e}"))?;
    fs::write(path, text).map_err(|e| format!("写入配置文件失败: {e}"))
}

pub fn clear_stored_config(app_local_data_dir: &Path) -> Result<(), String> {
    let path = config_file_path(app_local_data_dir);
    if path.exists() {
        fs::remove_file(path).map_err(|e| format!("清除本地配置失败: {e}"))?;
    }
    Ok(())
}

/// 合并出包默认配置与本地覆写配置，生成当前生效配置。未配置服务器地址时返回 None。
pub fn resolve_effective_config(stored: &StoredConfig) -> Option<EffectiveConfig> {
    let (raw_url, is_default_url) = match stored.server_url.as_deref().map(str::trim) {
        Some(u) if !u.is_empty() => (u, false),
        _ if !EMBEDDED_DEFAULT_SERVER_URL.trim().is_empty() => (EMBEDDED_DEFAULT_SERVER_URL.trim(), true),
        _ => return None,
    };
    let (origin, host, port) = normalize_server_url(raw_url).ok()?;
    let (ca_pem, is_default_ca) = match stored.ca_pem.as_deref().map(str::trim) {
        Some(pem) if !pem.is_empty() => (pem.to_string(), false),
        _ if !EMBEDDED_SITE_CA_PEM.trim().is_empty() => (EMBEDDED_SITE_CA_PEM.trim().to_string(), true),
        _ => (String::new(), true),
    };
    let cert_sha256 = if ca_pem.is_empty() {
        String::new()
    } else {
        crate::cert::inspect_pem(&ca_pem)
            .map(|info| info.sha256)
            .unwrap_or_default()
    };
    Some(EffectiveConfig {
        server_url: origin.clone(),
        origin,
        host,
        port,
        ca_pem,
        cert_sha256,
        is_default: is_default_url && is_default_ca,
    })
}

#[cfg(test)]
#[path = "../enterprise_url.rs"]
mod enterprise_url;

/// Exercise startup resolution on two disposable profiles without entering the
/// real user's data directory or accepting any path from the caller.
#[cfg(feature = "enterprise-defaults")]
pub fn verify_enterprise_default() -> bool {
    use std::time::{SystemTime, UNIX_EPOCH};
    let Ok(expected) = std::env::var("SHANGHENG_VERIFY_ORIGIN") else { return false };
    if crate::update::parse_p256_spki_pem(EMBEDDED_UPDATER_PUBKEY_PEM).is_err() {
        return false;
    }
    let Ok(timestamp) = SystemTime::now().duration_since(UNIX_EPOCH) else { return false };
    let dir = std::env::temp_dir().join(format!("shsi-{}-{}", std::process::id(), timestamp.as_nanos()));
    if fs::create_dir(&dir).is_err() {
        return false;
    }
    let file = config_file_path(&dir);
    let check = || -> Option<bool> {
        let clean = resolve_effective_config(&load_stored_config(&dir))?;
        if !clean.is_default || clean.origin != expected
            || clean.login_url().ok()?.as_str() != format!("{expected}/")
            || (!clean.ca_pem.is_empty() && clean.cert_sha256.is_empty())
            || file.exists()
        {
            return None;
        }
        let custom = "https://previous.invalid:9443";
        let old = StoredConfig {
            server_url: Some(custom.to_owned()), tray_hint_shown: true, ..Default::default()
        };
        save_stored_config(&dir, &old).ok()?;
        let before = fs::read(&file).ok()?;
        let existing = resolve_effective_config(&load_stored_config(&dir))?;
        Some(!existing.is_default && existing.origin == custom && fs::read(&file).ok()? == before)
    };
    let valid = check() == Some(true);
    let _ = fs::remove_file(file);
    fs::remove_dir(dir).is_ok() && valid
}

/// 使用与客户端启动时相同的更新开关和 RA2 组件探针，只检查当前 EXE 旁的资源。
#[cfg(feature = "enterprise-defaults")]
pub fn verify_update_bundle() -> bool {
    use crate::assist::component::{check_availability, AgentRuntimeConfig};
    let info = crate::desktop_get_app_info();
    let key_sha = hex::encode(Sha256::digest(EMBEDDED_UPDATER_PUBKEY_PEM.as_bytes()));
    if info.updates_disabled
        || std::env::var("SHANGHENG_VERIFY_VERSION").ok() != Some(info.version)
        || std::env::var("SHANGHENG_VERIFY_UPDATER_SHA256").ok() != Some(key_sha)
    {
        return false;
    }
    let Ok(exe) = std::env::current_exe() else { return false };
    let Some(parent) = exe.parent() else { return false };
    let dir = parent.join("resources/assist");
    let component = check_availability(Some(&dir));
    let Some(path) = component.config_path else { return false };
    let Ok(config) = AgentRuntimeConfig::load(&path) else { return false };
    let ca = config.resolve_trusted_ca_pem_path(&path);
    component.available && !EMBEDDED_SITE_CA_PEM.is_empty()
        && fs::read_to_string(ca).is_ok_and(|pem| pem == EMBEDDED_SITE_CA_PEM)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalize_server_url_enforces_strict_https_origin() {
        let (origin, host, port) = normalize_server_url("https://192.0.2.10/").unwrap();
        assert_eq!(origin, "https://192.0.2.10");
        assert_eq!(host, "192.0.2.10");
        assert_eq!(port, 443);

        let (origin2, host2, port2) = normalize_server_url("https://localhost:8443").unwrap();
        assert_eq!(origin2, "https://localhost:8443");
        assert_eq!(host2, "localhost");
        assert_eq!(port2, 8443);

        assert!(normalize_server_url("http://192.0.2.10").is_err());
        assert!(normalize_server_url("https://192.0.2.10/api").is_err());
        assert!(normalize_server_url("https://user:pass@192.0.2.10").is_err());
        assert!(normalize_server_url("https://192.0.2.10?a=1").is_err());
    }

    #[test]
    fn same_origin_check_blocks_cross_origin_and_downgrade() {
        assert!(is_same_origin("https://192.0.2.10/login", "https://192.0.2.10"));
        assert!(is_same_origin("https://localhost:8443/api/v1/auth/me", "https://localhost:8443"));
        assert!(!is_same_origin("http://192.0.2.10/login", "https://192.0.2.10"));
        assert!(!is_same_origin("https://192.0.2.10:8443/login", "https://192.0.2.10"));
        assert!(!is_same_origin("https://192.0.2.11/login", "https://192.0.2.10"));
    }

    #[test]
    fn webview_profile_key_changes_when_origin_or_cert_changes() {
        let a = EffectiveConfig {
            server_url: "https://192.0.2.10".into(),
            origin: "https://192.0.2.10".into(),
            host: "192.0.2.10".into(),
            port: 443,
            ca_pem: String::new(),
            cert_sha256: "AA:BB".into(),
            is_default: false,
        };
        let mut b = a.clone();
        b.cert_sha256 = "CC:DD".into();
        let mut c = a.clone();
        c.origin = "https://192.0.2.11".into();
        assert_ne!(a.webview_profile_key(), b.webview_profile_key());
        assert_ne!(a.webview_profile_key(), c.webview_profile_key());
    }
}

//! 正式桌面客户端独立签名更新通道（V39-A-03）：
//! - 复用锁定商衡服务器的 `cert.rs` 独占根严格 HTTPS（WinHTTP，禁忽略证书错误、禁跨主机重定向）；
//! - 使用 Windows 原生 CNG（ECDSA P-256 + SHA-256）与出包内置公钥严格验签 `latest.json.sig` 与安装包签名；
//! - 签名私钥绝不进仓库或服务器公开目录；拒绝未签名、篡改、伪造签名、路径穿越或外网 URL；
//! - 校验服务端 `/api/v1/client/version` 双向兼容性，不兼容时明确提示、绝不循环重启；
//! - 安装前安全停止后台任务并落盘状态，失败时清理临时文件并完整保留原安装。

use crate::config::{EffectiveConfig, EMBEDDED_UPDATER_PUBKEY_PEM};
use crate::session::{self, APP_VERSION};
use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const DESKTOP_MANIFEST_PATH: &str = "/downloads/desktop/latest.json";
pub const DESKTOP_MANIFEST_SIG_PATH: &str = "/downloads/desktop/latest.json.sig";
pub const DESKTOP_DOWNLOAD_PREFIX: &str = "/downloads/desktop/";
const MANUAL_DOWNLOAD_PATH: &str = "/api/v1/client/desktop-download";
pub const CLIENT_VERSION_API_PATH: &str = "/api/v1/client/version";
pub const EXPECTED_ARCH: &str = "windows-x86_64";

const MAX_MANIFEST_BYTES: usize = 256 * 1024;
const MAX_SIG_BYTES: usize = 16 * 1024;
const MAX_INSTALLER_BYTES: usize = 256 * 1024 * 1024;

/// ECDSA P-256 X.509 SubjectPublicKeyInfo (SPKI) DER 固定前 27 字节头（含 0x04 未压缩点标记）。
const P256_SPKI_PREFIX: [u8; 27] = [
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a,
    0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00, 0x04,
];

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct UpdatePackage {
    pub filename: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
    pub signature: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
pub struct UpdateManifest {
    pub version: String,
    pub arch: String,
    pub min_server_version: String,
    #[serde(default)]
    pub pub_date: Option<String>,
    #[serde(default)]
    pub notes: String,
    pub package: UpdatePackage,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct ServerVersionInfo {
    pub server_version: String,
    pub min_client_version: String,
    #[serde(default)]
    pub desktop_channel_path: Option<String>,
    #[serde(default)]
    pub desktop_download_prefix: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum UpdateCheckStatus {
    UpToDate,
    Available,
    Incompatible,
    Unconfigured,
    Error,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdateCheckResult {
    pub status: UpdateCheckStatus,
    pub current_version: String,
    pub latest_version: Option<String>,
    pub server_version: Option<String>,
    pub min_server_version: Option<String>,
    pub min_client_version: Option<String>,
    pub notes: Option<String>,
    pub package_size: Option<u64>,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingUpdateState {
    pub from_version: String,
    pub to_version: String,
    pub installer_path: String,
    pub sha256: String,
    pub background_flushed: bool,
    pub prepared_at_unix: u64,
}

#[derive(Debug, Clone)]
pub struct VerifiedUpdatePlan {
    pub manifest: UpdateManifest,
    pub server: ServerVersionInfo,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SemVer {
    pub major: u64,
    pub minor: u64,
    pub patch: u64,
    /// `None` 表示正式版（高于任意 `-rcN`）；`Some(n)` 表示预发布 `-rcN`。
    pub rc: Option<u64>,
}

impl SemVer {
    pub fn parse(raw: &str) -> Result<Self, String> {
        let s = raw.trim().trim_start_matches('v');
        let (core, rc) = match s.split_once("-rc") {
            Some((c, r)) => {
                let n = r
                    .parse::<u64>()
                    .map_err(|_| format!("版本号预发布格式无效: {raw}"))?;
                if n == 0 {
                    return Err(format!("版本号预发布序号必须大于 0: {raw}"));
                }
                (c, Some(n))
            }
            None => {
                if s.contains('-') {
                    return Err(format!("不支持的版本号后缀: {raw}"));
                }
                (s, None)
            }
        };
        let parts: Vec<&str> = core.split('.').collect();
        if parts.len() != 3 {
            return Err(format!("版本号格式无效（需 major.minor.patch）: {raw}"));
        }
        let major = parts[0]
            .parse::<u64>()
            .map_err(|_| format!("主版本号无效: {raw}"))?;
        let minor = parts[1]
            .parse::<u64>()
            .map_err(|_| format!("次版本号无效: {raw}"))?;
        let patch = parts[2]
            .parse::<u64>()
            .map_err(|_| format!("补丁版本号无效: {raw}"))?;
        Ok(Self {
            major,
            minor,
            patch,
            rc,
        })
    }
}

impl Ord for SemVer {
    fn cmp(&self, other: &Self) -> Ordering {
        (self.major, self.minor, self.patch)
            .cmp(&(other.major, other.minor, other.patch))
            .then_with(|| match (self.rc, other.rc) {
                (None, None) => Ordering::Equal,
                (None, Some(_)) => Ordering::Greater,
                (Some(_), None) => Ordering::Less,
                (Some(a), Some(b)) => a.cmp(&b),
            })
    }
}

impl PartialOrd for SemVer {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

pub fn embedded_updater_pubkey_pem() -> &'static str {
    EMBEDDED_UPDATER_PUBKEY_PEM.trim()
}

/// 严格校验安装包文件名与下载路径：仅允许同源 `/downloads/desktop/ShanghengSI-<ver>-x64-setup.exe`。
pub fn validate_package_target(pkg: &UpdatePackage) -> Result<(), String> {
    let fname = pkg.filename.as_str();
    if fname.is_empty()
        || fname.contains('/')
        || fname.contains('\\')
        || fname.contains("..")
        || !fname.starts_with("ShanghengSI-")
        || !fname.ends_with("-x64-setup.exe")
    {
        return Err("更新包文件名不符合正式桌面客户端安全白名单".into());
    }
    let ver_part = fname.strip_prefix("ShanghengSI-")
        .and_then(|s| s.strip_suffix("-x64-setup.exe"))
        .ok_or("更新包文件名缺少版本号")?;
    SemVer::parse(ver_part).map_err(|_| "更新包文件名中的版本号格式无效".to_string())?;

    let expected_url = format!("{DESKTOP_DOWNLOAD_PREFIX}{fname}");
    if pkg.url != expected_url {
        return Err("更新包下载地址不在允许的内网独立更新目录内，已拒绝".into());
    }
    if pkg.size == 0 || pkg.size as usize > MAX_INSTALLER_BYTES {
        return Err("更新包体积超出允许范围".into());
    }
    if pkg.sha256.len() != 64 || !pkg.sha256.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("更新包 SHA-256 摘要格式无效".into());
    }
    if pkg.signature.trim().is_empty() {
        return Err("更新包缺少签名，已拒绝".into());
    }
    Ok(())
}

/// 从标准 X.509 SPKI PEM 解析出 ECDSA P-256 64 字节未压缩坐标 `X(32) || Y(32)`（严格拒绝私钥）。
pub fn parse_p256_spki_pem(pem: &str) -> Result<[u8; 64], String> {
    if pem.contains("PRIVATE KEY") {
        return Err("更新验签配置严禁包含私钥".into());
    }
    let mut in_block = false;
    let mut b64 = String::new();
    for raw in pem.lines() {
        let line = raw.trim();
        if line == "-----BEGIN PUBLIC KEY-----" {
            in_block = true;
            b64.clear();
            continue;
        }
        if line == "-----END PUBLIC KEY-----" {
            if !in_block {
                return Err("更新公钥 PEM 格式错误".into());
            }
            in_block = false;
            break;
        }
        if in_block && !line.is_empty() {
            b64.push_str(line);
        }
    }
    if in_block || b64.is_empty() {
        return Err("未找到有效的更新公钥（BEGIN PUBLIC KEY）".into());
    }
    let der = BASE64
        .decode(b64.as_bytes())
        .map_err(|_| "更新公钥 Base64 解码失败".to_string())?;
    if der.len() != 91 || der[..27] != P256_SPKI_PREFIX {
        return Err("更新公钥不是合法的 ECDSA P-256 SPKI 公钥".into());
    }
    let mut xy = [0u8; 64];
    xy.copy_from_slice(&der[27..91]);
    Ok(xy)
}

/// 将 Base64 签名解码为 IEEE P1363 64 字节 `r(32) || s(32)`（同时兼容原始 64 字节与 ASN.1 DER 签名）。
pub fn decode_ecdsa_p256_signature(sig_b64: &str) -> Result<[u8; 64], String> {
    let cleaned: String = sig_b64.chars().filter(|c| !c.is_whitespace()).collect();
    if cleaned.is_empty() {
        return Err("签名为空".into());
    }
    let raw = BASE64
        .decode(cleaned.as_bytes())
        .map_err(|_| "签名 Base64 解码失败".to_string())?;
    if raw.len() == 64 {
        let mut out = [0u8; 64];
        out.copy_from_slice(&raw);
        return Ok(out);
    }
    parse_der_ecdsa_p256(&raw)
}

fn parse_der_ecdsa_p256(der: &[u8]) -> Result<[u8; 64], String> {
    if der.len() < 8 || der[0] != 0x30 {
        return Err("ECDSA 签名格式无效".into());
    }
    let seq_len = der[1] as usize;
    if seq_len + 2 != der.len() {
        return Err("ECDSA DER 签名长度不一致".into());
    }
    let (r, rest) = read_der_int_32(&der[2..])?;
    let (s, tail) = read_der_int_32(rest)?;
    if !tail.is_empty() {
        return Err("ECDSA DER 签名存在多余尾部字节".into());
    }
    let mut out = [0u8; 64];
    out[..32].copy_from_slice(&r);
    out[32..].copy_from_slice(&s);
    Ok(out)
}

fn read_der_int_32(buf: &[u8]) -> Result<([u8; 32], &[u8]), String> {
    if buf.len() < 3 || buf[0] != 0x02 {
        return Err("ECDSA DER 整数标签无效".into());
    }
    let len = buf[1] as usize;
    if len == 0 || buf.len() < 2 + len {
        return Err("ECDSA DER 整数长度无效".into());
    }
    let mut val = &buf[2..2 + len];
    if val.len() == 33 && val[0] == 0x00 {
        val = &val[1..];
    }
    if val.len() > 32 {
        return Err("ECDSA DER 整数超出 P-256 范围".into());
    }
    let mut out = [0u8; 32];
    out[32 - val.len()..].copy_from_slice(val);
    Ok((out, &buf[2 + len..]))
}

/// 使用 Windows CNG (`BCryptVerifySignature`) 验证 ECDSA P-256 对给定 32 字节 SHA-256 摘要的签名。
#[cfg(windows)]
pub fn verify_ecdsa_p256_digest(
    pubkey_pem: &str,
    sha256_digest: &[u8; 32],
    sig_b64: &str,
) -> Result<(), String> {
    use windows::Win32::Security::Cryptography::{
        BCryptCloseAlgorithmProvider, BCryptDestroyKey, BCryptImportKeyPair,
        BCryptOpenAlgorithmProvider, BCryptVerifySignature, BCRYPT_ALG_HANDLE,
        BCRYPT_ECCPUBLIC_BLOB, BCRYPT_ECDSA_P256_ALGORITHM, BCRYPT_FLAGS, BCRYPT_KEY_HANDLE,
        BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS,
    };

    const BCRYPT_ECDSA_PUBLIC_P256_MAGIC: u32 = 0x3153_4345; // "ECS1"

    let xy = parse_p256_spki_pem(pubkey_pem)?;
    let sig = decode_ecdsa_p256_signature(sig_b64)?;

    let mut blob = [0u8; 72];
    blob[0..4].copy_from_slice(&BCRYPT_ECDSA_PUBLIC_P256_MAGIC.to_le_bytes());
    blob[4..8].copy_from_slice(&32u32.to_le_bytes());
    blob[8..72].copy_from_slice(&xy);

    unsafe {
        let mut alg = BCRYPT_ALG_HANDLE::default();
        let status = BCryptOpenAlgorithmProvider(
            &mut alg,
            BCRYPT_ECDSA_P256_ALGORITHM,
            None,
            BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS(0),
        );
        if status.is_err() {
            return Err("初始化 Windows CNG ECDSA 算法失败".into());
        }

        let mut key = BCRYPT_KEY_HANDLE::default();
        let import_status = BCryptImportKeyPair(
            alg,
            None,
            BCRYPT_ECCPUBLIC_BLOB,
            &mut key,
            &blob,
            0,
        );
        if import_status.is_err() {
            let _ = BCryptCloseAlgorithmProvider(alg, 0);
            return Err("导入更新验签公钥失败".into());
        }

        let verify_status = BCryptVerifySignature(
            key,
            None,
            sha256_digest,
            &sig,
            BCRYPT_FLAGS(0),
        );
        let _ = BCryptDestroyKey(key);
        let _ = BCryptCloseAlgorithmProvider(alg, 0);

        if verify_status.is_ok() {
            Ok(())
        } else {
            Err("更新签名校验未通过，已拒绝未签名或被篡改的数据".into())
        }
    }
}

#[cfg(not(windows))]
pub fn verify_ecdsa_p256_digest(
    _pubkey_pem: &str,
    _sha256_digest: &[u8; 32],
    _sig_b64: &str,
) -> Result<(), String> {
    Err("仅支持 Windows 桌面客户端验签".into())
}

pub fn verify_ecdsa_p256_bytes(pubkey_pem: &str, data: &[u8], sig_b64: &str) -> Result<(), String> {
    let digest: [u8; 32] = Sha256::digest(data).into();
    verify_ecdsa_p256_digest(pubkey_pem, &digest, sig_b64)
}

/// 校验并解析已签名的更新清单。
pub fn verify_and_parse_manifest(
    pubkey_pem: &str,
    manifest_bytes: &[u8],
    manifest_sig_b64: &str,
) -> Result<UpdateManifest, String> {
    if pubkey_pem.trim().is_empty() {
        return Err("当前安装包未内置更新验签公钥，已拒绝自动更新".into());
    }
    verify_ecdsa_p256_bytes(pubkey_pem, manifest_bytes, manifest_sig_b64)?;
    let manifest: UpdateManifest = serde_json::from_slice(manifest_bytes)
        .map_err(|e| format!("更新清单 JSON 解析失败: {e}"))?;
    validate_manifest(&manifest)?;
    Ok(manifest)
}

fn validate_manifest(manifest: &UpdateManifest) -> Result<(), String> {
    if manifest.arch != EXPECTED_ARCH {
        return Err(format!(
            "更新包架构不匹配（期望 {EXPECTED_ARCH}，实际 {}）",
            manifest.arch
        ));
    }
    SemVer::parse(&manifest.version)?;
    SemVer::parse(&manifest.min_server_version)?;
    validate_package_target(&manifest.package)?;
    if manifest.package.filename != format!("ShanghengSI-{}-x64-setup.exe", manifest.version) {
        return Err("更新清单与安装包版本不一致，请管理员核对发布内容".into());
    }
    Ok(())
}

/// 综合当前客户端版本、公司服务器版本与已验签更新清单，给出明确判定（不兼容绝不循环重启）。
pub fn evaluate_compatibility(
    current_version: &str,
    server: &ServerVersionInfo,
    manifest: &UpdateManifest,
) -> Result<UpdateCheckResult, String> {
    let cur = SemVer::parse(current_version)?;
    let target = SemVer::parse(&manifest.version)?;
    let min_srv = SemVer::parse(&manifest.min_server_version)?;
    let min_cli = SemVer::parse(&server.min_client_version)?;

    // 无法核对兼容性时不推断服务端版本，更不能将其当作新版客户端。
    let srv_ver = SemVer::parse(&server.server_version)
        .map_err(|_| "无法核对公司服务器版本，已暂停安装。".to_string())?;
    if srv_ver < min_srv {
        return Ok(UpdateCheckResult {
            status: UpdateCheckStatus::Incompatible,
            current_version: current_version.to_string(),
            latest_version: Some(manifest.version.clone()),
            server_version: Some(server.server_version.clone()),
            min_server_version: Some(manifest.min_server_version.clone()),
            min_client_version: Some(server.min_client_version.clone()),
            notes: Some(manifest.notes.trim().to_string()),
            package_size: Some(manifest.package.size),
            message: format!(
                "发现新客户端版本 v{}，但公司服务器当前版本为 v{}（要求不低于 v{}），暂不安装以避免兼容问题，请联系管理员先升级公司服务器。",
                manifest.version, server.server_version, manifest.min_server_version
            ),
        });
    }

    // 2. 新客户端版本必须 >= 服务端声明的 min_client_version
    if target < min_cli {
        return Ok(UpdateCheckResult {
            status: UpdateCheckStatus::Incompatible,
            current_version: current_version.to_string(),
            latest_version: Some(manifest.version.clone()),
            server_version: Some(server.server_version.clone()),
            min_server_version: Some(manifest.min_server_version.clone()),
            min_client_version: Some(server.min_client_version.clone()),
            notes: Some(manifest.notes.trim().to_string()),
            package_size: Some(manifest.package.size),
            message: format!(
                "内网更新通道中的客户端版本 v{} 低于公司服务器最低兼容版本 v{}，已停止更新。",
                manifest.version, server.min_client_version
            ),
        });
    }

    // 3. 禁止降级或重复安装同版本
    if target <= cur {
        return Ok(UpdateCheckResult {
            status: UpdateCheckStatus::UpToDate,
            current_version: current_version.to_string(),
            latest_version: Some(manifest.version.clone()),
            server_version: Some(server.server_version.clone()),
            min_server_version: Some(manifest.min_server_version.clone()),
            min_client_version: Some(server.min_client_version.clone()),
            notes: None,
            package_size: None,
            message: format!("当前电脑已是最新版本（v{current_version}）。"),
        });
    }

    let notes_text = manifest.notes.trim();
    let msg = if notes_text.is_empty() {
        format!("发现新的商衡SI 正式客户端 v{}（当前 v{current_version}），已完成签名校验。", manifest.version)
    } else {
        format!(
            "发现新的商衡SI 正式客户端 v{}（当前 v{current_version}）：{notes_text}",
            manifest.version
        )
    };

    Ok(UpdateCheckResult {
        status: UpdateCheckStatus::Available,
        current_version: current_version.to_string(),
        latest_version: Some(manifest.version.clone()),
        server_version: Some(server.server_version.clone()),
        min_server_version: Some(manifest.min_server_version.clone()),
        min_client_version: Some(server.min_client_version.clone()),
        notes: Some(notes_text.to_string()),
        package_size: Some(manifest.package.size),
        message: msg,
    })
}

/// 联网（仅限单一锁定内网商衡 HTTPS 服务器）拉取并严格验签更新清单与服务端兼容信息。
fn fetch_verified_plan(
    cfg: &EffectiveConfig,
    pubkey_pem: &str,
) -> Result<Option<VerifiedUpdatePlan>, String> {
    if pubkey_pem.trim().is_empty() {
        return Ok(None);
    }

    let (ver_status, ver_body) =
        session::https_get_bytes(cfg, CLIENT_VERSION_API_PATH, MAX_MANIFEST_BYTES)?;
    if ver_status != 200 {
        return Err(format!(
            "无法获取公司服务器版本兼容信息（HTTP {ver_status}），请确认服务器已升级至 V3.9+"
        ));
    }
    let server: ServerVersionInfo = serde_json::from_slice(&ver_body)
        .map_err(|e| format!("解析公司服务器版本信息失败: {e}"))?;

    let (m_status, manifest_bytes) =
        session::https_get_bytes(cfg, DESKTOP_MANIFEST_PATH, MAX_MANIFEST_BYTES)?;
    if m_status == 404 {
        return Ok(None);
    }
    if m_status != 200 {
        return Err(format!("获取客户端更新清单失败（HTTP {m_status}）"));
    }

    let (s_status, sig_bytes) =
        session::https_get_bytes(cfg, DESKTOP_MANIFEST_SIG_PATH, MAX_SIG_BYTES)?;
    if s_status != 200 {
        return Err(format!("更新清单缺少有效签名文件（HTTP {s_status}），已拒绝"));
    }
    let sig_str = std::str::from_utf8(&sig_bytes)
        .map_err(|_| "更新清单签名文件编码无效".to_string())?
        .trim();

    let manifest = verify_and_parse_manifest(pubkey_pem, &manifest_bytes, sig_str)?;
    Ok(Some(VerifiedUpdatePlan { manifest, server }))
}

/// 人工下载清单只提供浏览器登录页提示。绝不把其中的地址、安装包或版本交给安装流程。
fn newer_manual_version(current: &str, bytes: &[u8]) -> Option<String> {
    #[derive(Deserialize)]
    struct Link { filename: String, url: String }
    #[derive(Deserialize)]
    struct Listing { version: String, arch: String, package: Link }
    let entry: Listing = serde_json::from_slice(bytes).ok()?;
    let v = SemVer::parse(&entry.version).ok()?;
    let filename = format!("ShanghengSI-{}-x64-setup.exe", entry.version);
    if entry.arch != EXPECTED_ARCH || entry.version != format!("{}.{}.{}", v.major, v.minor, v.patch)
        || entry.package.filename != filename || entry.package.url != format!("{DESKTOP_DOWNLOAD_PREFIX}{filename}")
        || v <= SemVer::parse(current).ok()? {
        return None;
    }
    Some(entry.version)
}

fn inspect_channel(
    current: &str,
    signed: Result<Option<VerifiedUpdatePlan>, String>,
    manual: impl FnOnce() -> Option<String>,
) -> (UpdateCheckResult, Option<UpdateManifest>) {
    let notice = |status, latest_version, message| UpdateCheckResult {
        status, current_version: current.to_owned(), latest_version, message,
        server_version: None, min_server_version: None, min_client_version: None,
        notes: None, package_size: None,
    };
    // 只在未配置、未发布或签名通道没有新版时查看人工入口。验签失败和不兼容绝不降级。
    let fallback = match signed {
        Ok(Some(plan)) => match evaluate_compatibility(current, &plan.server, &plan.manifest) {
            Ok(res) if res.status == UpdateCheckStatus::Available => return (res, Some(plan.manifest)),
            Ok(res) if res.status == UpdateCheckStatus::UpToDate => res,
            Ok(res) => return (res, None),
            Err(e) => return (notice(UpdateCheckStatus::Error, None, e), None),
        },
        Err(e) => return (notice(UpdateCheckStatus::Error, None, e), None),
        Ok(None) => notice(UpdateCheckStatus::Unconfigured, None,
            "本机未配置更新公钥，或公司服务器尚未发布签名清单，无法在线升级。".into()),
    };
    if let Some(version) = manual() {
        let message = format!("公司浏览器登录页提供客户端 v{version}（本机 v{current}）。\n此为人工下载信息，未通过应用内更新验签，不会自动安装。请与管理员核对后，在浏览器打开公司登录页选择「下载桌面客户端」。");
        return (notice(UpdateCheckStatus::Unconfigured, Some(version), message), None);
    }
    (fallback, None)
}

pub(crate) fn check_for_prompt(cfg: &EffectiveConfig) -> (UpdateCheckResult, Option<UpdateManifest>) {
    inspect_channel(APP_VERSION, fetch_verified_plan(cfg, embedded_updater_pubkey_pem()), || {
        let (status, body) = session::https_get_bytes(cfg, MANUAL_DOWNLOAD_PATH, MAX_MANIFEST_BYTES).ok()?;
        if status != 200 { return None; }
        newer_manual_version(APP_VERSION, &body)
    })
}

pub fn check_for_update(cfg: &EffectiveConfig) -> UpdateCheckResult {
    check_for_prompt(cfg).0
}

/// 对已下载的临时安装包执行字节大小、SHA-256 与 ECDSA P-256 公钥严格验签；失败立即删除临时文件。
pub fn verify_downloaded_installer(
    pubkey_pem: &str,
    part_path: &Path,
    actual_size: u64,
    actual_sha256_hex: &str,
    pkg: &UpdatePackage,
) -> Result<(), String> {
    let cleanup = || {
        let _ = fs::remove_file(part_path);
    };

    if actual_size != pkg.size {
        cleanup();
        return Err(format!(
            "安装包大小校验失败（期望 {} 字节，实际 {} 字节），已删除临时文件",
            pkg.size, actual_size
        ));
    }
    if !actual_sha256_hex.eq_ignore_ascii_case(&pkg.sha256) {
        cleanup();
        return Err("安装包 SHA-256 校验失败，文件可能已损坏或被篡改，已删除临时文件".into());
    }
    let digest_vec = hex::decode(actual_sha256_hex).map_err(|_| {
        cleanup();
        "安装包 SHA-256 摘要解码失败".to_string()
    })?;
    let digest: [u8; 32] = digest_vec.try_into().map_err(|_| {
        cleanup();
        "安装包 SHA-256 摘要长度异常".to_string()
    })?;
    if let Err(e) = verify_ecdsa_p256_digest(pubkey_pem, &digest, &pkg.signature) {
        cleanup();
        return Err(format!("安装包签名校验失败：{e}，已删除临时文件并保留原安装"));
    }
    Ok(())
}

/// 仅记录已完成的停机点，不负责停止任务。正式调用必须持安装互斥、页面确认和原生队列停机锁。
pub(crate) fn record_checked_install(
    local_data_dir: &Path,
    from_version: &str,
    to_version: &str,
    installer_path: &Path,
    sha256: &str,
) -> Result<PathBuf, String> {
    let updates_dir = local_data_dir.join("updates");
    fs::create_dir_all(&updates_dir).map_err(|e| format!("创建更新状态目录失败: {e}"))?;
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let state = PendingUpdateState {
        from_version: from_version.to_string(),
        to_version: to_version.to_string(),
        installer_path: installer_path.to_string_lossy().to_string(),
        sha256: sha256.to_lowercase(),
        background_flushed: true,
        prepared_at_unix: now,
    };
    let state_path = updates_dir.join("pending-install.json");
    let json =
        serde_json::to_string_pretty(&state).map_err(|e| format!("序列化更新状态失败: {e}"))?;
    crate::queue::atomic_cipher(&state_path,json.as_bytes()).map_err(|_| "无法可靠保存更新状态，已推迟安装")?;
    Ok(state_path)
}

fn recheck_target(
    current: &str, confirmed: &UpdateManifest, plan: &VerifiedUpdatePlan,
) -> Result<(), String> {
    if &plan.manifest != confirmed {
        return Err("发布内容已变化，请重新检查更新并确认。".into());
    }
    let eval = evaluate_compatibility(current, &plan.server, &plan.manifest)?;
    if eval.status != UpdateCheckStatus::Available {
        return Err(eval.message);
    }
    Ok(())
}

/// 下载、严格验签并准备执行安装（返回已验签并落盘的安装包路径，由调用方安全退出后启动）。
pub(crate) fn download_and_prepare_install(
    cfg: &EffectiveConfig,
    local_data_dir: &Path,
    confirmed: &UpdateManifest,
) -> Result<(PathBuf, UpdateManifest), String> {
    let pubkey = embedded_updater_pubkey_pem();
    let plan = fetch_verified_plan(cfg, pubkey)?.ok_or("签名更新通道已不可用，请重新检查更新。")?;
    recheck_target(APP_VERSION, confirmed, &plan)?;

    let pending_dir = local_data_dir.join("updates").join("pending");
    fs::create_dir_all(&pending_dir).map_err(|e| format!("创建临时更新目录失败: {e}"))?;
    let part_path = pending_dir.join(format!("{}.part", plan.manifest.package.filename));
    let final_path = pending_dir.join(&plan.manifest.package.filename);

    let (status, written, actual_sha) = session::https_download_to_file(
        cfg,
        &plan.manifest.package.url,
        &part_path,
        MAX_INSTALLER_BYTES,
    )?;
    if status != 200 {
        let _ = fs::remove_file(&part_path);
        return Err(format!("下载客户端安装包失败（HTTP {status}）"));
    }

    verify_downloaded_installer(pubkey, &part_path, written, &actual_sha, &plan.manifest.package)?;

    if final_path.exists() {
        let _ = fs::remove_file(&final_path);
    }
    fs::rename(&part_path, &final_path).map_err(|e| {
        let _ = fs::remove_file(&part_path);
        format!("准备安装包文件失败: {e}")
    })?;

    // 这里只能证明下载和签名；实际停机成功后才由统一入口写收据并启动。
    Ok((final_path, plan.manifest))
}

/// 启动已通过签名校验的 NSIS 安装程序（不经 shell 拼接）。
pub(crate) fn launch_verified_installer(installer_path: &Path, signed:&UpdatePackage) -> Result<(), String> {
    use std::io::Read;
    let mut opts=fs::OpenOptions::new();opts.read(true);
    #[cfg(windows)] {use std::os::windows::fs::OpenOptionsExt;opts.share_mode(1);}
    // 下载至实际启动可能跨越用户操作。持同一只读句柄禁止改写/删除，并重新核对已签清单摘要。
    let mut held=opts.open(installer_path).map_err(|_|"已验签的安装包不可读取")?;
    let meta=held.metadata().map_err(|_|"无法读取安装包元数据")?;
    if !meta.is_file() || meta.len()!=signed.size || signed.size>MAX_INSTALLER_BYTES as u64{return Err("安装包已改变，已推迟安装".into())}
    let mut chunk=[0u8;65536];let mut hash=Sha256::new();
    loop{let n=held.read(&mut chunk).map_err(|_|"无法复核安装包")?;if n==0{break}hash.update(&chunk[..n]);}
    if !hex::encode(hash.finalize()).eq_ignore_ascii_case(&signed.sha256){return Err("安装包摘要已改变，未启动".into())}
    // 传入 Tauri NSIS 内置被动覆盖升级参数：
    // /P 仅显示紧凑进度条跳过向导页，/UPDATE 直接覆盖不先卸载旧版，/R 安装完成后自动重启新版客户端。
    std::process::Command::new(installer_path)
        .args(["/P", "/UPDATE", "/R"])
        .spawn()
        .map_err(|e| format!("启动安装程序失败: {e}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 在单元测试中通过 Windows CNG 动态生成临时 ECDSA P-256 密钥对并签名，零外部依赖、零硬编码私钥。
    #[cfg(windows)]
    struct EphemeralP256Key {
        pubkey_pem: String,
        priv_blob: Vec<u8>,
    }

    #[cfg(windows)]
    impl EphemeralP256Key {
        fn generate() -> Self {
            use windows::Win32::Security::Cryptography::{
                BCryptCloseAlgorithmProvider, BCryptDestroyKey, BCryptExportKey,
                BCryptFinalizeKeyPair, BCryptGenerateKeyPair, BCryptOpenAlgorithmProvider,
                BCRYPT_ALG_HANDLE, BCRYPT_ECCPRIVATE_BLOB, BCRYPT_ECCPUBLIC_BLOB,
                BCRYPT_ECDSA_P256_ALGORITHM, BCRYPT_KEY_HANDLE,
                BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS,
            };

            unsafe {
                let mut alg = BCRYPT_ALG_HANDLE::default();
                assert!(BCryptOpenAlgorithmProvider(
                    &mut alg,
                    BCRYPT_ECDSA_P256_ALGORITHM,
                    None,
                    BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS(0),
                )
                .is_ok());

                let mut key = BCRYPT_KEY_HANDLE::default();
                assert!(BCryptGenerateKeyPair(alg, &mut key, 256, 0).is_ok());
                assert!(BCryptFinalizeKeyPair(key, 0).is_ok());

                let mut pub_len = 0u32;
                assert!(
                    BCryptExportKey(key, None, BCRYPT_ECCPUBLIC_BLOB, None, &mut pub_len, 0).is_ok()
                );
                let mut pub_blob = vec![0u8; pub_len as usize];
                assert!(BCryptExportKey(
                    key,
                    None,
                    BCRYPT_ECCPUBLIC_BLOB,
                    Some(&mut pub_blob),
                    &mut pub_len,
                    0,
                )
                .is_ok());

                let mut priv_len = 0u32;
                assert!(BCryptExportKey(
                    key,
                    None,
                    BCRYPT_ECCPRIVATE_BLOB,
                    None,
                    &mut priv_len,
                    0,
                )
                .is_ok());
                let mut priv_blob = vec![0u8; priv_len as usize];
                assert!(BCryptExportKey(
                    key,
                    None,
                    BCRYPT_ECCPRIVATE_BLOB,
                    Some(&mut priv_blob),
                    &mut priv_len,
                    0,
                )
                .is_ok());

                let _ = BCryptDestroyKey(key);
                let _ = BCryptCloseAlgorithmProvider(alg, 0);

                // 组装标准 91 字节 X.509 SPKI DER 并编码为 PEM
                assert_eq!(pub_blob.len(), 72);
                let mut spki = Vec::with_capacity(91);
                spki.extend_from_slice(&P256_SPKI_PREFIX);
                spki.extend_from_slice(&pub_blob[8..72]);
                let pubkey_pem = format!(
                    "-----BEGIN PUBLIC KEY-----\n{}\n-----END PUBLIC KEY-----\n",
                    BASE64.encode(&spki)
                );

                Self {
                    pubkey_pem,
                    priv_blob,
                }
            }
        }

        fn sign_raw_b64(&self, data: &[u8]) -> String {
            use windows::Win32::Security::Cryptography::{
                BCryptCloseAlgorithmProvider, BCryptDestroyKey, BCryptImportKeyPair,
                BCryptOpenAlgorithmProvider, BCryptSignHash, BCRYPT_ALG_HANDLE,
                BCRYPT_ECCPRIVATE_BLOB, BCRYPT_ECDSA_P256_ALGORITHM, BCRYPT_FLAGS,
                BCRYPT_KEY_HANDLE, BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS,
            };

            let digest: [u8; 32] = Sha256::digest(data).into();
            unsafe {
                let mut alg = BCRYPT_ALG_HANDLE::default();
                assert!(BCryptOpenAlgorithmProvider(
                    &mut alg,
                    BCRYPT_ECDSA_P256_ALGORITHM,
                    None,
                    BCRYPT_OPEN_ALGORITHM_PROVIDER_FLAGS(0),
                )
                .is_ok());

                let mut key = BCRYPT_KEY_HANDLE::default();
                assert!(BCryptImportKeyPair(
                    alg,
                    None,
                    BCRYPT_ECCPRIVATE_BLOB,
                    &mut key,
                    &self.priv_blob,
                    0,
                )
                .is_ok());

                let mut sig = [0u8; 64];
                let mut sig_len = 0u32;
                assert!(BCryptSignHash(
                    key,
                    None,
                    &digest,
                    Some(&mut sig),
                    &mut sig_len,
                    BCRYPT_FLAGS(0),
                )
                .is_ok());
                assert_eq!(sig_len, 64);

                let _ = BCryptDestroyKey(key);
                let _ = BCryptCloseAlgorithmProvider(alg, 0);
                BASE64.encode(sig)
            }
        }

        fn sign_der_b64(&self, data: &[u8]) -> String {
            let raw = BASE64.decode(self.sign_raw_b64(data)).unwrap();
            let encode_int = |slice: &[u8]| -> Vec<u8> {
                let first_nz = slice.iter().position(|&b| b != 0).unwrap_or(slice.len() - 1);
                let trimmed = &slice[first_nz..];
                let mut out = vec![0x02];
                if trimmed[0] & 0x80 != 0 {
                    out.push((trimmed.len() + 1) as u8);
                    out.push(0x00);
                } else {
                    out.push(trimmed.len() as u8);
                }
                out.extend_from_slice(trimmed);
                out
            };
            let mut body = encode_int(&raw[..32]);
            body.extend_from_slice(&encode_int(&raw[32..]));
            let mut der = vec![0x30, body.len() as u8];
            der.extend_from_slice(&body);
            BASE64.encode(der)
        }
    }

    #[test]
    fn semver_ordering_and_validation() {
        assert!(SemVer::parse("3.9.1").unwrap() > SemVer::parse("3.9.0").unwrap());
        assert!(SemVer::parse("3.9.0").unwrap() > SemVer::parse("3.9.0-rc1").unwrap());
        assert!(SemVer::parse("3.9.0-rc2").unwrap() > SemVer::parse("3.9.0-rc1").unwrap());
        assert!(SemVer::parse("3.10.0").unwrap() > SemVer::parse("3.9.9").unwrap());
        assert!(SemVer::parse("3.9").is_err());
        assert!(SemVer::parse("3.9.0-beta").is_err());
    }

    #[test]
    fn package_target_blocks_external_urls_traversal_and_invoice_paths() {
        let valid = UpdatePackage {
            filename: "ShanghengSI-3.9.1-x64-setup.exe".into(),
            url: "/downloads/desktop/ShanghengSI-3.9.1-x64-setup.exe".into(),
            size: 1024,
            sha256: "a".repeat(64),
            signature: "c2ln".into(),
        };
        assert!(validate_package_target(&valid).is_ok());

        let mut external = valid.clone();
        external.url = "https://evil.example/ShanghengSI-3.9.1-x64-setup.exe".into();
        assert!(validate_package_target(&external).is_err());

        let mut invoice_path = valid.clone();
        invoice_path.url = "/downloads/windows/ShanghengInvoice-x64-setup.exe".into();
        assert!(validate_package_target(&invoice_path).is_err());

        let mut traversal = valid.clone();
        traversal.filename = "../ShanghengSI-3.9.1-x64-setup.exe".into();
        assert!(validate_package_target(&traversal).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn signed_manifest_and_installer_verification_accepts_valid_and_rejects_tampered() {
        let key = EphemeralP256Key::generate();
        let forged_key = EphemeralP256Key::generate();
        let installer_bytes = b"simulated-nsis-installer-payload-v3.9.1";
        let installer_sha = hex::encode(Sha256::digest(installer_bytes));

        let manifest = UpdateManifest {
            version: "3.9.1".into(),
            arch: EXPECTED_ARCH.into(),
            min_server_version: "3.9.0".into(),
            pub_date: Some("2026-12-09T00:00:00Z".into()),
            notes: "修复托盘更新体验".into(),
            package: UpdatePackage {
                filename: "ShanghengSI-3.9.1-x64-setup.exe".into(),
                url: "/downloads/desktop/ShanghengSI-3.9.1-x64-setup.exe".into(),
                size: installer_bytes.len() as u64,
                sha256: installer_sha.clone(),
                signature: key.sign_der_b64(installer_bytes),
            },
        };
        let manifest_bytes = serde_json::to_vec(&manifest).unwrap();
        let manifest_sig_raw = key.sign_raw_b64(&manifest_bytes);
        let manifest_sig_der = key.sign_der_b64(&manifest_bytes);

        // 1. 合法签名（Raw P1363 与 ASN.1 DER 均通过）
        assert!(verify_and_parse_manifest(&key.pubkey_pem, &manifest_bytes, &manifest_sig_raw).is_ok());
        let parsed = verify_and_parse_manifest(&key.pubkey_pem, &manifest_bytes, &manifest_sig_der).unwrap();
        assert_eq!(parsed.version, "3.9.1");

        // 2. 篡改清单任意 1 字节 -> 严格拒绝
        let mut tampered_manifest = manifest_bytes.clone();
        tampered_manifest[0] ^= 0x01;
        assert!(verify_and_parse_manifest(&key.pubkey_pem, &tampered_manifest, &manifest_sig_raw).is_err());

        // 3. 伪造私钥签名 -> 严格拒绝
        let forged_sig = forged_key.sign_raw_b64(&manifest_bytes);
        assert!(verify_and_parse_manifest(&key.pubkey_pem, &manifest_bytes, &forged_sig).is_err());

        // 4. 缺失公钥或空签名 -> 严格拒绝
        assert!(verify_and_parse_manifest("", &manifest_bytes, &manifest_sig_raw).is_err());
        assert!(verify_and_parse_manifest(&key.pubkey_pem, &manifest_bytes, "").is_err());

        // 5. 合法安装包验证通过，篡改包或伪造包签名严格拒绝且自动清理临时文件
        let tmp_dir = std::env::temp_dir().join(format!(
            "shangheng_update_test_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&tmp_dir);
        fs::create_dir_all(&tmp_dir).unwrap();

        let good_part = tmp_dir.join("good.part");
        fs::write(&good_part, installer_bytes).unwrap();
        assert!(verify_downloaded_installer(
            &key.pubkey_pem,
            &good_part,
            installer_bytes.len() as u64,
            &installer_sha,
            &parsed.package,
        )
        .is_ok());
        assert!(good_part.exists());

        // 模拟篡改包内容（哈希不符）-> 拒绝并删除临时文件
        let bad_part = tmp_dir.join("tampered.part");
        fs::write(&bad_part, b"tampered-bytes").unwrap();
        let bad_sha = hex::encode(Sha256::digest(b"tampered-bytes"));
        assert!(verify_downloaded_installer(
            &key.pubkey_pem,
            &bad_part,
            installer_bytes.len() as u64,
            &bad_sha,
            &parsed.package,
        )
        .is_err());
        assert!(!bad_part.exists());

        // 模拟哈希一致但使用伪造签名 -> 拒绝并删除临时文件
        let forged_part = tmp_dir.join("forged.part");
        fs::write(&forged_part, installer_bytes).unwrap();
        let mut forged_pkg = parsed.package.clone();
        forged_pkg.signature = forged_key.sign_raw_b64(installer_bytes);
        assert!(verify_downloaded_installer(
            &key.pubkey_pem,
            &forged_part,
            installer_bytes.len() as u64,
            &installer_sha,
            &forged_pkg,
        )
        .is_err());
        assert!(!forged_part.exists());

        // 6. 安装前状态落盘验证
        let state_file = record_checked_install(
            &tmp_dir,
            "3.9.0",
            "3.9.1",
            &good_part,
            &installer_sha,
        )
        .unwrap();
        let saved: PendingUpdateState =
            serde_json::from_str(&fs::read_to_string(&state_file).unwrap()).unwrap();
        assert!(saved.background_flushed);
        assert_eq!(saved.from_version, "3.9.0");
        assert_eq!(saved.to_version, "3.9.1");

        let _ = fs::remove_dir_all(&tmp_dir);
    }

    #[test]
    fn manual_metadata_is_notice_only_and_cannot_replace_failed_verification() {
        let listing = r#"{"version":"3.9.5","arch":"windows-x86_64","package":{"filename":"ShanghengSI-3.9.5-x64-setup.exe","url":"/downloads/desktop/ShanghengSI-3.9.5-x64-setup.exe"}}"#;
        let manual = || newer_manual_version("3.9.3", listing.as_bytes());
        let (res, target) = inspect_channel("3.9.3", Ok(None), manual);
        assert_eq!(res.status, UpdateCheckStatus::Unconfigured);
        assert_eq!(res.latest_version.as_deref(), Some("3.9.5"));
        assert!(target.is_none());
        assert!(newer_manual_version("3.9.5", listing.as_bytes()).is_none());
        for invalid in [listing.replace("x86_64", "arm64"), listing.replace("/desktop/", "/windows/")] {
            assert!(newer_manual_version("3.9.3", invalid.as_bytes()).is_none());
        }
        let (failed, target) = inspect_channel("3.9.3", Err("验签失败".into()), || panic!("不得降级"));
        assert_eq!(failed.status, UpdateCheckStatus::Error);
        assert!(target.is_none());
    }

    /// 已验签结果用内存对象代替；这里只测后续判定和停机，不下载、不签名、不写回执。
    #[cfg(windows)]
    #[test]
    fn offline_channel_to_gate() {
        use crate::update_gate::{nonce, Gate};
        use std::{cell::Cell, io::Write, time::Duration};

        let mut plan = VerifiedUpdatePlan {
            manifest: UpdateManifest {
                version: "3.9.5".into(), arch: EXPECTED_ARCH.into(),
                min_server_version: "3.9.0".into(), pub_date: None, notes: String::new(),
                package: UpdatePackage {
                    filename: "ShanghengSI-3.9.5-x64-setup.exe".into(),
                    url: "/downloads/desktop/ShanghengSI-3.9.5-x64-setup.exe".into(),
                    size: 8, sha256: "b".repeat(64), signature: "fixture".into(),
                },
            },
            server: ServerVersionInfo {
                server_version: "3.9.4".into(), min_client_version: "3.9.0".into(),
                desktop_channel_path: None, desktop_download_prefix: None,
            },
        };
        let current = "3.9.3";
        let (_, manual) = inspect_channel(current, Ok(None), || Some("3.9.5".into()));
        let (_, denied) = inspect_channel(current, Err("验签拒绝".into()), || panic!("禁止降级"));
        let (_, signed) = inspect_channel(current, Ok(Some(plan.clone())), || panic!("签名通道优先"));
        // 弹窗取消仅作输入替身；真实的二次清单比对、挑战、超时和冻结均由产品代码执行。
        let eligible = |offer: Option<&UpdateManifest>, accepted: bool, next: &VerifiedUpdatePlan|
            offer.is_some_and(|m| accepted && recheck_target(current, m, next).is_ok());
        assert!(!eligible(manual.as_ref(), true, &plan));
        assert!(!eligible(denied.as_ref(), true, &plan));
        assert!(!eligible(signed.as_ref(), false, &plan));
        plan.manifest.package.size += 1;
        assert!(!eligible(signed.as_ref(), true, &plan));
        plan.manifest.package.size -= 1;
        assert!(eligible(signed.as_ref(), true, &plan));

        let gate = Gate::default();
        let starts = Cell::new(0);
        let resumes = Cell::new(0);
        // 默认单测不依赖 Node。仅浏览器联跑时通过匿名管道传本次挑战和布尔回执。
        let bridge = matches!(std::env::var("SHANGHENG_TEST_GATE_PIPE").as_deref(), Ok("1"));
        let (tx, rx) = std::sync::mpsc::channel();
        if bridge {
            std::thread::spawn(move || {
                for _ in 0..2 {
                    let mut line = String::new();
                    if std::io::stdin().read_line(&mut line).unwrap_or(0) == 0 || tx.send(line).is_err() {
                        break;
                    }
                }
            });
        }
        for (stage, ready) in [("timeout", false), ("busy", false), ("idle", true)] {
            let n = nonce().unwrap();
            let outcome = gate.quiesce(&n, Duration::from_millis(20), || {
                if stage == "timeout" { return Ok(()); }
                let (reply, answer) = if bridge {
                    println!("GATE_TEST {stage} {n}");
                    std::io::stdout().flush().unwrap();
                    let line = rx.recv_timeout(Duration::from_secs(10)).expect("缺少浏览器回执");
                    serde_json::from_str::<(String, bool)>(&line).unwrap()
                } else {
                    (n.clone(), ready)
                };
                assert_eq!(answer, ready);
                gate.ack(&reply, answer)?;
                assert!(gate.ack(&reply, answer).is_err());
                Ok(())
            }, || resumes.set(resumes.get() + 1), || {
                starts.set(starts.get() + 1); // 下游替身：只计数，不调用安装器。
                Ok(())
            });
            assert_eq!(outcome.is_ok(), ready);
            assert_eq!(gate.frozen(), ready);
            assert_eq!(starts.get(), if ready { 1 } else { 0 });
            assert!(gate.ack(&n, true).is_err());
        }
        assert_eq!(resumes.get(), 2);
    }

    #[test]
    fn compatibility_check_blocks_incompatible_server_without_restart_loop() {
        let manifest = UpdateManifest {
            version: "3.9.1".into(),
            arch: EXPECTED_ARCH.into(),
            min_server_version: "3.9.0".into(),
            pub_date: None,
            notes: "改进稳定性".into(),
            package: UpdatePackage {
                filename: "ShanghengSI-3.9.1-x64-setup.exe".into(),
                url: "/downloads/desktop/ShanghengSI-3.9.1-x64-setup.exe".into(),
                size: 2048,
                sha256: "b".repeat(64),
                signature: "c2ln".into(),
            },
        };

        // 服务端 3.8.0 < 要求 3.9.0 -> 返回 Incompatible
        let old_server = ServerVersionInfo {
            server_version: "3.8.0".into(),
            min_client_version: "3.8.0".into(),
            desktop_channel_path: None,
            desktop_download_prefix: None,
        };
        let res = evaluate_compatibility("3.9.0", &old_server, &manifest).unwrap();
        assert_eq!(res.status, UpdateCheckStatus::Incompatible);
        assert!(res.message.contains("公司服务器"));

        // 服务端 3.9.2 与客户端 3.9.0 -> Available
        let ok_server = ServerVersionInfo {
            server_version: "3.9.2".into(),
            min_client_version: "3.9.0".into(),
            desktop_channel_path: None,
            desktop_download_prefix: None,
        };
        let res2 = evaluate_compatibility("3.9.0", &ok_server, &manifest).unwrap();
        assert_eq!(res2.status, UpdateCheckStatus::Available);
        assert_eq!(res2.latest_version.as_deref(), Some("3.9.1"));

        // 已是 3.9.1 -> UpToDate（不重复安装）
        let res3 = evaluate_compatibility("3.9.1", &ok_server, &manifest).unwrap();
        assert_eq!(res3.status, UpdateCheckStatus::UpToDate);

        let mut plan = VerifiedUpdatePlan { server: ok_server, manifest: manifest.clone() };
        let (notice, target) = inspect_channel("3.9.1", Ok(Some(plan.clone())), || Some("3.9.5".into()));
        assert_eq!(notice.status, UpdateCheckStatus::Unconfigured);
        assert!(target.is_none());
        let (_, signed) = inspect_channel("3.9.0", Ok(Some(plan.clone())), || panic!("签名通道优先"));
        let accepted = signed.unwrap();
        assert!(recheck_target("3.9.0", &accepted, &plan).is_ok());
        plan.server.server_version = "dev".into();
        assert!(recheck_target("3.9.0", &accepted, &plan).is_err());
        plan.server.server_version = "3.9.2".into();
        plan.manifest.package.sha256 = "c".repeat(64);
        assert!(recheck_target("3.9.0", &accepted, &plan).is_err());
        assert!(validate_manifest(&accepted).is_ok());
        plan.manifest.version = "3.9.2".into();
        assert!(validate_manifest(&plan.manifest).is_err());
    }
}

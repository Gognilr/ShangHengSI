use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{fs::File, io::{Read, Result as IoResult}, path::Path, sync::Mutex};
use tauri::{AppHandle, Manager, WebviewWindow};
use tauri_plugin_dialog::DialogExt;

use crate::{config::{EffectiveConfig, EMBEDDED_UPDATER_PUBKEY_PEM}, update::{UpdateManifest, UpdatePackage}, AppState};

const MAX_INSTALLER: u64 = 256 * 1024 * 1024;

#[derive(Serialize, Clone)]
pub struct Artifact {
    filename: String,
    version: String,
    size: u64,
    sha256: String,
}

struct LocalFile {
    artifact: Artifact,
    path: std::path::PathBuf,
    origin: String,
}

#[derive(Default)]
pub struct Selection(Mutex<Option<LocalFile>>);

#[derive(Deserialize)]
struct Plan {
    version: String,
    min_server_version: String,
    notes: String,
    sha256: String,
    size: u64,
}

fn effective(app: &AppHandle) -> Result<EffectiveConfig, String> {
    app.state::<AppState>().effective.read().ok().and_then(|cfg| cfg.clone())
        .ok_or_else(|| "尚未配置公司服务器地址".into())
}

fn read_bounded(path: &Path, limit: u64) -> IoResult<Vec<u8>> {
    let file = File::open(path)?;
    if !file.metadata()?.is_file() {
        return Err(std::io::ErrorKind::InvalidInput.into());
    }
    let mut body = Vec::new();
    file.take(limit + 1).read_to_end(&mut body)?;
    if body.len() as u64 > limit {
        return Err(std::io::ErrorKind::InvalidData.into());
    }
    Ok(body)
}

#[cfg(windows)]
fn installer_version(path: &Path) -> Result<String, String> {
    use std::os::windows::ffi::OsStrExt;
    use windows::{core::{w, PCWSTR}, Win32::Storage::FileSystem::*};
    let path: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let invalid = || "无法读取 Windows 安装程序的版本信息".to_string();
    let size = unsafe { GetFileVersionInfoSizeW(PCWSTR(path.as_ptr()), None) };
    if size == 0 || size > 1024 * 1024 { return Err(invalid()); }
    let mut info = vec![0u8; size as usize];
    unsafe { GetFileVersionInfoW(PCWSTR(path.as_ptr()), None, size, info.as_mut_ptr().cast()) }.map_err(|_| invalid())?;
    let (mut section, mut len) = (std::ptr::null_mut(), 0);
    if !unsafe { VerQueryValueW(info.as_ptr().cast(), w!("\\"), &mut section, &mut len) }.as_bool()
        || section.is_null() || (len as usize) < std::mem::size_of::<VS_FIXEDFILEINFO>() {
        return Err(invalid());
    }
    let data = unsafe { std::ptr::read_unaligned(section.cast::<VS_FIXEDFILEINFO>()) };
    if data.dwSignature != 0xFEEF04BD { return Err(invalid()); }
    Ok(format!("{}.{}.{}", data.dwFileVersionMS >> 16, data.dwFileVersionMS & 0xffff, data.dwFileVersionLS >> 16))
}

#[cfg(not(windows))]
fn installer_version(_: &Path) -> Result<String, String> {
    Err("仅管理员 Windows 客户端可以读取安装包版本".into())
}

#[tauri::command]
pub async fn desktop_release_pick(app: AppHandle) -> Result<Option<Artifact>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let cfg = effective(&app)?;
        let selection = app.state::<Selection>();
        *selection.0.lock().map_err(|_| "无法读取发布选择")? = None;
        let Some(file) = app.dialog().file().add_filter("Windows 安装包", &["exe"]).blocking_pick_file() else {
            return Ok(None);
        };
        let path = file.into_path().map_err(|_| "请选择本机安装包")?;
        let filename = path.file_name().and_then(|p| p.to_str()).ok_or("安装包文件名无法读取")?.to_owned();
        let bytes = read_bounded(&path, MAX_INSTALLER).map_err(|_| "安装包无法读取或超过 256 MiB")?;
        if !bytes.starts_with(b"MZ") { return Err("请选择 Windows EXE 安装包".into()); }
        let version = installer_version(&path)?;
        let artifact = Artifact { filename, version, size: bytes.len() as u64, sha256: hex::encode(Sha256::digest(&bytes)) };
        *selection.0.lock().map_err(|_| "无法保存发布选择")? = Some(LocalFile { artifact: artifact.clone(), path, origin: cfg.origin });
        Ok(Some(artifact))
    }).await.map_err(|_| "安装包读取任务异常".to_string())?
}

#[tauri::command]
pub async fn desktop_release_publish(app: AppHandle, ticket: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let cfg = effective(&app)?;
        let selection = app.state::<Selection>();
        let selected = selection.0.lock().map_err(|_| "无法读取发布选择")?.take().ok_or("请重新选择安装包")?;
        if selected.origin != cfg.origin { return Err("服务器已切换，请重新选择安装包".into()); }
        let (status, response) = crate::session::publication_request(&cfg, &ticket, None)?;
        if status != 200 { return Err("本次发布授权已失效，请重新确认".into()); }
        let plan: Plan = serde_json::from_slice(&response).map_err(|_| "发布内容无法核对")?;
        let body = read_bounded(&selected.path, MAX_INSTALLER).map_err(|_| "安装包无法读取")?;
        let hash = hex::encode(Sha256::digest(&body));
        if plan.version != selected.artifact.version || plan.version != installer_version(&selected.path)?
            || plan.sha256 != selected.artifact.sha256 || plan.size != selected.artifact.size
            || plan.sha256 != hash || plan.size != body.len() as u64 {
            return Err("安装包自选择以来已变化，请重新确认".into());
        }
        let filename = format!("ShanghengSI-{}-x64-setup.exe", plan.version);
        let signature = signing::sign(&cfg.origin, &body)?;
        let manifest = UpdateManifest {
            version: plan.version, min_server_version: plan.min_server_version,
            arch: crate::update::EXPECTED_ARCH.into(), notes: plan.notes, pub_date: None,
            package: UpdatePackage {
                url: format!("/downloads/desktop/{filename}"), filename, size: plan.size,
                sha256: hash, signature,
            },
        };
        let manifest = serde_json::to_vec(&manifest).map_err(|_| "无法生成更新清单")?;
        let signature = signing::sign(&cfg.origin, &manifest)?;
        let (status, _) = crate::session::publication_request(&cfg, &ticket, Some((&body, &BASE64.encode(&manifest), &signature)))?;
        if status != 201 { return Err("服务器未确认发布，请在发布页刷新版本后核对".into()); }
        Ok(())
    }).await.map_err(|_| "发布任务异常，请先核对当前版本".to_string())?
}

#[tauri::command]
pub async fn settings_import_release_key(window: WebviewWindow, app: AppHandle, pem: String, mut password: String) -> Result<(), String> {
    if window.label() != "server-settings" { return Err("请在本机服务器设置中导入签名密钥".into()); }
    tauri::async_runtime::spawn_blocking(move || {
        let result = effective(&app).and_then(|cfg| signing::import(&cfg.origin, &pem, &password));
        unsafe { password.as_bytes_mut().fill(0); }
        result
    }).await.map_err(|_| "密钥导入任务异常".to_string())?
}

#[cfg(windows)]
mod signing {
    use super::*;
    use windows::{core::PCWSTR, Win32::Security::Cryptography::*};

    struct Handle(NCRYPT_HANDLE);
    impl Drop for Handle {
        fn drop(&mut self) { unsafe { let _ = NCryptFreeObject(self.0); } }
    }

    fn provider() -> Result<Handle, String> {
        let mut provider = NCRYPT_PROV_HANDLE::default();
        unsafe { NCryptOpenStorageProvider(&mut provider, MS_KEY_STORAGE_PROVIDER, 0) }
            .map_err(|_| "无法打开 Windows 密钥存储".to_string())?;
        Ok(Handle(NCRYPT_HANDLE(provider.0)))
    }

    fn key_name(origin: &str) -> Vec<u16> {
        let digest = hex::encode(Sha256::digest(origin.as_bytes()));
        format!("ShangHengSI.WindowsRelease.{digest}").encode_utf16().chain([0]).collect()
    }

    fn sign_handle(key: NCRYPT_KEY_HANDLE, bytes: &[u8]) -> Result<String, String> {
        let digest: [u8; 32] = Sha256::digest(bytes).into();
        let mut signature = [0u8; 64];
        let mut size = 0;
        unsafe { NCryptSignHash(key, None, &digest, Some(&mut signature), &mut size, NCRYPT_FLAGS(0)) }
            .map_err(|_| "Windows 更新密钥无法签名".to_string())?;
        if size != 64 { return Err("只支持 ECDSA P-256 更新签名".into()); }
        let signature = BASE64.encode(signature);
        crate::update::verify_ecdsa_p256_digest(EMBEDDED_UPDATER_PUBKEY_PEM, &digest, &signature)?;
        Ok(signature)
    }

    fn import_key(provider: &Handle, blob: &[u8], password: &mut [u16], name: Option<&mut [u16]>) -> Result<Handle, String> {
        let mut buffers = vec![BCryptBuffer {
            cbBuffer: std::mem::size_of_val(password) as u32, BufferType: NCRYPTBUFFER_PKCS_SECRET,
            pvBuffer: password.as_mut_ptr().cast(),
        }];
        if let Some(name) = name {
            buffers.push(BCryptBuffer { cbBuffer: std::mem::size_of_val(name) as u32,
                BufferType: NCRYPTBUFFER_PKCS_KEY_NAME, pvBuffer: name.as_mut_ptr().cast() });
        }
        let desc = BCryptBufferDesc { ulVersion: 0, cBuffers: buffers.len() as u32, pBuffers: buffers.as_mut_ptr() };
        let mut key = NCRYPT_KEY_HANDLE::default();
        unsafe { NCryptImportKey(NCRYPT_PROV_HANDLE(provider.0.0), None, NCRYPT_PKCS8_PRIVATE_KEY_BLOB,
            Some(&desc), &mut key, blob, NCRYPT_FLAGS(0)) }
            .map_err(|_| "无法导入加密密钥，请核对文件和口令，已登记的密钥不会被覆盖".to_string())?;
        Ok(Handle(NCRYPT_HANDLE(key.0)))
    }

    pub fn import(origin: &str, pem: &str, password: &str) -> Result<(), String> {
        if pem.len() > 16384 || password.is_empty() || password.len() > 512 || password.contains('\0') {
            return Err("加密私钥或口令格式无效".into());
        }
        let body = pem.trim().strip_prefix("-----BEGIN ENCRYPTED PRIVATE KEY-----")
            .and_then(|s| s.strip_suffix("-----END ENCRYPTED PRIVATE KEY-----"))
            .ok_or("请选择加密的 PKCS#8 私钥 PEM 文件")?;
        let blob = BASE64.decode(body.split_whitespace().collect::<String>()).map_err(|_| "私钥 PEM 编码无效")?;
        let provider = provider()?;
        let mut secret: Vec<u16> = password.encode_utf16().chain([0]).collect();
        let result = (|| {
            let key = import_key(&provider, &blob, &mut secret, None)?;
            sign_handle(NCRYPT_KEY_HANDLE(key.0.0), b"ShangHengSI Windows Release Key")?;
            if sign(origin, b"ShangHengSI Windows Release Key").is_ok() { return Ok(()); }
            let stored = import_key(&provider, &blob, &mut secret, Some(&mut key_name(origin)))?;
            sign_handle(NCRYPT_KEY_HANDLE(stored.0.0), b"ShangHengSI Windows Release Key")?;
            Ok(())
        })();
        secret.fill(0);
        result
    }

    pub fn sign(origin: &str, bytes: &[u8]) -> Result<String, String> {
        let provider = provider()?;
        let mut key = NCRYPT_KEY_HANDLE::default();
        let name = key_name(origin);
        unsafe { NCryptOpenKey(NCRYPT_PROV_HANDLE(provider.0.0), &mut key, PCWSTR(name.as_ptr()), CERT_KEY_SPEC(0), NCRYPT_FLAGS(0)) }
            .map_err(|_| "请先在管理员 Windows 电脑的服务器设置中导入更新签名密钥".to_string())?;
        let key = Handle(NCRYPT_HANDLE(key.0));
        sign_handle(NCRYPT_KEY_HANDLE(key.0.0), bytes)
    }

    #[test]
    #[ignore = "需要使用独立生成的加密测试私钥和内置测试公钥"]
    fn encrypted_fixture_is_reopenable_by_name() {
        let fixture = std::env::var("SHANGHENG_TEST_ENCRYPTED_KEY").unwrap();
        let shell = std::process::id();
        let origin = format!("https://publication-fixture-{shell}.invalid");
        let pem = std::fs::read_to_string(fixture).unwrap();
        assert!(import(&origin, &pem, "wrong-test-passphrase").is_err());
        import(&origin, &pem, "fixture-only-2026").unwrap();
        let signed = sign(&origin, b"fixture signature after reopening the provider");
        let provider = provider().unwrap();
        let name = key_name(&origin);
        let mut key = NCRYPT_KEY_HANDLE::default();
        unsafe {
            NCryptOpenKey(NCRYPT_PROV_HANDLE(provider.0.0), &mut key, PCWSTR(name.as_ptr()),
                CERT_KEY_SPEC(0), NCRYPT_FLAGS(0)).unwrap();
            NCryptDeleteKey(key, 0).unwrap();
        }
        assert!(signed.is_ok());
    }
}

#[cfg(not(windows))]
mod signing {
    pub fn import(_: &str, _: &str, _: &str) -> Result<(), String> { Err("仅支持在 Windows 导入更新密钥".into()) }
    pub fn sign(_: &str, _: &[u8]) -> Result<String, String> { Err("仅支持在 Windows 签发更新".into()) }
}

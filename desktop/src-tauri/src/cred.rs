//! 设备凭据安全存储模块（V39Q-03 / V39Q-15）：
//! - 使用 Windows 当前用户级 DPAPI (`CryptProtectData` / `CryptUnprotectData`) 加密设备令牌，
//!   写入 Windows Credential Manager (`CredWriteW` / `CredReadW` / `CredDeleteW`)；
//! - 按服务器 origin 隔离凭据目标名，切换服务器绝不串用凭据；
//! - 设备令牌绝不写入普通配置文件、日志或暴露给 JS。

use sha2::{Digest, Sha256};

/// 按锁定服务器 origin 生成唯一且隔离的 Windows Credential Manager 目标名。
pub fn target_name_for_origin(origin: &str) -> String {
    let mut h = Sha256::new();
    h.update(origin.trim().to_ascii_lowercase().as_bytes());
    let digest = hex::encode(h.finalize());
    format!("ShangHengSI:device:{}", &digest[..16])
}

#[cfg(windows)]
pub(crate) fn dpapi_protect(plain: &[u8]) -> Result<Vec<u8>, String> {
    use std::ptr;
    use windows::Win32::Foundation::LocalFree;
    use windows::Win32::Foundation::HLOCAL;
    use windows::Win32::Security::Cryptography::{
        CryptProtectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    let input = CRYPT_INTEGER_BLOB {
        cbData: plain.len() as u32,
        pbData: plain.as_ptr() as *mut u8,
    };
    let mut output = CRYPT_INTEGER_BLOB::default();
    unsafe {
        CryptProtectData(
            &input,
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        )
        .map_err(|e| format!("DPAPI 加密设备令牌失败: {e}"))?;
        let slice = std::slice::from_raw_parts(output.pbData, output.cbData as usize);
        let result = slice.to_vec();
        if !output.pbData.is_null() {
            let _ = LocalFree(Some(HLOCAL(output.pbData as *mut _)));
        }
        let _ = ptr::null::<u8>();
        Ok(result)
    }
}

#[cfg(windows)]
pub(crate) fn dpapi_unprotect(cipher: &[u8]) -> Result<Vec<u8>, String> {
    use windows::Win32::Foundation::LocalFree;
    use windows::Win32::Foundation::HLOCAL;
    use windows::Win32::Security::Cryptography::{
        CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    let input = CRYPT_INTEGER_BLOB {
        cbData: cipher.len() as u32,
        pbData: cipher.as_ptr() as *mut u8,
    };
    let mut output = CRYPT_INTEGER_BLOB::default();
    unsafe {
        CryptUnprotectData(
            &input,
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        )
        .map_err(|e| format!("DPAPI 解密设备令牌失败: {e}"))?;
        let slice = std::slice::from_raw_parts(output.pbData, output.cbData as usize);
        let result = slice.to_vec();
        if !output.pbData.is_null() {
            let _ = LocalFree(Some(HLOCAL(output.pbData as *mut _)));
        }
        Ok(result)
    }
}

#[cfg(windows)]
pub fn save_device_token(origin: &str, token: &str) -> Result<(), String> {
    save_device_token_with_preference(origin, token, true)
}

#[cfg(windows)]
struct CurrentLogin {
    origin: String,
    keep_login: bool,
    token: Option<String>,
}

#[cfg(windows)]
static CURRENT_LOGIN: std::sync::Mutex<Option<CurrentLogin>> = std::sync::Mutex::new(None);

#[cfg(windows)]
pub fn keeps_login(origin: &str) -> bool {
    CURRENT_LOGIN.lock().ok().and_then(|entry| entry.as_ref()
        .filter(|login| login.origin == origin).map(|login| login.keep_login)).unwrap_or(true)
}

#[cfg(windows)]
pub fn save_device_token_with_preference(origin: &str, token: &str, keep_login: bool) -> Result<(), String> {
    use windows::core::PWSTR;
    use windows::Win32::Security::Credentials::{
        CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
    };

    let mut session = CURRENT_LOGIN.lock().map_err(|_| "无法访问本次设备会话")?;
    if !keep_login {
        delete_persistent_device_token(origin);
        *session = Some(CurrentLogin { origin: origin.into(), keep_login, token: Some(token.into()) });
        return Ok(());
    }
    let encrypted = dpapi_protect(token.as_bytes())?;
    let mut target_w: Vec<u16> = target_name_for_origin(origin)
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let mut user_w: Vec<u16> = "ShangHengSI"
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();

    let mut blob = encrypted;
    let cred = CREDENTIALW {
        Flags: windows::Win32::Security::Credentials::CRED_FLAGS(0),
        Type: CRED_TYPE_GENERIC,
        TargetName: PWSTR(target_w.as_mut_ptr()),
        Comment: PWSTR::null(),
        LastWritten: Default::default(),
        CredentialBlobSize: blob.len() as u32,
        CredentialBlob: blob.as_mut_ptr(),
        Persist: CRED_PERSIST_LOCAL_MACHINE,
        AttributeCount: 0,
        Attributes: std::ptr::null_mut(),
        TargetAlias: PWSTR::null(),
        UserName: PWSTR(user_w.as_mut_ptr()),
    };

    unsafe {
        CredWriteW(&cred, 0).map_err(|e| format!("写入 Windows 凭据管理器失败: {e}"))?;
    }
    *session = None;
    Ok(())
}

#[cfg(windows)]
pub fn load_device_token(origin: &str) -> Result<Option<String>, String> {
    use std::ptr;
    use windows::core::PCWSTR;
    use windows::Win32::Security::Credentials::{
        CredFree, CredReadW, CREDENTIALW, CRED_TYPE_GENERIC,
    };

    if let Some(login) = CURRENT_LOGIN.lock().map_err(|_| "无法访问本次设备会话")?
        .as_ref().filter(|login| login.origin == origin && !login.keep_login) {
        return Ok(login.token.clone());
    }
    let target_w: Vec<u16> = target_name_for_origin(origin)
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let mut cred_ptr: *mut CREDENTIALW = ptr::null_mut();
    unsafe {
        if CredReadW(PCWSTR(target_w.as_ptr()), CRED_TYPE_GENERIC, Some(0), &mut cred_ptr).is_err() {
            return Ok(None);
        }
        if cred_ptr.is_null() {
            return Ok(None);
        }
        let cred = &*cred_ptr;
        let cipher = if cred.CredentialBlob.is_null() || cred.CredentialBlobSize == 0 {
            Vec::new()
        } else {
            std::slice::from_raw_parts(cred.CredentialBlob, cred.CredentialBlobSize as usize).to_vec()
        };
        CredFree(cred_ptr as *const _);
        if cipher.is_empty() {
            return Ok(None);
        }
        let plain = dpapi_unprotect(&cipher)?;
        let token = String::from_utf8(plain).map_err(|_| "设备令牌解码失败".to_string())?;
        Ok(Some(token))
    }
}

#[cfg(windows)]
pub fn delete_device_token(origin: &str) {
    reset_device_token(origin, None);
}

#[cfg(windows)]
pub fn reset_device_token(origin: &str, keep_login: Option<bool>) {
    if let Ok(mut entry) = CURRENT_LOGIN.lock() {
        if keep_login.is_some() || entry.as_ref().is_some_and(|login| login.origin == origin) {
            *entry = keep_login.map(|keep_login| CurrentLogin { origin: origin.into(), keep_login, token: None });
        }
        delete_persistent_device_token(origin);
    }
}

#[cfg(windows)]
fn delete_persistent_device_token(origin: &str) {
    use windows::core::PCWSTR;
    use windows::Win32::Security::Credentials::{CredDeleteW, CRED_TYPE_GENERIC};

    let target_w: Vec<u16> = target_name_for_origin(origin)
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    unsafe {
        let _ = CredDeleteW(PCWSTR(target_w.as_ptr()), CRED_TYPE_GENERIC, Some(0));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn target_name_is_isolated_per_origin() {
        let a = target_name_for_origin("https://192.0.2.10");
        let b = target_name_for_origin("https://192.0.2.11");
        assert_ne!(a, b);
        assert!(a.starts_with("ShangHengSI:device:"));
    }

    #[cfg(windows)]
    #[test]
    fn dpapi_roundtrip_encrypts_and_decrypts_token() {
        let sample = "fake-device-token-v39-a-01";
        let cipher = dpapi_protect(sample.as_bytes()).expect("dpapi protect");
        assert_ne!(cipher, sample.as_bytes());
        let plain = dpapi_unprotect(&cipher).expect("dpapi unprotect");
        assert_eq!(plain, sample.as_bytes());
    }
}

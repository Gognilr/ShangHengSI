//! Rust 后台持久设备会话客户端（V39Q-03 / V39Q-14 / V39Q-15）：
//! - 使用 Windows 原生 WinHTTP 发起到单一锁定商衡 HTTPS 来源的请求，禁止重定向；
//! - 在 `WINHTTP_CALLBACK_STATUS_SENDING_REQUEST` 阶段（TLS 握手刚完成、HTTP 请求头/体尚未发送前）
//!   提取服务器证书链并调用与 WebView2 一致的 `cert::verify_server_cert_chain`（`hExclusiveRoot` + `CERT_CHAIN_POLICY_SSL`）
//!   进行严格验签；验签不通过立即中止连接，绝不向未验证服务器发送设备令牌。

use crate::cert;
use crate::config::EffectiveConfig;
use crate::cred;
use serde::{Deserialize, Serialize};

pub const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Serialize)]
struct BindReq<'a> {
    bind_code: &'a str,
    device_name: &'a str,
    client_version: &'a str,
}

#[derive(Debug, Deserialize)]
struct BindResp {
    device_token: String,
}

#[derive(Debug, Deserialize)]
struct ResumeTicketResp {
    ticket: String,
}

/// 读取当前 Windows 计算机名作为设备展示名（不含敏感个人数据）。
pub fn local_device_name() -> String {
    #[cfg(windows)]
    {
        use windows::core::PWSTR;
        use windows::Win32::System::SystemInformation::{ComputerNameDnsHostname, GetComputerNameExW};
        let mut size = 0u32;
        unsafe {
            let _ = GetComputerNameExW(ComputerNameDnsHostname, None, &mut size);
            if size > 1 && size < 256 {
                let mut buf = vec![0u16; size as usize];
                if GetComputerNameExW(
                    ComputerNameDnsHostname,
                    Some(PWSTR(buf.as_mut_ptr())),
                    &mut size,
                )
                .is_ok()
                {
                    let name = String::from_utf16_lossy(&buf[..size as usize]);
                    if !name.trim().is_empty() {
                        return name.trim().to_string();
                    }
                }
            }
        }
    }
    "Windows 设备".into()
}

/// 用 WebView2 传入的 60 秒一次性 bind_code 向服务端换取高熵 device_token，
/// 并直接写入 Windows DPAPI + Credential Manager（令牌全程不经过 JS）。
pub fn bind_device(cfg: &EffectiveConfig, bind_code: &str) -> Result<bool, String> {
    let device_name = local_device_name();
    let payload = serde_json::to_string(&BindReq {
        bind_code,
        device_name: &device_name,
        client_version: APP_VERSION,
    })
    .map_err(|e| format!("序列化绑定请求失败: {e}"))?;

    let (status, body) = https_post_json(cfg, "/api/v1/auth/device/bind", Some(&payload), None)?;
    if status != 200 {
        return Err(format!("设备绑定失败（HTTP {status}）"));
    }
    let parsed: BindResp =
        serde_json::from_slice(&body).map_err(|e| format!("解析设备绑定响应失败: {e}"))?;
    cred::save_device_token(&cfg.origin, &parsed.device_token)?;
    Ok(true)
}

/// 凭本地 DPAPI 保存的 device_token 向服务端换取 60 秒单次有效 resume-ticket。
/// 若设备令牌不存在或已被服务端吊销（401），返回 `Ok(None)` 并自动清理本地失效凭据。
pub fn request_resume_ticket(cfg: &EffectiveConfig) -> Result<Option<String>, String> {
    let Some(token) = cred::load_device_token(&cfg.origin)? else {
        return Ok(None);
    };
    let (status, body) = https_post_json(cfg, "/api/v1/auth/device/resume-ticket", None, Some(&token))?;
    if status == 401 {
        cred::delete_device_token(&cfg.origin);
        return Ok(None);
    }
    if status != 200 {
        return Err(format!("获取恢复票据失败（HTTP {status}）"));
    }
    let parsed: ResumeTicketResp =
        serde_json::from_slice(&body).map_err(|e| format!("解析恢复票据失败: {e}"))?;
    Ok(Some(parsed.ticket))
}

/// 向服务端发送桌面端退出请求（同步吊销两侧会话），无论网络是否成功都清除本机 DPAPI 凭据。
pub fn logout_device(cfg: &EffectiveConfig) {
    if let Ok(Some(token)) = cred::load_device_token(&cfg.origin) {
        let _ = https_post_json(cfg, "/api/v1/auth/device/logout", None, Some(&token));
    }
    cred::delete_device_token(&cfg.origin);
}

#[cfg(windows)]
fn https_post_json(
    cfg: &EffectiveConfig,
    path: &str,
    json_body: Option<&str>,
    bearer_token: Option<&str>,
) -> Result<(u16, Vec<u8>), String> {
    use std::ffi::c_void;
    use std::ptr;
    use std::sync::atomic::{AtomicBool, Ordering};
    use windows::core::PCWSTR;
    use windows::Win32::Networking::WinHttp::{
        WinHttpAddRequestHeaders, WinHttpCloseHandle, WinHttpConnect, WinHttpOpen,
        WinHttpOpenRequest, WinHttpQueryDataAvailable, WinHttpQueryHeaders, WinHttpQueryOption,
        WinHttpReadData, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetOption,
        WinHttpSetStatusCallback, SECURITY_FLAG_IGNORE_CERT_CN_INVALID,
        SECURITY_FLAG_IGNORE_CERT_DATE_INVALID, SECURITY_FLAG_IGNORE_UNKNOWN_CA,
        WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_ADDREQ_FLAG_ADD,
        WINHTTP_CALLBACK_STATUS_SENDING_REQUEST, WINHTTP_FLAG_SECURE, WINHTTP_OPTION_CONTEXT_VALUE,
        WINHTTP_OPTION_REDIRECT_POLICY, WINHTTP_OPTION_REDIRECT_POLICY_NEVER,
        WINHTTP_OPTION_SECURITY_FLAGS, WINHTTP_OPTION_SERVER_CERT_CONTEXT,
        WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_QUERY_STATUS_CODE,
    };
    use windows::Win32::Security::Cryptography::{
        CertEnumCertificatesInStore, CertFreeCertificateContext, CERT_CONTEXT,
    };

    struct VerifyCtx {
        expected_host: String,
        trusted_roots: Vec<Vec<u8>>,
        rejected: AtomicBool,
    }

    unsafe extern "system" fn cert_callback(
        hrequest: *mut c_void,
        context: usize,
        status: u32,
        _status_info: *mut c_void,
        _status_info_len: u32,
    ) {
        if status != WINHTTP_CALLBACK_STATUS_SENDING_REQUEST || context == 0 {
            return;
        }
        let vctx = &*(context as *const VerifyCtx);
        let mut cert_ptr: *const CERT_CONTEXT = ptr::null();
        let mut cert_len = std::mem::size_of::<*const CERT_CONTEXT>() as u32;
        let ok = WinHttpQueryOption(
            hrequest,
            WINHTTP_OPTION_SERVER_CERT_CONTEXT,
            Some((&mut cert_ptr as *mut *const CERT_CONTEXT) as *mut c_void),
            &mut cert_len,
        );
        if ok.is_err() || cert_ptr.is_null() {
            vctx.rejected.store(true, Ordering::SeqCst);
            let _ = WinHttpCloseHandle(hrequest);
            return;
        }
        let cert_ref = &*cert_ptr;
        let leaf_der =
            std::slice::from_raw_parts(cert_ref.pbCertEncoded, cert_ref.cbCertEncoded as usize)
                .to_vec();
        let mut intermediates = Vec::new();
        if !cert_ref.hCertStore.is_invalid() {
            let mut prev: *const CERT_CONTEXT = ptr::null();
            loop {
                let next = CertEnumCertificatesInStore(cert_ref.hCertStore, Some(prev));
                if next.is_null() {
                    break;
                }
                let item = &*next;
                let der =
                    std::slice::from_raw_parts(item.pbCertEncoded, item.cbCertEncoded as usize);
                if der != leaf_der.as_slice() {
                    intermediates.push(der.to_vec());
                }
                prev = next;
            }
        }
        let _ = CertFreeCertificateContext(Some(cert_ptr));

        if cert::verify_server_cert_chain(
            &leaf_der,
            &intermediates,
            &vctx.trusted_roots,
            &vctx.expected_host,
        )
        .is_err()
        {
            vctx.rejected.store(true, Ordering::SeqCst);
            let _ = WinHttpCloseHandle(hrequest);
        }
    }

    let trusted_roots = if cfg.ca_pem.trim().is_empty() {
        Vec::new()
    } else {
        cert::parse_pem_certs(&cfg.ca_pem)?
    };

    let ua: Vec<u16> = format!("ShangHengSI-Desktop/{APP_VERSION}")
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let host_w: Vec<u16> = cfg
        .host
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let method_w: Vec<u16> = "POST\0".encode_utf16().collect();
    let path_w: Vec<u16> = path.encode_utf16().chain(std::iter::once(0)).collect();

    unsafe {
        let session = WinHttpOpen(
            PCWSTR(ua.as_ptr()),
            WINHTTP_ACCESS_TYPE_NO_PROXY,
            PCWSTR::null(),
            PCWSTR::null(),
            0,
        );
        if session.is_null() {
            return Err("初始化 WinHTTP 会话失败".into());
        }

        let connect = WinHttpConnect(session, PCWSTR(host_w.as_ptr()), cfg.port, 0);
        if connect.is_null() {
            let _ = WinHttpCloseHandle(session);
            return Err("连接商衡服务器失败".into());
        }

        let request = WinHttpOpenRequest(
            connect,
            PCWSTR(method_w.as_ptr()),
            PCWSTR(path_w.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            ptr::null(),
            WINHTTP_FLAG_SECURE,
        );
        if request.is_null() {
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("创建 HTTPS 请求失败".into());
        }

        // 严禁跨主机自动重定向
        let no_redirect = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
        let _ = WinHttpSetOption(
            Some(request),
            WINHTTP_OPTION_REDIRECT_POLICY,
            Some(&no_redirect.to_ne_bytes()),
        );

        let vctx = Box::new(VerifyCtx {
            expected_host: cfg.host.clone(),
            trusted_roots,
            rejected: AtomicBool::new(false),
        });

        // 仅当存在显式内置/导入的公开 root.crt 时，交由独占根回调严格验签
        if !vctx.trusted_roots.is_empty() {
            let sec_flags = SECURITY_FLAG_IGNORE_UNKNOWN_CA
                | SECURITY_FLAG_IGNORE_CERT_CN_INVALID
                | SECURITY_FLAG_IGNORE_CERT_DATE_INVALID;
            let _ = WinHttpSetOption(
                Some(request),
                WINHTTP_OPTION_SECURITY_FLAGS,
                Some(&sec_flags.to_ne_bytes()),
            );
            let ctx_ptr = (&*vctx as *const VerifyCtx) as usize;
            let _ = WinHttpSetOption(
                Some(request),
                WINHTTP_OPTION_CONTEXT_VALUE,
                Some(&ctx_ptr.to_ne_bytes()),
            );
            WinHttpSetStatusCallback(
                request,
                Some(cert_callback),
                WINHTTP_CALLBACK_STATUS_SENDING_REQUEST,
                0,
            );
        }

        let mut headers = String::from("Content-Type: application/json\r\n");
        if let Some(tok) = bearer_token {
            headers.push_str(&format!("Authorization: Bearer {tok}\r\n"));
        }
        let headers_w: Vec<u16> = headers.encode_utf16().collect();
        let _ = WinHttpAddRequestHeaders(request, &headers_w, WINHTTP_ADDREQ_FLAG_ADD);

        let body_bytes = json_body.unwrap_or("").as_bytes();
        let send_res = WinHttpSendRequest(
            request,
            None,
            if body_bytes.is_empty() {
                None
            } else {
                Some(body_bytes.as_ptr() as *const c_void)
            },
            body_bytes.len() as u32,
            body_bytes.len() as u32,
            0,
        );

        if vctx.rejected.load(Ordering::SeqCst) {
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("服务器证书未通过内置根证书严格校验，已中止连接".into());
        }
        if send_res.is_err() {
            let _ = WinHttpCloseHandle(request);
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("发送 HTTPS 请求失败，请检查网络连接或服务器证书".into());
        }

        if WinHttpReceiveResponse(request, ptr::null_mut()).is_err() {
            let _ = WinHttpCloseHandle(request);
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("接收服务器响应失败".into());
        }

        let mut status_code = 0u32;
        let mut status_size = std::mem::size_of::<u32>() as u32;
        let _ = WinHttpQueryHeaders(
            request,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some((&mut status_code as *mut u32) as *mut c_void),
            &mut status_size,
            ptr::null_mut(),
        );

        let mut resp_body = Vec::new();
        loop {
            let mut avail = 0u32;
            if WinHttpQueryDataAvailable(request, &mut avail).is_err() || avail == 0 {
                break;
            }
            let mut chunk = vec![0u8; avail as usize];
            let mut read = 0u32;
            if WinHttpReadData(
                request,
                chunk.as_mut_ptr() as *mut c_void,
                avail,
                &mut read,
            )
            .is_err()
                || read == 0
            {
                break;
            }
            resp_body.extend_from_slice(&chunk[..read as usize]);
        }

        let _ = WinHttpCloseHandle(request);
        let _ = WinHttpCloseHandle(connect);
        let _ = WinHttpCloseHandle(session);

        Ok((status_code as u16, resp_body))
    }
}

#[cfg(not(windows))]
fn https_post_json(
    _cfg: &EffectiveConfig,
    _path: &str,
    _json_body: Option<&str>,
    _bearer_token: Option<&str>,
) -> Result<(u16, Vec<u8>), String> {
    Err("仅支持 Windows 桌面客户端".into())
}

//! Rust 后台持久设备会话客户端（V39Q-03 / V39Q-14 / V39Q-15）：
//! - 使用 Windows 原生 WinHTTP 发起到单一锁定商衡 HTTPS 来源的请求，禁止重定向；
//! - 在 `WINHTTP_CALLBACK_STATUS_SENDING_REQUEST` 阶段（TLS 握手刚完成、HTTP 请求头/体尚未发送前）
//!   提取服务器证书链并调用`cert::verify_server_cert_chain`（`hExclusiveRoot` + `CERT_CHAIN_POLICY_SSL`）
//!   进行严格验签；验签不通过立即中止连接，绝不向未验证服务器发送设备令牌。

use crate::cert;
use crate::config::EffectiveConfig;
use crate::cred;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io::Write;
use std::path::Path;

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
pub fn bind_device(cfg: &EffectiveConfig, bind_code: &str, keep_login: bool) -> Result<bool, String> {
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
    cred::save_device_token_with_preference(&cfg.origin, &parsed.device_token, keep_login)?;
    Ok(true)
}

/// 凭本地 DPAPI 保存的 device_token 向服务端换取 60 秒单次有效 resume-ticket。
/// 无凭据时返回空值；服务端拒绝时清理凭据并把失效状态交给登录页。
pub fn request_resume_ticket(cfg: &EffectiveConfig) -> Result<Option<String>, String> {
    let Some(token) = cred::load_device_token(&cfg.origin)? else {
        return Ok(None);
    };
    let (status, body) = https_post_json(cfg, "/api/v1/auth/device/resume-ticket", None, Some(&token))?;
    if status == 401 {
        cred::delete_device_token(&cfg.origin);
        return Err("DEVICE_SESSION_EXPIRED".into());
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
    let mut out = Vec::new();
    let status = https_request_sink(
        cfg,
        "POST",
        path,
        json_body.map(str::as_bytes),
        Some("Content-Type: application/json\r\n"),
        bearer_token,
        4 * 1024 * 1024,
        &mut |chunk| {
            out.extend_from_slice(chunk);
            Ok(())
        },
    )?;
    Ok((status, out))
}

/// 通过本机受控 WinHTTP（配置企业 CA 时仅信其根） 发起同源 HTTPS GET（禁重定向、限制最大体积）。
pub fn https_get_bytes(
    cfg: &EffectiveConfig,
    path: &str,
    max_bytes: usize,
) -> Result<(u16, Vec<u8>), String> {
    let mut out = Vec::new();
    let status = https_request_sink(cfg, "GET", path, None, None, None, max_bytes, &mut |chunk| {
        out.extend_from_slice(chunk);
        Ok(())
    })?;
    Ok((status, out))
}

pub(crate) fn publication_request(
    cfg: &EffectiveConfig, ticket: &str, upload: Option<(&[u8], &str, &str)>,
) -> Result<(u16, Vec<u8>), String> {
    if ticket.is_empty() || ticket.len() > 8192 || !ticket.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_=".contains(&b)) {
        return Err("发布授权格式无效".into());
    }
    let mut out = Vec::new();
    let (method, path, body, headers) = match upload {
        None => ("GET", "/api/v1/client/windows-publication", None, None),
        Some((body, manifest, signature)) => ("POST", "/api/v1/client/windows-publication", Some(body),
            Some(format!("Content-Type: application/octet-stream\r\nX-Release-Manifest: {manifest}\r\nX-Release-Signature: {signature}\r\n"))),
    };
    let status = https_request_sink(cfg, method, path, body, headers.as_deref(), Some(ticket),
        32 * 1024, &mut |chunk| { out.extend_from_slice(chunk); Ok(()) })?;
    Ok((status, out))
}

/// 发票夹专用的固定设备端点；不暴露为 IPC，不接受业务页面提供的主机、路径或凭据。
pub(crate) enum FolderEndpoint { Context, Bind, Ingest, Ledger, Notifications, Ack }

pub(crate) fn folder_request(
    cfg: &EffectiveConfig, token: &str, endpoint: FolderEndpoint,
    body: Option<&[u8]>, binding: Option<&str>, boundary: Option<&str>,
) -> Result<(u16, Vec<u8>), String> {
    use FolderEndpoint::*;
    let (method, path) = match endpoint {
        Context => ("GET", "/api/v1/invoice-folder/device/context"),
        Bind => ("POST", "/api/v1/invoice-folder/device/bind"),
        Ingest => ("POST", "/api/v1/invoice-folder/device/ingest"),
        Ledger => ("POST", "/api/v1/invoice-folder/device/ledger"),
        Notifications => ("GET", "/api/v1/invoice-folder/device/notifications"),
        Ack => ("POST", "/api/v1/invoice-folder/device/notifications/ack"),
    };
    let mut headers = String::new();
    if let Some(id) = binding {
        if !crate::invoice_folder::uuid_text(id) { return Err("设备绑定无效".into()); }
        headers.push_str(&format!("X-Invoice-Binding: {id}\r\n"));
    }
    if let Some(b) = boundary {
        if b.is_empty() || b.len() > 68 || !b.bytes().all(|c| c.is_ascii_alphanumeric()) {
            return Err("上传分隔符无效".into());
        }
        headers.push_str(&format!("Content-Type: multipart/form-data; boundary={b}\r\n"));
    } else if body.is_some() { headers.push_str("Content-Type: application/json\r\n"); }
    let mut bytes = Vec::new();
    let status = https_request_sink(cfg, method, path, body, Some(&headers), Some(token),
        4 * 1024 * 1024, &mut |part| { bytes.extend_from_slice(part); Ok(()) })?;
    Ok((status, bytes))
}

/// 远程协助专用的固定同源设备端点（不接受业务页面传入任意路径或凭据）。
pub(crate) enum AssistEndpoint<'a> {
    Presence,
    DeviceConfirm,
    Decision(&'a str),
    Heartbeat(&'a str),
    End(&'a str),
}

pub(crate) fn assist_request(
    cfg: &EffectiveConfig,
    token: &str,
    endpoint: AssistEndpoint<'_>,
    body: Option<&[u8]>,
) -> Result<(u16, Vec<u8>), String> {
    let path = match endpoint {
        AssistEndpoint::Presence => "/api/v1/assist/presence".to_string(),
        AssistEndpoint::DeviceConfirm => "/api/v1/assist/device/confirm".to_string(),
        AssistEndpoint::Decision(id) => {
            if !crate::invoice_folder::uuid_text(id) {
                return Err("协助会话编号格式无效".into());
            }
            format!("/api/v1/assist/sessions/{id}/decision")
        }
        AssistEndpoint::Heartbeat(id) => {
            if !crate::invoice_folder::uuid_text(id) {
                return Err("协助会话编号格式无效".into());
            }
            format!("/api/v1/assist/sessions/{id}/heartbeat")
        }
        AssistEndpoint::End(id) => {
            if !crate::invoice_folder::uuid_text(id) {
                return Err("协助会话编号格式无效".into());
            }
            format!("/api/v1/assist/sessions/{id}/end")
        }
    };
    let mut bytes = Vec::new();
    let status = https_request_sink(
        cfg,
        "POST",
        &path,
        body,
        Some("Content-Type: application/json\r\n"),
        Some(token),
        2 * 1024 * 1024,
        &mut |part| {
            bytes.extend_from_slice(part);
            Ok(())
        },
    )?;
    Ok((status, bytes))
}

/// 通过本机受控 WinHTTP（配置企业 CA 时仅信其根） 流式下载同源 HTTPS 资源至本地文件，返回 `(status, bytes_written, sha256_hex)`。
pub fn https_download_to_file(
    cfg: &EffectiveConfig,
    path: &str,
    dest: &Path,
    max_bytes: usize,
) -> Result<(u16, u64, String), String> {
    if let Some(parent) = dest.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建临时下载目录失败: {e}"))?;
    }
    let mut file = std::fs::File::create(dest).map_err(|e| format!("创建临时安装包文件失败: {e}"))?;
    let mut hasher = Sha256::new();
    let mut total: u64 = 0;

    let res = https_request_sink(cfg, "GET", path, None, None, None, max_bytes, &mut |chunk| {
        file.write_all(chunk)
            .map_err(|e| format!("写入临时安装包失败: {e}"))?;
        hasher.update(chunk);
        total += chunk.len() as u64;
        Ok(())
    });

    match res {
        Ok(status) => {
            let _ = file.flush();
            drop(file);
            if status != 200 {
                let _ = std::fs::remove_file(dest);
            }
            Ok((status, total, hex::encode(hasher.finalize())))
        }
        Err(err) => {
            drop(file);
            let _ = std::fs::remove_file(dest);
            Err(err)
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn https_request_sink(
    cfg: &EffectiveConfig,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
    extra_headers: Option<&str>,
    bearer_token: Option<&str>,
    max_bytes: usize,
    on_chunk: &mut dyn FnMut(&[u8]) -> Result<(), String>,
) -> Result<u16, String> {
    let bytes = body.unwrap_or(&[]);
    let len = u32::try_from(bytes.len()).map_err(|_| "请求超过长度限制")?;
    request_reader(cfg, method, path, &mut std::io::Cursor::new(bytes), len, extra_headers, bearer_token, max_bytes, on_chunk)
}

#[cfg(windows)]
#[allow(clippy::too_many_arguments)]
fn request_reader(
    cfg: &EffectiveConfig,
    method: &str,
    path: &str,
    reader: &mut dyn std::io::Read,
    body_len: u32,
    extra_headers: Option<&str>,
    bearer_token: Option<&str>,
    max_bytes: usize,
    on_chunk: &mut dyn FnMut(&[u8]) -> Result<(), String>,
) -> Result<u16, String> {
    use std::ffi::c_void;
    use std::ptr;
    use std::sync::atomic::{AtomicBool, Ordering};
    use windows::core::PCWSTR;
    use windows::Win32::Networking::WinHttp::{
        WinHttpAddRequestHeaders, WinHttpCloseHandle, WinHttpConnect, WinHttpOpen,
        WinHttpOpenRequest, WinHttpQueryDataAvailable, WinHttpQueryHeaders, WinHttpQueryOption,
        WinHttpReadData, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetOption, WinHttpSetTimeouts, WinHttpWriteData,
        WinHttpSetStatusCallback, SECURITY_FLAG_IGNORE_UNKNOWN_CA,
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
        verified: AtomicBool,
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
        } else {
            vctx.verified.store(true, Ordering::SeqCst);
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
    let method_w: Vec<u16> = method.encode_utf16().chain(std::iter::once(0)).collect();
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

        if WinHttpSetTimeouts(session, 5000, 5000, 20000, 60000).is_err() {
            let _ = WinHttpCloseHandle(session);
            return Err("无法设置网络等待上限".into());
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
        if WinHttpSetOption(Some(request), WINHTTP_OPTION_REDIRECT_POLICY, Some(&no_redirect.to_ne_bytes())).is_err() {
            let _ = WinHttpCloseHandle(request);
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("无法锁定公司服务器来源".into());
        }

        let vctx = Box::new(VerifyCtx {
            expected_host: cfg.host.clone(),
            trusted_roots,
            verified: AtomicBool::new(false),
            rejected: AtomicBool::new(false),
        });

        // 仅当存在显式内置/导入的公开 root.crt 时，交由独占根回调严格验签
        if !vctx.trusted_roots.is_empty() {
            // 只把未经系统信任的签发根交给该请求的独占根校验；名称和有效期错误始终由系统拒绝。
            let sec_flags = SECURITY_FLAG_IGNORE_UNKNOWN_CA;
            let previous = WinHttpSetStatusCallback(request, Some(cert_callback), WINHTTP_CALLBACK_STATUS_SENDING_REQUEST, 0);
            let ctx_ptr = (&*vctx as *const VerifyCtx) as usize;
            if previous.map(|f| f as usize) == Some(usize::MAX)
                || WinHttpSetOption(Some(request), WINHTTP_OPTION_CONTEXT_VALUE, Some(&ctx_ptr.to_ne_bytes())).is_err()
                || WinHttpSetOption(Some(request), WINHTTP_OPTION_SECURITY_FLAGS, Some(&sec_flags.to_ne_bytes())).is_err() {
                let _ = WinHttpCloseHandle(request);
                let _ = WinHttpCloseHandle(connect);
                let _ = WinHttpCloseHandle(session);
                return Err("无法启用公司证书校验".into());
            }
        }

        let mut headers = String::new();
        if let Some(h) = extra_headers {
            headers.push_str(h);
        }
        if let Some(tok) = bearer_token {
            headers.push_str(&format!("Authorization: Bearer {tok}\r\n"));
        }
        if !headers.is_empty() {
            let headers_w: Vec<u16> = headers.encode_utf16().collect();
            let _ = WinHttpAddRequestHeaders(request, &headers_w, WINHTTP_ADDREQ_FLAG_ADD);
        }

        let context = (&*vctx as *const VerifyCtx) as usize;
        let send_res = WinHttpSendRequest(request, None, None, 0, body_len, context);

        if vctx.rejected.load(Ordering::SeqCst) {
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("服务器证书未通过内置根证书严格校验，已中止连接".into());
        }
        // 不能以“尚未收到拒绝”冒充“已验证”。无肯定回执时不发送任何请求正文。
        if !vctx.trusted_roots.is_empty() && !vctx.verified.load(Ordering::SeqCst) {
            let _ = WinHttpCloseHandle(request);
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("未取得公司根证书校验回执，已中止连接".into());
        }
        if send_res.is_err() {
            let _ = WinHttpCloseHandle(request);
            let _ = WinHttpCloseHandle(connect);
            let _ = WinHttpCloseHandle(session);
            return Err("发送 HTTPS 请求失败，请检查网络连接或服务器证书".into());
        }

        // TLS 与固定来源验证完成后分块发送正文，不把文件编码进 JSON/Base64。
        let mut left = body_len as usize;
        let mut buffer = [0u8; 64 * 1024];
        while left != 0 {
            let n = left.min(buffer.len());
            let chunk = &mut buffer[..n];
            let mut sent = 0;
            if reader.read_exact(chunk).is_err()
                || WinHttpWriteData(request, Some(chunk.as_ptr().cast()), n as u32, &mut sent).is_err()
                || sent as usize != n {
                let _ = WinHttpCloseHandle(request);
                let _ = WinHttpCloseHandle(connect);
                let _ = WinHttpCloseHandle(session);
                return Err("发送公司服务器数据时连接中断".into());
            }
            left -= n;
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

        let mut total_read: usize = 0;
        let mut sink_err: Option<String> = None;
        loop {
            let mut avail = 0u32;
            if WinHttpQueryDataAvailable(request, &mut avail).is_err() || avail == 0 {
                break;
            }
            let to_read = (avail as usize).min(64 * 1024);
            let mut chunk = vec![0u8; to_read];
            let mut read = 0u32;
            if WinHttpReadData(
                request,
                chunk.as_mut_ptr() as *mut c_void,
                to_read as u32,
                &mut read,
            )
            .is_err()
                || read == 0
            {
                break;
            }
            total_read = total_read.saturating_add(read as usize);
            if total_read > max_bytes {
                sink_err = Some(format!("响应体积超过安全上限（{max_bytes} 字节）"));
                break;
            }
            if let Err(e) = on_chunk(&chunk[..read as usize]) {
                sink_err = Some(e);
                break;
            }
        }

        let _ = WinHttpCloseHandle(request);
        let _ = WinHttpCloseHandle(connect);
        let _ = WinHttpCloseHandle(session);

        if let Some(err) = sink_err {
            return Err(err);
        }
        Ok(status_code as u16)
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

#[cfg(not(windows))]
#[allow(clippy::too_many_arguments)]
fn request_reader(
    _cfg: &EffectiveConfig,
    _method: &str,
    _path: &str,
    _reader: &mut dyn std::io::Read,
    _body_len: u32,
    _extra_headers: Option<&str>,
    _bearer_token: Option<&str>,
    _max_bytes: usize,
    _on_chunk: &mut dyn FnMut(&[u8]) -> Result<(), String>,
) -> Result<u16, String> {
    Err("仅支持 Windows 桌面客户端".into())
}

/// 本地原件固定协议，不向前端暴露任意 URL、请求头或设备凭据。
pub(crate) fn original_context(cfg: &EffectiveConfig, token: &str) -> Result<Vec<u8>, String> {
    let mut result = vec![];
    let status=https_request_sink(cfg, "GET", "/api/v1/local-original/device/context", None, None,
        Some(token), 16*1024, &mut |b| {result.extend_from_slice(b); Ok(())})?;
    if status!=200{return Err("需要同一账号的有效文件审查权限".into())}
    Ok(result)
}

pub(crate) fn original_stream(cfg:&EffectiveConfig, token:&str, session_id:&str, sha:&str,
    target:crate::file_binding::Target<'_>, file:&mut std::fs::File, len:u32) -> Result<(u16,Vec<u8>),String> {
    use crate::file_binding::Target;
    if !crate::invoice_folder::uuid_text(session_id)||!crate::file_binding::valid_sha(sha){return Err("原件关联参数无效".into())}
    let mut headers=format!("Content-Type: application/octet-stream\r\nX-Session-ID: {session_id}\r\nX-File-SHA256: {sha}\r\n");
    let url=match target {
        Target::New{name,previous}=>{
            let safe=crate::file_binding::header_name(name)?;
            headers.push_str(&format!("X-File-Name: {safe}\r\n"));
            if let Some(id)=previous {
                if !crate::invoice_folder::uuid_text(id){return Err("上一稿标识无效".into())}
                headers.push_str(&format!("X-Previous-File-ID: {id}\r\n"));
            }
            "/api/v1/local-original/device/upload"
        }
        Target::Existing(id)=>{
            if !crate::invoice_folder::uuid_text(id){return Err("原件标识无效".into())}
            headers.push_str(&format!("X-Task-File-ID: {id}\r\n"));
            "/api/v1/local-original/device/reassociate"
        }
    };
    let mut buf=vec![];
    let status=request_reader(cfg,"POST",url,file,len,Some(&headers),Some(token),32*1024,
        &mut |b|{buf.extend_from_slice(b);Ok(())})?;
    Ok((status,buf))
}

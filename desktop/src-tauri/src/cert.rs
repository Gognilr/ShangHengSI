//! 双策略（V39Q-14，负责人确认）：WebView2 正常使用 Windows 信任；仅为明确配置的公司 CA 补充受限信任。
//! - 使用 Windows CryptoAPI 内存独占根库（`hExclusiveRoot`）与 `CERT_CHAIN_POLICY_SSL`（`AUTHTYPE_SERVER`）
//!   完整校验证书链、有效期、SAN/主机名与服务器认证用途；
//! - 绝不修改员工电脑系统根证书库、绝不信任服务器首次返回的证书（禁 TOFU）、绝不全局忽略证书错误；
//! - Rust WinHTTP 配置企业 CA 时要求独占根。WebView2 对系统已信任的合法证书不会触发错误回调；不声称端到端固定唯一根。

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use serde::Serialize;
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CertPreview {
    pub cert_count: usize,
    pub sha256: String,
}

/// 解析一个或多个 X.509 PEM 证书块为 DER 字节序列（拒绝私钥与非法块，兼容单行或无换行 PEM）。
pub fn parse_pem_certs(pem: &str) -> Result<Vec<Vec<u8>>, String> {
    const BEGIN: &str = "-----BEGIN CERTIFICATE-----";
    const END: &str = "-----END CERTIFICATE-----";
    if pem.contains("PRIVATE KEY") {
        return Err("禁止导入私钥文件，请仅导入公开根证书（root.crt）".into());
    }
    let mut certs = Vec::new();
    let mut rest = pem;
    while let Some(start) = rest.find(BEGIN) {
        let after_begin = &rest[start + BEGIN.len()..];
        let Some(end) = after_begin.find(END) else {
            return Err("证书 PEM 格式错误".into());
        };
        let b64: String = after_begin[..end]
            .chars()
            .filter(|c| !c.is_whitespace())
            .collect();
        if b64.is_empty() {
            return Err("证书 PEM 格式错误".into());
        }
        let der = BASE64
            .decode(b64.as_bytes())
            .map_err(|_| "证书 Base64 解码失败，请检查 root.crt 是否完整".to_string())?;
        if der.len() < 32 {
            return Err("证书内容长度异常".into());
        }
        certs.push(der);
        rest = &after_begin[end + END.len()..];
    }
    if rest.contains(END) {
        return Err("证书 PEM 格式错误".into());
    }
    if certs.is_empty() {
        return Err("未在内容中找到有效的 X.509 CERTIFICATE 证书块".into());
    }
    Ok(certs)
}

/// 计算首张根证书的 SHA-256 指纹（冒号分隔大写十六进制，供管理员核验）。
pub fn format_sha256(der: &[u8]) -> String {
    let digest = Sha256::digest(der);
    digest
        .iter()
        .map(|b| format!("{b:02X}"))
        .collect::<Vec<_>>()
        .join(":")
}

pub fn inspect_pem(pem: &str) -> Result<CertPreview, String> {
    let certs = parse_pem_certs(pem)?;
    #[cfg(windows)]
    {
        // 验证每个 DER 块均可被 Windows CryptoAPI 解析为合法 X.509 证书
        for der in &certs {
            validate_der_cert_windows(der)?;
        }
    }
    Ok(CertPreview {
        cert_count: certs.len(),
        sha256: format_sha256(&certs[0]),
    })
}

#[cfg(windows)]
fn validate_der_cert_windows(der: &[u8]) -> Result<(), String> {
    use windows::Win32::Security::Cryptography::{
        CertCreateCertificateContext, CertFreeCertificateContext, X509_ASN_ENCODING,
    };
    unsafe {
        let ctx = CertCreateCertificateContext(X509_ASN_ENCODING, der);
        if ctx.is_null() {
            return Err("证书 DER 解析失败，不是合法的 X.509 证书".into());
        }
        let _ = CertFreeCertificateContext(Some(ctx));
    }
    Ok(())
}

/// 使用 Windows CryptoAPI `hExclusiveRoot` 独占根信任引擎 + `CERT_CHAIN_POLICY_SSL`
/// 严格校验证书链、有效期、SAN（`expected_host`）与 `AUTHTYPE_SERVER`。
#[cfg(windows)]
pub fn verify_server_cert_chain(
    leaf_der: &[u8],
    intermediates_der: &[Vec<u8>],
    trusted_roots_der: &[Vec<u8>],
    expected_host: &str,
) -> Result<(), u32> {
    verify_chain(leaf_der,intermediates_der,trusted_roots_der,expected_host,false)
}

#[cfg(windows)]
fn verify_chain(leaf_der:&[u8],intermediates_der:&[Vec<u8>],trusted_roots_der:&[Vec<u8>],
                expected_host:&str, supplemental:bool)->Result<(),u32>{
    use std::ffi::c_void;
    use std::ptr;
    use windows::core::PWSTR;
    use windows::Win32::Security::Cryptography::{
        CertAddEncodedCertificateToStore, CertCloseStore, CertCreateCertificateChainEngine,
        CertCreateCertificateContext, CertFreeCertificateChain, CertFreeCertificateChainEngine,
        CertFreeCertificateContext, CertGetCertificateChain, CertOpenStore,
        CertVerifyCertificateChainPolicy, AUTHTYPE_SERVER, CERT_CHAIN_ENGINE_CONFIG,
        CERT_CHAIN_PARA, CERT_CHAIN_POLICY_FLAGS, CERT_CHAIN_POLICY_PARA, CERT_CHAIN_POLICY_SSL,
        CERT_CHAIN_POLICY_STATUS, CERT_OPEN_STORE_FLAGS, CERT_STORE_ADD_ALWAYS,
        CERT_STORE_PROV_MEMORY, CERT_TRUST_IS_UNTRUSTED_ROOT, HCERTCHAINENGINE,
        PKCS_7_ASN_ENCODING, X509_ASN_ENCODING,
    };

    /// Windows `wincrypt.h` 中的 `SSL_EXTRA_CERT_CHAIN_POLICY_PARA`（`HTTPSPolicyCallbackData`）。
    #[repr(C)]
    struct SslExtraCertChainPolicyPara {
        cb_size: u32,
        dw_auth_type: u32,
        fdw_checks: u32,
        pwsz_server_name: PWSTR,
    }

    if trusted_roots_der.is_empty() || expected_host.trim().is_empty() {
        return Err(CERT_TRUST_IS_UNTRUSTED_ROOT);
    }

    let encoding = X509_ASN_ENCODING | PKCS_7_ASN_ENCODING;

    unsafe {
        // 1. 构建仅包含内置/已核验公司 root.crt 的独占根内存证书库
        let root_store = CertOpenStore(
            CERT_STORE_PROV_MEMORY,
            encoding,
            None,
            CERT_OPEN_STORE_FLAGS(0),
            None,
        )
        .map_err(|e| e.code().0 as u32)?;
        for root in trusted_roots_der {
            if CertAddEncodedCertificateToStore(
                Some(root_store),
                encoding,
                root,
                CERT_STORE_ADD_ALWAYS,
                None,
            )
            .is_err()
            {
                let _ = CertCloseStore(Some(root_store), 0);
                return Err(0x8009_2004);
            }
        }

        // 2. 构建附加中间证书内存库
        let extra_store = CertOpenStore(
            CERT_STORE_PROV_MEMORY,
            encoding,
            None,
            CERT_OPEN_STORE_FLAGS(0),
            None,
        )
        .map_err(|e| {
            let _ = CertCloseStore(Some(root_store), 0);
            e.code().0 as u32
        })?;
        for inter in intermediates_der {
            let _ = CertAddEncodedCertificateToStore(
                Some(extra_store),
                encoding,
                inter,
                CERT_STORE_ADD_ALWAYS,
                None,
            );
        }

        // 3. 创建绑定 hExclusiveRoot 的独立证书链引擎（彻底隔离系统根证书库）
        let mut engine_cfg = CERT_CHAIN_ENGINE_CONFIG {
            cbSize: std::mem::size_of::<CERT_CHAIN_ENGINE_CONFIG>() as u32,
            hExclusiveRoot: root_store,
            ..Default::default()
        };
        let mut engine = HCERTCHAINENGINE::default();
        if CertCreateCertificateChainEngine(&mut engine_cfg, &mut engine).is_err() {
            let _ = CertCloseStore(Some(extra_store), 0);
            let _ = CertCloseStore(Some(root_store), 0);
            return Err(0x800B_0109);
        }

        // 4. 创建叶证书上下文并构建完整证书链（校验签名与有效期）
        let leaf_ctx = CertCreateCertificateContext(encoding, leaf_der);
        if leaf_ctx.is_null() {
            CertFreeCertificateChainEngine(Some(engine));
            let _ = CertCloseStore(Some(extra_store), 0);
            let _ = CertCloseStore(Some(root_store), 0);
            return Err(0x8009_2004);
        }

        let chain_para = CERT_CHAIN_PARA {
            cbSize: std::mem::size_of::<CERT_CHAIN_PARA>() as u32,
            ..Default::default()
        };
        // 不为搭链联网下载证书。WebView 的 generic invalid 还可能有其他原因；
        // 必须证明系统以所提供的证书链仅报“根不受信任”，才可尝试企业根例外。
        const OFFLINE_CHAIN_FLAGS:u32=0x0000_0004 | 0x0000_0100; // CACHE_ONLY_URL_RETRIEVAL | DISABLE_AUTH_ROOT_AUTO_UPDATE
        let unknown_only=if supplemental {
            let added=trusted_roots_der.iter().all(|der| CertAddEncodedCertificateToStore(
                Some(extra_store),encoding,der,CERT_STORE_ADD_ALWAYS,None).is_ok());
            let mut system=ptr::null_mut();
            let built=added && CertGetCertificateChain(None,leaf_ctx,None,Some(extra_store),&chain_para,
                OFFLINE_CHAIN_FLAGS,None,&mut system).is_ok();
            let only=built && !system.is_null() && (*system).TrustStatus.dwErrorStatus==CERT_TRUST_IS_UNTRUSTED_ROOT;
            if !system.is_null(){CertFreeCertificateChain(system)}
            only
        }else{true};
        let mut chain_ctx = ptr::null_mut();
        let chain_ok = CertGetCertificateChain(
            Some(engine),
            leaf_ctx,
            None,
            Some(extra_store),
            &chain_para,
            OFFLINE_CHAIN_FLAGS,
            None,
            &mut chain_ctx,
        );

        let result = if unknown_only && chain_ok.is_ok() && !chain_ctx.is_null() {
            // 5. 使用 CERT_CHAIN_POLICY_SSL + AUTHTYPE_SERVER 严格校验 SAN/主机名与服务器用途
            let mut host_wide: Vec<u16> = expected_host.encode_utf16().chain(std::iter::once(0)).collect();
            let mut ssl_para = SslExtraCertChainPolicyPara {
                cb_size: std::mem::size_of::<SslExtraCertChainPolicyPara>() as u32,
                dw_auth_type: AUTHTYPE_SERVER.0,
                fdw_checks: 0,
                pwsz_server_name: PWSTR(host_wide.as_mut_ptr()),
            };
            let policy_para = CERT_CHAIN_POLICY_PARA {
                cbSize: std::mem::size_of::<CERT_CHAIN_POLICY_PARA>() as u32,
                dwFlags: CERT_CHAIN_POLICY_FLAGS(0),
                pvExtraPolicyPara: (&mut ssl_para as *mut SslExtraCertChainPolicyPara) as *mut c_void,
            };
            let mut policy_status = CERT_CHAIN_POLICY_STATUS {
                cbSize: std::mem::size_of::<CERT_CHAIN_POLICY_STATUS>() as u32,
                ..Default::default()
            };
            let verified = CertVerifyCertificateChainPolicy(
                CERT_CHAIN_POLICY_SSL,
                chain_ctx,
                &policy_para,
                &mut policy_status,
            );
            if verified.as_bool() && policy_status.dwError == 0 {
                Ok(())
            } else {
                Err(if policy_status.dwError != 0 {
                    policy_status.dwError
                } else {
                    0x800B_0109
                })
            }
        } else {
            Err(0x800B_0109)
        };

        if !chain_ctx.is_null() {
            CertFreeCertificateChain(chain_ctx);
        }
        let _ = CertFreeCertificateContext(Some(leaf_ctx));
        CertFreeCertificateChainEngine(Some(engine));
        let _ = CertCloseStore(Some(extra_store), 0);
        let _ = CertCloseStore(Some(root_store), 0);

        result
    }
}

/// 只允许初始化时的无网络空页，或安装并清理回调成功后的本公司 HTTPS。
pub fn allow_navigation(ready:bool, url:&str, origin:&str)->bool {
    !ready && url=="about:blank" || ready && crate::config::is_same_origin(url,origin)
}

/// 先在 about:blank 上挂回调，等清理旧例外的异步回执，再开始第一次 HTTPS 导航。
/// 不阻塞 STA 消息泵；调度成功不等价于校验启用，所有异步失败都保持门闩关闭。
#[cfg(windows)]
pub fn start_webview(win:&tauri::WebviewWindow,cfg:&crate::config::EffectiveConfig,
                     target:&url::Url,ready:std::sync::Arc<std::sync::atomic::AtomicBool>)->Result<(),String>{
    use std::sync::{Arc,atomic::Ordering};
    use webview2_com::{ServerCertificateErrorDetectedEventHandler,ClearServerCertificateErrorActionsCompletedHandler,take_pwstr};
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2_14, COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_ALWAYS_ALLOW as ALLOW,
        COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_CANCEL as CANCEL, COREWEBVIEW2_WEB_ERROR_STATUS_CERTIFICATE_IS_INVALID,
        COREWEBVIEW2_WEB_ERROR_STATUS_UNKNOWN,
    };
    use windows_core::{HSTRING,Interface,PWSTR};
    if !crate::config::is_same_origin(target.as_str(),&cfg.origin){return Err("拒绝连接非公司服务器".into())}
    let origin=cfg.origin.clone();let host=cfg.host.clone();
    let roots=if cfg.ca_pem.trim().is_empty(){vec![]}else{parse_pem_certs(&cfg.ca_pem)?};
    let target=target.as_str().to_owned();let failed_win=win.clone();let closed=ready.clone();
    let failed=Arc::new(move ||{
        closed.store(false,Ordering::Release);
        let _=failed_win.set_title("安全连接未建立 · 请从托盘检查公司服务器配置或 WebView2 版本");
        // 连接失败可能只剩空白页面，保留原生标题的故障提示。
        crate::chrome::set_main_caption_hidden(&failed_win, false);
    });
    let dispatch_failed=failed.clone();let close_window=win.clone();
    win.with_webview(move |platform| unsafe{
        let initialized=(||->windows_core::Result<()>{
            let core=platform.controller().CoreWebView2()?;
            let core14=core.cast::<ICoreWebView2_14>()?;
            let on_fatal=failed.clone();let enabled=ready.clone();
            let handler=ServerCertificateErrorDetectedEventHandler::create(Box::new(move |sender,args|{
                let fatal=||{
                    on_fatal();
                    if let Some(core)=sender.as_ref(){
                        let _=core.Stop();
                        if core.Navigate(&HSTRING::from("about:blank")).is_ok(){return}
                    }
                    let _=close_window.destroy();
                };
                let Some(args)=args else{fatal();return Ok(())};
                // 先明确取消。读取状态/证书、解析中间链的任一步失败均保持取消，不提供人工绕过。
                if let Err(e)=args.SetAction(CANCEL){fatal();return Err(e)}
                if !enabled.load(Ordering::Acquire){return Ok(())}
                let mut status=COREWEBVIEW2_WEB_ERROR_STATUS_UNKNOWN;
                if args.ErrorStatus(&mut status).is_err() || status!=COREWEBVIEW2_WEB_ERROR_STATUS_CERTIFICATE_IS_INVALID ||
                    roots.is_empty(){return Ok(())}
                let mut uri=PWSTR::null();
                if args.RequestUri(&mut uri).is_err()||uri.is_null(){return Ok(())}
                if !crate::config::is_same_origin(&take_pwstr(uri),&origin){return Ok(())}
                let Ok(cert)=args.ServerCertificate() else{return Ok(())};
                let mut pem=PWSTR::null();
                if cert.ToPemEncoding(&mut pem).is_err()||pem.is_null(){return Ok(())}
                let Ok(leaf)=parse_pem_certs(&take_pwstr(pem))else{return Ok(())};
                if leaf.len()!=1{return Ok(())}
                let Ok(chain)=cert.PemEncodedIssuerCertificateChain()else{return Ok(())};
                let mut count=0;
                if chain.Count(&mut count).is_err()||count>16{return Ok(())}
                let mut issuers=Vec::new();
                for i in 0..count{
                    let mut p=PWSTR::null();
                    if chain.GetValueAtIndex(i,&mut p).is_err()||p.is_null(){return Ok(())}
                    let Ok(mut certs)=parse_pem_certs(&take_pwstr(p))else{return Ok(())};
                    if certs.len()!=1{return Ok(())} issuers.append(&mut certs);
                }
                if verify_chain(&leaf[0],&issuers,&roots,&host,true).is_ok(){
                    if let Err(e)=args.SetAction(ALLOW){fatal();return Err(e)}
                }
                Ok(())
            }));
            let mut token=0;
            core14.add_ServerCertificateErrorDetected(&handler,&mut token)?;
            let after_clear=failed.clone();
            let activate=ClearServerCertificateErrorActionsCompletedHandler::create(Box::new(move |result|{
                if let Err(e)=result{after_clear();return Err(e)}
                ready.store(true,Ordering::Release);
                if let Err(e)=core.Navigate(&HSTRING::from(target.as_str())){after_clear();return Err(e)}
                Ok(())
            }));
            core14.ClearServerCertificateErrorActions(&activate)
        })();
        if initialized.is_err(){failed();}
    }).map_err(|_|{dispatch_failed();"无法初始化 WebView2 证书处理，未连接远端".to_string()})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn business_navigation_is_closed_until_handler_setup_completes(){
        let origin="https://fixture.invalid:8443";
        assert!(allow_navigation(false,"about:blank",origin));
        assert!(!allow_navigation(false,"https://fixture.invalid:8443/login",origin));
        assert!(allow_navigation(true,"https://fixture.invalid:8443/login",origin));
        for u in ["http://fixture.invalid","https://fixture.invalid","https://other.invalid:8443","file:///local"] {
            assert!(!allow_navigation(true,u,origin));
        }
    }

    #[test]
    fn parse_pem_rejects_private_key_and_invalid_input() {
        let priv_key = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----";
        assert!(parse_pem_certs(priv_key).is_err());
        assert!(parse_pem_certs("not a pem").is_err());
        assert!(parse_pem_certs("-----END CERTIFICATE-----").is_err());
    }

    #[test]
    fn parse_pem_accepts_single_line_certificate_block() {
        let payload = BASE64.encode([0x30u8; 40]);
        let single_line = format!("-----BEGIN CERTIFICATE-----{payload}-----END CERTIFICATE-----");
        let certs = parse_pem_certs(&single_line).unwrap();
        assert_eq!(certs.len(), 1);
        assert_eq!(certs[0], vec![0x30u8; 40]);
    }

    #[test]
    fn format_sha256_produces_colon_uppercase_hex() {
        let fp = format_sha256(b"shangheng-test-cert");
        assert_eq!(fp.split(':').count(), 32);
        assert!(fp.chars().all(|c| c == ':' || c.is_ascii_hexdigit()));
    }

    #[cfg(windows)]
    #[test]
    fn verify_rejects_empty_roots_and_garbage_der() {
        assert!(verify_server_cert_chain(b"garbage", &[], &[], "192.0.2.10").is_err());
        assert!(verify_server_cert_chain(b"garbage", &[], &[b"not-a-cert".to_vec()], "192.0.2.10").is_err());
    }
}

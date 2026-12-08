//! 零手动严格证书验签模块（V39Q-14 方案 1）：
//! - 使用 Windows CryptoAPI 内存独占根库（`hExclusiveRoot`）与 `CERT_CHAIN_POLICY_SSL`（`AUTHTYPE_SERVER`）
//!   完整校验证书链、有效期、SAN/主机名与服务器认证用途；
//! - 绝不修改员工电脑系统根证书库、绝不信任服务器首次返回的证书（禁 TOFU）、绝不全局忽略证书错误；
//! - WebView2 回调与 Rust WinHTTP 后台客户端共用本模块同一验签函数。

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

/// 解析一个或多个 X.509 PEM 证书块为 DER 字节序列（拒绝私钥与非法块）。
pub fn parse_pem_certs(pem: &str) -> Result<Vec<Vec<u8>>, String> {
    if pem.contains("PRIVATE KEY") {
        return Err("禁止导入私钥文件，请仅导入公开根证书（root.crt）".into());
    }
    let mut certs = Vec::new();
    let mut in_block = false;
    let mut b64 = String::new();
    for raw_line in pem.lines() {
        let line = raw_line.trim();
        if line == "-----BEGIN CERTIFICATE-----" {
            in_block = true;
            b64.clear();
            continue;
        }
        if line == "-----END CERTIFICATE-----" {
            if !in_block {
                return Err("证书 PEM 格式错误".into());
            }
            in_block = false;
            let der = BASE64
                .decode(b64.as_bytes())
                .map_err(|_| "证书 Base64 解码失败，请检查 root.crt 是否完整".to_string())?;
            if der.len() < 32 {
                return Err("证书内容长度异常".into());
            }
            certs.push(der);
            b64.clear();
            continue;
        }
        if in_block && !line.is_empty() {
            b64.push_str(line);
        }
    }
    if in_block || certs.is_empty() {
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
        let mut chain_ctx = ptr::null_mut();
        let chain_ok = CertGetCertificateChain(
            Some(engine),
            leaf_ctx,
            None,
            Some(extra_store),
            &chain_para,
            0,
            None,
            &mut chain_ctx,
        );

        let result = if chain_ok.is_ok() && !chain_ctx.is_null() {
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

/// 为 WebView2 安装 `ICoreWebView2_14::add_ServerCertificateErrorDetected` 严格验签回调。
#[cfg(windows)]
pub fn attach_webview2_cert_handler(
    webview: &tauri::Webview,
    locked_origin: String,
    expected_host: String,
    ca_pem: String,
) -> Result<(), String> {
    use std::sync::Arc;
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2_14, COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_ALWAYS_ALLOW,
        COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_CANCEL,
    };
    use webview2_com::ServerCertificateErrorDetectedEventHandler;
    use windows_core::{Interface, PWSTR};

    let trusted_roots = if ca_pem.trim().is_empty() {
        Vec::new()
    } else {
        parse_pem_certs(&ca_pem)?
    };
    let trusted_roots = Arc::new(trusted_roots);

    webview
        .with_webview(move |platform_webview| unsafe {
            let core = match platform_webview.controller().CoreWebView2() {
                Ok(c) => c,
                Err(_) => return,
            };
            let Ok(core14) = core.cast::<ICoreWebView2_14>() else {
                return;
            };
            let origin = locked_origin.clone();
            let host = expected_host.clone();
            let roots = trusted_roots.clone();

            let handler = ServerCertificateErrorDetectedEventHandler::create(Box::new(
                move |_sender, args| {
                    let Some(args) = args else {
                        return Ok(());
                    };
                    // 默认严格拒绝
                    let mut action = COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_CANCEL;

                    let mut uri_ptr = PWSTR::null();
                    if args.RequestUri(&mut uri_ptr).is_ok() && !uri_ptr.is_null() {
                        let req_uri = uri_ptr.to_string().unwrap_or_default();
                        // 1. 仅允许锁定的单一商衡 HTTPS 来源
                        if crate::config::is_same_origin(&req_uri, &origin) && !roots.is_empty() {
                            if let Ok(cert) = args.ServerCertificate() {
                                let mut leaf_pem_ptr = PWSTR::null();
                                if cert.ToPemEncoding(&mut leaf_pem_ptr).is_ok() && !leaf_pem_ptr.is_null() {
                                    let leaf_pem = leaf_pem_ptr.to_string().unwrap_or_default();
                                    if let Ok(leaf_certs) = parse_pem_certs(&leaf_pem) {
                                        if let Some(leaf_der) = leaf_certs.first() {
                                            let mut intermediates = Vec::new();
                                            if let Ok(chain) = cert.PemEncodedIssuerCertificateChain() {
                                                let mut count = 0u32;
                                                if chain.Count(&mut count).is_ok() {
                                                    for i in 0..count {
                                                        let mut item_ptr = PWSTR::null();
                                                        if chain.GetValueAtIndex(i, &mut item_ptr).is_ok()
                                                            && !item_ptr.is_null()
                                                        {
                                                            if let Ok(pem_str) = item_ptr.to_string() {
                                                                if let Ok(mut parsed) = parse_pem_certs(&pem_str) {
                                                                    intermediates.append(&mut parsed);
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                            if verify_server_cert_chain(leaf_der, &intermediates, &roots, &host).is_ok() {
                                                action = COREWEBVIEW2_SERVER_CERTIFICATE_ERROR_ACTION_ALWAYS_ALLOW;
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    let _ = args.SetAction(action);
                    Ok(())
                },
            ));

            let mut token = 0i64;
            let _ = core14.add_ServerCertificateErrorDetected(&handler, &mut token);
        })
        .map_err(|e| format!("挂载 WebView2 证书校验回调失败: {e}"))
}

/// 切换服务器或信任根变更时，调用 `ICoreWebView2_14::ClearServerCertificateErrorActions`
/// 清除旧的 `AlwaysAllow` 放行缓存（V39Q-14 约束 4）。
#[cfg(windows)]
pub fn clear_webview2_cert_cache(webview: &tauri::Webview) -> Result<(), String> {
    use webview2_com::ClearServerCertificateErrorActionsCompletedHandler;
    use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2_14;
    use windows_core::Interface;

    webview
        .with_webview(|platform_webview| unsafe {
            let Ok(core) = platform_webview.controller().CoreWebView2() else {
                return;
            };
            let Ok(core14) = core.cast::<ICoreWebView2_14>() else {
                return;
            };
            let handler = ClearServerCertificateErrorActionsCompletedHandler::create(Box::new(|_res| Ok(())));
            let _ = core14.ClearServerCertificateErrorActions(&handler);
        })
        .map_err(|e| format!("清除 WebView2 证书缓存失败: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_pem_rejects_private_key_and_invalid_input() {
        let priv_key = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----";
        assert!(parse_pem_certs(priv_key).is_err());
        assert!(parse_pem_certs("not a pem").is_err());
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

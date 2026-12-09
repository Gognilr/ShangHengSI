//! Read-only observer, built only as an explicit CI example. No command bridge, devices or production configuration.
#[cfg(not(windows))]
fn main() { panic!("Requires the isolated Windows fixture") }

#[cfg(windows)]
fn main() {
    use shangheng_si_desktop_lib::{cert, config};
    use std::{env, fs, io::Write, path::PathBuf, sync::{Arc, atomic::{AtomicBool, Ordering}}, time::Duration};
    use tauri::{WebviewUrl, WebviewWindowBuilder};
    use webview2_com::{Microsoft::Web::WebView2::Win32::{ICoreWebView2_14, COREWEBVIEW2_WEB_ERROR_STATUS}, ServerCertificateErrorDetectedEventHandler};
    use windows_core::Interface;
    assert!(env::var("SHSI_TLS_FIXTURE").as_deref()==Ok("1") && env::var("RUNNER_ENVIRONMENT").as_deref()==Ok("github-hosted") &&
            env::var("GITHUB_ACTIONS").as_deref()==Ok("true"));
    let a: Vec<_> = env::args_os().skip(1).collect();
    if a.len()==1 && a[0]=="--check-empty-default" {
        assert!(!config::has_embedded_default());
        println!("fixture-no-compiled-server");
        return;
    }
    assert_eq!(a.len(),3);
    let port: u16=a[0].to_str().unwrap().parse().unwrap();
    let temp=PathBuf::from(env::var_os("RUNNER_TEMP").unwrap()).canonicalize().unwrap();
    let dir=PathBuf::from(&a[1]).canonicalize().unwrap(); assert!(dir.starts_with(temp));
    let ca=fs::read_to_string(dir.join("company.pub.pem")).unwrap();
    let origin=format!("https://localhost:{port}");
    let cfg=config::resolve_effective_config(&config::StoredConfig{server_url:Some(origin.clone()),ca_pem:Some(ca),..Default::default()}).unwrap();
    let target=url::Url::parse(&format!("{origin}/fixture")).unwrap();
    let name=a[2].to_str().unwrap().to_string();
    assert!(["system","company","untrusted","wrong-host","expired"].contains(&name.as_str()));
    // A separate native HTTPS GET has no bearer/cookies, uses no WebView exceptions and accepts only its configured CA.
    let native=shangheng_si_desktop_lib::session::https_get_bytes(&cfg,"/native",512);
    let accepted=matches!(&native,Ok((200,b)) if b.as_slice()==b"synthetic-native-response");
    println!("native-company-check {}",accepted); let _=std::io::stdout().flush();
    if name=="system" {
        let mut os_cfg=cfg.clone(); os_cfg.ca_pem.clear();os_cfg.cert_sha256.clear();
        let result=shangheng_si_desktop_lib::session::https_get_bytes(&os_cfg,"/native-os",512);
        println!("native-default-check {}",matches!(&result,Ok((200,b)) if b.as_slice()==b"synthetic-native-response"));
        let _=std::io::stdout().flush();
    }
    let dir2=dir.clone(); let ready=Arc::new(AtomicBool::new(false));
    tauri::Builder::default().setup(move |app|{
        let observe=Arc::new(AtomicBool::new(false));
        let r=ready.clone(); let allowed_origin=origin.clone();
        let win=WebviewWindowBuilder::new(app,"fixture",WebviewUrl::External("about:blank".parse()?))
            .visible(false).data_directory(dir2.join(format!("webview-{name}")))
            .on_navigation(move |u| cert::allow_navigation(r.load(Ordering::Acquire),u.as_str(),&allowed_origin))
            .build()?;
        let o=observe.clone();
        win.with_webview(move |wv| unsafe {
            let c=wv.controller().CoreWebView2().unwrap().cast::<ICoreWebView2_14>().unwrap();
            let h=ServerCertificateErrorDetectedEventHandler::create(Box::new(move |_sender,args|{
                if let Some(args)=args { let mut status=COREWEBVIEW2_WEB_ERROR_STATUS(0); args.ErrorStatus(&mut status)?;
                    println!("fixture-cert-event {}",status.0); let _=std::io::stdout().flush(); }
                // Observation only. Only the shipped handler may choose an action.
                Ok(())
            })); let mut token=0; c.add_ServerCertificateErrorDetected(&h,&mut token).unwrap();
            o.store(true,Ordering::Release);
        })?;
        assert!(observe.load(Ordering::Acquire),"observer failed to attach before navigation");
        cert::start_webview(&win,&cfg,&target,ready.clone()).map_err(std::io::Error::other)?;
        let app=app.handle().clone();let done=dir2.join(format!("finish-{name}"));let r=ready.clone();
        std::thread::spawn(move || {
            for _ in 0..500 {if done.is_file(){println!("fixture-ready {}",r.load(Ordering::Acquire));app.exit(0);return} std::thread::sleep(Duration::from_millis(100));}
            app.exit(3);
        });
        Ok(())
    }).run(tauri::generate_context!()).expect("WebView2 probe did not run");
}

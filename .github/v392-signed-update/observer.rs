//! Dedicated Windows-only acceptance observer. The shipped updater implements all trust checks.
#[cfg(not(windows))]
fn main() { panic!("Windows runner required") }

#[cfg(windows)]
fn main() {
    use shangheng_si_desktop_lib::{config, update};
    use std::{env, fs, path::PathBuf};
    assert_eq!(env::var("RUNNER_ENVIRONMENT").as_deref(), Ok("github-hosted"));
    assert_eq!(env::var("GITHUB_ACTIONS").as_deref(), Ok("true"));
    let args: Vec<_> = env::args().skip(1).collect();
    assert_eq!(args.len(), 3);
    let port: u16 = args[0].parse().unwrap();
    let scratch = PathBuf::from(&args[1]).canonicalize().unwrap();
    let temp = PathBuf::from(env::var_os("RUNNER_TEMP").unwrap()).canonicalize().unwrap();
    assert!(scratch.starts_with(temp));
    let cfg = config::resolve_effective_config(&config::StoredConfig {
        server_url: Some(format!("https://localhost:{port}")),
        ca_pem: Some(fs::read_to_string(scratch.join("root.pub.pem")).unwrap()),
        ..Default::default()
    }).unwrap();
    match args[2].as_str() {
        "check" => println!("{}",serde_json::to_string(&update::check_for_update(&cfg)).unwrap()),
        "download" => match update::download_and_prepare_install(&cfg, &scratch) {
            Ok((f, m)) => println!("{}",serde_json::json!({"ok":true,"file":f.file_name().unwrap().to_string_lossy(),"version":m.version})),
            Err(e) => println!("{}",serde_json::json!({"ok":false,"error":e})),
        },
        _ => panic!("unknown observer mode"),
    }
}

//! 只对本轮解包目录运行。调用实际壳库与包内进程，不进入业务登录或打开采集。
#![cfg(windows)]

use shangheng_si_desktop_lib::assist::component::{
    check_availability, resolve_assist_resource_dir, AgentCommand, AgentEvent, AgentRuntimeConfig,
    ManagedAgentProcess, VERSION,
};
use std::{fs, path::PathBuf, sync::mpsc, time::Duration};

#[test]
#[ignore = "需要隔离企业包解出的资源目录"]
fn isolated_enterprise_payload() {
    let root = PathBuf::from(std::env::var_os("RA2_PACKAGE_ROOT").unwrap());
    let dir = root.join("resources/assist");
    assert_eq!(resolve_assist_resource_dir(Some(&root)).unwrap(), dir);
    let missing = root.parent().unwrap().join("missing/resources/assist");
    fs::create_dir_all(&missing).unwrap();
    for file in [
        "manifest.json",
        "assist-runtime-config.json",
        "enterprise-ca.crt",
    ] {
        fs::copy(dir.join(file), missing.join(file)).unwrap();
    }
    let unavailable = check_availability(Some(&missing));
    assert!(!unavailable.available && unavailable.entrypoint.is_none());
    assert!(unavailable
        .reason
        .unwrap()
        .contains("shangheng-assist-agent.exe"));

    let actual = check_availability(Some(&dir));
    assert!(actual.available, "{:?}", actual.reason);
    assert_eq!(actual.component_version.as_deref(), Some(VERSION));
    let caps = actual.capabilities.unwrap();
    assert_eq!(caps.protocol, 2);
    assert_eq!(caps.modes, ["view_only", "control"]);
    assert_eq!(
        caps.extras,
        [
            "clipboard",
            "files",
            "system_audio",
            "microphone",
            "display_settings"
        ]
    );
    assert!(!caps.displays.is_empty());
    let path = actual.config_path.unwrap();
    let cfg = AgentRuntimeConfig::load(&path).unwrap();
    let ca = cfg.resolve_trusted_ca_pem_path(&path);
    assert_eq!(
        PathBuf::from(&ca),
        dir.join("enterprise-ca.crt").canonicalize().unwrap()
    );
    assert_eq!(cfg.signaling.wss_url, "wss://127.0.0.1:8445/ws/signal");
    assert_eq!(cfg.network.allowed_cidrs, ["127.0.0.0/8"]);

    // 时间固定在过去。C++ 先检查协议、范围、CA 可读性和网段，再拒绝过期请求。
    // 分别开新进程，绝不发送可进入信令或采集的有效启动指令。
    for (mode, extras, expected) in [
        ("view_only", vec!["files".into()], 10),
        ("control", vec!["files".into()], 13),
        ("view_only", vec![], 13),
    ] {
        let id = format!("00000000-0000-4000-8000-0000000000{expected}");
        let (events, rx) = mpsc::channel();
        let (exit, closed) = mpsc::channel();
        let agent = ManagedAgentProcess::spawn_with_exit(
            actual.entrypoint.as_ref().unwrap(),
            &path,
            id.clone(),
            move |event| events.send(event).unwrap(),
            move |code| exit.send(code).unwrap(),
        )
        .unwrap();
        agent
            .send(&AgentCommand::StartSession {
                viewer: None,
                session_id: id.clone(),
                role: "admin".into(),
                granted_mode: mode.into(),
                screen_id: "Display0".into(),
                displays: caps.displays.clone(),
                signaling_wss_url: cfg.signaling.wss_url.clone(),
                trusted_ca_pem_path: ca.clone(),
                allowed_cidrs: cfg.network.allowed_cidrs.clone(),
                local_expected_ip: "127.0.0.1".into(),
                peer_expected_ip: "127.0.0.2".into(),
                connect_deadline_unix: 1,
                protocol: caps.protocol,
                topology_version: caps.topology_version.clone(),
                status_bar_visible_confirmed: false,
                authorization_verified: true,
                extras,
            })
            .unwrap();
        assert_eq!(
            closed.recv_timeout(Duration::from_secs(8)).unwrap(),
            Some(expected)
        );
        assert!(
            matches!(rx.try_recv(), Ok(AgentEvent::Error { session_id, fatal: true, .. }) if session_id == id)
        );
        assert!(matches!(rx.try_recv(), Ok(AgentEvent::Stopped {
            session_id, capture_stopped: true, input_stopped: true, frame_cleared: true, ..
        }) if session_id == id));
        assert!(rx.try_recv().is_err() && agent.is_exited());
    }
}

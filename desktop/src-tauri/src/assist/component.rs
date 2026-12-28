//! 受管 CrossDesk 原生组件校验与 stdio NDJSON 子进程桥接（SI-02B / SI-02C）。
//!
//! 严格遵守 `desktop/assist/manifest.json` 与 `desktop/assist/protocol.json`：
//! - 待机零行为：不启动会话子进程、不联网、不采集、不监听端口；
//! - `build_status != "ready"` 或二进制缺失/SHA-256 不匹配时，如实返回 `available = false`；
//! - 一次性邀请上下文仅经 `stdin` JSON 行注入，绝不进入命令行、环境变量、WebView、文件或日志。

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone, Deserialize)]
pub struct ComponentArtifact {
    pub path: String,
    pub required: bool,
    pub sha256: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct BundleLayout {
    pub entrypoint_relative_path: String,
    pub config_relative_path: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ComponentManifest {
    pub schema_version: u32,
    pub component_id: String,
    pub component_version: String,
    pub build_status: String,
    #[serde(default)]
    pub build_status_reason: Option<String>,
    pub bundle_layout: BundleLayout,
    #[serde(default)]
    pub artifacts: Vec<ComponentArtifact>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DisplayInfo {
    pub screen_id: String,
    pub label: String,
    pub width: u32,
    pub height: u32,
    pub scale_percent: u32,
    pub is_primary: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ComponentAvailability {
    pub available: bool,
    pub component_version: Option<String>,
    pub reason: Option<String>,
    pub entrypoint: Option<PathBuf>,
    pub config_path: Option<PathBuf>,
}

impl ComponentAvailability {
    pub fn unavailable(version: Option<String>, reason: impl Into<String>) -> Self {
        Self {
            available: false,
            component_version: version,
            reason: Some(reason.into()),
            entrypoint: None,
            config_path: None,
        }
    }
}

/// 查找随包 `resources/assist` 目录（优先 Tauri 资源目录，其次可执行文件旁 `resources/assist`）。
pub fn resolve_assist_resource_dir(resource_dir: Option<&Path>) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(dir) = resource_dir {
        candidates.push(dir.join("resources").join("assist"));
        candidates.push(dir.join("assist"));
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            candidates.push(parent.join("resources").join("assist"));
            candidates.push(parent.join("assist"));
        }
    }
    candidates.into_iter().find(|p| p.join("manifest.json").is_file())
}

fn sha256_file_hex(path: &Path) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|e| format!("读取组件文件失败: {e}"))?;
    Ok(hex::encode(Sha256::digest(&bytes)))
}

/// 离线核对 `manifest.json`、离线运行时配置与必需二进制 SHA-256（无联网、无采集）。
pub fn check_availability(assist_dir: Option<&Path>) -> ComponentAvailability {
    let Some(dir) = assist_dir else {
        return ComponentAvailability::unavailable(None, "未安装远程协助受管组件清单");
    };
    let manifest_path = dir.join("manifest.json");
    let raw = match fs::read_to_string(&manifest_path) {
        Ok(s) => s,
        Err(_) => return ComponentAvailability::unavailable(None, "无法读取远程协助组件清单"),
    };
    let manifest: ComponentManifest = match serde_json::from_str(&raw) {
        Ok(m) => m,
        Err(_) => return ComponentAvailability::unavailable(None, "远程协助组件清单格式无效"),
    };
    let version = Some(manifest.component_version.clone());
    if manifest.build_status != "ready" {
        let reason = manifest
            .build_status_reason
            .unwrap_or_else(|| "远程协助原生组件尚未完成离线构建".into());
        return ComponentAvailability::unavailable(version, reason);
    }

    let config_path = dir.join(&manifest.bundle_layout.config_relative_path);
    if !config_path.is_file() {
        return ComponentAvailability::unavailable(version, "缺少远程协助离线运行时配置");
    }

    for art in &manifest.artifacts {
        if !art.required {
            continue;
        }
        let target = dir.join(&art.path);
        if !target.is_file() {
            return ComponentAvailability::unavailable(
                version,
                format!("缺少必需协助组件文件: {}", art.path),
            );
        }
        let Some(expected) = art.sha256.as_deref().map(str::trim).filter(|s| s.len() == 64) else {
            return ComponentAvailability::unavailable(
                version,
                format!("组件清单缺少有效摘要: {}", art.path),
            );
        };
        match sha256_file_hex(&target) {
            Ok(actual) if actual.eq_ignore_ascii_case(expected) => {}
            _ => {
                return ComponentAvailability::unavailable(
                    version,
                    format!("组件完整性校验未通过: {}", art.path),
                );
            }
        }
    }

    let entrypoint = dir.join(&manifest.bundle_layout.entrypoint_relative_path);
    if !entrypoint.is_file() {
        return ComponentAvailability::unavailable(version, "缺少远程协助主程序");
    }

    // 进一步执行离线 `--mode probe`（超时 5 秒，无联网无采集）
    if let Err(reason) = run_offline_probe(&entrypoint, &config_path) {
        return ComponentAvailability::unavailable(version, reason);
    }

    ComponentAvailability {
        available: true,
        component_version: version,
        reason: None,
        entrypoint: Some(entrypoint),
        config_path: Some(config_path),
    }
}

#[derive(Debug, Deserialize)]
struct ProbeResultEvent {
    #[serde(rename = "type")]
    event_type: String,
    available: bool,
    #[serde(default)]
    reason: Option<String>,
}

fn run_offline_probe(entrypoint: &Path, config_path: &Path) -> Result<(), String> {
    let mut cmd = Command::new(entrypoint);
    cmd.arg("--mode")
        .arg("probe")
        .arg("--config")
        .arg(config_path)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    let mut child = cmd.spawn().map_err(|e| format!("启动协助组件探针失败: {e}"))?;
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if let Ok(Some(status)) = child.try_wait() {
            if !status.success() {
                return Err(format!(
                    "协助组件离线自检失败（退出码 {}）",
                    status.code().unwrap_or(-1)
                ));
            }
            break;
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err("协助组件离线自检超时".into());
        }
        std::thread::sleep(Duration::from_millis(50));
    }

    let Some(stdout) = child.stdout.take() else {
        return Err("协助组件探针未返回状态".into());
    };
    let mut line = String::new();
    let mut reader = BufReader::new(stdout);
    let _ = reader.read_line(&mut line);
    let parsed: ProbeResultEvent =
        serde_json::from_str(line.trim()).map_err(|_| "协助组件探针响应格式无效".to_string())?;
    if parsed.event_type != "probe_result" || !parsed.available {
        return Err(parsed
            .reason
            .unwrap_or_else(|| "协助组件报告当前不可用".into()));
    }
    Ok(())
}

/// 桌面壳经 `stdin` 发往受管组件的控制指令（严格对齐 `desktop/assist/protocol.json`）。
#[derive(Debug, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum AgentCommand {
    StartSession {
        session_id: String,
        role: String,
        granted_mode: String,
        screen_id: String,
        signaling_wss_url: String,
        trusted_ca_pem_path: String,
        allowed_cidrs: Vec<String>,
        local_expected_ip: String,
        peer_expected_ip: String,
        connect_deadline_unix: i64,
        max_deadline_unix: i64,
        once_invite_context: serde_json::Value,
    },
    DowngradeMode {
        session_id: String,
        granted_mode: String,
    },
    SyncLease {
        session_id: String,
        granted_mode: String,
        remaining_seconds: i64,
        should_stop: bool,
        #[serde(skip_serializing_if = "Option::is_none")]
        end_reason: Option<String>,
    },
    StopSession {
        session_id: String,
        reason: String,
    },
}

/// 受管组件经 `stdout` 上报给桌面壳的 NDJSON 事件。
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum AgentEvent {
    Connecting {
        session_id: String,
        #[serde(default)]
        timestamp_unix: i64,
    },
    Connected {
        session_id: String,
        granted_mode: String,
        screen_id: String,
        #[serde(default)]
        peer_ip: String,
        #[serde(default)]
        direct_udp_encrypted: bool,
        #[serde(default)]
        capture_width: u32,
        #[serde(default)]
        capture_height: u32,
    },
    ModeChanged {
        session_id: String,
        granted_mode: String,
        #[serde(default)]
        enforced_locally: bool,
    },
    CaptureDegraded {
        session_id: String,
        reason: String,
        #[serde(default)]
        downgraded_to_view_only: bool,
    },
    UacOrLocked {
        session_id: String,
        reason: String,
        #[serde(default)]
        frame_cleared: bool,
    },
    ScreenChanged {
        session_id: String,
        reason: String,
        #[serde(default)]
        frame_cleared: bool,
    },
    Error {
        session_id: String,
        code: String,
        message: String,
        #[serde(default)]
        fatal: bool,
    },
    Stopped {
        session_id: String,
        reason: String,
        #[serde(default)]
        frame_cleared: bool,
        #[serde(default)]
        capture_stopped: bool,
        #[serde(default)]
        input_stopped: bool,
        #[serde(default)]
        invite_revoked: bool,
    },
}

/// 受管会话子进程句柄：仅在员工同意且商衡核准后启动，Drop 或 stop 时确保停止并关闭 stdin。
pub struct ManagedAgentProcess {
    session_id: String,
    stdin: Arc<Mutex<Option<ChildStdin>>>,
    child: Arc<Mutex<Option<Child>>>,
}

impl ManagedAgentProcess {
    /// 启动受管子进程：`--mode session --config <config_path>`，命令行绝不含任何会话凭据。
    pub fn spawn(
        entrypoint: &Path,
        config_path: &Path,
        session_id: String,
        on_event: impl Fn(AgentEvent) + Send + 'static,
    ) -> Result<Self, String> {
        let mut cmd = Command::new(entrypoint);
        cmd.arg("--mode")
            .arg("session")
            .arg("--config")
            .arg(config_path)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("启动远程协助受管进程失败: {e}"))?;
        let stdin = child.stdin.take();
        let stdout = child.stdout.take();

        if let Some(out) = stdout {
            std::thread::spawn(move || {
                let reader = BufReader::new(out);
                for line in reader.lines().map_while(Result::ok) {
                    let trimmed = line.trim();
                    if trimmed.is_empty() {
                        continue;
                    }
                    if let Ok(evt) = serde_json::from_str::<AgentEvent>(trimmed) {
                        on_event(evt);
                    }
                }
            });
        }

        Ok(Self {
            session_id,
            stdin: Arc::new(Mutex::new(stdin)),
            child: Arc::new(Mutex::new(Some(child))),
        })
    }

    pub fn send(&self, cmd: &AgentCommand) -> Result<(), String> {
        let line = serde_json::to_string(cmd).map_err(|e| format!("序列化协助指令失败: {e}"))?;
        let mut guard = self.stdin.lock().map_err(|_| "协助子进程通道不可用".to_string())?;
        let Some(stdin) = guard.as_mut() else {
            return Err("协助子进程输入通道已关闭".into());
        };
        writeln!(stdin, "{line}").map_err(|e| format!("写入协助子进程失败: {e}"))?;
        let _ = stdin.flush();
        Ok(())
    }

    pub fn stop(&self, reason: &str) {
        let _ = self.send(&AgentCommand::StopSession {
            session_id: self.session_id.clone(),
            reason: reason.to_string(),
        });
        // 关闭 stdin 触发协议退出码 15（stdin EOF 自停释放）
        if let Ok(mut guard) = self.stdin.lock() {
            guard.take();
        }
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                let deadline = Instant::now() + Duration::from_secs(2);
                while Instant::now() < deadline {
                    if matches!(child.try_wait(), Ok(Some(_))) {
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(50));
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

impl Drop for ManagedAgentProcess {
    fn drop(&mut self) {
        self.stop("shell_exiting");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pending_offline_build_manifest_reports_unavailable() {
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("assist");
        let avail = check_availability(Some(&manifest_dir));
        assert!(!avail.available);
        assert_eq!(avail.component_version.as_deref(), Some("0.1.0-si02b"));
        assert!(avail.reason.is_some());
    }

    #[test]
    fn agent_command_serializes_required_protocol_fields() {
        let cmd = AgentCommand::SyncLease {
            session_id: "00000000-0000-0000-0000-000000000001".into(),
            granted_mode: "view_only".into(),
            remaining_seconds: 1200,
            should_stop: false,
            end_reason: None,
        };
        let v: serde_json::Value = serde_json::to_value(&cmd).unwrap();
        assert_eq!(v["type"], "sync_lease");
        assert_eq!(v["granted_mode"], "view_only");
        assert_eq!(v["should_stop"], false);
        assert!(v.get("end_reason").is_none());
    }
}

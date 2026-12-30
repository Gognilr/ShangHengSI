#ifndef SHANGHENG_ASSIST_AGENT_PROTOCOL_H_
#define SHANGHENG_ASSIST_AGENT_PROTOCOL_H_

#include <cstdint>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace shangheng::assist {

constexpr const char* kComponentVersion = "0.2.1-ra2";

// 协议退出码（严格对齐 desktop/assist/protocol.json）
enum ExitCode : int {
  kExitOk = 0,
  kExitConfigInvalid = 10,
  kExitTlsOrUrlRejected = 11,
  kExitUnauthorizedOrExpired = 12,
  kExitDirectConnectFailed = 13,
  kExitDesktopOrDisplayStop = 14,
  kExitStdinEof = 15,
};

struct DisplayMeta {
  std::string screen_id;
  std::string label;
  uint32_t width = 0;
  uint32_t height = 0;
  uint32_t scale_percent = 100;
  bool is_primary = false;
  // 仅进程内使用，不输出到 probe_result JSON
  int left = 0;
  int top = 0;
  int right = 0;
  int bottom = 0;
  std::wstring device;
};

struct RuntimeConfig {
  std::string wss_url;
  std::string trusted_ca_pem_path;
  std::string client_agent_header = "ShangHeng-Assist-Managed/0.1";
  uint64_t connect_window_seconds = 20;
  std::vector<std::string> allowed_cidrs;
  uint32_t max_stream_height = 1080;
  uint32_t fallback_stream_height = 720;
};

struct StartSessionCmd {
  std::vector<std::string> extras;
  std::vector<DisplayMeta> displays;
  std::string viewer_name, viewer_device;
  uint32_t display_width = 0, display_height = 0;
  std::string session_id;
  std::string role;          // "admin" | "target"
  std::string granted_mode;  // "view_only" | "control"
  std::string screen_id;
  std::string signaling_wss_url;
  std::string trusted_ca_pem_path;
  std::vector<std::string> allowed_cidrs;
  std::string local_expected_ip;
  std::string peer_expected_ip;
  int64_t connect_deadline_unix = 0;
  std::string topology_version;
};

struct DowngradeModeCmd {
  std::string session_id;
  std::string granted_mode;  // 仅允许 "view_only"
};

struct SyncLeaseCmd {
  std::string session_id;
  std::string granted_mode;
  bool status_bar_visible = false;
  std::string viewer_id;
  nlohmann::json handoff;
  bool should_stop = false;
  std::string end_reason;
};

struct StopSessionCmd {
  std::string session_id;
  std::string reason;
};

int64_t UnixNowSeconds();
std::string TopologyVersion(const std::vector<DisplayMeta>& displays);

// 敏感字符串内存擦除
void SecureClearString(std::string& s);

// 严格离线配置加载与校验
bool LoadRuntimeConfig(const std::string& config_path, RuntimeConfig& out,
                       std::string& err);

// 校验 WSS URL（仅允许 wss://，禁止公网 IP 字面量与 userinfo）
bool ValidateSignalingWssUrl(const std::string& url,
                             const std::vector<std::string>& allowed_cidrs,
                             std::string& host_out, int& port_out,
                             std::string& err);

// 校验 IPv4/IPv6 CIDR 与受控局域网 IP（拒绝公网 IP 字面量）
bool IsValidCidr(const std::string& cidr);
bool IsIpInCidrs(const std::string& ip_str,
                 const std::vector<std::string>& cidrs);
bool IsPublicIpLiteral(const std::string& ip_str);
bool IsPrivateOrLoopbackIp(const std::string& ip_str);

// 路径解析（相对路径基于配置文件目录）
std::string ResolvePathRelativeToConfig(const std::string& config_path,
                                        const std::string& raw_path);
bool FileExistsUtf8(const std::string& path);

// 解析并校验 start_session / downgrade_mode / sync_lease / stop_session
bool ParseStartSession(const nlohmann::json& j, const std::string& config_path,
                       StartSessionCmd& out, int& exit_code, std::string& err);
bool ParseDowngradeMode(const nlohmann::json& j, DowngradeModeCmd& out,
                        std::string& err);
bool ParseSyncLease(const nlohmann::json& j, SyncLeaseCmd& out,
                    std::string& err);
bool ParseStopSession(const nlohmann::json& j, StopSessionCmd& out,
                      std::string& err);

// 线程安全向 stdout 输出一行 UTF-8 NDJSON 事件
void EmitJsonLine(const nlohmann::json& obj);
void EmitProbeResult(bool available, const std::string& reason,
                     const std::vector<DisplayMeta>& displays);
void EmitConnecting(const std::string& session_id);
void EmitConnected(const std::string& session_id,
                   const std::string& granted_mode,
                   const std::string& screen_id, const std::string& peer_ip,
                   bool direct_udp_encrypted, uint32_t capture_width,
                   uint32_t capture_height);
void EmitModeChanged(const std::string& session_id,
                     const std::string& granted_mode, bool enforced_locally);
void EmitCaptureDegraded(const std::string& session_id,
                         const std::string& reason,
                         bool downgraded_to_view_only);
void EmitUacOrLocked(const std::string& session_id, const std::string& reason);
void EmitScreenChanged(const std::string& session_id,
                       const std::string& reason);
void EmitError(const std::string& session_id, const std::string& code,
               const std::string& message, bool fatal);
void EmitStopped(const std::string& session_id, const std::string& reason,
                 bool frame_cleared, bool capture_stopped, bool input_stopped,
                 bool invite_revoked);

}  // namespace shangheng::assist

#endif

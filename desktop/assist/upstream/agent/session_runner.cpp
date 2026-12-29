#include "session_runner.h"

#include <windows.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "display_probe.h"
#include "input_injector.h"
#include "minirtc.h"
#include "screen_capture.h"
#include "viewer_window.h"

namespace shangheng::assist {
namespace {

constexpr int64_t kLeaseTimeoutSeconds = 15;
constexpr const char* kVideoStreamId = "Display0";
constexpr const char* kControlStreamId = "control";

std::string JoinCsv(const std::vector<std::string>& items) {
  std::string out;
  for (size_t i = 0; i < items.size(); ++i) {
    if (i > 0) out += ',';
    out += items[i];
  }
  return out;
}

class SessionController {
 public:
  SessionController(const std::string& config_path, const RuntimeConfig& config)
      : config_path_(config_path), config_(config) {}

  ~SessionController() {
    ShutdownResources();
    WipeSecrets();
  }

  int Run() {
    // 禁止 MiniRTC 写入任何本地日志文件，确保零凭据落盘且 stdout 保持纯 NDJSON
    MiniRtcConfigureLogging(MiniRtcLogOff, nullptr, nullptr);

    std::thread stdin_thread(&SessionController::StdinLoop, this);

    // 主监控循环：检查建连窗口、会话总时长、续期心跳超时及停止请求
    while (!stop_requested_.load(std::memory_order_acquire)) {
      std::unique_lock<std::mutex> lock(cv_mutex_);
      cv_.wait_for(lock, std::chrono::milliseconds(100),
                   [this] { return stop_requested_.load(); });
      if (stop_requested_.load()) break;

      if (started_.load()) {
        const int64_t now = UnixNowSeconds();
        if (!connected_.load() && connect_deadline_unix_ > 0 &&
            now >= connect_deadline_unix_) {
          lock.unlock();
          EmitError(session_id_, "DIRECT_CONNECT_TIMEOUT",
                    "局域网直连建连窗口已到期", true);
          RequestStop("connect_failed", kExitDirectConnectFailed);
          break;
        }
        if (max_deadline_unix_ > 0 && now >= max_deadline_unix_) {
          lock.unlock();
          RequestStop("lease_expired", kExitOk);
          break;
        }
        const int64_t last_lease = last_lease_unix_.load();
        if (last_lease > 0 && (now - last_lease) > kLeaseTimeoutSeconds) {
          lock.unlock();
          RequestStop("lease_expired", kExitOk);
          break;
        }
      }
    }

    if (stdin_thread.joinable()) {
      // 等待正在进行的 StartSession 安全返回，避免主线程析构 SessionController 时产生竞态
      {
        std::unique_lock<std::mutex> lock(cv_mutex_);
        cv_.wait_for(lock, std::chrono::seconds(5),
                     [this] { return !start_in_progress_.load(); });
      }
      stdin_thread.detach();
    }

    const bool had_started = started_.load();
    std::string reason;
    int exit_code = kExitOk;
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      reason = stop_reason_.empty() ? "client_exit" : stop_reason_;
      exit_code = exit_code_;
    }

    const bool invite_revoked = ShutdownResources();
    WipeSecrets();

    if (had_started && !stopped_emitted_.exchange(true)) {
      EmitStopped(session_id_, reason, true, true, true, invite_revoked);
    }
    return exit_code;
  }

 private:
  void RequestStop(const std::string& reason, int exit_code) {
    bool expected = false;
    if (stop_requested_.compare_exchange_strong(expected, true)) {
      {
        std::lock_guard<std::mutex> lock(state_mutex_);
        stop_reason_ = reason;
        exit_code_ = exit_code;
      }
      cv_.notify_all();
    }
  }

  void StdinLoop() {
    std::string line;
    while (!stop_requested_.load() && std::getline(std::cin, line)) {
      if (!line.empty() && line.back() == '\r') line.pop_back();
      if (line.empty()) continue;

      const auto j = nlohmann::json::parse(line, nullptr, false);
      SecureClearString(line);
      if (j.is_discarded() || !j.is_object() || !j.contains("type") ||
          !j["type"].is_string()) {
        if (started_.load()) {
          EmitError(session_id_, "INVALID_COMMAND", "指令 JSON 格式无效", false);
        }
        continue;
      }
      const std::string type = j["type"].get<std::string>();
      HandleCommand(type, j);
    }

    // stdin 关闭（EOF）立即停机释放并返回退出码 15
    if (!stop_requested_.load()) {
      RequestStop("shell_exiting", kExitStdinEof);
    }
  }

  void HandleCommand(const std::string& type, const nlohmann::json& j) {
    if (type == "start_session") {
      if (started_.load()) {
        EmitError(session_id_, "ALREADY_STARTED", "协助会话已启动", false);
        return;
      }
      StartSessionCmd cmd;
      int parse_exit = kExitConfigInvalid;
      std::string err;
      if (!ParseStartSession(j, config_path_, cmd, parse_exit, err)) {
        const std::string sid =
            j.contains("session_id") && j["session_id"].is_string()
                ? j["session_id"].get<std::string>()
                : "";
        EmitError(sid, "START_SESSION_REJECTED", err, true);
        if (!sid.empty()) {
          stopped_emitted_.store(true);
          EmitStopped(sid, "connect_failed", true, true, true, false);
        }
        RequestStop("connect_failed", parse_exit);
        return;
      }
      start_in_progress_.store(true);
      StartSession(std::move(cmd));
      start_in_progress_.store(false);
      cv_.notify_all();
      return;
    }

    if (!started_.load()) {
      // 未收到合法 start_session 前忽略其他指令
      return;
    }

    if (type == "downgrade_mode") {
      DowngradeModeCmd cmd;
      std::string err;
      if (!ParseDowngradeMode(j, cmd, err) || cmd.session_id != session_id_) {
        EmitError(session_id_, "INVALID_DOWNGRADE", err, false);
        return;
      }
      // 先在本地原子截断键鼠控制，再向桌面壳回报 mode_changed
      input_.DowngradeToViewOnly();
      viewer_.SetControlAllowed(false);
      {
        std::lock_guard<std::mutex> lock(state_mutex_);
        granted_mode_ = "view_only";
      }
      EmitModeChanged(session_id_, "view_only", true);
      return;
    }

    if (type == "sync_lease") {
      SyncLeaseCmd cmd;
      std::string err;
      if (!ParseSyncLease(j, cmd, err) || cmd.session_id != session_id_) {
        return;
      }
      last_lease_unix_.store(UnixNowSeconds());
      if (cmd.granted_mode == "view_only") {
        std::string current_mode;
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          current_mode = granted_mode_;
        }
        if (current_mode != "view_only") {
          input_.DowngradeToViewOnly();
          viewer_.SetControlAllowed(false);
          {
            std::lock_guard<std::mutex> lock(state_mutex_);
            granted_mode_ = "view_only";
          }
          EmitModeChanged(session_id_, "view_only", true);
        }
      }
      if (cmd.should_stop || cmd.remaining_seconds <= 0) {
        const std::string reason =
            cmd.end_reason.empty() ? "lease_expired" : cmd.end_reason;
        RequestStop(reason, kExitOk);
      }
      return;
    }

    if (type == "stop_session") {
      StopSessionCmd cmd;
      std::string err;
      if (!ParseStopSession(j, cmd, err) || cmd.session_id != session_id_) {
        RequestStop("admin_ended", kExitOk);
        return;
      }
      RequestStop(cmd.reason, kExitOk);
    }
  }

  void StartSession(StartSessionCmd cmd) {
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      session_id_ = cmd.session_id;
      role_ = cmd.role;
      granted_mode_ = cmd.granted_mode;
      screen_id_ = cmd.screen_id;
      peer_expected_ip_ = cmd.peer_expected_ip;
      local_expected_ip_ = cmd.local_expected_ip;
      peer_label_ = cmd.peer_label;
      local_user_id_ = cmd.local_user_id;
      remote_user_id_ = cmd.remote_user_id;
      invite_id_ = cmd.invite_id;
      invite_code_ = cmd.invite_code;
      connect_deadline_unix_ = cmd.connect_deadline_unix;
      max_deadline_unix_ = cmd.max_deadline_unix;
      if (local_user_id_.empty()) {
        local_user_id_ = "si_" + role_ + "_" +
                         session_id_.substr(0, std::min<size_t>(12, session_id_.size()));
      }
    }
    // 立即清理原始 once_invite_context 中的临时凭据副本
    cmd.once_invite_context.clear();
    SecureClearString(cmd.invite_code);

    last_lease_unix_.store(UnixNowSeconds());
    started_.store(true);

    // Target 端：先确认获准单屏存在且不在安全桌面/锁屏
    DisplayMeta target_display{};
    if (role_ == "target") {
      std::string desk_reason;
      if (IsSecureDesktopOrLocked(desk_reason)) {
        EmitUacOrLocked(session_id_, desk_reason);
        RequestStop(desk_reason, kExitDesktopOrDisplayStop);
        return;
      }
      const auto displays = EnumerateDisplaysOffline();
      if (!FindDisplayById(displays, screen_id_, target_display)) {
        EmitScreenChanged(session_id_, "display_changed");
        RequestStop("display_changed", kExitDesktopOrDisplayStop);
        return;
      }
      input_.Configure(target_display, granted_mode_ == "control");
    }

    EmitConnecting(session_id_);

    // 应用 MiniRTC 企业 TLS 固定 CA、受管握手头与局域网 ICE 白名单补丁
    if (MiniRtcSetTrustedCaPemPath(cmd.trusted_ca_pem_path.c_str()) != 0) {
      EmitError(session_id_, "TLS_CA_CONFIG_FAILED", "配置企业 CA 证书失败", true);
      RequestStop("connect_failed", kExitTlsOrUrlRejected);
      return;
    }
    if (!config_.client_agent_header.empty()) {
      MiniRtcSetSignalingHeader("X-ShangHeng-Assist-Client",
                                config_.client_agent_header.c_str());
    }
    const std::string cidrs_csv = JoinCsv(cmd.allowed_cidrs);
    if (MiniRtcSetManagedLanPolicy(cidrs_csv.c_str(),
                                   cmd.local_expected_ip.c_str(),
                                   cmd.peer_expected_ip.c_str(), true) != 0) {
      EmitError(session_id_, "LAN_POLICY_FAILED", "配置局域网直连白名单失败", true);
      RequestStop("connect_failed", kExitTlsOrUrlRejected);
      return;
    }

    std::string host;
    int port = 443;
    std::string url_err;
    if (!ValidateSignalingWssUrl(cmd.signaling_wss_url, cmd.allowed_cidrs, host,
                                 port, url_err) ||
        cmd.signaling_wss_url.size() >= sizeof(MiniRtcParams::signal_server_ip)) {
      EmitError(session_id_, "SIGNAL_URL_INVALID", url_err, true);
      RequestStop("connect_failed", kExitTlsOrUrlRejected);
      return;
    }

    MiniRtcParams params{};
    params.use_cfg_file = false;
    std::memcpy(params.signal_server_ip, cmd.signaling_wss_url.c_str(),
                cmd.signaling_wss_url.size() + 1);
    params.signal_server_port = port;
    params.hardware_acceleration = false;
    params.native_video_output = false;
    params.av1_encoding = false;
    // 强制关闭 TURN / 中继，开启 SRTP 端到端加密
    params.turn_mode = MiniRtcTurnDisabled;
    params.enable_srtp = true;
    params.video_content_type = MiniRtcVideoContentTypeScreenContent;
    params.video_quality = MiniRtcVideoQualityHigh;
    params.video_frame_rate = 15;
    params.video_degradation_preference =
        MiniRtcVideoDegradationPreferenceMaintainResolution;
    params.user_id = local_user_id_.c_str();
    params.user_data = this;
    params.on_signal_status = &SessionController::OnSignalStatusStatic;
    params.on_signal_message = &SessionController::OnSignalMessageStatic;
    params.on_connection_status = &SessionController::OnConnectionStatusStatic;
    params.on_receive_video_frame =
        &SessionController::OnReceiveVideoFrameStatic;
    params.on_receive_data_buffer =
        &SessionController::OnReceiveDataBufferStatic;

    MiniRtcPeerPtr* peer = MiniRtcCreatePeer(&params);
    if (!peer) {
      EmitError(session_id_, "MINIRTC_CREATE_FAILED",
                "初始化受管协助传输内核失败", true);
      RequestStop("connect_failed", kExitDirectConnectFailed);
      return;
    }
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer_ = peer;
    }

    if (role_ == "target") {
      MiniRtcAddVideoStream(peer, kVideoStreamId);
    }
    MiniRtcAddDataStream(peer, kControlStreamId, true);

    if (MiniRtcInit(peer) != 0) {
      if (!stop_requested_.load()) {
        EmitError(session_id_, "MINIRTC_INIT_FAILED",
                  "启动受管信令连接失败", true);
        RequestStop("connect_failed", kExitDirectConnectFailed);
      }
      return;
    }

    if (role_ == "target") {
      target_display_ = target_display;
      const bool cap_ok = capture_.Start(
          target_display_, config_.max_stream_height,
          config_.fallback_stream_height, 15,
          [this](const uint8_t* nv12, size_t size, uint32_t w, uint32_t h) {
            OnCapturedFrame(nv12, size, w, h);
          },
          [this](const std::string& kind, const std::string& reason) {
            if (kind == "uac_or_locked") {
              EmitUacOrLocked(session_id_, reason);
            } else {
              EmitScreenChanged(session_id_, reason);
            }
            RequestStop(reason, kExitDesktopOrDisplayStop);
          });
      if (!cap_ok) {
        EmitError(session_id_, "CAPTURE_INIT_FAILED", "启动单屏采集失败", true);
        RequestStop("display_changed", kExitDesktopOrDisplayStop);
        return;
      }
    } else {
      const std::string label =
          peer_label_.empty() ? session_id_.substr(0, 8) : peer_label_;
      viewer_.Start(
          label, granted_mode_ == "control",
          [this](const nlohmann::json& evt) { SendControlEvent(evt); },
          [this]() { RequestStop("admin_ended", kExitOk); });
    }
  }

  void OnCapturedFrame(const uint8_t* nv12, size_t size, uint32_t w,
                       uint32_t h) {
    if (!connected_.load() || stop_requested_.load()) return;
    MiniRtcPeerPtr* peer = nullptr;
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer = peer_;
    }
    if (!peer) return;
    MiniRtcVideoFrame frame{};
    frame.data = reinterpret_cast<const char*>(nv12);
    frame.size = size;
    frame.width = w;
    frame.height = h;
    const int64_t ts = MiniRtcGetSystemTimeMicros(peer);
    frame.captured_timestamp = ts > 0 ? static_cast<uint64_t>(ts) : 0;
    MiniRtcSendVideoFrame(peer, &frame, kVideoStreamId);
  }

  void SendControlEvent(const nlohmann::json& evt) {
    if (!connected_.load() || stop_requested_.load()) return;
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      if (granted_mode_ != "control") return;
    }
    MiniRtcPeerPtr* peer = nullptr;
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer = peer_;
    }
    if (!peer) return;
    const std::string payload = evt.dump();
    MiniRtcSendReliableDataFrame(peer, payload.data(), payload.size(),
                                 kControlStreamId);
  }

  void SendOnceInviteIssue() {
    MiniRtcPeerPtr* peer = nullptr;
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer = peer_;
    }
    if (!peer) return;
    const nlohmann::json req = {{"type", "device_invite"},
                                {"action", "issue"},
                                {"mode", "once"},
                                {"request_id", "si_issue_" + session_id_}};
    const std::string wire = req.dump();
    MiniRtcSendSignalMessage(peer, wire.data(), wire.size());
  }

  bool TryRevokeUnusedInvite() {
    std::string invite_id;
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      if (role_ != "target" || invite_id_.empty() || invite_used_) {
        return false;
      }
      invite_id = invite_id_;
    }
    MiniRtcPeerPtr* peer = nullptr;
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer = peer_;
    }
    if (!peer || !signal_connected_.load()) return false;
    const nlohmann::json req = {{"type", "device_invite"},
                                {"action", "revoke"},
                                {"invite_id", invite_id},
                                {"request_id", "si_revoke_" + session_id_}};
    const std::string wire = req.dump();
    const bool sent =
        MiniRtcSendSignalMessage(peer, wire.data(), wire.size()) == 0;
    if (sent) {
      std::this_thread::sleep_for(std::chrono::milliseconds(150));
    }
    return sent;
  }

  bool ShutdownResources() {
    if (resources_cleaned_.exchange(true)) return invite_revoked_.load();
    capture_.StopAndClear();
    input_.StopAll();
    viewer_.ClearAndClose();
    const bool revoked = TryRevokeUnusedInvite();
    invite_revoked_.store(revoked);

    MiniRtcPeerPtr* peer = nullptr;
    {
      std::lock_guard<std::mutex> lock(peer_mutex_);
      peer = peer_;
      peer_ = nullptr;
    }
    if (peer) {
      MiniRtcDestroyPeer(&peer);
    }
    return revoked;
  }

  void WipeSecrets() {
    std::lock_guard<std::mutex> lock(state_mutex_);
    SecureClearString(invite_id_);
    SecureClearString(invite_code_);
    SecureClearString(local_user_id_);
    SecureClearString(remote_user_id_);
  }

  // MiniRTC 回调
  static void OnSignalStatusStatic(MiniRtcSignalStatus status, const char*,
                                   const size_t, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || self->stop_requested_.load()) return;
    if (status == MiniRtcSignalConnected) {
      self->signal_connected_.store(true);
      if (self->role_ == "target") {
        std::string existing_id;
        {
          std::lock_guard<std::mutex> lock(self->state_mutex_);
          existing_id = self->invite_id_;
        }
        if (existing_id.empty()) {
          self->SendOnceInviteIssue();
        }
      } else {
        std::string target;
        {
          std::lock_guard<std::mutex> lock(self->state_mutex_);
          if (!self->remote_user_id_.empty()) {
            target = self->invite_code_.empty()
                         ? self->remote_user_id_
                         : (self->remote_user_id_ + "@" + self->invite_code_);
          }
        }
        if (!target.empty()) {
          MiniRtcPeerPtr* peer = nullptr;
          {
            std::lock_guard<std::mutex> lock(self->peer_mutex_);
            peer = self->peer_;
          }
          if (peer) MiniRtcJoinConnection(peer, target.c_str());
          SecureClearString(target);
        }
      }
    } else if (status == MiniRtcSignalTlsCertError) {
      self->signal_connected_.store(false);
      EmitError(self->session_id_, "TLS_CERT_VERIFY_FAILED",
                "信令服务器 TLS 证书校验未通过", true);
      self->RequestStop("connect_failed", kExitTlsOrUrlRejected);
    } else if (status == MiniRtcSignalFailed) {
      self->signal_connected_.store(false);
      EmitError(self->session_id_, "SIGNAL_CONNECT_FAILED",
                "无法连接企业内网信令服务", true);
      self->RequestStop("connect_failed", kExitDirectConnectFailed);
    }
  }

  static void OnSignalMessageStatic(const char* message, size_t size,
                                    void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || !message || size == 0 || self->stop_requested_.load()) return;
    const auto j = nlohmann::json::parse(message, message + size, nullptr, false);
    if (j.is_discarded() || !j.is_object()) return;
    if (j.value("type", "") == "device_invite") {
      const std::string action = j.value("action", "");
      if (action == "issue" && j.value("status", "") == "success") {
        std::lock_guard<std::mutex> lock(self->state_mutex_);
        if (j.contains("invite_id") && j["invite_id"].is_string()) {
          self->invite_id_ = j["invite_id"].get<std::string>();
        }
      } else if (action == "used") {
        std::lock_guard<std::mutex> lock(self->state_mutex_);
        self->invite_used_ = true;
      }
    }
  }

  static void OnConnectionStatusStatic(MiniRtcConnectionStatus status,
                                       const char*, const size_t,
                                       void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || self->stop_requested_.load()) return;
    if (status == MiniRtcConnectionConnected) {
      if (!self->connected_.exchange(true)) {
        {
          std::lock_guard<std::mutex> lock(self->state_mutex_);
          self->invite_used_ = true;
        }
        const uint32_t w =
            self->role_ == "target" ? self->capture_.output_width() : 0;
        const uint32_t h =
            self->role_ == "target" ? self->capture_.output_height() : 0;
        EmitConnected(self->session_id_, self->granted_mode_, self->screen_id_,
                      self->peer_expected_ip_, true, w, h);
      }
    } else if (status == MiniRtcConnectionFailed ||
               status == MiniRtcConnectionDisconnected ||
               status == MiniRtcConnectionProxyRelayUnavailable) {
      EmitError(self->session_id_, "DIRECT_CONNECTION_FAILED",
                "局域网直连失败，已按策略直接结束（禁止中继与打洞）", true);
      self->RequestStop("connect_failed", kExitDirectConnectFailed);
    } else if (status == MiniRtcConnectionClosed) {
      self->RequestStop("client_exit", kExitOk);
    }
  }

  static void OnReceiveVideoFrameStatic(const MiniRtcVideoFrame* video_frame,
                                        const char*, const size_t, const char*,
                                        const size_t, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || !video_frame || self->stop_requested_.load() ||
        self->role_ != "admin") {
      return;
    }
    if (video_frame->data && video_frame->size > 0 && video_frame->width >= 2 &&
        video_frame->height >= 2) {
      self->viewer_.PushNv12Frame(
          reinterpret_cast<const uint8_t*>(video_frame->data),
          video_frame->size, video_frame->width, video_frame->height);
      return;
    }
    if (video_frame->native_frame && video_frame->native_frame->copy_to_nv12 &&
        video_frame->native_frame->owner && video_frame->width >= 2 &&
        video_frame->height >= 2) {
      const size_t nv12_size =
          static_cast<size_t>(video_frame->width) * video_frame->height * 3 / 2;
      std::vector<uint8_t> tmp(nv12_size);
      if (video_frame->native_frame->copy_to_nv12(
              video_frame->native_frame->owner, tmp.data(), tmp.size()) == 0) {
        self->viewer_.PushNv12Frame(tmp.data(), tmp.size(), video_frame->width,
                                    video_frame->height);
      }
      SecureZeroMemory(tmp.data(), tmp.size());
    }
  }

  static void OnReceiveDataBufferStatic(const char* data, size_t size,
                                        const char*, const size_t, const char*,
                                        const size_t, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || !data || size == 0 || self->stop_requested_.load() ||
        self->role_ != "target") {
      return;
    }
    const auto j = nlohmann::json::parse(data, data + size, nullptr, false);
    if (j.is_discarded() || !j.is_object()) return;
    bool coord_mismatch = false;
    self->input_.HandleRemoteInputJson(j, coord_mismatch);
    if (coord_mismatch) {
      {
        std::lock_guard<std::mutex> lock(self->state_mutex_);
        self->granted_mode_ = "view_only";
      }
      EmitCaptureDegraded(self->session_id_, "coordinate_mapping_mismatch",
                          true);
      EmitModeChanged(self->session_id_, "view_only", true);
    }
  }

  const std::string config_path_;
  const RuntimeConfig config_;

  std::atomic<bool> started_{false};
  std::atomic<bool> start_in_progress_{false};
  std::atomic<bool> signal_connected_{false};
  std::atomic<bool> connected_{false};
  std::atomic<bool> stop_requested_{false};
  std::atomic<bool> resources_cleaned_{false};
  std::atomic<bool> stopped_emitted_{false};
  std::atomic<bool> invite_revoked_{false};
  std::atomic<int64_t> last_lease_unix_{0};

  std::mutex cv_mutex_;
  std::condition_variable cv_;

  std::mutex state_mutex_;
  std::string session_id_;
  std::string role_;
  std::string granted_mode_;
  std::string screen_id_;
  std::string local_expected_ip_;
  std::string peer_expected_ip_;
  std::string peer_label_;
  std::string local_user_id_;
  std::string remote_user_id_;
  std::string invite_id_;
  std::string invite_code_;
  bool invite_used_ = false;
  int64_t connect_deadline_unix_ = 0;
  int64_t max_deadline_unix_ = 0;
  std::string stop_reason_;
  int exit_code_ = kExitOk;
  DisplayMeta target_display_{};

  std::mutex peer_mutex_;
  MiniRtcPeerPtr* peer_ = nullptr;

  ScreenCapture capture_;
  InputInjector input_;
  ViewerWindow viewer_;
};

}  // namespace

int RunSessionMode(const std::string& config_path, const RuntimeConfig& config) {
  SessionController controller(config_path, config);
  return controller.Run();
}

}  // namespace shangheng::assist

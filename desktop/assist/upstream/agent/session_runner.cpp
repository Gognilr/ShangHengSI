#include "session_runner.h"

#include <windows.h>

#include <algorithm>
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
#include "media_session.h"
#include "session_audio.h"
#include "session_clipboard.h"
#include "session_display.h"
#include "viewer_media.h"
#include <deque>
#include "minirtc.h"
#include "pairing.h"
#include "screen_capture.h"
#include "viewer_window.h"
#include <stream_names.h>
#include <video_frame_rates.h>

namespace shangheng::assist {
namespace {

constexpr int64_t kLeaseTimeoutSeconds = 15;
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

    // 建连窗口与续期独立计时，持续使用没有固定截止。
    while (!stop_requested_.load(std::memory_order_acquire)) {
      std::unique_lock<std::mutex> lock(cv_mutex_);
      cv_.wait_for(lock, std::chrono::milliseconds(100),
                   [this] { return stop_requested_.load(); });
      if (stop_requested_.load()) break;

      if (started_.load()) {
        const int64_t now = UnixNowSeconds();
        if (!reported_ && (now >= connect_deadline_unix_ ||
                            Tick() >= connect_until_)) {
          lock.unlock();
          EmitError(session_id_, "DIRECT_CONNECT_TIMEOUT",
                    "局域网直连建连窗口已到期", true);
          RequestStop("connect_failed", kExitDirectConnectFailed);
          break;
        }
        if (connected_ && capture_pending_.exchange(false)) {
          BeginCapture();
          refresh_ = true;
        }
        if (Live()) {
          if (clips_) clips_->Pulse();
          PumpMedia();
        }
        if (stop_requested_.load()) break;
        if (connected_ && !reported_ && (role_ == "target" ? !captures_.empty() && !captures_.front()->is_stopped() : viewer_.FramePresented())) {
          std::lock_guard<std::mutex> state(state_mutex_);
          EmitConnected(session_id_, granted_mode_, screen_id_, peer_expected_ip_, true,
                        role_ == "target" ? captures_.front()->output_width() : frame_width_.load(),
                        role_ == "target" ? captures_.front()->output_height() : frame_height_.load());
          reported_ = true;
        }
        if (Tick() - last_lease_ms_.load() >= kLeaseTimeoutSeconds * 1000) {
          lock.unlock();
          RequestStop("lease_expired", kExitOk);
          break;
        }
      }
    }

    if (stdin_thread.joinable()) {
      // 管道可能仍阻塞在 getline。取消同步读取并等待线程退出，不能让它访问析构后的状态。
      while (WaitForSingleObject(stdin_thread.native_handle(), 25) == WAIT_TIMEOUT) {
        if (reading_.load()) CancelSynchronousIo(stdin_thread.native_handle());
      }
      stdin_thread.join();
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
  static int64_t Tick() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
  }

  void RequestStop(const std::string& reason, int exit_code) {
    bool expected = false;
    if (stop_requested_.compare_exchange_strong(expected, true)) {
      input_.StopAll();
      if (started_ && clipboard_) clipboard_->LoseFocus();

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
    while (!stop_requested_.load()) {
      reading_.store(true);
      const bool got_line = !stop_requested_.load() && static_cast<bool>(std::getline(std::cin, line));
      reading_.store(false);
      if (!got_line || stop_requested_.load()) break;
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
      try {
        HandleCommand(type, j);
      } catch (...) {
        RequestStop("connect_failed", kExitConfigInvalid);
      }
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
      StartSession(std::move(cmd));
      return;
    }

    if (!started_.load()) {
      // 未收到合法 start_session 前忽略其他指令
      return;
    }

    if (type == "revoke_extra") {
      const auto extra = j.value("extra", "");
      if (j.value("session_id", "") != session_id_ ||
          (extra != "clipboard" && extra != "files" && !IsMediaExtra(extra))) {
        RequestStop("connect_failed", kExitUnauthorizedOrExpired);
        return;
      }
      bool enforced = false;
      if (std::find(extras_.begin(), extras_.end(), extra) != extras_.end()) {
        if (clipboard_ && (extra == "clipboard" || extra == "files")) {
          clipboard_->Revoke(extra);
          enforced = true;
        } else if (media_ && IsMediaExtra(extra)) {
          enforced = media_->Revoke(extra);
          refresh_ = true;
        } else if (panel_ && IsMediaExtra(extra)) {
          enforced = panel_->Revoke(extra);
        }
      }
      EmitJsonLine({{"type", "extra_revoked"}, {"session_id", session_id_},
                    {"extra", extra}, {"enforced_locally", enforced}});
      if (!enforced) RequestStop("connect_failed", kExitUnauthorizedOrExpired);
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
      if (clipboard_) clipboard_->Stop();
      if (!RevokeControlledMedia()) return;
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
        RequestStop("connect_failed", kExitUnauthorizedOrExpired);
        return;
      }
      if (cmd.should_stop || (role_ == "target" && !cmd.status_bar_visible)) {
        RequestStop(cmd.end_reason.empty() ? "lease_expired" : cmd.end_reason, kExitOk);
        return;
      }
      if (Tick() - last_lease_ms_.load() >= kLeaseTimeoutSeconds * 1000 || !ReceiveBinding(cmd)) {
        RequestStop("connect_failed", kExitUnauthorizedOrExpired);
        return;
      }
      last_lease_ms_.store(Tick());
      if (cmd.granted_mode == "view_only") {
        std::string current_mode;
        {
          std::lock_guard<std::mutex> lock(state_mutex_);
          current_mode = granted_mode_;
        }
        if (current_mode != "view_only") {
          input_.DowngradeToViewOnly();
          if (clipboard_) clipboard_->Stop();
          if (!RevokeControlledMedia()) return;
          viewer_.SetControlAllowed(false);
          {
            std::lock_guard<std::mutex> lock(state_mutex_);
            granted_mode_ = "view_only";
          }
          EmitModeChanged(session_id_, "view_only", true);
        }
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

  static bool IsMediaExtra(const std::string& extra) {
    return extra == "system_audio" || extra == "microphone" || extra == "display_settings";
  }

  bool RevokeControlledMedia() {
    viewer_control_ = false;
    refresh_ = true;
    if (!media_ || media_->Downgrade()) return true;
    RequestStop("connect_failed", kExitUnauthorizedOrExpired);
    return false;
  }

  void StartSession(StartSessionCmd cmd) {
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      session_id_ = cmd.session_id;
      role_ = cmd.role;
      granted_mode_ = cmd.granted_mode;
      screen_id_ = cmd.screen_id;
      topology_version_ = cmd.topology_version;
      peer_expected_ip_ = cmd.peer_expected_ip;
      local_expected_ip_ = cmd.local_expected_ip;
      connect_deadline_unix_ = cmd.connect_deadline_unix;
      connect_until_ = Tick() + (connect_deadline_unix_ - UnixNowSeconds()) * 1000;
    }
    extras_ = cmd.extras;
    auto has = [&](const char* item) {
      return std::find(extras_.begin(), extras_.end(), item) != extras_.end();
    };
    if (cmd.granted_mode == "control" && (has("clipboard") || has("files"))) {
      clipboard_ = std::make_unique<ClipboardBridge>(session_id_, cmd.granted_mode, extras_,
          [this](const char* stream, const std::string& packet) {
            if (stop_requested_ || !connected_ || Tick() - last_lease_ms_ >= kLeaseTimeoutSeconds * 1000)
              return -1;
            std::lock_guard<std::mutex> lock(peer_mutex_);
            if (!peer_) return -1;
            const int result = MiniRtcSendReliableDataFrame(peer_, packet.data(), packet.size(), stream);
            return result == MiniRtcSendWouldBlock ? 1 : result;
          });
      clips_ = std::make_unique<SessionClipboard>(*clipboard_, input_, session_id_, role_ == "admin",
          [this] { return Live() && (role_ == "admin" ? viewer_control_.load() : input_.IsControlAllowed()); });
      if (role_ == "admin") {
        viewer_control_ = true;
        clipboard_->LoseFocus();
        viewer_.BindClipboard(*clipboard_, [this] { return clips_->PasteFromViewer(nullptr); },
            has("files") ? std::function<bool(void*)>([this](void* h) { return clips_->PasteFromViewer(h); }) : nullptr,
            [this] { clips_->Blur(); });
        if (has("files")) viewer_.BindDropOut([this](int x, int y) { clips_->DropHere(x, y); });
      }
    }
    last_lease_ms_.store(Tick());
    started_.store(true);

    // 仅在核对全部授权屏与当前本机拓扑后建立采集器。
    approved_ = cmd.displays;
    if (role_ == "target") {
      std::string desk_reason;
      if (IsSecureDesktopOrLocked(desk_reason)) {
        EmitUacOrLocked(session_id_, desk_reason);
        RequestStop(desk_reason, kExitDesktopOrDisplayStop);
        return;
      }
      const auto displays = EnumerateDisplaysOffline();
      if (!BindDisplays(displays, cmd.topology_version)) {
        EmitScreenChanged(session_id_, "display_changed");
        RequestStop("display_changed", kExitDesktopOrDisplayStop);
        return;
      }
      input_.Configure(targets_, granted_mode_ == "control");
    }

    if (std::any_of(extras_.begin(), extras_.end(), IsMediaExtra)) BindMedia();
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
    // 首帧后使用 MiniRTC 动态调整编码，实收帧率由查看器独立统计。
    params.video_frame_rate = 30;
    params.video_degradation_preference =
        MiniRtcVideoDegradationPreferenceBalanced;
    params.on_signal_exchange = &SessionController::Exchange;
    params.user_id = "";
    params.user_data = this;
    params.on_signal_status = &SessionController::OnSignalStatusStatic;
    if (role_ == "admin") {
      // 官方查看器先注册一次临时设备，再用同一把进程内密钥登录 C- 身份。
      MiniRtcParams registration = params;
      registration.on_signal_status = [](MiniRtcSignalStatus status, const char*, size_t, void* data) {
        auto* self = static_cast<SessionController*>(data);
        if (status == MiniRtcSignalConnecting || self->registered_.load()) return;
        if (status == MiniRtcSignalConnected) self->registered_.store(true);
        else self->RequestStop("connect_failed", kExitDirectConnectFailed);
        self->cv_.notify_all();
      };
      auto* temporary = MiniRtcCreatePeer(&registration);
      if (temporary && MiniRtcInit(temporary) == 0) {
        std::unique_lock<std::mutex> lock(cv_mutex_);
        cv_.wait_for(lock, std::chrono::seconds(4),
                     [this] { return registered_.load() || stop_requested_.load(); });
      }
      if (temporary) MiniRtcDestroyPeer(&temporary);
      if (!registered_ || stop_requested_) {
        RequestStop("connect_failed", kExitDirectConnectFailed);
        return;
      }
      login_.AsViewer();
      params.user_id = login_.id().c_str();
    }
    params.on_connection_status = &SessionController::OnConnectionStatusStatic;
    if (role_ == "admin") params.on_net_status_report = &SessionController::OnNetwork;
    params.on_receive_audio_buffer = &SessionController::OnAudio;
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
      for (const auto& d : approved_) {
        if (MiniRtcAddVideoStream(peer, d.screen_id.c_str()) != 0) {
          RequestStop("connect_failed", kExitDirectConnectFailed);
          return;
        }
      }
    }
    MiniRtcAddDataStream(peer, kControlStreamId, true);
    if (clipboard_) {
      // PNG 与文件共用原版按需传输流，收到清单时按实际类型再次授权。
      if ((has("clipboard") && MiniRtcAddDataStream(peer, crossdesk::kClipboardStream, true)) ||
          MiniRtcAddDataStream(peer, crossdesk::kClipboardFilesStream, true)) {
        RequestStop("connect_failed", kExitDirectConnectFailed);
        return;
      }
    }

    for (bool mic : {false, true}) {
      if (!has(mic ? "microphone" : "system_audio")) continue;
      const char* stream = mic ? crossdesk::kMicrophoneStream : crossdesk::kHostAudioStream;
      int rc = (mic == (role_ == "admin"))
        ? MiniRtcAddAudioStreamWithContentType(peer, stream, mic ? MiniRtcAudioContentTypeSpeech :
              MiniRtcAudioContentTypeStereoSystemAudio)
        : MiniRtcSetAudioReceiveChannels(peer, stream, mic ? 1 : 2);
      if (rc) { RequestStop("connect_failed", kExitDirectConnectFailed); return; }
    }

    if (MiniRtcInit(peer) != 0) {
      if (!stop_requested_.load()) {
        EmitError(session_id_, "MINIRTC_INIT_FAILED",
                  "启动受管信令连接失败", true);
        RequestStop("connect_failed", kExitDirectConnectFailed);
      }
      return;
    }

    if (role_ == "target") {
      // 待官方消费和对端身份均已核对后，由监控线程开启获准屏。
      capture_pending_.store(true);
    } else {
      ViewerInfo info;
      info.name = cmd.viewer_name;
      info.device = cmd.viewer_device;
      for (const auto& d : approved_)
        info.displays.push_back({1 + std::stoi(d.screen_id.substr(7)), int(d.width),
                                 int(d.height), d.is_primary});
      viewer_.Start(std::move(info), granted_mode_ == "control",
          [this](const nlohmann::json& evt) { SendControlEvent(evt); },
          [this]() { RequestStop("admin_ended", kExitOk); }, panel_.get());
    }
  }

  bool BindDisplays(const std::vector<DisplayMeta>& all, const std::string& version) {
    if (approved_.empty() || TopologyVersion(all) != version) return false;
    targets_.clear();
    for (const auto& d : approved_) {
      DisplayMeta current;
      if (!FindDisplayById(all, d.screen_id, current) || d.width != current.width ||
          d.height != current.height || d.scale_percent != current.scale_percent ||
          d.is_primary != current.is_primary) return false;
      targets_.push_back(current);
      captures_.push_back(std::make_unique<ScreenCapture>());
    }
    return true;
  }

  void BeginCapture() {
    for (size_t i = 0; i < targets_.size(); ++i) {
      if (stop_requested_.load()) return;
      const bool cap_ok = captures_[i]->Start(
          targets_[i], topology_version_, config_.max_stream_height,
          config_.fallback_stream_height, fps_.load(),
          [this, id = targets_[i].screen_id](const uint8_t* nv12, size_t size, uint32_t w, uint32_t h) {
            OnCapturedFrame(id, nv12, size, w, h);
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
        EmitError(session_id_, "CAPTURE_INIT_FAILED", "启动获准屏采集失败", true);
        RequestStop("display_changed", kExitDesktopOrDisplayStop);
        return;
      }
    }
  }

  void OnCapturedFrame(const std::string& id, const uint8_t* nv12, size_t size, uint32_t w,
                       uint32_t h) {
    if (!Live()) return;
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
    MiniRtcSendVideoFrame(peer, &frame, id.c_str());
  }

  bool Live() const {
    return connected_ && !stop_requested_ && Tick() - last_lease_ms_ < kLeaseTimeoutSeconds * 1000;
  }

  bool SendControlEvent(const nlohmann::json& evt) {
    if (!Live()) return false;
    auto kind = evt.value("kind", "");
    if (kind != "video" && kind != "media" && kind != "audio") {
      std::lock_guard<std::mutex> lock(state_mutex_);
      if (granted_mode_ != "control") return false;
    }
    if (clips_ && evt.value("copy", false)) clips_->Expect(GetForegroundWindow(), GetClipboardSequenceNumber());
    const std::string payload = evt.dump();
    std::lock_guard lock(peer_mutex_);
    return peer_ && MiniRtcSendReliableDataFrame(peer_, payload.data(), payload.size(), kControlStreamId) == 0;
  }

#include "session_media.inl"

  bool SendSignal(const nlohmann::json& request) {
    auto wire = request.dump();
    std::lock_guard<std::mutex> lock(peer_mutex_);
    return peer_ && MiniRtcSendSignalMessage(peer_, wire.data(), wire.size()) == 0;
  }

  bool ReceiveBinding(const SyncLeaseCmd& cmd) {
    if (cmd.viewer_id.empty() && cmd.handoff.is_null()) return true;
    if (role_ == "target") {
      if (!cmd.handoff.is_null() || cmd.viewer_id.rfind("C-", 0) != 0 ||
          !DeviceId(cmd.viewer_id.substr(2))) return false;
      {
        std::lock_guard<std::mutex> lock(state_mutex_);
        if (once_) return remote_user_id_ == cmd.viewer_id;
        if (!signal_connected_.load()) return true;  // 续期在签发前会重复提供查看器标识
        remote_user_id_ = cmd.viewer_id;
        once_ = std::make_unique<OnceInvite>(session_id_, login_.id(), remote_user_id_);
      }
      return SendSignal(once_->Request("issue"));
    }
    if (!cmd.viewer_id.empty() || !signal_connected_.load() || !cmd.handoff.is_object())
      return false;
    auto& offer = cmd.handoff;
    auto host = offer.value("host_id", "");
    auto code = offer.value("code", "");
    if (offer.value("viewer_id", "") != login_.id() || !DeviceId(host) ||
        !offer.contains("invite_id") || offer.value("invite_id", "").empty() ||
        code.size() != 8 || code.find_first_not_of("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") != std::string::npos)
      return false;
    {
      std::lock_guard<std::mutex> lock(state_mutex_);
      if (!remote_user_id_.empty()) return false;
      remote_user_id_ = host;
    }
    auto destination = host + "@invite:" + code;
    SecureClearString(code);
    std::lock_guard<std::mutex> lock(peer_mutex_);
    const bool ok = peer_ && MiniRtcJoinConnection(peer_, destination.c_str()) == 0;
    SecureClearString(destination);
    return ok;
  }

  bool TryRevokeUnusedInvite() {
    std::unique_lock<std::mutex> lock(state_mutex_);
    if (!once_ || !signal_connected_.load() || invite_used_) return false;
    // 取消可能早于签发回执。只向同一设备撤销已核实的这一代。
    if (!replies_.wait_for(lock, std::chrono::milliseconds(600),
                           [this] { return !once_->generation().empty(); }) || invite_used_)
      return false;
    for (const std::string action : {"revoke", "status"}) {
      awaiting_ = action;
      const auto request = once_->Request(action);
      lock.unlock();
      if (!SendSignal(request)) return false;
      lock.lock();
      if (!replies_.wait_for(lock, std::chrono::milliseconds(700),
                             [this] { return awaiting_.empty() || invite_used_; }) || invite_used_)
        return false;
    }
    return true;
  }

  // 通过 MiniRTC 的正式交换回调处理挑战；在传输层接收 offer/join 前核对对端。
  static int Exchange(MiniRtcSignalExchangeStage stage, const char* data, size_t n,
                      char* response, size_t capacity, void* context) {
    auto* self = static_cast<SessionController*>(context);
    try {
      auto j = nlohmann::json::parse(data, data + n);
      auto type = j.at("type").get<std::string>();
      nlohmann::json reply;
      if (stage == MiniRtcSignalExchangeStagePrepareLogin) {
        reply = self->login_.Prepare(j);
      } else if (type == "login_challenge") {
        reply = self->login_.Answer(j);
      } else if (type == "login") {
        return self->login_.Accept(j) ? 0 : -1;
      } else {
        std::lock_guard<std::mutex> lock(self->state_mutex_);
        if (type == "device_invite" && self->once_) {
          auto& once = *self->once_;
          if (once.Issued(j)) {
            if (!self->stop_requested_)
              EmitJsonLine({{"type","once_issued"}, {"session_id", self->session_id_},
                            {"handoff", once.Offer(j)}});
          } else if (!self->invite_used_ && once.Used(j)) {
            self->invite_used_ = true;
            EmitJsonLine({{"type","once_consumed"}, {"session_id", self->session_id_},
                          {"consumed_id", once.generation()}});
          } else if (!self->awaiting_.empty() && once.EmptyReply(j, self->awaiting_)) {
            self->awaiting_.clear();
          }
          self->replies_.notify_all();
        } else if (type == "user_join_transmission") {
          if (self->role_ != "target" || !self->invite_used_ ||
              j.value("status","") != "success" ||
              j.value("user_id","") != self->remote_user_id_ ||
              j.value("transmission_id","") != self->login_.id()) return -1;
          self->matched_ = true;
        } else if (type == "offer") {
          if (self->role_ != "admin" || self->remote_user_id_.empty() ||
              j.value("remote_user_id","") != self->remote_user_id_ ||
              j.value("transmission_id","") != self->remote_user_id_) return -1;
          self->matched_ = true;
        }
        return 0;
      }
      if (!reply.is_object()) return -1;
      auto wire = reply.dump();
      if (wire.size() > capacity) return -1;
      std::memcpy(response, wire.data(), wire.size());
      return static_cast<int>(wire.size());
    } catch (...) {
      return -1;
    }
  }

  static void OnSignalStatusStatic(MiniRtcSignalStatus status, const char*,
                                   const size_t, void* context) {
    auto* self = static_cast<SessionController*>(context);
    if (status == MiniRtcSignalConnecting || self->stop_requested_) return;
    if (status != MiniRtcSignalConnected) {
      self->signal_connected_.store(false);
      self->RequestStop("connect_failed", kExitDirectConnectFailed);
      return;
    }
    self->signal_connected_.store(true);
    if (self->role_ == "admin")
      EmitJsonLine({{"type","viewer_ready"}, {"session_id",self->session_id_},
                    {"viewer_id",self->login_.id()}});
  }

  bool MatchesPeer(const char* id, size_t n) {
    std::lock_guard<std::mutex> lock(state_mutex_);
    return matched_ && id && remote_user_id_ == std::string(id, n);
  }

  bool ShutdownResources() {
    if (resources_cleaned_.exchange(true)) return invite_revoked_.load();
    if (media_ && !media_->Stop())
      EmitError(session_id_, "MEDIA_STOP_FAILED", "无法确认音频停止或显示恢复，已结束协助", true);
    if (!display_.Recover())
      EmitError(session_id_, "DISPLAY_RESTORE_FAILED", "显示器已变化，未覆盖本机设置", true);
    if (clipboard_) clipboard_->Stop();
    for (auto& capture : captures_) capture->StopAndClear();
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
    SecureClearString(remote_user_id_);
  }

  static void OnConnectionStatusStatic(MiniRtcConnectionStatus status,
                                       const char* remote, size_t n, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || self->stop_requested_) return;
    if (status == MiniRtcConnectionConnected) {
      if (!self->MatchesPeer(remote, n)) {
        self->RequestStop("connect_failed", kExitUnauthorizedOrExpired);
        return;
      }
      self->connected_.store(true);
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

  // 不复制端点、登录标识等敏感字段。初始登录回调的零计数不是测量结果。
  static void OnNetwork(const char*, size_t, MiniRtcTraversalMode path,
                        const MiniRtcNetTrafficStats* report, const char* remote,
                        size_t n, void* context) {
    auto* self = static_cast<SessionController*>(context);
    if (!self || !report || self->stop_requested_ || !self->connected_ ||
        !self->MatchesPeer(remote, n) || path == MiniRtcTraversalUnknown) return;
    ViewerStats stats;
    stats.direct = path == MiniRtcTraversalP2P;
    stats.encrypted = report->srtp_active;
    stats.rtt = report->rtt_ms;
    const auto& video = report->video_inbound_stats;
    if (video.rtp_packet_count) {
      stats.bitrate = video.bitrate;
      if (video.bitrate) stats.loss = video.loss_rate;
    }
    stats.decoder.assign(report->video_decoder,
        strnlen_s(report->video_decoder, sizeof(report->video_decoder)));
    self->viewer_.UpdateNetwork(std::move(stats));
  }

  static void OnReceiveVideoFrameStatic(const MiniRtcVideoFrame* video_frame,
                                        const char* remote, size_t n, const char* stream,
                                        size_t len, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || !video_frame || self->stop_requested_.load() ||
        self->role_ != "admin" || !self->connected_ || !self->MatchesPeer(remote,n) ||
        !stream || len > 10) return;
    const auto it = std::find_if(self->approved_.begin(), self->approved_.end(),
        [&](const auto& d) { return d.screen_id == std::string_view(stream, len); });
    if (it == self->approved_.end()) return;
    const int screen = 1 + std::stoi(it->screen_id.substr(7));
    const auto w = video_frame->width, h = video_frame->height;
    if (w < 2 || h < 2 || (w | h) & 1 || w > 65535 || h > 65535) return;
    if (video_frame->data && video_frame->size >= static_cast<size_t>(w) * h * 3 / 2) {
      self->frame_width_ = w;
      self->frame_height_ = h;
      self->viewer_.PushScreenFrame(screen,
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
        self->frame_width_ = w;
        self->frame_height_ = h;
        self->viewer_.PushScreenFrame(screen, tmp.data(), tmp.size(), video_frame->width,
                                    video_frame->height);
      }
      SecureZeroMemory(tmp.data(), tmp.size());
    }
  }

  static void OnReceiveDataBufferStatic(const char* data, size_t size,
                                        const char* remote, size_t n, const char* stream,
                                        size_t len, void* user_data) {
    auto* self = static_cast<SessionController*>(user_data);
    if (!self || !data || size == 0 || self->stop_requested_.load() ||
        !self->connected_ || !self->MatchesPeer(remote,n) || !stream) {
      return;
    }
    const std::string channel(stream, len);
    if (self->clipboard_ &&
        (channel == crossdesk::kClipboardStream || channel == crossdesk::kClipboardFilesStream)) {
      if (Tick() - self->last_lease_ms_ < kLeaseTimeoutSeconds * 1000)
        self->clipboard_->Receive(channel, data, size);
      return;
    }
    if (channel != kControlStreamId || size > 65536) return;
    const auto j = nlohmann::json::parse(data, data + size, nullptr, false);
    if (j.is_discarded() || !j.is_object() || Tick() - self->last_lease_ms_ >= kLeaseTimeoutSeconds * 1000)
      return;
    if (!j.contains("kind") || !j.at("kind").is_string()) return;
    if ((self->panel_ && j.at("kind") == "media") ||
        (self->media_ && (j.at("kind") == "audio" || j.at("kind") == "display"))) {
      std::lock_guard lock(self->inbox_mutex_);
      if (self->messages_.size() < 64) self->messages_.push_back(j);
      return;
    }
    if (self->role_ != "target") return;
    if (j.at("kind") == "video") {
      if (!j.contains("rate_index") || !j.at("rate_index").is_number_unsigned() ||
          !j.contains("quality") || !j.at("quality").is_number_unsigned() ||
          !j.contains("preference") || !j.at("preference").is_number_unsigned() ||
          !j.contains("cursor") || !j.at("cursor").is_boolean() ||
          j.at("quality") > 2 || j.at("preference") > 2 ||
          j.at("rate_index") >= crossdesk::kVideoFrameRates.size()) return;
      const auto fps = crossdesk::kVideoFrameRates[j.at("rate_index").get<size_t>()];
      std::lock_guard lock(self->peer_mutex_);
      if (!self->peer_ || MiniRtcUpdateVideoSettings(self->peer_, remote, n,
              static_cast<MiniRtcVideoQuality>(j.at("quality").get<int>()), fps,
              j.at("preference").get<uint8_t>()) != 0) return;
      self->fps_ = fps;
      for (auto& capture : self->captures_) capture->SetVideo(fps, j.at("cursor").get<bool>());
      return;
    }
    bool coord_mismatch = false;
    if (j.at("kind") == "drag_out" && self->clips_) {
      if (self->clips_->DragOut()) {
        // 取消员工端尚未结束的本机拖动。跨机只发原版复制清单。
        bool ignored = false;
        auto cancel = j;
        cancel["vk"] = int(VK_ESCAPE);
        cancel["kind"] = "key_down";
        self->input_.HandleRemoteInputJson(cancel, ignored);
        cancel["kind"] = "key_up";
        self->input_.HandleRemoteInputJson(cancel, ignored);
      }
      return;
    }
    const bool copy = self->clips_ && j.at("kind") == "key_down" &&
        j.contains("vk") && j.at("vk") == int('C') && self->input_.ControlKeyDown();
    const auto before = copy ? GetClipboardSequenceNumber() : 0;
    HWND origin = copy ? GetForegroundWindow() : nullptr;
    if (self->input_.HandleRemoteInputJson(j, coord_mismatch) && copy)
      self->clips_->Expect(origin, before);
    if (coord_mismatch) {
      self->input_.DowngradeToViewOnly();
      if (self->clipboard_) self->clipboard_->Stop();
      if (!self->RevokeControlledMedia()) return;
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
  std::atomic<bool> reading_{false};
  std::atomic<bool> signal_connected_{false};
  std::atomic<bool> connected_{false};
  std::atomic<bool> stop_requested_{false};
  std::atomic<bool> resources_cleaned_{false};
  std::atomic<bool> stopped_emitted_{false};
  std::atomic<bool> invite_revoked_{false};
  std::atomic<int64_t> last_lease_ms_{0};
  std::atomic<bool> registered_{false}, capture_pending_{false};
  std::atomic<uint32_t> frame_width_{0}, frame_height_{0};
  bool reported_ = false;
  bool matched_ = false;
  DeviceLogin login_;
  std::unique_ptr<OnceInvite> once_;
  std::condition_variable replies_;
  std::string awaiting_;

  std::mutex cv_mutex_;
  std::condition_variable cv_;

  std::mutex state_mutex_;
  std::string session_id_;
  std::string role_;
  std::string granted_mode_;
  std::string screen_id_, topology_version_;
  std::string local_expected_ip_;
  std::string peer_expected_ip_;
  std::string remote_user_id_;
  bool invite_used_ = false;
  int64_t connect_deadline_unix_ = 0;
  int64_t connect_until_ = 0;
  std::string stop_reason_;
  int exit_code_ = kExitOk;
  std::vector<DisplayMeta> approved_, targets_;
  std::atomic<uint32_t> fps_{30};

  std::mutex peer_mutex_;
  MiniRtcPeerPtr* peer_ = nullptr;

  std::vector<std::unique_ptr<ScreenCapture>> captures_;
  InputInjector input_;
  std::vector<std::string> extras_;
  std::unique_ptr<ClipboardBridge> clipboard_;
  std::unique_ptr<SessionClipboard> clips_;
  SessionAudio audio_;
  SessionDisplay display_;
  std::mutex inbox_mutex_;
  std::deque<nlohmann::json> messages_;
  std::atomic<bool> refresh_{false}, viewer_control_{false};
  std::unique_ptr<MediaSession> media_;
  std::unique_ptr<ViewerMedia> panel_;
  ViewerWindow viewer_;
};

}  // namespace

int RunSessionMode(const std::string& config_path, const RuntimeConfig& config) {
  SessionController controller(config_path, config);
  return controller.Run();
}

}  // namespace shangheng::assist

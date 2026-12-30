// 由 SessionController 持有。只有目标端批准后才注册相应的 MiniRTC 音频流。
  bool AudioDevice(bool mic, bool on) {
    if (on && !Live()) return false;
    if (mic != (role_ == "admin")) return audio_.Playback(mic, on);
    return audio_.Capture(mic, on, [this, mic](const char* pcm, size_t bytes) {
      if (!Live()) return;
      std::lock_guard lock(peer_mutex_);
      if (!peer_ || !Live()) return;
      MiniRtcAudioFrame frame{pcm, bytes, 0};
      MiniRtcSendAudioFrame(peer_, &frame, mic ? crossdesk::kMicrophoneStream : crossdesk::kHostAudioStream);
    });
  }

  static void OnAudio(const char* data, size_t bytes, const char* remote, size_t n,
                      const char* stream, size_t len, void* user) {
    auto* self = static_cast<SessionController*>(user);
    if (!self || !data || !stream || !self->Live() || !self->MatchesPeer(remote, n)) return;
    const bool mic = self->role_ == "target";
    if (std::string_view(stream, len) != (mic ? crossdesk::kMicrophoneStream : crossdesk::kHostAudioStream))
      return;
    if (mic && self->media_ && bytes == 960)
      self->media_->Packet(self->session_id_, true, reinterpret_cast<const int16_t*>(data), bytes / 2);
    if (!mic && self->panel_ && bytes == 1920) self->audio_.Play(data, bytes);
  }

  void BindMedia() {
    auto has = [&](const char* key) {
      return std::find(extras_.begin(), extras_.end(), key) != extras_.end();
    };
    auto audio = [this](bool mic, bool on) { return AudioDevice(mic, on); };
    if (role_ == "admin") {
      panel_ = std::make_unique<ViewerMedia>(has("system_audio"), has("microphone"), has("display_settings"),
          audio, [this](const auto& event) { return SendControlEvent(event); });
      return;
    }
    MediaPorts ports;
    ports.authorized = [this] { return Live(); };
    ports.status = [this](const std::string& item, bool active) {
      EmitJsonLine({{"type", "media_state"}, {"session_id", session_id_},
                    {"extra", item}, {"active", active}});
    };
    ports.stream = audio;
    ports.pcm = [this](const auto&, const int16_t* data, size_t count) {
      return audio_.Play(data, count * sizeof(int16_t));
    };
    std::vector<MediaScreen> screens;
    if (has("display_settings")) {
      screens = display_.Open(targets_, topology_version_);
      ports.read = [this](int n) { return display_.Read(n); };
      ports.apply = [this](const MediaScreen& from, const MediaScreen& to) {
        input_.Map({});
        for (auto& capture : captures_) capture->StopAndClear();
        if (!display_.Apply(from, to, targets_, topology_version_)) return false;
        if (Live()) {
          input_.Map(targets_);
          capture_pending_ = true;
        }
        return true;
      };
    }
    MediaCapabilities caps{2, has("system_audio") && SessionAudio::Supports(false, false),
        has("microphone") && SessionAudio::Supports(false, true), !screens.empty(), !screens.empty()};
    media_ = std::make_unique<MediaSession>(session_id_, granted_mode_ == "control", extras_, screens,
        MediaCapabilities{2, true, true, true, true}, caps, std::move(ports));
  }

  // 设备操作在会话线程执行，RTC 回调不等待设备启动、显示切换或文件传输。
  void PumpMedia() {
    if (!panel_ && !media_) return;
    std::deque<nlohmann::json> messages;
    {
      std::lock_guard lock(inbox_mutex_);
      messages.swap(messages_);
    }
    try {
      for (const auto& message : messages) {
        if (!Live()) break;
        if (media_ && message.at("kind") == "audio") {
          bool mic = message.at("mic"), on = message.at("on");
          auto current = media_->State(0);
          if ((mic ? current.microphone : current.sound) != on && !media_->Toggle(mic)) {
            RequestStop("connect_failed", kExitUnauthorizedOrExpired);
            return;
          }
        } else {
          int n = message.at("screen");
          if (n < 1 || n > 32 || std::none_of(approved_.begin(), approved_.end(), [n](const auto& d) {
                return d.screen_id == "Display" + std::to_string(n - 1);
              })) continue;
          if (panel_) panel_->Update(n, message);
          else if (input_.IsControlAllowed()) {
            int w = message.at("width"), h = message.at("height"), scale = message.at("scale");
            if (!(w == 0 && h == 0 && scale == 0 ? media_->Restore(n) : media_->Change(n, w, h, scale))) {
              RequestStop("display_changed", kExitDesktopOrDisplayStop);
              return;
            }
            refresh_ = true;
          }
        }
      }
      if (media_ && refresh_.exchange(false)) {
        for (const auto& d : approved_) {
          int n = std::stoi(d.screen_id.substr(7)) + 1;
          const auto m = media_->State(n);
          if (!SendControlEvent({{"kind","media"}, {"screen",n}, {"width",m.width}, {"height",m.height},
              {"original_width",m.original_width}, {"original_height",m.original_height}, {"scale",m.scale},
              {"revision",m.revision}, {"changed",m.changed}, {"modes",m.modes}, {"scales",m.scales},
              {"sound",m.sound_reason.empty()}, {"mic",m.mic_reason.empty()}})) refresh_ = true;
        }
      }
    } catch (const std::exception&) {
      RequestStop("connect_failed", kExitUnauthorizedOrExpired);
    }
  }

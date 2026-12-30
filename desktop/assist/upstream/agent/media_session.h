#pragma once

#include "media_controls.h"

#include <display_resolution.h>
#include <stream_names.h>
#include <system_audio_format.h>

#include <algorithm>
#include <functional>
#include <map>
#include <mutex>
#include <optional>

namespace shangheng::assist {

struct MediaCapabilities {
  int protocol = 0;
  bool system_audio = false, microphone = false, resolution = false, scale = false;
};

// 屏号只用于界面路由。变更必须匹配原生标识、拓扑、完整现况和最近一次请求。
struct MediaScreen {
  crossdesk::DisplayResolutionInfo display;
  std::string topology, session;
  uint64_t request = 0;
  bool reversible = false, traceable = false;
  bool operator==(const MediaScreen& other) const {
    return display == other.display && topology == other.topology && session == other.session &&
           request == other.request && reversible == other.reversible && traceable == other.traceable;
  }
};

// 每个会话拥有独立端点。回调同步完成且不重入。apply 必须核对预期现况再原子应用，
// 由设备独立回读变更归属。未提供可靠端点时不触碰系统设备或注册音频流。
struct MediaPorts {
  std::function<bool()> authorized;
  std::function<void(const std::string&, bool)> status;
  std::function<bool(bool microphone, bool open)> stream;
  std::function<bool(const std::string&, const int16_t*, size_t)> pcm;
  std::function<std::optional<MediaScreen>(int)> read;
  std::function<bool(const MediaScreen&, const MediaScreen&)> apply;
};

class MediaSession final : public MediaControls {
 public:
  MediaSession(std::string session, bool control, const std::vector<std::string>& extras,
               const std::vector<MediaScreen>& approved, MediaCapabilities admin,
               MediaCapabilities target, MediaPorts ports)
      : id_(std::move(session)), ports_(std::move(ports)) {
    auto has = [&](const char* key) {
      return !id_.empty() && std::find(extras.begin(), extras.end(), key) != extras.end();
    };
    compatible_ = admin.protocol == 2 && target.protocol == 2;
    audio_[0] = {has("system_audio"), admin.system_audio && target.system_audio};
    audio_[1] = {control && has("microphone"), admin.microphone && target.microphone};
    display_ = control && has("display_settings");
    resolution_ = admin.resolution && target.resolution;
    scale_ = admin.scale && target.scale;
    for (const auto& screen : approved) {
      int n = screen.display.display_id;
      if (n <= 0 || !screens_.emplace(n, Screen{screen, screen}).second) {
        display_ = false;
        break;
      }
    }
  }
  ~MediaSession() override { Stop(); }

  MediaOptions State(int n) const override {
    std::lock_guard guard(lock_);
    MediaOptions out;
    out.sound = audio_[0].active;
    out.microphone = audio_[1].active;
    out.sound_reason = AudioReason(false);
    out.mic_reason = AudioReason(true);
    auto found = screens_.find(n);
    if (found == screens_.end()) return out;
    const auto& s = found->second;
    const auto& d = s.now.display;
    out.width = d.current.width;
    out.height = d.current.height;
    out.scale = d.ScalePercent();
    out.original_width = s.original.display.current.width;
    out.original_height = s.original.display.current.height;
    out.changed = s.changed();
    out.revision = s.revision;
    out.display_reason = DisplayReason(s);
    if (out.display_reason.empty()) {
      if (Resolution(s)) {
        out.modes.emplace_back(out.original_width, out.original_height);
        for (auto mode : d.modes)
          if (crossdesk::ValidDisplayResolution(mode) && !(mode == s.original.display.current))
            out.modes.emplace_back(mode.width, mode.height);
      }
      if (Scale(s)) out.scales = d.scale_percentages;
    }
    return out;
  }

  bool Toggle(bool mic) override {
    std::lock_guard guard(lock_);
    if (!Live() || !AudioReason(mic).empty()) return false;
    if (!SetAudio(mic, !audio_[mic].active)) {
      Finish();
      return false;
    }
    return true;
  }

  // 原版 MiniRTC 每包 10 ms。员工端系统声音为双声道，管理员麦克风为单声道。
  bool Packet(const std::string& session, bool from_admin, const int16_t* data, size_t samples) {
    std::lock_guard guard(lock_);
    if (session != id_ || !Live() || !audio_[from_admin].active || !data) return false;
    namespace format = crossdesk::system_audio;
    if (samples != size_t(format::kSamplesPerPacket * (from_admin ? 1 : format::kChannels)) ||
        (!from_admin && !format::ValidPcmSize(samples * sizeof(int16_t)))) return false;
    if (ports_.pcm(from_admin ? crossdesk::kMicrophoneStream : crossdesk::kHostAudioStream,
                   data, samples)) return true;
    if (!SetAudio(from_admin, false)) Finish();
    return false;
  }

  bool Change(int n, int width, int height, int percent) override {
    std::lock_guard guard(lock_);
    auto it = screens_.find(n);
    if (it == screens_.end() || !Live() || !DisplayReason(it->second).empty()) return false;
    auto& s = it->second;
    auto desired = s.now.display;
    crossdesk::DisplayResolutionChange change{n, desired.display_key, {width, height}};
    if (!(desired.current == change.resolution) &&
        (!Resolution(s) || !crossdesk::ValidDisplayResolution(change.resolution) ||
         !crossdesk::SupportsDisplayResolution(desired, change))) return false;
    if (percent != desired.ScalePercent()) {
      if (!Scale(s) || !desired.SupportsScale(percent)) return false;
      desired.scale_percent = percent == s.original.display.ScalePercent()
                                  ? s.original.display.scale_percent : percent;
    }
    desired.current = change.resolution;
    return Commit(s, desired);
  }

  bool Restore(int n) override {
    std::lock_guard guard(lock_);
    auto it = screens_.find(n);
    return it != screens_.end() && Live() && DisplayReason(it->second).empty() &&
           Commit(it->second, it->second.original.display);
  }
  bool Check() override {
    std::lock_guard guard(lock_);
    if (!Live()) return false;
    if (display_ && ports_.read) {
      for (const auto& [_, s] : screens_)
        if (!Matches(s)) {
          failure_ = L"显示器已变化，协助已停止";
          Finish();
          return false;
        }
    }
    return true;
  }
  void Silence() override {
    std::lock_guard guard(lock_);
    if (!SetAudio(true, false) || !SetAudio(false, false)) Finish();
  }
  bool Revoke(const std::string& item) {
    std::lock_guard guard(lock_);
    if (ended_) return false;
    bool ok = false;
    if (item == "display_settings" && display_) {
      display_ = false;
      ok = RestoreAll();
    } else if (item == "system_audio" || item == "microphone") {
      bool mic = item == "microphone";
      if (!audio_[mic].granted) return false;
      audio_[mic].granted = false;
      ok = SetAudio(mic, false);
    }
    if (!ok) Finish();
    return ok;
  }
  bool Downgrade() override {
    std::lock_guard guard(lock_);
    audio_[1].granted = display_ = false;
    if (!ended_ && SetAudio(true, false) && RestoreAll()) return true;
    Finish();
    return false;
  }
  bool Stop() override {
    std::lock_guard guard(lock_);
    return Finish();
  }

 private:
  struct Channel { bool granted, supported, active = false; };
  struct Screen {
    MediaScreen original, now;
    uint64_t revision = 0;
    bool changed() const { return !(original.display == now.display); }
  };
  std::string id_;
  MediaPorts ports_;
  mutable std::mutex lock_;
  Channel audio_[2]{};
  std::map<int, Screen> screens_;
  bool compatible_, display_, resolution_, scale_, ended_ = false, cleaned_ = false;
  std::wstring failure_;

  bool Live() {
    if (ended_) return false;
    if (ports_.authorized && ports_.authorized()) return true;
    Finish();
    return false;
  }
  std::wstring AudioReason(bool mic) const {
    if (ended_ || !audio_[mic].granted) return L"未授权";
    if (!compatible_) return L"版本不支持";
    if (!audio_[mic].supported || !ports_.stream || !ports_.pcm ||
        !ports_.authorized || !ports_.status) return L"设备不支持";
    return {};
  }
  bool SetAudio(bool mic, bool on) {
    auto& active = audio_[mic].active;
    if (active == on) return true;
    if (!ports_.stream(mic, on)) return false;
    active = on;
    ports_.status(mic ? "microphone" : "system_audio", on);
    return true;
  }
  bool Resolution(const Screen& s) const {
    const auto& d = s.original.display;
    return resolution_ && d.modes.size() > 1 &&
           d.modes.size() <= crossdesk::kMaxDisplayResolutionModes &&
           crossdesk::SupportsDisplayResolution(d, {d.display_id, d.display_key, d.current});
  }
  bool Scale(const Screen& s) const {
    const auto& d = s.original.display;
    return scale_ && d.scale_percentages.size() > 1 &&
           d.scale_percentages.size() <= crossdesk::kMaxDisplayScaleOptions &&
           std::is_sorted(d.scale_percentages.begin(), d.scale_percentages.end()) &&
           d.scale_percentages.front() > 0 && d.SupportsScale(d.ScalePercent());
  }
  std::wstring DisplayReason(const Screen& s) const {
    if (!failure_.empty()) return failure_;
    if (ended_ || !display_) return L"未授权";
    if (!compatible_) return L"版本不支持";
    const auto& m = s.original;
    if (!m.traceable || m.topology.empty() || !crossdesk::ValidDisplayResolutionPreference(
            m.display.CurrentPreference()))
      return L"无法核验变更来源";
    if (!m.reversible || !ports_.read || !ports_.apply || !ports_.status || !ports_.authorized)
      return L"无法可靠恢复";
    if (!Matches(s)) return L"显示器已变化";
    if (!Resolution(s) && !Scale(s)) return L"设备不支持";
    return {};
  }
  bool Matches(const Screen& s) const {
    return ports_.read(s.now.display.display_id) == s.now;
  }
  bool Write(Screen& s, const crossdesk::DisplayResolutionInfo& desired) {
    if (!Matches(s)) return false;
    if (s.now.display == desired) return true;
    MediaScreen next = s.now;
    next.display = desired;
    next.session = id_;
    ++next.request;
    if (!ports_.apply(s.now, next) || !(ports_.read(next.display.display_id) == next)) return false;
    s.now = std::move(next);
    ++s.revision;
    return true;
  }
  bool AnyChanged() const {
    return std::any_of(screens_.begin(), screens_.end(), [](auto& p) { return p.second.changed(); });
  }
  bool Commit(Screen& s, const crossdesk::DisplayResolutionInfo& desired) {
    bool previous = AnyChanged();
    if (!Write(s, desired)) {
      failure_ = L"无法核验显示变更，协助已停止";
      Finish();
      return false;
    }
    if (previous != AnyChanged()) ports_.status("display_settings", !previous);
    return true;
  }
  bool RestoreAll() {
    if (!AnyChanged()) return true;
    bool ok = true;
    for (auto& [_, s] : screens_) {
      // 外部拔插或改动不能写回旧模式。逐屏核对，不能覆盖其他会话和员工的调整。
      if (s.changed() && !Write(s, s.original.display)) ok = false;
    }
    if (ok) ports_.status("display_settings", false);
    else failure_ = L"显示器已变化，未覆盖当前设置";
    return ok;
  }
  bool Finish() {
    if (ended_) return cleaned_;
    ended_ = true;
    bool mic = SetAudio(true, false);
    bool sound = SetAudio(false, false);
    cleaned_ = RestoreAll() && mic && sound && failure_.empty();
    return cleaned_;
  }
};

}  // namespace shangheng::assist

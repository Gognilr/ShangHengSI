#pragma once

#include "media_controls.h"
#include <map>
#include <mutex>
#include <functional>
#include <nlohmann/json.hpp>

namespace shangheng::assist {

// 员工端只下发菜单的值和可用项，设备标识与恢复记录不离开员工电脑。
class ViewerMedia final : public MediaControls {
  using Json = nlohmann::json;
  mutable std::mutex lock_;
  std::map<int, MediaOptions> views_;
  bool allowed_[2]{}, active_[2]{}, display_ = false, stopped_ = false;
  std::function<bool(bool, bool)> local_;
  std::function<bool(const Json&)> send_;
  bool Audio(bool mic, bool on) {
    if (active_[mic] == on) return true;
    if (on && (!allowed_[mic] || stopped_)) return false;
    if (!local_(mic, on)) {
      local_(mic, false);
      return false;
    }
    active_[mic] = on;
    if (send_({{"kind","audio"}, {"mic",mic}, {"on",on}})) return true;
    active_[mic] = false;
    local_(mic, false);
    return !on;
  }

 public:
  ViewerMedia(bool sound, bool mic, bool display, std::function<bool(bool, bool)> local,
              std::function<bool(const Json&)> send)
      : allowed_{sound, mic}, display_(display), local_(std::move(local)), send_(std::move(send)) {}
  void Update(int n, const Json& data) {
    MediaOptions next;
    next.width = data.at("width");
    next.height = data.at("height");
    next.scale = data.at("scale");
    next.revision = data.at("revision");
    next.changed = data.at("changed");
    next.original_width = data.at("original_width");
    next.original_height = data.at("original_height");
    if (data.at("modes").size() > crossdesk::kMaxDisplayResolutionModes ||
        data.at("scales").size() > crossdesk::kMaxDisplayScaleOptions) return;
    data.at("modes").get_to(next.modes);
    data.at("scales").get_to(next.scales);
    std::lock_guard guard(lock_);
    if (stopped_) return;
    if (allowed_[0]) next.sound_reason = data.at("sound") == true ? L"" : L"设备不支持";
    if (allowed_[1]) next.mic_reason = data.at("mic") == true ? L"" : L"对方缺少虚拟麦克风";
    if (display_) next.display_reason = next.modes.empty() && next.scales.empty() ? L"无法可靠恢复" : L"";
    views_[n] = std::move(next);
  }
  MediaOptions State(int n) const override {
    std::lock_guard guard(lock_);
    auto it = views_.find(n);
    MediaOptions result = it == views_.end() ? MediaOptions{} : it->second;
    result.sound = active_[0];
    result.microphone = active_[1];
    if (!allowed_[0]) result.sound_reason = L"未授权";
    if (!allowed_[1]) result.mic_reason = L"未授权";
    if (!display_) result.display_reason = L"未授权";
    return result;
  }
  bool Toggle(bool mic) override {
    std::lock_guard guard(lock_);
    return Audio(mic, !active_[mic]);
  }
  bool Change(int screen, int w, int h, int scale) override {
    std::lock_guard guard(lock_);
    return display_ && !stopped_ && views_.count(screen) &&
           send_({{"kind","display"}, {"screen",screen}, {"width",w}, {"height",h}, {"scale",scale}});
  }
  bool Restore(int n) override { return Change(n, 0, 0, 0); }
  bool Check() override { std::lock_guard guard(lock_); return !stopped_; }
  void Silence() override {
    std::lock_guard guard(lock_);
    Audio(true, false);
    Audio(false, false);
  }
  bool Revoke(const std::string& item) {
    std::lock_guard guard(lock_);
    if (item == "display_settings") { display_ = false; return true; }
    bool mic = item == "microphone";
    allowed_[mic] = false;
    return Audio(mic, false);
  }
  bool Downgrade() override { return Revoke("microphone") && Revoke("display_settings"); }
  bool Stop() override {
    std::lock_guard guard(lock_);
    stopped_ = true;
    return Audio(true, false) && Audio(false, false);
  }
};
}  // namespace shangheng::assist

#pragma once

#include "display_probe.h"
#include "media_session.h"
#include "display_resolution_win.h"
#include "runtime/display_resolution_restoration.h"
#include "common/private_file.h"
#include <shlobj.h>

namespace shangheng::assist {

// 原版按枚举下标寻址。只构造获准显示器的列表，设备键与恢复记录留在员工本机。
class SessionDisplay {
  using Info = crossdesk::DisplayInfo;
  std::vector<Info> list_;
  std::map<int, MediaScreen> screens_;
  std::map<int, size_t> indices_;
  std::vector<std::string> devices_;
  crossdesk::DisplayResolutionRestoration modes_, scales_;
  std::string topology_;

  static std::vector<std::string> Identities(const std::vector<DisplayMeta>& all) {
    std::vector<std::string> result;
    for (const auto& d : all) {
      std::string key;
      if (!crossdesk::WindowsResolutionDeviceKey(d.device, key) || crossdesk::IsManagedVddKey(key))
        return {};
      result.push_back(key + (d.is_primary ? ":p" : ":s"));
    }
    return result;
  }

 public:
  std::vector<MediaScreen> Open(const std::vector<DisplayMeta>& targets, const std::string& version) {
    wchar_t root[MAX_PATH]{};
    if (FAILED(SHGetFolderPathW(nullptr, CSIDL_LOCAL_APPDATA, nullptr, 0, root))) return {};
    try {
      auto folder = std::filesystem::path(root) / L"ShangHengAssistDisplay";
      crossdesk::private_file::EnsureDirectory(folder);
      modes_.Load(folder / L"mode.json", crossdesk::RecoverWindowsDisplayResolution);
      scales_.Load(folder / L"scale.json", crossdesk::RecoverWindowsDisplayScale);
      if (!Recover()) return {};
    } catch (...) { return {}; }
    auto all = EnumerateDisplaysOffline();
    devices_ = Identities(all);
    if (devices_.empty() || TopologyVersion(all) != version) return {};
    topology_ = version;
    for (auto& d : targets) {
      list_.emplace_back(nullptr, crossdesk::GetDisplayLabel(d.device), d.is_primary,
                         d.left, d.top, d.right, d.bottom);
    }
    std::vector<MediaScreen> result;
    for (auto info : crossdesk::QueryWindowsDisplayResolutions(list_)) {
      const auto i = info.display_id;
      const auto& d = targets.at(i);
      int n = std::stoi(d.screen_id.substr(7)) + 1;
      info.display_id = n;
      if (info.current.width != d.width || info.current.height != d.height ||
          info.ScalePercent() != d.scale_percent) continue;
      indices_[n] = i;
      MediaScreen screen{info, version, {}, 0, true, true};
      screens_[n] = screen;
      result.push_back(screen);
    }
    return result;
  }

  std::optional<MediaScreen> Read(int n) const {
    auto it = screens_.find(n);
    if (it == screens_.end()) return {};
    auto all = EnumerateDisplaysOffline();
    if (TopologyVersion(all) != topology_ || Identities(all) != devices_) return {};
    return it->second;
  }

  bool Apply(const MediaScreen& before, const MediaScreen& after,
             std::vector<DisplayMeta>& targets, std::string& version) {
    const auto& desired = after.display;
    const int n = desired.display_id;
    if (!(Read(n) == before)) return false;
    const auto index = indices_.at(n);
    auto& target = targets.at(index);
    const auto& key = desired.display_key;
    bool ok = true;
    if (!(desired.current == before.display.current)) {
      ok = crossdesk::ApplyWindowsDisplayResolution(list_, {int(index), key, desired.current},
          [&](const auto& record) { return modes_.Prepare(key, record); });
      if (ok) modes_.Commit(key);
    }
    if (ok && desired.ScalePercent() != before.display.ScalePercent()) {
      int old = crossdesk::WindowsDisplayScalePercent(target.device);
      int next = desired.ScalePercent();
      ok = old == before.display.ScalePercent() &&
           scales_.Prepare(key, {{uint64_t(old)}, {uint64_t(next)}}) &&
           crossdesk::SetWindowsDisplayScale(target.device, old, next);
      if (ok) scales_.Commit(key);
    }
    if (!ok) return false;
    auto all = EnumerateDisplaysOffline();
    if (Identities(all) != devices_) return false;
    for (auto& d : targets) {
      DisplayMeta current;
      if (!FindDisplayById(all, d.screen_id, current) ||
          current.width != (&d == &target ? unsigned(desired.current.width) : d.width) ||
          current.height != (&d == &target ? unsigned(desired.current.height) : d.height) ||
          current.scale_percent != (&d == &target ? unsigned(desired.ScalePercent()) : d.scale_percent))
        return false;
      d = current;
    }
    topology_ = version = TopologyVersion(all);
    screens_[n] = after;
    return true;
  }

  bool Recover() {
    const bool restored = !modes_.Initialized() || modes_.RestoreAll();
    return (!scales_.Initialized() || scales_.RestoreAll()) && restored;
  }
};
}  // namespace shangheng::assist

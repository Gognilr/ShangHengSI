#ifndef SHANGHENG_ASSIST_AGENT_INPUT_INJECTOR_H_
#define SHANGHENG_ASSIST_AGENT_INPUT_INJECTOR_H_

#include <atomic>
#include <windows.h>
#include "keyboard_state.h"
#include <mutex>
#include <nlohmann/json.hpp>
#include <string>

#include "protocol.h"

namespace shangheng::assist {

// 受控输入注入器（员工端 role=target）：
// - granted_mode=view_only 或降权后，原子丢弃全部远端键鼠事件；
// - 绝不调用 BlockInput 禁用本机键鼠；
// - 仅映射至本次获准的物理矩形，异常时上报失败由调用方降级为 view_only。
class InputInjector {
 public:
  void Configure(const std::vector<DisplayMeta>& displays, bool allow_control);
  void DowngradeToViewOnly();
  void StopAll();
  bool Paste(HWND target, DWORD sequence);
  bool Permitted(HWND window);
  bool DragOrigin(POINT& point);
  bool ControlKeyDown() {
    std::lock_guard lock(mutex_);
    return keys_.count({VK_CONTROL, false}) || keys_.count({VK_LCONTROL, false}) ||
           keys_.count({VK_RCONTROL, false});
  }
  void Map(const std::vector<DisplayMeta>& displays) {
    std::lock_guard<std::mutex> lock(mutex_);
    ReleaseHeld();
    displays_ = displays;
  }
  bool IsControlAllowed() const { return allow_control_.load(); }

  // 返回 false 且 coord_mismatch=true 时需立即降级为 view_only 并上报 capture_degraded
  bool HandleRemoteInputJson(const nlohmann::json& j, bool& coord_mismatch);

 private:
  std::atomic<bool> allow_control_{false};
  std::atomic<bool> stopped_{false};
  std::mutex mutex_;
  void ReleaseHeld();
  bool OnApprovedScreen(HWND window) const;
  POINT drag_origin_{};
  crossdesk::PressedKeys keys_;
  std::map<std::string, INPUT> releases_;
  std::vector<DisplayMeta> displays_;
};

}  // namespace shangheng::assist

#endif

#ifndef SHANGHENG_ASSIST_AGENT_INPUT_INJECTOR_H_
#define SHANGHENG_ASSIST_AGENT_INPUT_INJECTOR_H_

#include <atomic>
#include <mutex>
#include <nlohmann/json.hpp>
#include <string>

#include "protocol.h"

namespace shangheng::assist {

// 受控输入注入器（员工端 role=target）：
// - granted_mode=view_only 或降权后，原子丢弃全部远端键鼠事件；
// - 绝不调用 BlockInput 禁用本机键鼠；
// - 仅映射至获准单屏物理矩形，异常时上报失败由调用方降级为 view_only。
class InputInjector {
 public:
  void Configure(const DisplayMeta& target_display, bool allow_control);
  void DowngradeToViewOnly();
  void StopAll();
  bool IsControlAllowed() const { return allow_control_.load(); }

  // 返回 false 且 coord_mismatch=true 时需立即降级为 view_only 并上报 capture_degraded
  bool HandleRemoteInputJson(const nlohmann::json& j, bool& coord_mismatch);

 private:
  std::atomic<bool> allow_control_{false};
  std::atomic<bool> stopped_{false};
  std::mutex mutex_;
  DisplayMeta display_{};
};

}  // namespace shangheng::assist

#endif

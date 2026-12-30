#ifndef SHANGHENG_ASSIST_AGENT_SCREEN_CAPTURE_H_
#define SHANGHENG_ASSIST_AGENT_SCREEN_CAPTURE_H_

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "protocol.h"

namespace shangheng::assist {

// 单屏受控采集器（员工端 role=target）：
// - 严格锁定获准的单个 screen_id 物理矩形；
// - 等比缩放至 max_height（1080p，低配或异常可降级 720p），保证偶数宽高输出 packed NV12；
// - 实时检测 UAC 安全桌面 / 锁屏 / 显示器变化（WM_DISPLAYCHANGE 与拓扑对比），立即清帧停采并触发回调。
class ScreenCapture {
 public:
  using FrameCallback = std::function<void(const uint8_t* nv12_data, size_t size,
                                           uint32_t width, uint32_t height)>;
  using InterruptCallback = std::function<void(const std::string& kind,
                                               const std::string& reason)>;

  ScreenCapture() = default;
  ~ScreenCapture();

  bool Start(const DisplayMeta& display, const std::string& topology_version, uint32_t max_height,
             uint32_t fallback_height, uint32_t fps, FrameCallback on_frame,
             InterruptCallback on_interrupt);
  void StopAndClear();
  void SetVideo(uint32_t fps, bool cursor) { fps_ = fps; cursor_ = cursor; }

  uint32_t output_width() const { return out_width_.load(); }
  uint32_t output_height() const { return out_height_.load(); }
  bool is_stopped() const { return stopped_.load(); }

 private:
  void CaptureLoop(DisplayMeta initial_display, uint32_t max_height,
                   uint32_t fallback_height, uint32_t fps);
  void ClearBuffers();

  std::atomic<bool> running_{false};
  std::atomic<bool> stopped_{true};
  std::atomic<uint32_t> out_width_{0};
  std::atomic<uint32_t> out_height_{0};
  std::atomic<bool> display_changed_flag_{false};

  std::string topology_version_;
  std::thread thread_;
  FrameCallback on_frame_;
  InterruptCallback on_interrupt_;

  std::mutex buf_mutex_;
  std::atomic<uint32_t> fps_{30};
  std::atomic<bool> cursor_{false};
  std::vector<uint8_t> nv12_buf_;
};

// 计算等比偶数缩放尺寸（只缩不放）
void ComputeScaledEvenSize(uint32_t src_w, uint32_t src_h, uint32_t max_h,
                           uint32_t& dst_w, uint32_t& dst_h);

// BGRA32 (top-down) 转 packed NV12 (BT.601 limited range)
bool ConvertBgraToNv12(const uint8_t* bgra, uint32_t width, uint32_t height,
                       uint8_t* nv12_out);

}  // namespace shangheng::assist

#endif

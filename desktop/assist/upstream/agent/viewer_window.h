#pragma once

#include "clipboard_bridge.h"

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <nlohmann/json.hpp>
#include <string>
#include <thread>
#include <vector>

namespace shangheng::assist {

struct ViewerInfo {
  std::string name, device;
  int screen = 1;
  int width = 0, height = 0;
};

struct ViewerStats {
  double rtt = -1, loss = -1;
  int64_t bitrate = -1;
  std::string decoder;
  bool direct = false, encrypted = false;
  uint64_t sampled = 0;
};

// 仅管理员 UI 线程操作 HWND。解码回调只发布最新像素和统计。
class ViewerWindow {
 public:
  using InputCallback = std::function<void(const nlohmann::json&)>;
  using CloseCallback = std::function<void()>;
  void BindClipboard(ClipboardBridge& clipboard) {
    paste_progress_ = [&clipboard] { return clipboard.Progress(); };
    cancel_paste_ = [&clipboard] { clipboard.Cancel(); };
    invalidate_paste_ = [&clipboard] { clipboard.LoseFocus(); };
    focus_paste_ = [&clipboard] { clipboard.Focus(); };
    request_paste_ = [&clipboard] { return clipboard.RequestFilePaste(); };
  }

  ~ViewerWindow();
  void Start(ViewerInfo info, bool allow_control, InputCallback input, CloseCallback close);
  void SetControlAllowed(bool allowed);
  void UpdateNetwork(ViewerStats stats);
  void PushNv12Frame(const uint8_t* data, size_t size, uint32_t width, uint32_t height);
  void ClearAndClose();
  bool FramePresented() const { return presented_.load(); }

 private:
  friend struct ViewerUI;
  friend struct ViewerTest;
  friend struct PasteTest;
  std::function<PasteProgress()> paste_progress_;
  std::function<bool()> request_paste_;
  CloseCallback cancel_paste_, invalidate_paste_, focus_paste_;
  std::atomic<bool> presented_{false}, running_{false}, allow_control_{false};
  std::atomic<void*> hwnd_{nullptr};
  std::thread ui_thread_;
  ViewerInfo info_;
  InputCallback on_input_;
  CloseCallback on_close_;
  std::mutex frame_mutex_;
  std::vector<uint8_t> bgra_frame_;
  int frame_w_ = 0, frame_h_ = 0;
  uint64_t frames_ = 0;
  ViewerStats stats_;
};

}  // namespace shangheng::assist

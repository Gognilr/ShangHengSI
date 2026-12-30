#pragma once

#include "clipboard_bridge.h"
#include "media_controls.h"

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <nlohmann/json.hpp>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace shangheng::assist {

struct ViewerDisplay {
  int screen, width, height;
  bool primary;
};

struct ViewerInfo {
  std::string name, device;
  // 只放本次核准的屏幕，编号为 Display 后缀加一，不能按列表位置推断。
  std::vector<ViewerDisplay> displays;
  ViewerInfo() = default;
  ViewerInfo(std::string who, std::string pc, int screen, int width, int height)
      : name(std::move(who)), device(std::move(pc)), displays{{screen, width, height, true}} {}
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
  void BindClipboard(ClipboardBridge& clipboard, std::function<bool()> paste = {},
                     std::function<bool(void*)> drop = {}, CloseCallback blur = {}) {
    drop_ = std::move(drop);
    paste_progress_ = [&clipboard] { return clipboard.Progress(); };
    cancel_paste_ = [&clipboard] { clipboard.Cancel(); };
    invalidate_paste_ = [&clipboard] { clipboard.LoseFocus(); };
    focus_paste_ = [&clipboard] { clipboard.Focus(); };
    request_paste_ = [&clipboard] { return clipboard.RequestFilePaste(); };
    if (paste) request_paste_ = std::move(paste);
    if (blur) invalidate_paste_ = std::move(blur);
  }

  void BindDropOut(std::function<void(int, int)> out) { drop_out_ = std::move(out); }
  ~ViewerWindow();
  void Start(ViewerInfo info, bool allow_control, InputCallback input, CloseCallback close,
             MediaControls* media = nullptr);
  void SetControlAllowed(bool allowed);
  void UpdateNetwork(ViewerStats stats);
  void PushNv12Frame(const uint8_t* data, size_t size, uint32_t width, uint32_t height);
  bool PushScreenFrame(int screen, const uint8_t* data, size_t size, uint32_t width, uint32_t height);
  void ClearAndClose();
  bool FramePresented() const { return presented_.load(); }

 private:
  friend struct ViewerUI;
  friend struct ViewerTest;
  friend struct PasteTest;
  MediaControls* media_ = nullptr;  // 由本会话拥有，先退出窗口线程再释放。
  std::function<PasteProgress()> paste_progress_;
  std::function<bool()> request_paste_;
  std::function<bool(void*)> drop_;
  std::function<void(int, int)> drop_out_;
  CloseCallback cancel_paste_, invalidate_paste_, focus_paste_;
  std::atomic<bool> presented_{false}, running_{false}, allow_control_{false};
  std::atomic<void*> hwnd_{nullptr};
  std::thread ui_thread_;
  ViewerInfo info_;
  InputCallback on_input_;
  CloseCallback on_close_;
  std::mutex frame_mutex_;
  struct Stream {
    std::vector<uint8_t> pixels;
    int width = 0, height = 0;
    uint64_t count = 0;
    uint64_t revision = 0;
  };
  std::map<int, Stream> streams_;
  ViewerStats stats_;
};

}  // namespace shangheng::assist

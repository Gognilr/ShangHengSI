#ifndef SHANGHENG_ASSIST_AGENT_VIEWER_WINDOW_H_
#define SHANGHENG_ASSIST_AGENT_VIEWER_WINDOW_H_

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <nlohmann/json.hpp>
#include <string>
#include <thread>
#include <vector>

namespace shangheng::assist {

// 管理员端受控原生 Windows 查看窗口（role=admin）：
// - 仅显示获准单屏画面，标题包含受助者标识与当前模式；
// - 仅当 granted_mode=control 且本窗口聚焦时回传键鼠事件；
// - 关闭窗口立即触发 on_close（上报 stopped 退出）；
// - 结束/停止时清零最后一帧像素缓冲。
class ViewerWindow {
 public:
  using InputCallback = std::function<void(const nlohmann::json& evt)>;
  using CloseCallback = std::function<void()>;

  ViewerWindow() = default;
  ~ViewerWindow();

  bool Start(const std::string& peer_label, bool allow_control,
             InputCallback on_input, CloseCallback on_close);
  void SetControlAllowed(bool allow_control);
  void PushNv12Frame(const uint8_t* nv12_data, size_t size, uint32_t width,
                     uint32_t height);
  void ClearAndClose();
  bool FramePresented() const { return presented_.load(); }

 private:
  void ThreadMain(std::string peer_label);
  void UpdateTitleLocked();
  bool ClientPointToNorm(int x, int y, double& nx, double& ny);
  bool IsFocusedAndControlling() const;

  std::atomic<bool> presented_{false};
  std::atomic<bool> running_{false};
  std::atomic<bool> allow_control_{false};
  std::atomic<bool> close_notified_{false};

  std::thread ui_thread_;
  std::atomic<void*> hwnd_{nullptr};  // HWND
  std::string peer_label_;
  InputCallback on_input_;
  CloseCallback on_close_;

  std::mutex frame_mutex_;
  std::vector<uint8_t> bgra_frame_;
  uint32_t frame_w_ = 0;
  uint32_t frame_h_ = 0;
  int view_x_ = 0;
  int view_y_ = 0;
  int view_w_ = 0;
  int view_h_ = 0;

  friend long long __stdcall ViewerWndProcTrampoline(void*, unsigned int,
                                                     unsigned long long,
                                                     long long);
};

}  // namespace shangheng::assist

#endif

#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace shangheng::assist {

// 由本次会话提供的实际状态。没有适配器时，菜单只解释不可用的原因。
struct MediaOptions {
  std::wstring sound_reason = L"未授权", mic_reason = L"未授权", display_reason = L"未授权";
  bool sound = false, microphone = false, changed = false;
  int width = 0, height = 0, scale = 0;
  int original_width = 0, original_height = 0;
  uint64_t revision = 0;
  std::vector<std::pair<int, int>> modes;
  std::vector<int> scales;
};

class MediaControls {
 public:
  virtual ~MediaControls() = default;
  virtual MediaOptions State(int screen) const = 0;
  virtual bool Toggle(bool microphone) = 0;
  virtual bool Change(int screen, int width, int height, int scale) = 0;
  virtual bool Restore(int screen) = 0;
  virtual void Silence() = 0;
  virtual bool Check() = 0;
  virtual bool Downgrade() = 0;
  virtual bool Stop() = 0;
};

}  // namespace shangheng::assist

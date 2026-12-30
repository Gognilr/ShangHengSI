#pragma once
#include <algorithm>
#include <cmath>

namespace shangheng::assist {

struct Box {
  int x = 0, y = 0, w = 0, h = 0;
  int right() const { return x + w; }
  int bottom() const { return y + h; }
  bool Has(int px, int py) const { return px >= x && px < right() && py >= y && py < bottom(); }
  Box Move(int dx, int dy) const { return {x + dx, y + dy, w, h}; }
};

// 统一使用实际客户区像素。仅工具栏随 DPI 换算。视频缩小时仍以获准屏的物理尺寸为准。
struct Viewport {
  Box clip, image;
  static Viewport Fit(Box clip, int width, int height, int percent, double pan_x, double pan_y) {
    if (width < 2 || height < 2 || clip.w <= 0 || clip.h <= 0) return {};
    const double scale =
        percent ? percent / 100.0 : std::min(double(clip.w) / width, double(clip.h) / height);
    int w = int(std::round(width * scale)), h = int(std::round(height * scale));
    auto offset = [](int space, double pan) {
      return space >= 0 ? space / 2 : int(std::round(std::clamp(pan, 0., 1.) * space));
    };
    return {clip, {clip.x + offset(clip.w - w, pan_x), clip.y + offset(clip.h - h, pan_y), w, h}};
  }
  bool Map(int x, int y, double& nx, double& ny) const {
    if (!clip.Has(x, y) || !image.Has(x, y) || image.w < 2 || image.h < 2) return false;
    nx = double(x - image.x) / (image.w - 1);
    ny = double(y - image.y) / (image.h - 1);
    return true;
  }
  bool Overflow() const { return image.w > clip.w || image.h > clip.h; }
};

}  // namespace shangheng::assist

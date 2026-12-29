#include "screen_capture.h"

#include <windows.h>

#include <algorithm>
#include <chrono>
#include <cstring>

#include "display_probe.h"

namespace shangheng::assist {
namespace {

LRESULT CALLBACK DisplayMsgWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
  if (msg == WM_NCCREATE) {
    auto* cs = reinterpret_cast<CREATESTRUCTW*>(lp);
    SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                      reinterpret_cast<LONG_PTR>(cs->lpCreateParams));
    return TRUE;
  }
  auto* flag =
      reinterpret_cast<std::atomic<bool>*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
  if (msg == WM_DISPLAYCHANGE && flag) {
    flag->store(true, std::memory_order_release);
  }
  return DefWindowProcW(hwnd, msg, wp, lp);
}

inline uint8_t ClampByte(int v) {
  if (v < 0) return 0;
  if (v > 255) return 255;
  return static_cast<uint8_t>(v);
}

bool SameGeometry(const DisplayMeta& a, const DisplayMeta& b) {
  return a.left == b.left && a.top == b.top && a.right == b.right &&
         a.bottom == b.bottom && a.width == b.width && a.height == b.height;
}

}  // namespace

void ComputeScaledEvenSize(uint32_t src_w, uint32_t src_h, uint32_t max_h,
                           uint32_t& dst_w, uint32_t& dst_h) {
  if (src_w < 2 || src_h < 2) {
    dst_w = 2;
    dst_h = 2;
    return;
  }
  double scale = 1.0;
  if (max_h > 0 && src_h > max_h) {
    scale = static_cast<double>(max_h) / static_cast<double>(src_h);
  }
  uint32_t w = static_cast<uint32_t>(src_w * scale);
  uint32_t h = static_cast<uint32_t>(src_h * scale);
  w &= ~1u;
  h &= ~1u;
  dst_w = std::max(2u, w);
  dst_h = std::max(2u, h);
}

void ConvertBgraToNv12(const uint8_t* bgra, uint32_t width, uint32_t height,
                       uint8_t* nv12_out) {
  const size_t y_size = static_cast<size_t>(width) * height;
  uint8_t* y_plane = nv12_out;
  uint8_t* uv_plane = nv12_out + y_size;

  for (uint32_t y = 0; y < height; ++y) {
    const uint8_t* row = bgra + static_cast<size_t>(y) * width * 4;
    uint8_t* y_row = y_plane + static_cast<size_t>(y) * width;
    for (uint32_t x = 0; x < width; ++x) {
      const int b = row[x * 4 + 0];
      const int g = row[x * 4 + 1];
      const int r = row[x * 4 + 2];
      y_row[x] = ClampByte(((66 * r + 129 * g + 25 * b + 128) >> 8) + 16);
    }
  }

  for (uint32_t y = 0; y < height; y += 2) {
    const uint8_t* r0 = bgra + static_cast<size_t>(y) * width * 4;
    const uint8_t* r1 = bgra + static_cast<size_t>(y + 1) * width * 4;
    uint8_t* uv_row = uv_plane + static_cast<size_t>(y / 2) * width;
    for (uint32_t x = 0; x < width; x += 2) {
      const int b = (r0[x * 4 + 0] + r0[(x + 1) * 4 + 0] + r1[x * 4 + 0] +
                     r1[(x + 1) * 4 + 0]) >>
                    2;
      const int g = (r0[x * 4 + 1] + r0[(x + 1) * 4 + 1] + r1[x * 4 + 1] +
                     r1[(x + 1) * 4 + 1]) >>
                    2;
      const int r = (r0[x * 4 + 2] + r0[(x + 1) * 4 + 2] + r1[x * 4 + 2] +
                     r1[(x + 1) * 4 + 2]) >>
                    2;
      uv_row[x + 0] =
          ClampByte(((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128);
      uv_row[x + 1] =
          ClampByte(((112 * r - 94 * g - 18 * b + 128) >> 8) + 128);
    }
  }
}

ScreenCapture::~ScreenCapture() { StopAndClear(); }

bool ScreenCapture::Start(const DisplayMeta& display, const std::string& topology_version,
                          uint32_t max_height,
                          uint32_t fallback_height, uint32_t fps,
                          FrameCallback on_frame,
                          InterruptCallback on_interrupt) {
  StopAndClear();
  topology_version_ = topology_version;
  const int src_w = display.right - display.left;
  const int src_h = display.bottom - display.top;
  if (src_w < 2 || src_h < 2) return false;

  on_frame_ = std::move(on_frame);
  on_interrupt_ = std::move(on_interrupt);
  display_changed_flag_.store(false);
  running_.store(true);
  stopped_.store(false);

  uint32_t dw = 0, dh = 0;
  ComputeScaledEvenSize(static_cast<uint32_t>(src_w),
                        static_cast<uint32_t>(src_h), max_height, dw, dh);
  out_width_.store(dw);
  out_height_.store(dh);

  thread_ = std::thread(&ScreenCapture::CaptureLoop, this, display, max_height,
                        fallback_height, std::clamp(fps, 1u, 30u));
  return true;
}

void ScreenCapture::ClearBuffers() {
  std::lock_guard<std::mutex> lock(buf_mutex_);
  if (!bgra_buf_.empty()) {
    SecureZeroMemory(bgra_buf_.data(), bgra_buf_.size());
    bgra_buf_.clear();
  }
  if (!nv12_buf_.empty()) {
    SecureZeroMemory(nv12_buf_.data(), nv12_buf_.size());
    nv12_buf_.clear();
  }
}

void ScreenCapture::StopAndClear() {
  running_.store(false);
  if (thread_.joinable()) {
    if (thread_.get_id() == std::this_thread::get_id()) {
      thread_.detach();
    } else {
      thread_.join();
    }
  }
  ClearBuffers();
  stopped_.store(true);
}

void ScreenCapture::CaptureLoop(DisplayMeta initial_display,
                                uint32_t max_height, uint32_t fallback_height,
                                uint32_t fps) {
  // 注册隐藏消息窗以监听 WM_DISPLAYCHANGE
  HINSTANCE hinst = GetModuleHandleW(nullptr);
  const wchar_t* cls_name = L"ShangHengAssistDisplayWatchWnd";
  WNDCLASSEXW wc{};
  wc.cbSize = sizeof(wc);
  wc.lpfnWndProc = DisplayMsgWndProc;
  wc.hInstance = hinst;
  wc.lpszClassName = cls_name;
  RegisterClassExW(&wc);
  HWND msg_wnd =
      CreateWindowExW(0, cls_name, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr,
                      hinst, &display_changed_flag_);

  const int src_w = initial_display.right - initial_display.left;
  const int src_h = initial_display.bottom - initial_display.top;
  uint32_t active_max_h = max_height > 0 ? max_height : 1080;
  uint32_t dst_w = 0, dst_h = 0;
  ComputeScaledEvenSize(static_cast<uint32_t>(src_w),
                        static_cast<uint32_t>(src_h), active_max_h, dst_w,
                        dst_h);
  out_width_.store(dst_w);
  out_height_.store(dst_h);

  const auto interval = std::chrono::milliseconds(1000 / std::max(1u, fps));
  auto last_topology_check = std::chrono::steady_clock::now() - std::chrono::milliseconds(300);
  int slow_frames = 0;

  HDC screen_dc = GetDC(nullptr);
  HDC mem_dc = screen_dc ? CreateCompatibleDC(screen_dc) : nullptr;
  HBITMAP dib = nullptr;
  void* dib_bits = nullptr;

  auto recreate_dib = [&](uint32_t w, uint32_t h) {
    if (dib) {
      DeleteObject(dib);
      dib = nullptr;
      dib_bits = nullptr;
    }
    if (!mem_dc) return false;
    BITMAPINFO bmi{};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = static_cast<LONG>(w);
    bmi.bmiHeader.biHeight = -static_cast<LONG>(h);  // top-down
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;
    dib = CreateDIBSection(mem_dc, &bmi, DIB_RGB_COLORS, &dib_bits, nullptr, 0);
    if (!dib || !dib_bits) return false;
    SelectObject(mem_dc, dib);
    SetStretchBltMode(mem_dc, HALFTONE);
    return true;
  };

  if (screen_dc && mem_dc) {
    recreate_dib(dst_w, dst_h);
  }

  while (running_.load()) {
    const auto frame_start = std::chrono::steady_clock::now();

    // 泵取 WM_DISPLAYCHANGE
    if (msg_wnd) {
      MSG msg{};
      while (PeekMessageW(&msg, msg_wnd, 0, 0, PM_REMOVE)) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
      }
    }

    // 1. 检测 UAC 安全桌面 / 锁屏
    std::string desk_reason;
    if (IsSecureDesktopOrLocked(desk_reason)) {
      ClearBuffers();
      running_.store(false);
      stopped_.store(true);
      if (on_interrupt_) on_interrupt_("uac_or_locked", desk_reason);
      break;
    }

    // 2. 检测显示器拓扑或分辨率变化
    const bool need_check =
        display_changed_flag_.load(std::memory_order_acquire) ||
        (frame_start - last_topology_check >= std::chrono::milliseconds(300));
    if (need_check) {
      last_topology_check = frame_start;
      const auto current = EnumerateDisplaysOffline();
      DisplayMeta matched{};
      if (display_changed_flag_.load(std::memory_order_acquire) ||
          TopologyVersion(current) != topology_version_ ||
          !FindDisplayById(current, initial_display.screen_id, matched) ||
          !SameGeometry(matched, initial_display)) {
        ClearBuffers();
        running_.store(false);
        stopped_.store(true);
        if (on_interrupt_) on_interrupt_("screen_changed", "display_changed");
        break;
      }
    }

    // 3. 单屏 GDI 采集与等比缩放 -> NV12
    if (screen_dc && mem_dc && dib && dib_bits) {
      const BOOL ok = StretchBlt(
          mem_dc, 0, 0, static_cast<int>(dst_w), static_cast<int>(dst_h),
          screen_dc, initial_display.left, initial_display.top, src_w, src_h,
          SRCCOPY | CAPTUREBLT);
      if (!ok) {
        std::string fail_reason;
        if (IsSecureDesktopOrLocked(fail_reason)) {
          ClearBuffers();
          running_.store(false);
          stopped_.store(true);
          if (on_interrupt_) on_interrupt_("uac_or_locked", fail_reason);
          break;
        }
      } else {
        const size_t bgra_size = static_cast<size_t>(dst_w) * dst_h * 4;
        const size_t nv12_size = static_cast<size_t>(dst_w) * dst_h * 3 / 2;
        std::lock_guard<std::mutex> lock(buf_mutex_);
        if (bgra_buf_.size() != bgra_size) bgra_buf_.resize(bgra_size);
        if (nv12_buf_.size() != nv12_size) nv12_buf_.resize(nv12_size);
        std::memcpy(bgra_buf_.data(), dib_bits, bgra_size);
        ConvertBgraToNv12(bgra_buf_.data(), dst_w, dst_h, nv12_buf_.data());
        if (on_frame_) {
          on_frame_(nv12_buf_.data(), nv12_size, dst_w, dst_h);
        }
      }
    }

    const auto elapsed = std::chrono::steady_clock::now() - frame_start;
    // 低配机自适应降级至 720p
    if (fallback_height > 0 && active_max_h > fallback_height &&
        elapsed > interval * 2) {
      if (++slow_frames >= 8) {
        active_max_h = fallback_height;
        ComputeScaledEvenSize(static_cast<uint32_t>(src_w),
                              static_cast<uint32_t>(src_h), active_max_h, dst_w,
                              dst_h);
        out_width_.store(dst_w);
        out_height_.store(dst_h);
        recreate_dib(dst_w, dst_h);
        slow_frames = 0;
      }
    } else {
      slow_frames = 0;
    }

    if (elapsed < interval) {
      std::this_thread::sleep_for(interval - elapsed);
    }
  }

  if (dib) DeleteObject(dib);
  if (mem_dc) DeleteDC(mem_dc);
  if (screen_dc) ReleaseDC(nullptr, screen_dc);
  if (msg_wnd) DestroyWindow(msg_wnd);
  ClearBuffers();
  stopped_.store(true);
}

}  // namespace shangheng::assist

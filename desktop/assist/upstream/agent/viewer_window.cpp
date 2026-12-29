#include "viewer_window.h"

#include <windows.h>

#include <algorithm>
#include <cstring>

namespace shangheng::assist {
namespace {

constexpr UINT kWmNewFrame = WM_APP + 101;
constexpr UINT kWmUpdateTitle = WM_APP + 102;
constexpr UINT kWmCloseViewer = WM_APP + 103;

std::wstring Utf8ToWide(const std::string& s) {
  if (s.empty()) return {};
  const int len = MultiByteToWideChar(CP_UTF8, 0, s.c_str(),
                                      static_cast<int>(s.size()), nullptr, 0);
  if (len <= 0) return {};
  std::wstring out(static_cast<size_t>(len), L'\0');
  MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()),
                      out.data(), len);
  return out;
}

inline uint8_t ClampByte(int v) {
  if (v < 0) return 0;
  if (v > 255) return 255;
  return static_cast<uint8_t>(v);
}

void ConvertNv12ToBgra(const uint8_t* nv12, uint32_t width, uint32_t height,
                       uint8_t* bgra_out) {
  const uint8_t* y_plane = nv12;
  const uint8_t* uv_plane = nv12 + static_cast<size_t>(width) * height;
  for (uint32_t y = 0; y < height; ++y) {
    const uint8_t* y_row = y_plane + static_cast<size_t>(y) * width;
    const uint8_t* uv_row = uv_plane + static_cast<size_t>(y / 2) * width;
    uint8_t* out_row = bgra_out + static_cast<size_t>(y) * width * 4;
    for (uint32_t x = 0; x < width; ++x) {
      const int c = static_cast<int>(y_row[x]) - 16;
      const uint32_t uv_idx = x & ~1u;
      const int d = static_cast<int>(uv_row[uv_idx + 0]) - 128;
      const int e = static_cast<int>(uv_row[uv_idx + 1]) - 128;
      const int r = (298 * c + 409 * e + 128) >> 8;
      const int g = (298 * c - 100 * d - 208 * e + 128) >> 8;
      const int b = (298 * c + 516 * d + 128) >> 8;
      out_row[x * 4 + 0] = ClampByte(b);
      out_row[x * 4 + 1] = ClampByte(g);
      out_row[x * 4 + 2] = ClampByte(r);
      out_row[x * 4 + 3] = 255;
    }
  }
}

}  // namespace

long long __stdcall ViewerWndProcTrampoline(void* hwnd_raw, unsigned int msg,
                                            unsigned long long wp,
                                            long long lp) {
  HWND hwnd = static_cast<HWND>(hwnd_raw);
  auto* self =
      reinterpret_cast<ViewerWindow*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
  if (msg == WM_NCCREATE) {
    auto* cs = reinterpret_cast<CREATESTRUCTW*>(lp);
    self = static_cast<ViewerWindow*>(cs->lpCreateParams);
    SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
    return TRUE;
  }
  if (!self) return DefWindowProcW(hwnd, msg, wp, lp);

  switch (msg) {
    case kWmNewFrame:
      InvalidateRect(hwnd, nullptr, FALSE);
      return 0;
    case kWmUpdateTitle:
      self->UpdateTitleLocked();
      return 0;
    case kWmCloseViewer:
      DestroyWindow(hwnd);
      return 0;
    case WM_PAINT: {
      PAINTSTRUCT ps{};
      HDC hdc = BeginPaint(hwnd, &ps);
      RECT rc{};
      GetClientRect(hwnd, &rc);
      const int cw = rc.right - rc.left;
      const int ch = rc.bottom - rc.top;
      HBRUSH bg = CreateSolidBrush(RGB(15, 23, 42));
      std::lock_guard<std::mutex> lock(self->frame_mutex_);
      if (!self->bgra_frame_.empty() && self->frame_w_ > 0 &&
          self->frame_h_ > 0 && cw > 0 && ch > 0) {
        const double sx = static_cast<double>(cw) / self->frame_w_;
        const double sy = static_cast<double>(ch) / self->frame_h_;
        const double s = std::min(sx, sy);
        const int dw = std::max(1, static_cast<int>(self->frame_w_ * s));
        const int dh = std::max(1, static_cast<int>(self->frame_h_ * s));
        const int dx = (cw - dw) / 2;
        const int dy = (ch - dh) / 2;
        self->view_x_ = dx;
        self->view_y_ = dy;
        self->view_w_ = dw;
        self->view_h_ = dh;

        // 填充留边区域
        RECT top{0, 0, cw, dy};
        RECT bottom{0, dy + dh, cw, ch};
        RECT left{0, dy, dx, dy + dh};
        RECT right{dx + dw, dy, cw, dy + dh};
        if (dy > 0) {
          FillRect(hdc, &top, bg);
          FillRect(hdc, &bottom, bg);
        }
        if (dx > 0) {
          FillRect(hdc, &left, bg);
          FillRect(hdc, &right, bg);
        }

        BITMAPINFO bmi{};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = static_cast<LONG>(self->frame_w_);
        bmi.bmiHeader.biHeight = -static_cast<LONG>(self->frame_h_);
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;
        SetStretchBltMode(hdc, COLORONCOLOR);
        const int drawn = StretchDIBits(hdc, dx, dy, dw, dh, 0, 0,
                      static_cast<int>(self->frame_w_),
                      static_cast<int>(self->frame_h_),
                      self->bgra_frame_.data(), &bmi, DIB_RGB_COLORS, SRCCOPY);
        if (drawn > 0 && IsWindowVisible(hwnd) && !IsIconic(hwnd)) self->presented_.store(true);
      } else {
        FillRect(hdc, &rc, bg);
        SetBkMode(hdc, TRANSPARENT);
        SetTextColor(hdc, RGB(226, 232, 240));
        const wchar_t* hint = L"正在等待受助端单屏画面…";
        DrawTextW(hdc, hint, -1, &rc,
                  DT_CENTER | DT_VCENTER | DT_SINGLELINE);
      }
      DeleteObject(bg);
      EndPaint(hwnd, &ps);
      return 0;
    }
    case WM_MOUSEMOVE:
    case WM_LBUTTONDOWN:
    case WM_LBUTTONUP:
    case WM_RBUTTONDOWN:
    case WM_RBUTTONUP:
    case WM_MBUTTONDOWN:
    case WM_MBUTTONUP:
    case WM_MOUSEWHEEL: {
      if (!self->IsFocusedAndControlling()) return 0;
      const int x = static_cast<short>(LOWORD(lp));
      const int y = static_cast<short>(HIWORD(lp));
      double nx = 0.0, ny = 0.0;
      if (!self->ClientPointToNorm(x, y, nx, ny)) return 0;
      if (msg == WM_MOUSEMOVE) {
        self->on_input_({{"kind", "mouse_move"}, {"nx", nx}, {"ny", ny}});
      } else if (msg == WM_MOUSEWHEEL) {
        const int delta = static_cast<short>(HIWORD(wp));
        self->on_input_(
            {{"kind", "mouse_wheel"}, {"nx", nx}, {"ny", ny}, {"delta", delta}});
      } else {
        const bool down = (msg == WM_LBUTTONDOWN || msg == WM_RBUTTONDOWN ||
                           msg == WM_MBUTTONDOWN);
        const char* btn =
            (msg == WM_RBUTTONDOWN || msg == WM_RBUTTONUP)
                ? "right"
                : ((msg == WM_MBUTTONDOWN || msg == WM_MBUTTONUP) ? "middle"
                                                                  : "left");
        self->on_input_({{"kind", down ? "mouse_down" : "mouse_up"},
                         {"nx", nx},
                         {"ny", ny},
                         {"button", btn}});
      }
      return 0;
    }
    case WM_KEYDOWN:
    case WM_SYSKEYDOWN:
    case WM_KEYUP:
    case WM_SYSKEYUP: {
      if (!self->IsFocusedAndControlling()) return 0;
      const bool down = (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN);
      const bool extended = (lp & (1LL << 24)) != 0;
      self->on_input_({{"kind", down ? "key_down" : "key_up"},
                       {"vk", static_cast<uint32_t>(wp & 0xFF)},
                       {"extended", extended}});
      return 0;
    }
    case WM_CLOSE:
      if (!self->close_notified_.exchange(true) && self->on_close_) {
        self->on_close_();
      }
      DestroyWindow(hwnd);
      return 0;
    case WM_DESTROY:
      self->hwnd_.store(nullptr, std::memory_order_release);
      PostQuitMessage(0);
      return 0;
    default:
      return DefWindowProcW(hwnd, msg, wp, lp);
  }
}

ViewerWindow::~ViewerWindow() { ClearAndClose(); }

bool ViewerWindow::Start(const std::string& peer_label, bool allow_control,
                         InputCallback on_input, CloseCallback on_close) {
  ClearAndClose();
  peer_label_ = peer_label.empty() ? "受助端" : peer_label;
  allow_control_.store(allow_control, std::memory_order_release);
  on_input_ = std::move(on_input);
  on_close_ = std::move(on_close);
  close_notified_.store(false);
  running_.store(true);
  ui_thread_ = std::thread(&ViewerWindow::ThreadMain, this, peer_label_);
  return true;
}

void ViewerWindow::SetControlAllowed(bool allow_control) {
  allow_control_.store(allow_control, std::memory_order_release);
  if (HWND hwnd = static_cast<HWND>(hwnd_.load(std::memory_order_acquire))) {
    PostMessageW(hwnd, kWmUpdateTitle, 0, 0);
  }
}

void ViewerWindow::PushNv12Frame(const uint8_t* nv12_data, size_t size,
                                 uint32_t width, uint32_t height) {
  if (!running_.load() || !nv12_data || width < 2 || height < 2) return;
  const size_t expected = static_cast<size_t>(width) * height * 3 / 2;
  if (size < expected) return;
  {
    std::lock_guard<std::mutex> lock(frame_mutex_);
    const size_t bgra_size = static_cast<size_t>(width) * height * 4;
    if (bgra_frame_.size() != bgra_size) bgra_frame_.resize(bgra_size);
    frame_w_ = width;
    frame_h_ = height;
    ConvertNv12ToBgra(nv12_data, width, height, bgra_frame_.data());
  }
  if (HWND hwnd = static_cast<HWND>(hwnd_.load(std::memory_order_acquire))) {
    PostMessageW(hwnd, kWmNewFrame, 0, 0);
  }
}

void ViewerWindow::ClearAndClose() {
  running_.store(false);
  allow_control_.store(false);
  {
    std::lock_guard<std::mutex> lock(frame_mutex_);
    if (!bgra_frame_.empty()) {
      SecureZeroMemory(bgra_frame_.data(), bgra_frame_.size());
      bgra_frame_.clear();
    }
    frame_w_ = 0;
    frame_h_ = 0;
  }
  if (HWND hwnd = static_cast<HWND>(hwnd_.load(std::memory_order_acquire))) {
    PostMessageW(hwnd, kWmCloseViewer, 0, 0);
  }
  if (ui_thread_.joinable()) {
    if (ui_thread_.get_id() == std::this_thread::get_id()) {
      ui_thread_.detach();
    } else {
      ui_thread_.join();
    }
  }
}

void ViewerWindow::UpdateTitleLocked() {
  HWND hwnd = static_cast<HWND>(hwnd_.load(std::memory_order_acquire));
  if (!hwnd) return;
  const std::string mode_text =
      allow_control_.load() ? "可控制" : "仅查看";
  const std::string title =
      "商衡 SI 远程协助 · " + peer_label_ + " [" + mode_text + "]";
  const std::wstring wtitle = Utf8ToWide(title);
  SetWindowTextW(hwnd, wtitle.c_str());
}

bool ViewerWindow::ClientPointToNorm(int x, int y, double& nx, double& ny) {
  std::lock_guard<std::mutex> lock(frame_mutex_);
  if (view_w_ <= 1 || view_h_ <= 1) return false;
  if (x < view_x_ || x > view_x_ + view_w_ || y < view_y_ ||
      y > view_y_ + view_h_) {
    return false;
  }
  nx = std::clamp(static_cast<double>(x - view_x_) / (view_w_ - 1), 0.0, 1.0);
  ny = std::clamp(static_cast<double>(y - view_y_) / (view_h_ - 1), 0.0, 1.0);
  return true;
}

bool ViewerWindow::IsFocusedAndControlling() const {
  if (!allow_control_.load(std::memory_order_acquire) || !on_input_) {
    return false;
  }
  HWND hwnd = static_cast<HWND>(hwnd_.load(std::memory_order_acquire));
  return hwnd != nullptr && GetForegroundWindow() == hwnd;
}

void ViewerWindow::ThreadMain(std::string) {
  HINSTANCE hinst = GetModuleHandleW(nullptr);
  const wchar_t* cls_name = L"ShangHengAssistViewerWnd";
  WNDCLASSEXW wc{};
  wc.cbSize = sizeof(wc);
  wc.style = CS_HREDRAW | CS_VREDRAW;
  wc.lpfnWndProc = reinterpret_cast<WNDPROC>(&ViewerWndProcTrampoline);
  wc.hInstance = hinst;
  wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
  wc.lpszClassName = cls_name;
  RegisterClassExW(&wc);

  const std::string mode_text =
      allow_control_.load() ? "可控制" : "仅查看";
  const std::wstring wtitle =
      Utf8ToWide("商衡 SI 远程协助 · " + peer_label_ + " [" + mode_text + "]");

  HWND hwnd = CreateWindowExW(
      0, cls_name, wtitle.c_str(), WS_OVERLAPPEDWINDOW | WS_VISIBLE,
      CW_USEDEFAULT, CW_USEDEFAULT, 1280, 760, nullptr, nullptr, hinst, this);
  if (!hwnd) {
    running_.store(false);
    return;
  }
  hwnd_.store(hwnd, std::memory_order_release);
  ShowWindow(hwnd, SW_SHOW);
  UpdateWindow(hwnd);

  MSG msg{};
  while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
    TranslateMessage(&msg);
    DispatchMessageW(&msg);
  }
  hwnd_.store(nullptr, std::memory_order_release);
}

}  // namespace shangheng::assist

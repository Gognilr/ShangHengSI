#include "viewer_window.h"

#include <windows.h>
#include <shobjidl.h>
#pragma comment(lib, "shell32.lib")
#include <memory>

#include <algorithm>
#include <cstring>
#include <windowsx.h>
#include <array>
#include <map>
#include <utility>
#include "viewer_layout.h"

namespace shangheng::assist {
namespace {

constexpr UINT kWmNewFrame = WM_APP + 101;
constexpr UINT kWmUpdateTitle = WM_APP + 102;
constexpr UINT kWmCloseViewer = WM_APP + 103;
constexpr UINT kWmRefreshRestore = WM_APP + 104;
constexpr wchar_t kViewerClass[] = L"ShangHengAssistViewerWnd";
constexpr wchar_t kRestoreChord[] = L"ShangHeng.Assist.MinimizedChord";

std::wstring Utf8ToWide(const std::string& s) {
  if (s.empty()) return {};
  const int len =
      MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), nullptr, 0);
  if (len <= 0) return {};
  std::wstring out(static_cast<size_t>(len), L'\0');
  MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), out.data(), len);
  return out;
}

inline uint8_t ClampByte(int v) {
  if (v < 0) return 0;
  if (v > 255) return 255;
  return static_cast<uint8_t>(v);
}

void ConvertNv12ToBgra(const uint8_t* nv12, uint32_t width, uint32_t height, uint8_t* bgra_out) {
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

namespace {
enum Action {
  None,
  Title,
  Fold,
  Minimize,
  Maximize,
  Fullscreen,
  End,
  Grip,
  Expand,
  Scale,
  Picture,
  More,
  Input,
  Keys,
  Stats,
  Combos,
  Back,
  CloseMenu,
  Pause,
  Fit,
  Original,
  Half,
  ThreeQuarters,
  QuarterMore,
  OneHalf,
  Twice,
  Navigator,
  Low,
  Medium,
  High,
  Speed,
  Balance,
  Detail,
  Local,
  Remote,
  Hidden,
  SystemKeys,
  InvertWheel,
  SideKeys,
  BindFull,
  BindMin,
  BindCursor,
  ResetKeys,
  ShowStats,
  SendTab,
  SendDesktop,
  SendStart,
  SendEsc,
  CancelPaste,
  Screens,
  Split,
  Merge,
  SwitchHere,
  AudioMenu,
  SystemSound,
  AdminMic,
  DisplayMenu,
  ResolutionList,
  ScaleList,
  RestoreDisplay,
  Disabled,
  PickScreen,
  ModeChoice = PickScreen + 32
};
struct Hit {
  Box box;
  int id;
  std::wstring hint;
};
constexpr int kRatios[] = {0, 100, 50, 75, 125, 150, 200};
struct Chord {
  UINT key, mods = MOD_CONTROL | MOD_ALT;
  HANDLE Tag() const { return reinterpret_cast<HANDLE>(MAKELPARAM(mods, key)); }
  bool operator==(Chord c) const { return key == c.key && mods == c.mods; }
  std::wstring Label() const {
    std::wstring s;
    if (mods & MOD_CONTROL) s += L"Ctrl+";
    if (mods & MOD_ALT) s += L"Alt+";
    if (mods & MOD_SHIFT) s += L"Shift+";
    return s + (key >= VK_F1 && key <= VK_F24 ? L"F" + std::to_wstring(key - VK_F1 + 1)
                                              : std::wstring(1, wchar_t(key)));
  }
};
constexpr std::array<Chord, 3> defaults{{{'F'}, {'H'}, {'C'}}};

std::wstring Decimal(double n, int digits, const wchar_t* suffix) {
  if (n < 0 || !std::isfinite(n)) return L"暂无数据";
  wchar_t result[64]{};
  swprintf_s(result, L"%.*f%s", digits, n, suffix);
  return result;
}
std::wstring Duration(uint64_t seconds) {
  wchar_t result[36]{};
  swprintf_s(result, L"%02llu:%02llu:%02llu", seconds / 3600, seconds / 60 % 60, seconds % 60);
  return result;
}
RECT Rect(Box b) {
  return {b.x, b.y, b.right(), b.bottom()};
}
Box Region(RECT r) {
  return {int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top)};
}
MONITORINFO Monitor(HMONITOR monitor) {
  MONITORINFO m{sizeof(m)};
  GetMonitorInfoW(monitor, &m);
  return m;
}
Box Within(Box b, Box work) {
  b.w = std::min(b.w, work.w);
  b.h = std::min(b.h, work.h);
  b.x = std::clamp(b.x, work.x, work.right() - b.w);
  b.y = std::clamp(b.y, work.y, work.bottom() - b.h);
  return b;
}
}  // namespace

// 只有这个对象直接接触窗口和交互状态。触发关闭时先丢弃未释放的输入。
struct ViewerUI {
  ViewerWindow& source;
  explicit ViewerUI(ViewerWindow& v, ViewerUI* owner = nullptr) : source(v), main(owner) {}
  // 两个 HWND 同属本会话 UI 线程。分离屏没有结束会话或创建连接的路径。
  ViewerUI* main;
  std::unique_ptr<ViewerUI> detached;
  size_t index = 0;
  Box before_split;
  bool split_max = false;
  ViewerUI& Root() { return main ? *main : *this; }
  bool SplitOpen() const { return detached && detached->hwnd; }
  const ViewerDisplay& Display() const { return source.info_.displays.at(index); }
  MediaOptions Options() const {
    auto options = source.media_ ? source.media_->State(Display().screen) : MediaOptions{};
    if (!Control() || Paused()) {
      options.mic_reason = options.display_reason = Control() ? L"操作已暂停" : L"未授权";
    }
    return options;
  }
  bool Multi() const { return source.info_.displays.size() > 1; }
  void SelectScreen(size_t next);
  void StepScreen(bool backwards);
  void SplitWindow();
  void MergeWindow();
  void ResetMapping();
  void ResetFrameCount();
  void Emit(nlohmann::json event) {
    if (Multi()) event["screen_id"] = "Display" + std::to_string(Display().screen - 1);
    source.on_input_(event);
  }
  HWND hwnd = nullptr;
  int dpi = 96, cw = 0, ch = 0;
  std::wstring name, device;
  bool full = false, was_max = false, was_folded = false, folded = false, peek = false;
  bool pause = false, show_stats = false, invert = false, side_keys = true, system_keys = true;
  bool dragging = false, minimized_key = false;
  std::wstring restore_warning;
  void RefreshRestoreKey(UINT cause);
  bool pasting = false;
  Box normal, bar, float_bar, panel, nav;
  double pan_x = .5, pan_y = .5, grip_position = .5;
  Viewport view;
  bool mapped = false;
  uint64_t mapped_revision = 0;
  int choices = None;
  int menu = None, parent = None, anchor = 0, scroll = 0, max_scroll = 0;
  int hover = None, pressed = None, grab = 0, zoom = 0, quality = High, preference = Balance;
  int cursor = Local, edit = -1;
  int mouse_x = -1, mouse_y = -1;
  std::vector<Hit> hits;
  std::map<UINT, bool> held;
  std::map<std::string, std::pair<double, double>> buttons;
  std::array<Chord, 3> bindings = defaults;
  std::wstring notice;
  uint64_t start = 0, enter = 0, leave = 0, hover_since = 0, notice_until = 0;
  uint64_t counter_at = 0, previous_frames = 0, render_ms = 0;
  double fps = -1;
  ViewerStats stats;
  int frame_w = 0, frame_h = 0;

  int D(int n) const { return MulDiv(n, dpi, 96); }
  bool Paused() const { return main ? main->pause : pause; }
  bool Control() const { return source.allow_control_.load() && source.running_; }
  bool Focused() const {
    return GetFocus() == hwnd && GetForegroundWindow() == hwnd && !IsIconic(hwnd);
  }
  bool CanSend(bool focused) const {
    return Control() && source.on_input_ && focused && mapped && !Paused() && !menu && !dragging &&
           !pressed && (!source.media_ ||
             (source.media_->Check() && source.media_->State(Display().screen).revision == mapped_revision));
  }
  void Notice(std::wstring message) {
    notice = std::move(message);
    notice_until = GetTickCount64() + 2400;
    Refresh();
  }
  void Refresh() { InvalidateRect(hwnd, nullptr, FALSE); }
  Box Bounds(int id) const {
    for (auto it = hits.rbegin(); it != hits.rend(); ++it)
      if (it->id == id) return it->box;
    return {};
  }
  int HitTest(int x, int y) const {
    for (auto it = hits.rbegin(); it != hits.rend(); ++it)
      if (it->box.Has(x, y)) return it->id;
    return None;
  }
  bool Open();
  void Paint(HDC target, bool screen);
  void Chrome(HDC dc);
  void Menu(HDC dc);
  void Tick(uint64_t now);
  void ToggleFullscreen();
  void ToggleMaximize();
  void Place(Box b) {
    SetWindowPos(hwnd, nullptr, b.x, b.y, b.w, b.h, SWP_NOZORDER | SWP_FRAMECHANGED);
  }
  void ResetMenu(int next = None) {
    ReleaseInputs();
    choices = None;
    edit = -1;
    scroll = 0;
    menu = next;
    notice.clear();
    leave = 0;
    if (peek && !next && !bar.Has(mouse_x, mouse_y)) leave = GetTickCount64();
    Refresh();
  }
  void Act(int id, bool focused = false);
  void Mouse(UINT msg, WPARAM w, int x, int y, bool focused);
  void Key(UINT key, bool down, bool extended, UINT mods, bool repeat = false);
  bool PasteKey(UINT key, UINT mods, bool repeat, bool focused) const {
    return key == 'V' && mods == MOD_CONTROL && CanSend(focused) && source.request_paste_ &&
           (repeat || source.request_paste_());
  }
  void ReleaseInputs();
  void UpdateTitle() {
    auto title = name + L" · 远程协助" + (Control() && !Paused() ? L"（可操作）" : L"（仅查看）");
    if (main) title += L" · 屏幕 " + std::to_wstring(Display().screen);
    if (!restore_warning.empty()) title += L" · " + restore_warning;
    SetWindowTextW(hwnd, title.c_str());
  }
  LRESULT Handle(UINT msg, WPARAM wp, LPARAM lp);
  static LRESULT CALLBACK WndProc(HWND win, UINT msg, WPARAM w, LPARAM l) {
    auto* ui = reinterpret_cast<ViewerUI*>(GetWindowLongPtrW(win, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
      ui = static_cast<ViewerUI*>(reinterpret_cast<CREATESTRUCTW*>(l)->lpCreateParams);
      SetWindowLongPtrW(win, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(ui));
      ui->hwnd = win;
    }
    return ui ? ui->Handle(msg, w, l) : DefWindowProcW(win, msg, w, l);
  }
};

#include "viewer_paint.inl"
#include "viewer_screens.inl"
#include "viewer_input.inl"

bool ViewerUI::Open() {
  const auto& displays = source.info_.displays;
  if (displays.empty() || displays.size() > 32 || index >= displays.size()) return false;
  for (const auto& d : displays) {
    if (d.screen <= 0 || d.width <= 0 || d.height <= 0 ||
        std::count_if(displays.begin(), displays.end(),
                      [&](const auto& item) { return item.screen == d.screen; }) != 1)
      return false;
  }
  HINSTANCE instance = GetModuleHandleW(nullptr);
  WNDCLASSW wc{};
  wc.style = CS_HREDRAW | CS_VREDRAW | CS_DBLCLKS;
  wc.lpfnWndProc = WndProc;
  wc.hInstance = instance;
  wc.lpszClassName = kViewerClass;
  wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
  RegisterClassW(&wc);
  name = Utf8ToWide(source.info_.name);
  if (name.empty()) name = L"受助端";
  device = Utf8ToWide(source.info_.device);
  dpi = GetDpiForSystem();
  POINT point{};
  GetCursorPos(&point);
  auto work = Region(Monitor(MonitorFromPoint(point, MONITOR_DEFAULTTOPRIMARY)).rcWork);
  auto b = Within({work.x + (work.w - D(908)) / 2, work.y + (work.h - D(578)) / 2, D(908), D(578)},
                  work);
  DWORD style = WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN;
  if (!CreateWindowExW(main ? WS_EX_TOOLWINDOW : WS_EX_APPWINDOW, wc.lpszClassName, L"", style, b.x, b.y, b.w, b.h, nullptr,
                       nullptr, instance, this))
    return false;
  dpi = GetDpiForWindow(hwnd);
  UpdateTitle();
  if (!main) source.hwnd_.store(hwnd);
  SetTimer(hwnd, 1, 50, nullptr);
  return true;
}

// 只在本机同一桌面的查看器之间标记最小化窗口的组合键。不传身份、会话或还原指令。
void ViewerUI::RefreshRestoreKey(UINT cause) {
  const Chord chord = bindings[1];
  const bool iconic = cause != WM_DESTROY && IsIconic(hwnd);
  if (cause == WM_SIZE || cause == WM_DESTROY) {
    if (iconic)
      SetPropW(hwnd, kRestoreChord, chord.Tag());
    else if (!RemovePropW(hwnd, kRestoreChord) && !minimized_key && restore_warning.empty() &&
             cause == WM_SIZE)
      return;
  }
  const bool notify = cause == WM_ACTIVATE || cause == WM_SIZE || cause == WM_DESTROY;
  bool duplicate = false, foreground_viewer = false;
  HWND foreground = GetForegroundWindow();
  HWND other = nullptr;
  while ((other = FindWindowExW(nullptr, other, kViewerClass, nullptr))) {
    if (other == hwnd) continue;
    if (other == foreground && !IsIconic(other)) foreground_viewer = true;
    HANDLE other_key = GetPropW(other, kRestoreChord);
    if (other_key == chord.Tag()) duplicate = true;
    if (notify && other_key) PostMessageW(other, kWmRefreshRestore, 0, 0);
  }
  // 前台查看器优先处理本机键。同键多窗最小化时，连先注册的窗口也不能抢还原。
  const bool published = GetPropW(hwnd, kRestoreChord) == chord.Tag();
  const bool want = iconic && published && !duplicate && !foreground_viewer;
  if (minimized_key && !want) {
    UnregisterHotKey(hwnd, 1);
    minimized_key = false;
  }
  if (want && !minimized_key)
    minimized_key = RegisterHotKey(hwnd, 1, chord.mods | MOD_NOREPEAT, chord.key) != FALSE;

  if (cause == WM_DESTROY) return;
  std::wstring warning;
  if (iconic && duplicate)
    warning = chord.Label() + L" 冲突，请从任务栏还原";
  else if (iconic && (!published || (want && !minimized_key)))
    warning = chord.Label() + L" 不可用，请从任务栏还原";
  if (warning != restore_warning) {
    if (!iconic && !restore_warning.empty()) Notice(restore_warning);
    restore_warning = std::move(warning);
    UpdateTitle();
  }
}

void ViewerUI::ToggleMaximize() {
  if (full) return;
  ResetMenu();
  ShowWindow(hwnd, IsZoomed(hwnd) ? SW_RESTORE : SW_MAXIMIZE);
  if (!IsZoomed(hwnd)) {
    RECT r{};
    GetWindowRect(hwnd, &r);
    Place(Within(Region(r), Region(Monitor(MonitorFromRect(&r, MONITOR_DEFAULTTONEAREST)).rcWork)));
  }
}

void ViewerUI::ToggleFullscreen() {
  ResetMenu();
  peek = false;
  if (!full) {
    auto m = Monitor(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST));
    was_max = IsZoomed(hwnd);
    was_folded = folded;
    if (was_max) ShowWindow(hwnd, SW_RESTORE);
    RECT r{};
    GetWindowRect(hwnd, &r);
    normal = Region(r);
    full = folded = true;
    SetWindowLongPtrW(hwnd, GWL_STYLE, WS_POPUP | WS_VISIBLE | WS_SYSMENU | WS_MINIMIZEBOX);
    Place(Region(m.rcMonitor));
  } else {
    full = false;
    folded = was_folded;
    SetWindowLongPtrW(hwnd, GWL_STYLE, WS_OVERLAPPEDWINDOW | WS_VISIBLE | WS_CLIPCHILDREN);
    RECT r = Rect(normal);
    Place(Within(normal, Region(Monitor(MonitorFromRect(&r, MONITOR_DEFAULTTONEAREST)).rcWork)));
    if (was_max) ShowWindow(hwnd, SW_MAXIMIZE);
  }
}

void ViewerUI::Tick(uint64_t now) {
  if (!main && source.media_ && !source.media_->Check()) {
    SendMessageW(hwnd, WM_CLOSE, 0, 0);
    return;
  }
  if (IsIconic(hwnd)) return;
  if (source.paste_progress_ && Control()) {
    bool active = source.paste_progress_().active;
    if (active || pasting) Refresh();
    pasting = active;
  }
  if (enter && now >= enter + 360 && folded && !peek) {
    peek = true;
    enter = 0;
    Refresh();
  }
  if (leave && now >= leave + 550 && !menu && !pressed && peek) {
    peek = false;
    leave = 0;
    Refresh();
  }
  if (!notice.empty() && now >= notice_until) {
    notice.clear();
    Refresh();
  }
  if (hover_since && now >= hover_since + 650) {
    hover_since = 0;
    Refresh();
  }
  if (start && now >= counter_at + 1000) {
    std::lock_guard<std::mutex> lock(source.frame_mutex_);
    auto count = source.streams_[Display().screen].count;
    fps = (count - previous_frames) * 1000. / (now - counter_at);
    previous_frames = count;
    counter_at = now;
    Refresh();
  }
}
LRESULT ViewerUI::Handle(UINT msg, WPARAM wp, LPARAM lp) {
  switch (msg) {
    case WM_NCCALCSIZE:
      return 0;
    case WM_NCACTIVATE:
      return TRUE;
    case WM_GETMINMAXINFO: {
      auto& m = *reinterpret_cast<MINMAXINFO*>(lp);
      auto screen = Monitor(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST));
      Box work = Region(full ? screen.rcMonitor : screen.rcWork);
      m.ptMaxPosition = {work.x - screen.rcMonitor.left, work.y - screen.rcMonitor.top};
      m.ptMaxSize = {work.w, work.h};
      m.ptMinTrackSize = {std::min(D(360), work.w), std::min(D(230), work.h)};
      return 0;
    }
    case WM_NCHITTEST: {
      POINT p{GET_X_LPARAM(lp), GET_Y_LPARAM(lp)};
      ScreenToClient(hwnd, &p);
      if (!full && !IsZoomed(hwnd)) {
        int e = D(5);
        bool left = p.x < e, right = p.x >= cw - e, top = p.y < e, bottom = p.y >= ch - e;
        if (p.x >= cw - D(17) && p.y >= ch - D(17)) return HTBOTTOMRIGHT;
        if (top) return left ? HTTOPLEFT : right ? HTTOPRIGHT : HTTOP;
        if (bottom) return left ? HTBOTTOMLEFT : right ? HTBOTTOMRIGHT : HTBOTTOM;
        if (left || right) return left ? HTLEFT : HTRIGHT;
      }
      if (!full && !menu && HitTest(p.x, p.y) == Title) return HTCAPTION;
      return HTCLIENT;
    }
    case WM_NCLBUTTONDBLCLK:
      if (wp == HTCAPTION) {
        ToggleMaximize();
        return 0;
      }
      break;
    case WM_DPICHANGED:
      dpi = HIWORD(wp);
      if (!IsIconic(hwnd)) Place(Region(*reinterpret_cast<RECT*>(lp)));
      Refresh();
      return 0;
    case WM_DISPLAYCHANGE:
      if (!IsIconic(hwnd)) {
        RECT r{};
        GetWindowRect(hwnd, &r);
        auto m = Monitor(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST));
        Place(full             ? Region(m.rcMonitor)
              : IsZoomed(hwnd) ? Region(m.rcWork)
                               : Within(Region(r), Region(m.rcWork)));
      }
      return 0;
    case WM_SYSCOMMAND:
      if (full && (wp & 0xfff0) == SC_MAXIMIZE) return 0;
      break;
    case WM_SIZE: {
      ReleaseInputs();
      mapped = false;
      if (wp == SIZE_MINIMIZED) {
        if (source.media_) source.media_->Silence();
        if (source.invalidate_paste_) source.invalidate_paste_();
        ResetMenu();
        peek = false;
      } else {
        cw = LOWORD(lp);
        ch = HIWORD(lp);
        Refresh();
      }
      RefreshRestoreKey(msg);
      return 0;
    }
    case kWmRefreshRestore:
      if (IsIconic(hwnd)) RefreshRestoreKey(msg);
      return 0;
    case WM_HOTKEY:
      if (wp == 1 && minimized_key && IsIconic(hwnd) &&
          HIWORD(lp) == bindings[1].key && (LOWORD(lp) & ~MOD_NOREPEAT) == bindings[1].mods) {
        // WM_HOTKEY 可能先于窗口变化通知出队，执行前以当前归属再核一次。
        RefreshRestoreKey(msg);
        if (!minimized_key) return 0;
        ShowWindow(hwnd, SW_RESTORE);
        SetForegroundWindow(hwnd);
      }
      return 0;
    case WM_ERASEBKGND:
      return 1;
    case kWmCloseViewer:
      DestroyWindow(hwnd);
      return 0;
    case kWmUpdateTitle:
      if (SplitOpen()) SendMessageW(detached->hwnd, kWmUpdateTitle, 0, 0);
      if (!Control() && source.invalidate_paste_) source.invalidate_paste_();
      ResetMenu();
      UpdateTitle();
      return 0;
    case kWmNewFrame:
      if (SplitOpen() && wp == detached->Display().screen && !IsIconic(detached->hwnd))
        detached->Refresh();
      if (wp == Display().screen && !IsIconic(hwnd)) Refresh();
      return 0;
    case WM_TIMER:
      Tick(GetTickCount64());
      return 0;
    case WM_PAINT: {
      PAINTSTRUCT ps{};
      HDC dc = BeginPaint(hwnd, &ps);
      if (!IsIconic(hwnd) && !IsRectEmpty(&ps.rcPaint)) Paint(dc, true);
      EndPaint(hwnd, &ps);
      return 0;
    }
    case WM_PRINTCLIENT:
      Paint(reinterpret_cast<HDC>(wp), false);
      return 0;
    case WM_MOUSELEAVE:
      enter = hover_since = hover = 0;
      mouse_x = mouse_y = -1;
      if (peek && !menu) leave = GetTickCount64();
      Refresh();
      return 0;
    case WM_SETCURSOR: {
      POINT p{};
      GetCursorPos(&p);
      ScreenToClient(hwnd, &p);
      if (LOWORD(lp) != HTCLIENT) break;
      auto hit = HitTest(p.x, p.y);
      auto pointer = hit == Grip || hit == Navigator          ? IDC_SIZEALL
                     : hit && hit != Title && hit != Disabled ? IDC_HAND
                                                              : IDC_ARROW;
      SetCursor(cursor == Hidden && !hit && !menu && view.image.Has(p.x, p.y) && Focused()
                    ? nullptr
                    : LoadCursorW(nullptr, pointer));
      return TRUE;
    }
    case WM_LBUTTONDBLCLK:
      msg = WM_LBUTTONDOWN;
      [[fallthrough]];
    case WM_MOUSEMOVE:
    case WM_LBUTTONDOWN:
    case WM_LBUTTONUP:
    case WM_MBUTTONDOWN:
    case WM_MBUTTONUP:
    case WM_RBUTTONDOWN:
    case WM_RBUTTONUP:
    case WM_MOUSEWHEEL:
    case WM_XBUTTONDOWN:
    case WM_XBUTTONUP:
      Mouse(msg, wp, GET_X_LPARAM(lp), GET_Y_LPARAM(lp), Focused());
      return TRUE;
    case WM_SYSKEYDOWN:
    case WM_SYSKEYUP:
    case WM_KEYUP:
    case WM_KEYDOWN: {
      if (wp == VK_F4 && GetKeyState(VK_MENU) < 0) break;
      UINT mods = (GetKeyState(VK_CONTROL) < 0 ? MOD_CONTROL : 0) |
                  (GetKeyState(VK_MENU) < 0 ? MOD_ALT : 0) |
                  (GetKeyState(VK_SHIFT) < 0 ? MOD_SHIFT : 0);
      Key(UINT(wp), msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN, lp & (1 << 24), mods,
          lp & (1 << 30));
      return 0;
    }
    case WM_ACTIVATE:
      RefreshRestoreKey(msg);
      Refresh();
      break;
    case WM_SETFOCUS:
      if (Control() && !Paused() && Focused() && source.focus_paste_) source.focus_paste_();
      break;
    case WM_KILLFOCUS:
    case WM_CANCELMODE:
      if (source.media_) source.media_->Silence();
      if (source.invalidate_paste_) source.invalidate_paste_();
      ResetMenu();
      peek = false;
      enter = leave = 0;
      if (GetCapture() == hwnd) ReleaseCapture();
      return 0;
    case WM_CAPTURECHANGED:
      pressed = None;
      dragging = false;
      ReleaseInputs();
      return 0;
    case WM_CLOSE:
      if (main) {
        main->MergeWindow();
        return 0;
      }
      ReleaseInputs();
      if (source.on_close_) source.on_close_();
      DestroyWindow(hwnd);
      return 0;
    case WM_NCDESTROY: {
      auto win = hwnd;
      SetWindowLongPtrW(win, GWLP_USERDATA, 0);
      hwnd = nullptr;
      return DefWindowProcW(win, msg, wp, lp);
    }
    case WM_DESTROY:
      RefreshRestoreKey(msg);
      KillTimer(hwnd, 1);
      ReleaseInputs();
      if (main) return 0;
      if (source.media_) source.media_->Stop();
      if (SplitOpen()) DestroyWindow(detached->hwnd);
      if (source.invalidate_paste_) source.invalidate_paste_();
      source.hwnd_ = nullptr;
      source.running_ = false;
      PostQuitMessage(0);
      return 0;
  }
  return DefWindowProcW(hwnd, msg, wp, lp);
}

ViewerWindow::~ViewerWindow() {
  ClearAndClose();
}

void ViewerWindow::Start(ViewerInfo info, bool allow_control, InputCallback input,
                         CloseCallback close, MediaControls* media) {
  ClearAndClose();
  media_ = media;
  info_ = std::move(info);
  allow_control_ = allow_control;
  on_input_ = std::move(input);
  on_close_ = std::move(close);
  running_ = true;
  ui_thread_ = std::thread([this]() {
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    // 受管进程一会话一进程，避免同一 EXE 的多个受助人合并为一个任务栏入口。
    auto app_id = L"ShangHeng.Assist.Viewer." + std::to_wstring(GetCurrentProcessId());
    SetCurrentProcessExplicitAppUserModelID(app_id.c_str());
    ViewerUI ui(*this);
    if (!ui.Open()) {
      running_ = false;
      if (on_close_) on_close_();
      return;
    }
    if (!running_) {
      DestroyWindow(ui.hwnd);
      return;
    }
    ShowWindow(ui.hwnd, SW_SHOW);
    UpdateWindow(ui.hwnd);
    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
      TranslateMessage(&msg);
      DispatchMessageW(&msg);
    }
  });
}

void ViewerWindow::SetControlAllowed(bool allowed) {
  // 本会话只接受降权，不从员工收回恢复控制。
  if (!allowed && allow_control_.exchange(false) && media_) media_->Downgrade();
  if (auto win = static_cast<HWND>(hwnd_.load())) PostMessageW(win, kWmUpdateTitle, 0, 0);
}

void ViewerWindow::UpdateNetwork(ViewerStats stats) {
  std::lock_guard<std::mutex> lock(frame_mutex_);
  stats.sampled = GetTickCount64();
  if (running_) stats_ = std::move(stats);
}

void ViewerWindow::PushNv12Frame(const uint8_t* data, size_t size, uint32_t w, uint32_t h) {
  // 只有单流入口才允许省略屏号，多流不能将来历不明的帧回退到首屏。
  if (running_ && info_.displays.size() == 1)
    PushScreenFrame(info_.displays.front().screen, data, size, w, h);
}

bool ViewerWindow::PushScreenFrame(int screen, const uint8_t* data, size_t size, uint32_t w, uint32_t h) {
  if (!running_ || !data || w < 2 || h < 2 || ((w | h) & 1) || w > 65535 || h > 65535 ||
      size < size_t(w) * h * 3 / 2 ||
      std::none_of(info_.displays.begin(), info_.displays.end(),
                   [screen](const auto& d) { return d.screen == screen; }))
    return false;
  {
    std::lock_guard<std::mutex> lock(frame_mutex_);
    if (!running_) return false;
    auto& frame = streams_[screen];
    if (frame.width != w || frame.height != h) {
      if (!frame.pixels.empty()) SecureZeroMemory(frame.pixels.data(), frame.pixels.size());
      frame.pixels.resize(size_t(w) * h * 4);
      frame.width = w;
      frame.height = h;
    }
    ConvertNv12ToBgra(data, w, h, frame.pixels.data());
    ++frame.count;
  }
  if (auto win = static_cast<HWND>(hwnd_.load())) PostMessageW(win, kWmNewFrame, screen, 0);
  return true;
}

void ViewerWindow::ClearAndClose() {
  running_ = false;
  allow_control_ = false;
  if (media_) media_->Stop();
  if (auto win = static_cast<HWND>(hwnd_.load())) PostMessageW(win, kWmCloseViewer, 0, 0);
  if (ui_thread_.joinable()) ui_thread_.join();
  media_ = nullptr;
  std::lock_guard<std::mutex> lock(frame_mutex_);
  for (auto& [_, stream] : streams_)
    if (!stream.pixels.empty()) SecureZeroMemory(stream.pixels.data(), stream.pixels.size());
  streams_.clear();
  stats_ = {};
  presented_ = false;
}

}  // namespace shangheng::assist

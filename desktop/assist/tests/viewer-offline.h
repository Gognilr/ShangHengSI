#include <cassert>
#include <filesystem>
#include <fstream>

namespace shangheng::assist {

struct ViewerTest {
  static int Run(const std::filesystem::path& dir, const std::vector<uint8_t>& decoded, int width,
                 int height) {
    // 只在此线程的新桌面建窗。不切换用户桌面，不注入输入。
    HDESK original = GetThreadDesktop(GetCurrentThreadId());
    HDESK isolated =
        CreateDesktopW((L"SI-Viewer-" + std::to_wstring(GetCurrentProcessId())).c_str(), nullptr,
                       nullptr, 0, GENERIC_ALL, nullptr);
    assert(isolated && SetThreadDesktop(isolated));
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    ViewerWindow viewer;
    viewer.running_ = true;
    viewer.info_ = {"林夏", "FIN-LAPTOP", 1, 1920, 1080};
    std::vector<nlohmann::json> sent;
    viewer.on_input_ = [&](auto& e) { sent.push_back(e); };
    ViewerUI ui(viewer);
    assert(ui.Open());
    HWND win = ui.hwnd;
    ShowWindow(win, SW_SHOW);
    viewer.PushNv12Frame(decoded.data(), decoded.size() - 1, width, height);
    assert(!viewer.FramePresented() && viewer.streams_[1].count == 0);
    viewer.PushNv12Frame(decoded.data(), decoded.size(), width, height);
    RedrawWindow(win, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE);
    assert(viewer.FramePresented() && viewer.streams_[1].count == 1);
    std::puts("decoded=1 malformed=0 presented=1");

    for (int dpi : {96, 120, 144, 192}) {
      auto area = Viewport::Fit({10, 55, 640 * dpi / 96, 360 * dpi / 96}, 1920, 1080, 0, .5, .5);
      double x, y;
      for (int i : {0, 1})
        for (int j : {0, 1}) {
          assert(area.Map(10 + i * (area.image.w - 1), 55 + j * (area.image.h - 1), x, y));
          assert(x == i && y == j);
        }
      assert(area.Map(10 + area.image.w / 2, 55 + area.image.h / 2, x, y));
      assert(std::abs(x - .5) < .002 && std::abs(y - .5) < .002);
      assert(!area.Map(10 + area.image.w, 55, x, y) && !area.Map(10, 55 + area.image.h, x, y));
      auto pan = Viewport::Fit({0, 55, 640, 420}, 1920, 1080, 125, 1, 1);
      assert(pan.Map(639, 474, x, y) && x == 1 && y == 1 && !pan.Map(0, 54, x, y));
      ui.dpi = dpi;
      SetWindowPos(win, nullptr, 0, 0, ui.D(435), ui.D(309), SWP_NOZORDER);
      RedrawWindow(win, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE);
      for (auto id : {More, End, Scale, Fullscreen, Fold, Minimize, Maximize}) {
        auto b = ui.Bounds(id);
        assert(b.w > 0 && b.x >= 0 && b.right() <= ui.cw && b.bottom() <= ui.bar.h);
      }
      assert(ui.Bounds(Fullscreen).right() < ui.Bounds(End).x);
    }
    std::puts("96/120/144/192 DPI corners, centre, margins and pan OK");
    // 16:9 虚构分区色卡，模拟降采样。重复重绘不算收帧。
    std::vector<uint8_t> card(960 * 540 * 3 / 2, 128);
    for (int y = 0; y < 540; ++y)
      for (int x = 0; x < 960; ++x) {
        int cell = (x / 120 + y / 90) % 2;
        card[y * 960 + x] = static_cast<uint8_t>(196 - y / 5 + cell * 9);
        if (x % 120 == 0 || y % 90 == 0) card[y * 960 + x] = 220;
        card[960 * 540 + (y / 2) * 960 + (x & ~1)] = 149;
        card[960 * 540 + (y / 2) * 960 + (x | 1)] = 96;
      }
    viewer.PushNv12Frame(card.data(), card.size(), 960, 540);
    auto size = [&](int w, int h) {
      SetWindowPos(win, nullptr, 0, 0, w, h, SWP_NOZORDER);
      ui.dpi = 96;
      RedrawWindow(win, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE);
    };
    size(908, 578);
    auto shot = [&](const char* name) {
      RedrawWindow(win, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE);
      Capture(win, dir / (std::string(name) + ".bmp"));
    };
    shot("08-view");
    auto click = [&](int id) {
      auto box = ui.Bounds(id);
      assert(box.w > 0);
      LPARAM p = MAKELPARAM(box.x + box.w / 2, box.y + box.h / 2);
      SendMessageW(win, WM_LBUTTONDOWN, MK_LBUTTON, p);
      SendMessageW(win, WM_LBUTTONUP, 0, p);
      UpdateWindow(win);
    };
    click(Fold);
    shot("09-fold");
    assert(ui.folded);
    auto grip = ui.Bounds(Grip);
    auto drag = [&](int x) {
      auto start = ui.Bounds(Grip);
      ui.Mouse(WM_LBUTTONDOWN, MK_LBUTTON, start.x + 3, 10, true);
      ui.Mouse(WM_MOUSEMOVE, MK_LBUTTON, x, 10, true);
      ui.Mouse(WM_LBUTTONUP, 0, x, 10, true);
      UpdateWindow(win);
    };
    drag(-100);
    assert(ui.Bounds(Grip).x == 0);
    drag(grip.x + 3);
    SendMessageW(win, WM_MOUSEMOVE, 0, MAKELPARAM(grip.x + 1, grip.y + 1));
    ui.Tick(GetTickCount64() + 370);
    UpdateWindow(win);
    assert(ui.peek);
    click(More);
    SendMessageW(win, WM_MOUSELEAVE, 0, 0);
    ui.Tick(GetTickCount64() + 560);
    assert(ui.peek && ui.menu == More);
    click(More);
    SendMessageW(win, WM_MOUSELEAVE, 0, 0);
    ui.Tick(GetTickCount64() + 560);
    UpdateWindow(win);
    assert(!ui.peek);
    click(Expand);
    assert(!ui.folded);
    click(Minimize);
    assert(IsIconic(win) && viewer.streams_[1].count == 2);
    wchar_t title[128]{};
    GetWindowTextW(win, title, 128);
    assert(std::wstring(title).find(L"林夏") != std::wstring::npos && ui.minimized_key);
    std::puts("IsIconic=1 restore hotkey registered, task title contains peer name");
    SendMessageW(win, WM_HOTKEY, 1, MAKELPARAM(MOD_CONTROL | MOD_ALT, 'H'));
    assert(!IsIconic(win));
    RECT restored{};
    GetClientRect(win, &restored);
    assert(restored.right == 908 && restored.bottom == 578);
    shot("10-restored");
    click(Maximize);
    assert(IsZoomed(win));
    ui.ToggleFullscreen();
    assert(ui.full);
    ui.ToggleFullscreen();
    assert(IsZoomed(win));
    // 只在隔离桌面按原稿尺寸对照工作区和全屏。
    size(1024, 622);
    assert(IsZoomed(win));
    shot("11-max");
    ui.ToggleMaximize();
    ui.ToggleFullscreen();
    size(1024, 576);
    shot("12-full");
    click(Expand);
    shot("13-fullbar");
    click(More);
    SendMessageW(win, WM_KEYDOWN, VK_ESCAPE, 0);
    assert(!ui.menu && ui.full);
    SendMessageW(win, WM_KEYDOWN, VK_ESCAPE, 0);
    assert(!ui.full);
    size(654, 546);
    shot("14-fit");
    size(908, 578);
    click(Scale);
    click(Original);
    assert(ui.zoom == 100);
    shot("15-pixel");
    click(Fit);
    click(Scale);
    shot("16-scale");
    click(Picture);
    shot("17-picture");
    click(More);
    shot("18-more");
    click(Input);
    shot("19-input");
    click(Back);
    click(Keys);
    shot("20-keys");
    click(BindFull);
    ui.Key('H', true, false, MOD_CONTROL | MOD_ALT);
    assert(ui.edit == 0 && !ui.notice.empty());
    ui.Key(VK_ESCAPE, true, false, 0);
    assert(ui.edit < 0);
    click(BindCursor);
    ui.Key('J', true, false, MOD_CONTROL | MOD_ALT);
    assert(ui.bindings[2].key == 'J');
    click(ResetKeys);
    assert(ui.bindings == defaults);
    click(Back);
    click(Stats);
    shot("21-stats");
    click(CloseMenu);
    size(435, 309);
    shot("36-compact");
    size(908, 578);
    click(More);
    click(Input);
    click(Combos);
    shot("37-send");
    click(CloseMenu);
    // 独立桌面不抢占用户前台。只给消息处理函数传入虚构焦点，系统消息仍由实际前台判断。
    auto mouse = [&](UINT msg) { ui.Mouse(msg, MAKEWPARAM(0, XBUTTON2), 454, 280, true); };
    mouse(WM_XBUTTONDOWN);
    assert(sent.empty());
    // 仅向内存回调验证查看器的已授权分支，没有受控端和任何系统输入注入。
    viewer.allow_control_ = true;
    SetFocus(win);
    assert(!ui.Focused());
    SendMessageW(win, WM_XBUTTONDOWN, MAKEWPARAM(0, XBUTTON2), MAKELPARAM(454, 280));
    assert(sent.empty());
    mouse(WM_XBUTTONDOWN);
    assert(sent.size() == 1 && sent.back()["button"] == "forward");
    SendMessageW(win, WM_KILLFOCUS, 0, 0);
    assert(sent.size() == 2 && sent.back()["kind"] == "mouse_up");
    viewer.SetControlAllowed(false);
    mouse(WM_XBUTTONDOWN);
    assert(sent.size() == 2 && viewer.streams_[1].count == 2);
    std::puts("redraw count unchanged, menu, focus, XBUTTON, minimize/restore, full screen OK");
    DestroyWindow(win);
    viewer.ClearAndClose();
    assert(!viewer.FramePresented() && viewer.streams_.empty());
    assert(SetThreadDesktop(original));
    CloseDesktop(isolated);
    return 0;
  }

  static void Capture(HWND win, const std::filesystem::path& dest) {
    RECT rc{};
    GetClientRect(win, &rc);
    HDC window = GetDC(win);
    HDC dc = CreateCompatibleDC(window);
    BITMAPINFO info{};
    info.bmiHeader = {sizeof(BITMAPINFOHEADER), rc.right, -rc.bottom, 1, 32, BI_RGB};
    void* pixels = nullptr;
    auto bmp = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &pixels, nullptr, 0);
    auto old = SelectObject(dc, bmp);
    assert(PrintWindow(win, dc, PW_CLIENTONLY));
    GdiFlush();
    DWORD bytes = rc.right * rc.bottom * 4;
    BITMAPFILEHEADER header{0x4d42, 54 + bytes, 0, 0, 54};
    std::ofstream out(dest, std::ios::binary);
    out.write(reinterpret_cast<const char*>(&header), sizeof(header));
    out.write(reinterpret_cast<const char*>(&info.bmiHeader), 40);
    out.write(static_cast<char*>(pixels), bytes);
    assert(out);
    SelectObject(dc, old);
    DeleteObject(bmp);
    DeleteDC(dc);
    ReleaseDC(win, window);
  }
};
}  // namespace shangheng::assist

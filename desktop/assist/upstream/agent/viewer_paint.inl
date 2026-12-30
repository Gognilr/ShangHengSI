namespace {
using Color = COLORREF;
constexpr Color Ink = RGB(20, 38, 58), Muted = RGB(80, 99, 122), Brand = RGB(2, 131, 112),
                Pale = RGB(230, 246, 241), Red = RGB(185, 56, 60), White = RGB(255, 255, 255),
                Line = RGB(222, 231, 239), Surface = RGB(244, 247, 250), Dark = RGB(25, 47, 59),
                Dim = RGB(123, 139, 157), Teal = RGB(17, 48, 57), Amber = RGB(157, 74, 6);

struct Painter {
  ViewerUI& ui;
  HDC dc;
  int D(int x) { return ui.D(x); }
  std::map<int, HFONT> fonts;
  Painter(ViewerUI& u, HDC canvas) : ui(u), dc(canvas) { SetBkMode(dc, TRANSPARENT); }
  ~Painter() {
    for (auto pair : fonts) DeleteObject(pair.second);
  }
  void Fill(Box box, Color color, int radius = 0, Color border = CLR_INVALID) {
    if (box.w <= 0 || box.h <= 0) return;
    auto brush = CreateSolidBrush(color);
    if (!radius) {
      auto rc = Rect(box);
      FillRect(dc, &rc, brush);
    } else {
      auto pen = CreatePen(PS_SOLID, 1, border == CLR_INVALID ? color : border);
      auto old = SelectObject(dc, brush);
      auto line = SelectObject(dc, pen);
      RoundRect(dc, box.x, box.y, box.right(), box.bottom(), D(radius * 2), D(radius * 2));
      SelectObject(dc, line);
      SelectObject(dc, old);
      DeleteObject(pen);
    }
    DeleteObject(brush);
  }
  void Text(Box b, const std::wstring& s, int size = 13, Color color = Ink, UINT align = DT_LEFT,
            bool bold = false, bool glyph = false) {
    if (s.empty() || b.w <= 0 || b.h <= 0) return;
    auto& f = fonts[size + (bold ? 100 : 0) + (glyph ? 200 : 0)];
    if (!f)
      f = CreateFontW(-D(size), 0, 0, 0, bold ? FW_SEMIBOLD : FW_NORMAL, FALSE, FALSE, FALSE,
                      DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
                      DEFAULT_PITCH, glyph ? L"Segoe MDL2 Assets" : L"Microsoft YaHei UI");
    auto old = SelectObject(dc, f);
    SetTextColor(dc, color);
    auto rc = Rect(b);
    DrawTextW(dc, s.c_str(), -1, &rc,
              DT_NOPREFIX | DT_SINGLELINE | DT_VCENTER | align | DT_END_ELLIPSIS);
    SelectObject(dc, old);
  }
  void Icon(Box b, wchar_t glyph, Color c = Ink, int size = 14) {
    Text(b, std::wstring(1, glyph), size, c, DT_CENTER, false, true);
  }
  void HitArea(Box b, int id, const std::wstring& hint = L"") { ui.hits.push_back({b, id, hint}); }
  bool Hover(int id) { return id != Disabled && ui.hover == id; }
};
std::wstring Dimensions(int w, int h) {
  return w > 0 && h > 0 ? std::to_wstring(w) + L" × " + std::to_wstring(h) : L"暂无数据";
}
}  // namespace

void ViewerUI::Paint(HDC target, bool screen) {
  if (cw < 1 || ch < 1) return;
  HDC dc = CreateCompatibleDC(target);
  HBITMAP bmp = CreateCompatibleBitmap(target, cw, ch);
  if (!dc || !bmp) {
    if (dc) DeleteDC(dc);
    if (bmp) DeleteObject(bmp);
    return;
  }
  auto old = SelectObject(dc, bmp);
  Painter p(*this, dc);
  p.Fill({0, 0, cw, ch}, Dark);
  hits.clear();
  const int bar_height = D(cw < D(586) ? 82 : 55);
  bar = {0, 0, cw, bar_height};
  if (full && cw > D(785)) bar = {(cw - D(785)) / 2, 0, D(785), bar_height};
  int offset = folded || full ? 0 : bar.h;
  Box clip{0, offset, cw, ch - offset};
  auto media = Options();
  if (mapped && mapped_revision != media.revision) {
    ReleaseInputs();
    mapped = false;
  }
  int width = Display().width, height = Display().height;
  uint64_t count = 0;
  bool drew = false;
  auto now = GetTickCount64();
  {
    std::lock_guard<std::mutex> lock(source.frame_mutex_);
    stats = source.stats_;
    if (now - stats.sampled > 3500) stats = {};
    auto& frame = source.streams_[Display().screen];
    // 计划内的分辨率和 DPI 变更均使旧帧失效，不能只凭宽高比继续操作。
    if (frame.revision != media.revision) {
      if (!frame.pixels.empty()) SecureZeroMemory(frame.pixels.data(), frame.pixels.size());
      frame.pixels.clear();
      frame.width = frame.height = 0;
      frame.revision = media.revision;
      source.info_.displays[index].width = width = media.width;
      source.info_.displays[index].height = height = media.height;
    }
    frame_w = frame.width;
    frame_h = frame.height;
    count = frame.count;
    if (width <= 0 || height <= 0) {
      width = frame_w;
      height = frame_h;
    }
    view = Viewport::Fit(clip, width, height, zoom, pan_x, pan_y);
    if (source.running_ && !frame.pixels.empty() && clip.h > 0) {
      BITMAPINFO info{};
      info.bmiHeader = {sizeof(BITMAPINFOHEADER), frame_w, -frame_h, 1, 32, BI_RGB};
      int saved = SaveDC(dc);
      IntersectClipRect(dc, 0, offset, cw, ch);
      // 仅调整本地缩放滤波。按上一帧耗时保留绘制余量，画质优先时保留用户选定滤波。
      bool smooth = quality == High || (quality == Medium && view.image.w < frame_w);
      if (preference != Detail && render_ms > (preference == Speed ? 16 : 33)) smooth = false;
      SetStretchBltMode(dc, smooth ? HALFTONE : COLORONCOLOR);
      if (smooth) SetBrushOrgEx(dc, 0, 0, nullptr);
      auto b = view.image;
      drew = StretchDIBits(dc, b.x, b.y, b.w, b.h, 0, 0, frame_w, frame_h,
                           frame.pixels.data(), &info, DIB_RGB_COLORS, SRCCOPY) > 0;
      RestoreDC(dc, saved);
      render_ms = GetTickCount64() - now;
    } else {
      p.Text(clip, L"正在等待受助端画面…", 14, White, DT_CENTER);
    }
  }
  // 缩放后允许偶数对齐造成的两像素误差。映射存疑不再放行输入。
  bool reliable =
      width > 0 && height > 0 &&
      std::abs(double(frame_w) * height - double(frame_h) * width) <= 2. * (width + height);
  if (!reliable && drew && Control()) {
    ReleaseInputs();
    source.SetControlAllowed(false);
    Notice(L"定位不可靠，已降为仅查看");
  }
  if (show_stats && drew) {
    Box label{D(12), ch - D(39), std::min(D(270), cw - D(24)), D(28)};
    p.Fill(label, Teal, 5);
    p.Text(label,
           Decimal(stats.rtt, 0, L" ms") + L"    " + Decimal(fps, 1, L" FPS") + L"    " +
               Decimal(stats.bitrate / 1e6, 2, L" Mbps"),
           12, White, DT_CENTER);
    p.HitArea(label, Disabled);
  }
  if (drew && view.Overflow()) {
    Box card{cw - D(146), ch - D(111), D(132), D(98)};
    p.Fill(card, Dark, 8);
    p.HitArea(card, Disabled);
    nav = {card.x + D(8), card.y + D(6), D(116), D(65)};
    p.Fill(nav, RGB(74, 103, 114), 4);
    double fx = std::min(1., double(clip.w) / view.image.w),
           fy = std::min(1., double(clip.h) / view.image.h);
    Box visible{nav.x + int(pan_x * (1 - fx) * nav.w), nav.y + int(pan_y * (1 - fy) * nav.h),
                std::max(D(3), int(fx * nav.w)), std::max(D(3), int(fy * nav.h))};
    p.Fill(visible, RGB(75, 137, 142), 2, White);
    p.HitArea(nav, Navigator, L"拖动查看画面");
    Box fit{card.x + D(6), nav.bottom(), card.w - D(12), D(25)};
    p.Text(fit, std::to_wstring(zoom) + L"%", 11, White);
    p.Text(fit, L"自适应", 12, White, DT_RIGHT);
    p.Icon({fit.x + D(49), fit.y, D(22), fit.h}, 0xe9a6, White, 12);
    p.HitArea(fit, Fit, L"自适应窗口");
  }
  if (Control() && !Paused() && source.paste_progress_) {
    auto transfer = source.paste_progress_();
    if (transfer.active) {
      const int w = std::min(D(305), cw - D(36));
      Box card{cw - w - D(18), ch - D(view.Overflow() ? 186 : 78), w, D(64)};
      p.Fill(card, White, 11, Line);
      p.HitArea(card, Disabled);
      p.Text({card.x + D(14), card.y + D(10), w - D(74), D(29)},
             L"正在粘贴　" + Utf8ToWide(transfer.label), 12);
      Box cancel{card.right() - D(54), card.y + D(8), D(46), D(33)};
      if (p.Hover(CancelPaste)) p.Fill(cancel, Pale, 6);
      p.Text(cancel, L"取消", 13, Brand, DT_CENTER, true);
      p.HitArea(cancel, CancelPaste);
      Box track{card.x + D(14), card.y + D(46), w - D(28), D(4)};
      p.Fill(track, Line, 2);
      if (transfer.total) {
        track.w = int(track.w * std::min(1., double(transfer.done) / transfer.total));
        p.Fill(track, Brand, 2);
      }
    }
  }
  Chrome(dc);
  if (menu) Menu(dc);
  if (!full && !IsZoomed(hwnd)) {
    Box grip{cw - D(19), ch - D(19), D(19), D(19)};
    p.Fill(grip, Dark);
    auto pen = CreatePen(PS_SOLID, 1, White);
    auto prev = SelectObject(dc, pen);
    for (int i : {5, 10, 15}) {
      MoveToEx(dc, cw - D(i), ch - D(2), nullptr);
      LineTo(dc, cw - D(2), ch - D(i));
    }
    SelectObject(dc, prev);
    DeleteObject(pen);
    p.HitArea(grip, Disabled);
  }
  if (!notice.empty() && edit < 0) {
    Box toast{(cw - D(252)) / 2, ch - D(52), D(252), D(32)};
    p.Fill(toast, Teal, 6);
    p.Text(toast, notice, 12, White, DT_CENTER);
    p.HitArea(toast, Disabled);
  } else if (hover && !hover_since && !pressed) {
    for (const auto& hit : hits)
      if (hit.id == hover && hit.box.Has(mouse_x, mouse_y) && !hit.hint.empty()) {
        int w = std::min(cw, D(18 + int(hit.hint.size()) * 12));
        Box tooltip = Within({mouse_x - w / 2, mouse_y + D(21), w, D(26)}, {0, 0, cw, ch});
        p.Fill(tooltip, Teal, 5);
        p.Text(tooltip, hit.hint, 12, White, DT_CENTER);
        break;
      }
  }
  // 轮廓只标识本机活动窗口，发送操作另行检查系统前台和焦点。
  if (!full && (main || SplitOpen()) && GetActiveWindow() == hwnd) {
    int edge = D(2);
    p.Fill({0, 0, cw, edge}, Brand);
    p.Fill({0, ch - edge, cw, edge}, Brand);
    p.Fill({0, 0, edge, ch}, Brand);
    p.Fill({cw - edge, 0, edge, ch}, Brand);
  }
  bool shown = BitBlt(target, 0, 0, cw, ch, dc, 0, 0, SRCCOPY) != FALSE;
  SelectObject(dc, old);
  DeleteObject(bmp);
  DeleteDC(dc);
  if (screen) {
    mapped_revision = media.revision;
    mapped =
        shown && drew && reliable && source.running_ && IsWindowVisible(hwnd) && !IsIconic(hwnd);
    if (shown && drew && source.running_ && IsWindowVisible(hwnd) && !IsIconic(hwnd) && !start) {
      start = counter_at = now;
      previous_frames = count;
      source.presented_ = true;
      Refresh();
    }
  }
}
void ViewerUI::Chrome(HDC dc) {
  Painter p(*this, dc);
  auto elapsed = start ? Duration((GetTickCount64() - start) / 1000) : L"连接中";
  if (folded && !peek) {
    int w = D(full ? 190 : 102);
    float_bar = {int(grip_position * (cw - w)), 0, w, D(30)};
    auto f = float_bar;
    p.Fill({f.x, -D(10), w, D(40)}, Teal, 10, RGB(72, 97, 105));
    p.HitArea(f, Expand, L"固定工具栏");
    Box grip{f.x, 0, D(27), f.h};
    p.HitArea(grip, Grip, L"水平拖动");
    p.Icon(grip, 0xe700, Line, 12);
    p.Fill({f.x + D(32), D(11), D(7), D(7)}, start ? RGB(95, 223, 202) : Dim, 4);
    p.Text({f.x + D(45), 0, D(34), f.h}, name, 12, White, DT_LEFT, true);
    p.Icon({f.x + D(77), 0, D(16), f.h}, 0xe70d, White, 10);
    if (full) {
      Box exit{f.x + D(102), 0, D(88), f.h};
      p.Fill({exit.x, 0, 1, f.h}, Muted);
      p.Icon({exit.x, 0, D(23), exit.h}, 0xe73f, White, 12);
      p.Text({exit.x + D(26), 0, D(60), exit.h}, L"退出全屏", 12, White);
      p.HitArea(exit, Fullscreen, L"退出全屏 " + bindings[0].Label());
    }
    return;
  }
  float_bar = {};
  bool narrow = !main && bar.w < D(586), compact = bar.w < D(full ? 780 : 813);
  int row = narrow ? D(33) : D(34);
  int y = bar.y + (narrow ? D(6) : (bar.h - row) / 2);
  p.Fill(bar, White, full ? 10 : 0);
  p.HitArea(bar, Title);
  int right = bar.right() - D(narrow ? 7 : 9);
  auto tool = [&](int id, wchar_t glyph, std::wstring label, std::wstring hint, int w) {
    right -= D(w);
    Box b{right, y, D(w), row};
    bool on = p.Hover(id) || menu == id || id == Scale;
    bool stop = id == End;
    if (stop || on) p.Fill(b, stop ? Red : Pale, 7);
    Color c = stop ? White : on ? Brand : Ink;
    if (label.empty())
      p.Icon(b, glyph, c, 14);
    else if (!glyph)
      p.Text(b, label, compact ? 12 : 13, c, DT_CENTER, stop);
    else {
      p.Icon({b.x + D(3), y, D(22), row}, glyph, c, 14);
      p.Text({b.x + D(26), y, b.w - D(27), row}, label, compact ? 12 : 13, c, DT_LEFT, stop);
    }
    p.HitArea(b, id, hint);
  };
  if (main) {
    p.Fill(bar, Surface);
    p.Icon({bar.x + D(5), y, D(21), row}, 0xe7f4);
    p.Text({bar.x + D(30), y, D(100), row}, L"屏幕 " + std::to_wstring(Display().screen),
           14, Ink, DT_LEFT, true);
    tool(Fullscreen, full ? 0xe73f : 0xe740, L"", full ? L"退出全屏" : L"全屏", 32);
    tool(Merge, 0xe8f4, L"合并", L"合并", 64);
    tool(SwitchHere, 0, L"切到此屏", L"切到此屏", 78);
    return;
  }
  if (!full)
    tool(Maximize, IsZoomed(hwnd) ? 0xe923 : 0xe922, L"", IsZoomed(hwnd) ? L"还原" : L"最大化", 32);
  tool(Minimize, 0xe921, L"", L"最小化 " + bindings[1].Label(), 32);
  tool(Fold, folded ? 0xe718 : 0xe96d, L"", folded ? L"固定工具栏" : L"收起工具栏", 32);
  right -= D(5);
  p.Fill({right, y, 1, row}, Line);
  if (narrow) {
    y += D(36);
    right = bar.right() - D(7);
  } else
    right -= D(8);
  tool(End, compact ? 0 : 0xe71a, L"结束协助", L"结束协助", compact ? 68 : 91);
  if (narrow) right = bar.x + D(7 + 66 + 62 + 60 + (full ? 85 : 60));
  bool icons = !narrow && bar.w < D(full ? 650 : 625);
  tool(Fullscreen, full ? 0xe73f : 0xe740,
       icons  ? L""
       : full ? L"退出全屏"
              : L"全屏",
       (full ? L"退出全屏 " : L"全屏 ") + bindings[0].Label(),
       icons  ? 36
       : full ? 85
              : 60);
  tool(More, 0xe712, icons ? L"" : L"更多", L"更多", icons ? 36 : 60);
  tool(Picture, 0xe9e9, icons ? L"" : L"画面", L"画面设置", icons ? 36 : 62);
  right -= D(compact ? 66 : 72);
  Box scale{right, y, D(compact ? 65 : 71), row};
  p.Fill(scale, Pale, 6);
  p.Text({scale.x, y, scale.w - D(13), row}, zoom ? std::to_wstring(zoom) + L"%" : L"自适应", 12,
         Brand, DT_CENTER);
  p.Icon({scale.right() - D(19), y, D(16), row}, 0xe70d, Brand, 10);
  p.HitArea(scale, Scale, L"本机缩放");
  int x = bar.x + D(compact ? 8 : 14);
  y = narrow ? D(6) : (bar.h - row) / 2;
  Box monitor{x, y, D(47), row};
  p.Fill(monitor, Pale, 8);
  p.Icon({x, y, D(Multi() ? 32 : 47), row}, 0xe7f4, Brand, 15);
  if (Multi()) p.Icon({x + D(29), y, D(13), row}, 0xe70d, Brand, 10);
  auto screen = L"屏幕 " + std::to_wstring(Display().screen) + L" · " +
                Dimensions(Display().width, Display().height);
  p.HitArea(monitor, Multi() ? Screens : Disabled, Multi() ? L"切换显示器" : screen);
  x = monitor.right() + D(8);
  bool control = Control() && !Paused();
  int badgeWidth = D(compact ? 46 : 67);
  bool with_device = Multi() && narrow && cw >= D(435);
  int badgeX = compact ? x + D(narrow ? (with_device ? 165 : 91) : 72) : std::min(right - D(73), x + D(190));
  if (!narrow) badgeX = std::min(badgeX, right - badgeWidth - D(5));
  Box badge{badgeX, y + (row - D(compact ? 22 : 26)) / 2, badgeWidth, D(compact ? 22 : 26)};
  p.Fill(badge, control ? RGB(255, 245, 231) : Pale, 6);
  if (!compact)
    p.Icon({badge.x + D(3), badge.y, D(21), badge.h}, control ? 0xe962 : 0xe7b3,
           control ? Amber : Brand, 12);
  p.Text({badge.x + (compact ? 0 : D(18)), badge.y, badge.w - (compact ? 0 : D(18)), badge.h},
         control ? L"可操作" : L"仅查看", 12, control ? Amber : Brand, DT_CENTER, true);
  if (narrow) {
    p.Text({x, y, D(35), row}, name, 13, Ink, DT_LEFT, true);
    if (with_device) p.Text({x + D(36), y, D(72), row}, device, 12, Muted);
    p.Text({badgeX - D(55), y, D(54), row}, elapsed, 11, Muted);
  } else {
    int w = badgeX - x - D(5);
    int nw = compact ? w : std::min(D(90), std::max(D(35), D(int(name.size()) * 14 + 5)));
    p.Text({x, y - D(2), nw, D(19)}, name, 13, Ink, DT_LEFT, true);
    if (!compact) p.Text({x + nw + D(3), y - D(2), w - nw - D(3), D(19)}, device, 12, Muted);
    if (!compact) p.Text({x, y + D(17), w - D(56), D(18)}, screen, 12, Muted);
    p.Text({x, y + D(17), w, D(18)}, elapsed, compact ? 11 : 12, Muted,
           compact ? DT_LEFT : DT_RIGHT);
  }
}
void ViewerUI::Menu(HDC dc) {
  Painter p(*this, dc);
  const auto media = Options();
  bool audio_disabled = !media.sound_reason.empty() && media.sound_reason == media.mic_reason;
  int choice_count = choices == ResolutionList ? int(media.modes.size()) :
                     choices == ScaleList ? int(media.scales.size()) : 0;
  auto origin = Bounds(anchor);
  int w = std::min(cw - D(12), D(menu == Scale || menu == More ? 228 : 318));
  int height = D(menu == Screens   ? 112 + 50 * int(source.info_.displays.size())
                 : menu == Scale     ? 273
                 : menu == More    ? (Multi() ? 308 : 273)
                 : menu == Picture ? 351
                 : menu == AudioMenu ? 149
                 : menu == DisplayMenu ? 278 + choice_count * 30
                 : menu == Stats   ? 333
                 : menu == Input   ? 295
                 : menu == Keys    ? 246
                                   : 230);
  const bool media_menu = menu == DisplayMenu || menu == AudioMenu;
  int top = bar.bottom() - D(media_menu ? 4 : 3);
  if (ch - top < height) top = std::max(D(3), ch - height - D(3));
  int left = media_menu && bar.w >= D(586) ? bar.right() - D(151) - w : origin.x + (origin.w - w) / 2;
  panel = {std::clamp(left, D(6), cw - w - D(6)), top, w,
           std::min(height, ch - top - D(3))};
  max_scroll = height - panel.h;
  scroll = std::clamp(scroll, 0, max_scroll);
  p.Fill(panel.Move(D(2), D(3)), RGB(138, 159, 171), 12);
  p.Fill(panel, White, 12, Line);
  p.HitArea(panel, Disabled);
  int state = SaveDC(dc);
  IntersectClipRect(dc, panel.x, panel.y, panel.right(), panel.bottom());
  int x = panel.x + D(16), y = top - scroll, inner = w - D(32);
  auto box = [&](int left, int dy, int width, int h) {
    return Box{x + D(left), y + D(dy), D(width), D(h)};
  };
  auto line = [&](int dy) { p.Fill({x, y + D(dy), inner, 1}, Line); };
  auto row = [&](int dy, int id, wchar_t glyph, std::wstring label, std::wstring value = L"",
                 bool arrow = false, bool selected = false, bool enabled = true) {
    auto b = menu == DisplayMenu ? Box{x, y + D(dy), inner, D(35)}
                                 : Box{x - D(8), y + D(dy), inner + D(16), D(35)};
    int action = enabled ? id : Disabled;
    if (selected || p.Hover(action)) p.Fill(b, Pale, 7);
    Color c = !enabled ? Dim : selected ? Brand : Ink;
    p.Icon({x - D(3), b.y, D(22), b.h}, glyph, selected ? Brand : enabled ? Muted : Dim, 14);
    int inset = arrow || selected ? D(24) : D(3);
    p.Text({x + D(25), b.y, inner - D(25) - inset, b.h}, label, 13, c, DT_LEFT, selected);
    p.Text({x, b.y, inner - inset, b.h}, value, 12, Muted, DT_RIGHT);
    if (arrow || selected)
      p.Icon({x + inner - D(16), b.y, D(16), b.h}, selected ? 0xe73e : 0xe76c,
             selected ? Brand : Muted, selected ? 13 : 10);
    p.HitArea(b, action);
  };
  auto group = [&](int dy, const wchar_t* label, int first, int selected,
                   std::initializer_list<const wchar_t*> labels) {
    p.Text(box(0, dy, 200, 20), label, 12, Muted);
    Box b{x, y + D(dy + 25), inner, D(36)};
    p.Fill(b, Surface, 9);
    int n = int(labels.size()), i = 0;
    for (auto item : labels) {
      int id = first + i;
      Box cell{b.x + (i * inner) / n + D(2), b.y + D(3), inner / n - D(4), D(30)};
      bool on = id == selected;
      if (on || p.Hover(id)) p.Fill(cell, on ? White : Pale, 7, on ? Line : Pale);
      p.Text(cell, item, 12, on ? Brand : id == Remote ? Dim : Muted, DT_CENTER, on);
      p.HitArea(cell, id == Remote ? Disabled : id, id == Remote ? L"当前组件不提供远端光标" : L"");
      ++i;
    }
  };
  auto check = [&](int dy, int id, const wchar_t* text, bool on, bool enabled = true,
                   const std::wstring& reason = L"") {
    Box b{x, y + D(dy), inner, D(35)};
    p.Text(b, text, 13, enabled ? Ink : Dim);
    Box tick{b.right() - D(16), b.y + D(10), D(16), D(16)};
    p.Fill(tick, on ? Brand : White, 2, on ? Brand : enabled ? Muted : Line);
    if (on) p.Icon(tick, 0xe73e, White, 12);
    if (!reason.empty()) p.Text({x, b.y, inner - D(24), b.h}, reason, 12, Muted, DT_RIGHT);
    p.HitArea(b, enabled ? id : Disabled, enabled ? L"" : !reason.empty() ? reason : L"仅查看，不能发送键鼠操作");
  };
  auto latency = Decimal(stats.rtt, 0, L" ms");
  if (menu == Screens) {
    p.Text(box(0, 11, 245, 33), L"已共享的显示器", 13, Ink, DT_LEFT, true);
    Box close{x + inner - D(30), y + D(11), D(30), D(33)};
    p.Icon(close, 0xe711, Muted, 13);
    p.HitArea(close, CloseMenu, L"关闭");
    int pos = 51;
    for (size_t i = 0; i < source.info_.displays.size(); ++i) {
      const auto& d = source.info_.displays[i];
      int id = PickScreen + int(i);
      auto cell = Box{x, y + D(pos), inner, D(50)};
      bool on = i == index;
      if (on || p.Hover(id)) p.Fill(cell, Pale, 7);
      p.Icon(box(5, pos, 22, 50), 0xe7f4, on ? Brand : Muted);
      auto label = L"屏幕 " + std::to_wstring(d.screen) + (d.primary ? L" · 主显示器" : L" · 扩展显示器");
      p.Text(box(34, pos + 5, 212, 20), label, 13, on ? Brand : Ink, DT_LEFT, on);
      p.Text(box(34, pos + 24, 212, 18), Dimensions(d.width, d.height), 12, Muted, DT_LEFT, on);
      if (on) p.Icon(box(259, pos, 22, 50), 0xe73e, Brand, 13);
      p.HitArea(cell, id);
      pos += 50;
    }
    line(pos + 6);
    row(pos + 13, SplitOpen() ? Merge : Split, 0xe89f, SplitOpen() ? L"合并" : L"分成两个窗口");
  } else if (menu == Scale) {
    int pos = 7;
    for (int id = Fit; id <= Twice; ++id) {
      int percent = kRatios[id - Fit];
      std::wstring label = id == Fit        ? L"自适应窗口"
                           : id == Original ? L"原始大小　100%"
                                            : std::to_wstring(percent) + L"%";
      row(pos, id,
          id == Fit        ? 0xe9a6
          : id == Original ? 0xeb9f
                           : 0xe721,
          label, L"", false, zoom == percent);
      pos += 35;
      if (id == Original) {
        line(pos + 6);
        pos += 13;
      }
    }
  } else if (menu == More) {
    if (Multi()) {
      row(7, Screens, 0xe7f4, L"切换显示器", L"", true);
      y += D(35);
    }
    row(7, Input, 0xe962, L"键盘和鼠标", L"", true);
    row(42, Keys, 0xe765, L"本机快捷键", L"", true);
    row(77, AudioMenu, 0xe767, L"声音和麦克风", audio_disabled ? media.sound_reason : L"",
        !audio_disabled, false, !audio_disabled);
    row(112, Stats, 0xe839, L"连接信息", latency, true);
    line(153);
    row(160, Pause, 0xe7b3, pause ? L"恢复操作" : L"暂停操作，仅查看", L"", false, false,
        Control());
    row(195, Fold, folded ? 0xe718 : 0xe74a, folded ? L"固定工具栏" : L"收起工具栏");
    row(230, Minimize, 0xe921, L"最小化", bindings[1].Label());
  } else {
    if (menu != Picture) {
      auto back = box(0, 10, 29, 35);
      p.Icon(back, 0xe76b, Muted, 11);
      p.HitArea(back, Back, L"返回");
    }
    auto close = Box{x + inner - D(29), y + D(10), D(29), D(35)};
    p.Icon(close, 0xe711, Muted, 12);
    p.HitArea(close, CloseMenu, L"关闭");
    p.Text(box(menu == Picture ? 0 : 34, 10, 180, 35),
           menu == Picture  ? L"画面设置"
           : menu == Input  ? L"键盘和鼠标"
           : menu == Keys   ? L"本机快捷键"
           : menu == AudioMenu ? L"声音和麦克风"
           : menu == DisplayMenu ? L"远端显示"
           : menu == Combos ? L"发送组合键"
                            : L"连接信息",
           14, Ink, DT_LEFT, true);
    if (menu == Picture) {
      group(51, L"画质", Low, quality, {L"流畅", L"均衡", L"高清"});
      group(122, L"目标帧率", Disabled, Disabled, {L"30 帧"});
      group(192, L"画面偏好", Speed, preference, {L"帧率优先", L"平衡", L"画质优先"});
      line(260);
      row(267, DisplayMenu, 0xe7f4, L"远端显示", media.display_reason,
          media.display_reason.empty(), false, media.display_reason.empty());
      row(302, Stats, 0xe839, L"连接信息", latency, true);
    } else if (menu == AudioMenu) {
      check(51, SystemSound, L"收听对方的系统声音", media.sound, media.sound_reason.empty(), media.sound_reason);
      line(93);
      check(100, AdminMic, L"将我的麦克风传到对方电脑", media.microphone, media.mic_reason.empty(), media.mic_reason);
    } else if (menu == DisplayMenu) {
      p.Text(box(0, 46, 95, 28), L"屏幕 " + std::to_wstring(Display().screen), 13, Muted);
      p.Text({x, y + D(46), inner, D(28)}, Dimensions(Display().width, Display().height),
             13, Ink, DT_RIGHT, true);
      line(77);
      int pos = 86;
      auto select = [&](int id, const wchar_t* label, const std::wstring& value, auto option) {
        p.Text(box(0, pos, 105, 29), label, 13, Ink);
        Box field{x + inner - D(155), y + D(pos), D(155), D(29)};
        p.Fill(field, Surface, 6, Line);
        p.Text({field.x + D(12), field.y, field.w - D(35), field.h}, value, 12, Ink);
        p.Icon({field.right() - D(19), field.y, D(18), field.h}, 0xe70d, Ink, 10);
        p.HitArea(field, id);
        pos += 36;
        if (choices != id) return;
        for (int i = 0; i < choice_count; ++i) {
          auto text = option(i);
          Box b{field.x, y + D(pos - 5), field.w, D(30)};
          bool selected = text == value;
          if (selected || p.Hover(ModeChoice + i)) p.Fill(b, Pale, 5);
          p.Text({b.x + D(12), b.y, b.w - D(12), b.h}, text, 12, selected ? Brand : Ink);
          // 只有面板内可见的下拉项允许命中，滚动时不让裁掉的项目盖住标题栏。
          int first = std::max(b.y, panel.y), last = std::min(b.bottom(), panel.bottom());
          if (last > first) p.HitArea({b.x, first, b.w, last - first}, ModeChoice + i);
          pos += 30;
        }
      };
      if (media.display_reason.empty()) {
        auto mode = [&](int i) {
          auto size = media.modes[i];
          return i == 0 ? std::wstring(L"保持原样") : Dimensions(size.first, size.second);
        };
        if (!media.modes.empty()) {
          bool same = media.width == media.original_width && media.height == media.original_height;
          select(ResolutionList, L"分辨率", same ? L"保持原样" : Dimensions(media.width, media.height), mode);
        }
        if (!media.scales.empty())
          select(ScaleList, L"系统缩放", std::to_wstring(media.scale) + L"%",
                 [&](int i) { return std::to_wstring(media.scales[i]) + L"%"; });
        p.Text({x, y + D(pos), inner, D(26)}, L"仅对本次协助生效，结束后恢复原显示设置。", 12, Muted);
        row(pos + 23, RestoreDisplay, 0xe72c, L"恢复原显示设置");
        pos += 64;
      } else {
        p.Text({x, y + D(pos), inner, D(35)}, media.display_reason, 13, Muted);
        pos += 41;
      }
      line(pos);
      row(pos + 7, Fit, 0xe9a6, L"本机自适应窗口", L"", false, zoom == 0);
    } else if (menu == Input) {
      group(51, L"光标显示", Local, cursor, {L"本机", L"远端", L"隐藏"});
      line(119);
      check(126, SystemKeys, L"转发系统快捷键", Control() && system_keys, Control());
      check(162, InvertWheel, L"反转滚轮方向", Control() && invert, Control());
      check(198, SideKeys, L"转发鼠标前进和后退键", Control() && side_keys, Control());
      line(241);
      row(247, Combos, 0xe765, L"发送组合键", L"", true);
    } else if (menu == Keys) {
      for (int i = 0; i < 3; ++i) {
        int dy = 50 + i * 36;
        p.Text(box(0, dy, 145, 34), i == 0   ? L"进入或退出全屏"
                                    : i == 1 ? L"最小化或恢复"
                                             : L"切换光标模式");
        auto label = bindings[i].Label();
        int kw = std::min(inner - D(140), D(std::max(72, int(label.size()) * 7 + 9)));
        Box key{x + inner - kw, y + D(dy + 3), kw, D(29)};
        p.Fill(key, edit == i ? Pale : Surface, 5, edit == i ? Brand : Line);
        p.Text(key, edit == i ? L"请按组合键" : label, 11, Ink, DT_CENTER);
        p.HitArea(key, BindFull + i);
      }
      line(164);
      row(170, ResetKeys, 0xe72c, L"恢复默认");
      p.Text({x, y + D(210), inner, D(25)}, notice.empty() ? L"编辑时按 Esc 取消。" : notice, 12,
             notice.empty() ? Muted : Red);
    } else if (menu == Combos) {
      bool enabled = Control() && !Paused();
      row(49, SendTab, 0xe80a, L"切换窗口", L"Alt + Tab", false, false, enabled);
      row(84, SendDesktop, 0xe80a, L"显示桌面", L"Win + D", false, false, enabled);
      row(119, SendStart, 0xe80a, L"开始菜单", L"Win", false, false, enabled);
      row(154, SendEsc, 0xe80a, L"退出当前操作", L"Esc", false, false, enabled);
      if (!enabled) p.Text(box(0, 193, 265, 25), L"仅查看，不能发送组合键。", 12, Muted);
    } else if (menu == Stats) {
      p.Text(box(0, 47, 110, 27), stats.direct ? L"● 内网直连" : L"暂无数据", 12,
             stats.direct ? Brand : Muted);
      if (stats.encrypted) {
        p.Icon(box(78, 47, 22, 27), 0xea18, Brand);
        p.Text(box(103, 47, 110, 27), L"已加密", 12, Brand);
      }
      auto tile = [&](int col, int dy, const wchar_t* label, std::wstring value) {
        Box b{x + col * (inner + D(8)) / 2, y + D(dy), (inner - D(8)) / 2, D(64)};
        p.Fill(b, Surface, 7);
        p.Text({b.x + D(8), b.y + D(7), b.w - D(16), D(20)}, label, 12, Muted);
        p.Text({b.x + D(8), b.y + D(28), b.w - D(16), D(27)}, value, 16, Ink, DT_LEFT, true);
      };
      tile(0, 83, L"延迟", latency);
      tile(1, 83, L"丢包率", Decimal(stats.loss * 100, 1, L"%"));
      tile(0, 155, L"接收帧率", Decimal(fps, 1, L" FPS"));
      tile(1, 155, L"接收速率", Decimal(stats.bitrate / 1e6, 2, L" Mbps"));
      auto info = [&](int dy, const wchar_t* label, std::wstring value) {
        p.Text(box(0, dy, 105, 21), label, 12, Muted);
        p.Text({x + D(90), y + D(dy), inner - D(90), D(21)}, value, 13, Ink, DT_RIGHT, true);
      };
      info(229, L"画面分辨率", Dimensions(frame_w, frame_h));
      info(250, L"编码 / 解码", stats.decoder.empty() ? L"暂无数据" : Utf8ToWide(stats.decoder));
      line(277);
      check(284, ShowStats, L"在画面左下角显示", show_stats);
    }
  }
  if (max_scroll) {
    int h = panel.h * panel.h / height;
    p.Fill({panel.right() - D(6), panel.y + scroll * (panel.h - h) / max_scroll, D(4), h}, Muted,
           2);
  }
  RestoreDC(dc, state);
}

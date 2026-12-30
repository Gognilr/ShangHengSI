// 分离屏和主窗口共享会话授权，各自持有本机视口、全屏和按键状态。
void ViewerUI::ResetMapping() {
  ResetMenu();
  if (source.invalidate_paste_) source.invalidate_paste_();
  mapped = false;
  zoom = 0;
  pan_x = pan_y = .5;
  fps = -1;
  counter_at = GetTickCount64();
  hits.clear();
}

void ViewerUI::SelectScreen(size_t next) {
  if (next >= source.info_.displays.size()) return;
  if (index == next) {
    ResetMenu();
    return;
  }
  ViewerUI* other = main ? main : SplitOpen() ? detached.get() : nullptr;
  ResetMapping();
  // 先向旧屏释放按键，再交换屏号。收到新屏有效绘制之前不接收操作。
  if (other && other->index == next) {
    other->ResetMapping();
    other->index = index;
    other->UpdateTitle();
    other->ResetFrameCount();
  }
  index = next;
  ResetFrameCount();
  UpdateTitle();
  if (Control() && !Paused() && Focused() && source.focus_paste_) source.focus_paste_();
}

void ViewerUI::ResetFrameCount() {
  std::lock_guard<std::mutex> lock(source.frame_mutex_);
  previous_frames = source.streams_[Display().screen].count;
}

void ViewerUI::StepScreen(bool backwards) {
  auto n = source.info_.displays.size();
  size_t next = (index + (backwards ? n - 1 : 1)) % n;
  ViewerUI* other = main ? main : SplitOpen() ? detached.get() : nullptr;
  if (other && other->index == next) {
    ResetMenu();
    if (source.invalidate_paste_) source.invalidate_paste_();
    if (IsIconic(other->hwnd)) ShowWindow(other->hwnd, SW_RESTORE);
    SetActiveWindow(other->hwnd);
    SetFocus(other->hwnd);
  } else {
    SelectScreen(next);
  }
}

void ViewerUI::SplitWindow() {
  if (main || !Multi() || SplitOpen()) return;
  ResetMenu();
  auto next = std::make_unique<ViewerUI>(source, this);
  next->index = (index + 1) % source.info_.displays.size();
  next->bindings = bindings;
  if (!next->Open()) {
    Notice(L"无法打开分离窗口");
    return;
  }
  if (full) ToggleFullscreen();
  split_max = IsZoomed(hwnd);
  if (split_max) ShowWindow(hwnd, SW_RESTORE);
  RECT rect{};
  GetWindowRect(hwnd, &rect);
  before_split = Region(rect);
  auto work = Region(Monitor(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)).rcWork);
  int gap = D(10);
  int w = std::min(D(498), (work.w - gap) / 2);
  int h = std::min(D(363), work.h);
  int x = work.x + (work.w - w * 2 - gap) / 2;
  int y = work.y + (work.h - h) / 2;
  if (w < D(360)) {
    w = std::min(work.w, D(498));
    x = work.x;
    gap = work.w - w * 2;
  }
  detached = std::move(next);
  Place({x, y, w, h});
  SetWindowPos(detached->hwnd, nullptr, x + w + gap, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE);
  ShowWindow(detached->hwnd, SW_SHOWNOACTIVATE);
  UpdateWindow(detached->hwnd);
  Refresh();
}

void ViewerUI::MergeWindow() {
  if (!SplitOpen()) return;
  detached->ResetMenu();
  ResetMenu();
  if (source.invalidate_paste_) source.invalidate_paste_();
  DestroyWindow(detached->hwnd);
  if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
  if (full) ToggleFullscreen();
  if (IsZoomed(hwnd)) ShowWindow(hwnd, SW_RESTORE);
  RECT r = Rect(before_split);
  Place(Within(before_split, Region(Monitor(MonitorFromRect(&r, MONITOR_DEFAULTTONEAREST)).rcWork)));
  if (split_max) ShowWindow(hwnd, SW_MAXIMIZE);
  SetActiveWindow(hwnd);
  SetFocus(hwnd);
  if (Control() && !Paused() && Focused() && source.focus_paste_) source.focus_paste_();
  Refresh();
}

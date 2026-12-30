// 此文件由 viewer_window.cpp 引入。窗口行为不改变员工端的任何权限。
void ViewerUI::Act(int id, bool focused) {
  if (id == Disabled || id == Title || id == None) return;
  if (id == SystemSound || id == AdminMic) {
    if (menu != AudioMenu || !focused || !source.media_ || !source.running_ || !start) return;
    const bool mic = id == AdminMic;
    auto options = Options();
    if (!(mic ? options.mic_reason : options.sound_reason).empty()) return;
    if (!source.media_->Toggle(mic)) Notice(L"音频设备不可用，已停止");
    Refresh();
    return;
  }
  if (id == RestoreDisplay || id >= ModeChoice) {
    if (menu != DisplayMenu || !focused || !source.media_ || !Control() || Paused() || !start)
      return;
    auto options = Options();
    if (!options.display_reason.empty()) return;
    if (id != RestoreDisplay) {
      size_t i = id - ModeChoice;
      if (choices == ResolutionList && i < options.modes.size()) {
        options.width = options.modes[i].first;
        options.height = options.modes[i].second;
      } else if (choices == ScaleList && i < options.scales.size()) {
        options.scale = options.scales[i];
      } else return;
    }
    ReleaseInputs();
    mapped = false;
    choices = None;
    scroll = 0;
    const int screen = Display().screen;
    bool ok = id == RestoreDisplay ? source.media_->Restore(screen) :
        source.media_->Change(screen, options.width, options.height, options.scale);
    if (!ok) Notice(L"无法核验显示变更，已停止调整");
    Refresh();
    return;
  }
  if (id >= PickScreen) {
    SelectScreen(id - PickScreen);
    return;
  }
  if (id >= Fit && id <= Twice) {
    zoom = kRatios[id - Fit];
    pan_x = pan_y = .5;
    ResetMenu();
    return;
  }
  if (id >= Rate15 && id <= Hidden) {
    if (id <= Rate30) rate = id;
    else if (id <= High) quality = id;
    else if (id <= Detail) preference = id;
    else {
      cursor = id;
      SendMessageW(hwnd, WM_SETCURSOR, (WPARAM)hwnd, HTCLIENT);
    }
    if (focused && source.on_input_ && start)
      Emit({{"kind", "video"}, {"quality", quality - Low}, {"cursor", cursor == Remote},
            {"fps", rate == Rate15 ? 15 : rate == Rate24 ? 24 : 30},
            {"preference", preference == Speed ? 0 : preference == Detail ? 1 : 2}});
    Refresh();
    return;
  }
  if (id >= BindFull && id <= BindCursor) {
    notice.clear();
    edit = id - BindFull;
    Refresh();
    return;
  }
  switch (id) {
    case Split:
      SplitWindow();
      return;
    case Merge:
      Root().MergeWindow();
      return;
    case SwitchHere:
      if (main) {
        main->SelectScreen(index);
        if (IsIconic(main->hwnd)) ShowWindow(main->hwnd, SW_RESTORE);
        SetActiveWindow(main->hwnd);
        SetFocus(main->hwnd);
      }
      return;
    case CancelPaste:
      if (source.cancel_paste_) source.cancel_paste_();
      Refresh();
      return;
    case Fullscreen:
      ToggleFullscreen();
      return;
    case Minimize:
      ResetMenu();
      ShowWindow(hwnd, IsIconic(hwnd) ? SW_RESTORE : SW_MINIMIZE);
      return;
    case Maximize:
      ToggleMaximize();
      return;
    case End:
      SendMessageW(hwnd, WM_CLOSE, 0, 0);
      return;
    case Expand:
    case Fold:
      folded = id == Fold && !folded;
      peek = false;
      enter = leave = 0;
      ResetMenu();
      return;
    case Screens:
      if (!Multi()) return;
      [[fallthrough]];
    case Scale:
    case Picture:
    case More:
      anchor = id;
      ResetMenu(menu == id ? None : id);
      return;
    case ResolutionList:
    case ScaleList:
      if (menu == DisplayMenu && focused && Options().display_reason.empty()) {
        choices = choices == id ? None : id;
        Refresh();
      }
      return;
    case DisplayMenu:
    case AudioMenu:
    case Stats:
    case Input:
    case Keys:
    case Combos:
      parent = menu;
      ResetMenu(id);
      return;
    case Back:
      ResetMenu(parent);
      parent = anchor;
      return;
    case CloseMenu:
      ResetMenu();
      return;
    case Pause:
      if (Control()) {
        pause = !pause;
        if (pause && source.media_ && Options().microphone) source.media_->Toggle(true);
        if (pause && source.invalidate_paste_) source.invalidate_paste_();
        if (!pause && Focused() && source.focus_paste_) source.focus_paste_();
        UpdateTitle();
        if (SplitOpen()) SendMessageW(detached->hwnd, kWmUpdateTitle, 0, 0);
        ResetMenu();
      }
      return;
    case InvertWheel:
      if (Control()) invert = !invert;
      break;
    case SystemKeys:
      if (Control()) system_keys = !system_keys;
      break;
    case SideKeys:
      if (Control()) side_keys = !side_keys;
      break;
    case ShowStats:
      show_stats = !show_stats;
      break;
    case ResetKeys:
      edit = -1;
      for (auto chord : defaults) {
        if (!RegisterHotKey(hwnd, 2, chord.mods | MOD_NOREPEAT, chord.key)) {
          Notice(L"默认快捷键已被占用");
          return;
        }
        UnregisterHotKey(hwnd, 2);
      }
      bindings = defaults;
      notice.clear();
      break;
    case SendTab:
    case SendDesktop:
    case SendStart:
    case SendEsc: {
      if (!Control() || pause) return;
      ResetMenu();
      if (!CanSend(Focused())) return;
      UINT first = id == SendTab ? VK_MENU : id == SendEsc ? VK_ESCAPE : VK_LWIN;
      UINT second = id == SendTab ? VK_TAB : id == SendDesktop ? 'D' : 0;
      // 明确选中的远端组合键不走本机快捷键（例如全屏时发送 Esc）。
      auto emit = [&](UINT key, bool down) {
        Emit(
            {{"kind", down ? "key_down" : "key_up"}, {"vk", key}, {"extended", key == VK_LWIN}});
      };
      emit(first, true);
      if (second) {
        emit(second, true);
        emit(second, false);
      }
      emit(first, false);
      return;
    }
  }
  Refresh();
}

void ViewerUI::ReleaseInputs() {
  if (source.on_input_) {
    for (auto [key, ext] : held)
      Emit({{"kind", "key_up"}, {"vk", key}, {"extended", ext}});
    for (auto& [button, pos] : buttons)
      Emit(
          {{"kind", "mouse_up"}, {"button", button}, {"nx", pos.first}, {"ny", pos.second}});
  }
  held.clear();
  bool release = !buttons.empty() && hwnd && GetCapture() == hwnd;
  buttons.clear();
  if (release) ReleaseCapture();
}

void ViewerUI::Key(UINT key, bool down, bool extended, UINT mods, bool repeat) {
  if (!down) {
    auto it = held.find(key);
    if (it != held.end()) {
      Emit({{"kind", "key_up"}, {"vk", key}, {"extended", it->second}});
      held.erase(it);
    }
    return;
  }
  if (Multi() && key == VK_TAB && (mods == MOD_CONTROL || mods == (MOD_CONTROL | MOD_SHIFT))) {
    if (!repeat) StepScreen((mods & MOD_SHIFT) != 0);
    return;
  }
  if (key == VK_ESCAPE && (edit >= 0 || menu || full)) {
    if (repeat) return;
    if (edit >= 0) {
      edit = -1;
      notice.clear();
      Refresh();
    } else if (menu)
      ResetMenu();
    else
      ToggleFullscreen();
    return;
  }
  if (edit >= 0) {
    if (repeat || key == VK_CONTROL || key == VK_MENU || key == VK_SHIFT) return;
    if (!(mods & (MOD_CONTROL | MOD_ALT)) ||
        !((key >= 'A' && key <= 'Z') || (key >= '0' && key <= '9') ||
          (key >= VK_F1 && key <= VK_F24))) {
      Notice(L"请用 Ctrl 或 Alt 加字母、数字或功能键");
      return;
    }
    Chord chord{key, mods};
    for (int i = 0; i < 3; ++i)
      if (i != edit && bindings[i] == chord) {
        Notice(L"快捷键已被使用");
        return;
      }
    if (!RegisterHotKey(hwnd, 2, mods | MOD_NOREPEAT, key)) {
      Notice(L"快捷键已被占用");
      return;
    }
    UnregisterHotKey(hwnd, 2);
    bindings[edit] = chord;
    edit = -1;
    notice.clear();
    Refresh();
    return;
  }
  for (int i = 0; i < 3; ++i) {
    if (bindings[i] == Chord{key, mods}) {
      if (!repeat) {
        ReleaseInputs();
        Act(i == 0 ? Fullscreen : i == 1 ? Minimize : cursor == Local ? Remote : cursor == Remote ? Hidden : Local);
      }
      return;
    }
  }
  // 文件请求由原版流按清单代次排队。同一次按键不再额外转发 V。
  if (PasteKey(key, mods, repeat, Focused())) return;
  if (key == 'V' && mods == MOD_CONTROL && source.request_paste_ && CanSend(Focused())) {
    Notice(L"未获准粘贴该内容或剪贴板已变化");
    return;
  }
  if (!CanSend(Focused()) || (mods & MOD_ALT && (key == VK_F4 || key == VK_TAB)) ||
      (key == VK_DELETE && (mods & MOD_CONTROL) && (mods & MOD_ALT)) ||
      (!system_keys && (key == VK_LWIN || key == VK_RWIN || key == VK_MENU)))
    return;
  held[key] = extended;
  Emit({{"kind", "key_down"}, {"vk", key}, {"extended", extended},
        {"copy", key == 'C' && mods == MOD_CONTROL && !repeat}});
}

void ViewerUI::Mouse(UINT msg, WPARAM w, int x, int y, bool focused) {
  if (msg == WM_MOUSEWHEEL) {
    POINT p{x, y};
    ScreenToClient(hwnd, &p);
    x = p.x;
    y = p.y;
    if (menu) {
      scroll = std::clamp(scroll - (GET_WHEEL_DELTA_WPARAM(w) > 0 ? D(48) : -D(48)), 0, max_scroll);
      Refresh();
      return;
    }
  }
  int hit = HitTest(x, y);
  auto now = GetTickCount64();
  if (msg == WM_MOUSEMOVE) {
    TRACKMOUSEEVENT track{sizeof(track), TME_LEAVE, hwnd};
    TrackMouseEvent(&track);
    mouse_x = x;
    mouse_y = y;
    if (hit != hover) {
      hover = hit;
      hover_since = hit ? now : 0;
      Refresh();
    }
    if (folded && !peek && !pressed && float_bar.Has(x, y)) {
      if (!enter) enter = now;
    } else
      enter = 0;
    if (peek && !menu && !bar.Has(x, y) && !pressed) {
      if (!leave) leave = now;
    } else
      leave = 0;
  }

  if (msg == WM_LBUTTONDOWN && (hit || menu)) {
    ReleaseInputs();
    if (!hit || (menu && !panel.Has(x, y) && !bar.Has(x, y))) {
      ResetMenu();
      return;
    }
    pressed = hit;
    if (hit == Grip) grab = x - float_bar.x;
    SetCapture(hwnd);
  }
  if (pressed == Grip || pressed == Navigator) {
    dragging = true;
    enter = 0;
    if (pressed == Grip) {
      grip_position = std::clamp((x - grab) / double(std::max(1, cw - float_bar.w)), 0., 1.);
    } else {
      auto position = [](int click, int size, int shown, int all) {
        if (shown >= all) return .5;
        return std::clamp((double(click) * all / size - .5 * shown) / (all - shown), 0., 1.);
      };
      pan_x = position(x - nav.x, nav.w, view.clip.w, view.image.w);
      pan_y = position(y - nav.y, nav.h, view.clip.h, view.image.h);
    }
    Refresh();
  }
  if (pressed) {
    if (msg == WM_LBUTTONUP) {
      int action = pressed;
      pressed = None;
      dragging = false;
      ReleaseCapture();
      if (hit == action && hit != Grip && hit != Navigator) Act(action, focused);
    }
    return;
  }
  if (hit || menu || !CanSend(focused)) {
    if (!buttons.empty()) ReleaseInputs();
    return;
  }
  double nx = 0, ny = 0;
  if (!view.Map(x, y, nx, ny)) {
    if (source.drop_out_ && buttons.count("left") && GetCapture() == hwnd) {
      if (msg == WM_MOUSEMOVE) return;
      if (msg == WM_LBUTTONUP && (x < 0 || x >= cw || y < 0 || y >= ch)) {
        POINT drop{x, y};
        if (ClientToScreen(hwnd, &drop)) {
          source.drop_out_(drop.x, drop.y);
          Emit({{"kind", "drag_out"}});
        }
      }
    }
    if (!buttons.empty()) ReleaseInputs();
    return;
  }
  if (msg == WM_MOUSEMOVE) {
    for (auto& entry : buttons) entry.second = {nx, ny};
    Emit({{"kind", "mouse_move"}, {"nx", nx}, {"ny", ny}});
  } else if (msg == WM_MOUSEWHEEL) {
    int delta = GET_WHEEL_DELTA_WPARAM(w);
    Emit(
        {{"kind", "mouse_wheel"}, {"nx", nx}, {"ny", ny}, {"delta", invert ? -delta : delta}});
  } else {
    bool down = msg == WM_LBUTTONDOWN || msg == WM_RBUTTONDOWN || msg == WM_MBUTTONDOWN ||
                msg == WM_XBUTTONDOWN;
    std::string button;
    if (msg == WM_XBUTTONDOWN || msg == WM_XBUTTONUP) {
      if (!side_keys) return;
      button = GET_XBUTTON_WPARAM(w) == XBUTTON2 ? "forward" : "back";
    } else if (msg == WM_MBUTTONDOWN || msg == WM_MBUTTONUP)
      button = "middle";
    else if (msg == WM_RBUTTONDOWN || msg == WM_RBUTTONUP)
      button = "right";
    else
      button = "left";
    if (down) {
      buttons[button] = {nx, ny};
      SetCapture(hwnd);
    } else if (!buttons.erase(button))
      return;
    Emit(
        {{"kind", down ? "mouse_down" : "mouse_up"}, {"button", button}, {"nx", nx}, {"ny", ny}});
    if (buttons.empty() && GetCapture() == hwnd) ReleaseCapture();
  }
}

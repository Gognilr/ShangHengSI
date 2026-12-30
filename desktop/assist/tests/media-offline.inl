// 复用原生查看器测试入口。两个方向只投递内存 PCM，显示器只改本结构体。
static int Media(const fs::path& dir) {
  CHECK(ImmDisableIME(0));  // 只限当前测试线程，防止输入法辅助窗口占用隔离桌面。
  const auto old = GetThreadDesktop(GetCurrentThreadId());
  auto desk = CreateDesktopW((L"SI-Media-" + std::to_wstring(GetCurrentProcessId())).c_str(),
                             nullptr, nullptr, 0, GENERIC_ALL, nullptr);
  CHECK(desk && SetThreadDesktop(desk));
  SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
  MediaScreen monitor;
  auto& d = monitor.display;
  d.display_id = 1;
  d.display_key = "fiction-panel";
  d.current = {1920, 1080};
  d.modes = {d.current, {1280, 720}};
  d.scale_percent = 100;
  d.scale_percentages = {100, 125};
  monitor.topology = "layout-a";
  monitor.reversible = monitor.traceable = true;
  const auto original = monitor;
  std::vector<std::string> extras{"system_audio", "microphone", "display_settings"};
  MediaCapabilities caps{2, true, true, true, true};
  MediaPorts ports;
  bool live = true, system = false, mic = false;
  int writes = 0, played = 0;
  std::map<std::string, bool> indicators;
  ports.authorized = [&] { return live; };
  ports.status = [&](const std::string& item, bool on) { indicators[item] = on; };
  ports.stream = [&](bool microphone, bool open) {
    (microphone ? mic : system) = open;
    return true;
  };
  ports.pcm = [&](const std::string& stream, const int16_t* pcm, size_t samples) {
    bool stereo = stream == crossdesk::kHostAudioStream;
    CHECK(stereo || stream == crossdesk::kMicrophoneStream);
    CHECK(samples == (stereo ? 960 : 480) && pcm[0] == (stereo ? 7 : 13));
    ++played;
    return true;
  };
  ports.read = [&](int screen) -> std::optional<MediaScreen> {
    CHECK(screen == 1);
    return monitor;
  };
  ports.apply = [&](const MediaScreen& expected, const MediaScreen& desired) {
    if (!(expected == monitor)) return false;
    CHECK(desired.session == "A" && desired.request > expected.request);
    ++writes;
    monitor = desired;
    return true;
  };
  std::vector<MediaScreen> allowed{monitor};
  MediaSession media("A", true, extras, allowed, caps, caps, ports);
  int16_t sound[960]{7}, voice[480]{13};
  CHECK(!system && !mic && !media.Packet("A", false, sound, 960));
  CHECK(!media.State(2).display_reason.empty() && !media.Change(2, 1280, 720, 125));
  ViewerWindow a;
  a.running_ = a.allow_control_ = true;
  a.info_ = {"林夏", "FIN-LAPTOP", 1, 1920, 1080};
  a.media_ = &media;
  a.on_input_ = [](const auto&) {};
  ViewerUI ui(a);
  CHECK(ui.Open());
  ShowWindow(ui.hwnd, SW_SHOW);
  SetWindowPos(ui.hwnd, nullptr, 0, 0, 908, 578, SWP_NOZORDER);
  ui.dpi = 96;
  auto draw = [&] { RedrawWindow(ui.hwnd, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE); };
  auto frame = [&] {
    std::vector<uint8_t> pixels(960 * 540 * 3 / 2, 128);
    for (int y = 0; y < 540; ++y)
      for (int x = 0; x < 960; ++x) {
        pixels[y * 960 + x] = 185 - y / 6 + 16 * ((x / 120 + y / 90) % 2);
        pixels[960 * 540 + (y / 2) * 960 + (x & ~1)] = 148;
        pixels[960 * 540 + (y / 2) * 960 + (x | 1)] = 100;
      }
    a.PushNv12Frame(pixels.data(), pixels.size(), 960, 540);
    draw();
  };
  auto click = [&](int action, bool focused = true) {
    draw();
    auto box = ui.Bounds(action);
    CHECK(box.w && box.h);
    int x = box.x + box.w / 2, y = box.y + box.h / 2;
    ui.Mouse(WM_LBUTTONDOWN, MK_LBUTTON, x, y, focused);
    ui.Mouse(WM_LBUTTONUP, 0, x, y, focused);
    draw();
  };
  frame();
  click(More);
  click(AudioMenu);
  ViewerTest::Capture(ui.hwnd, dir / "34-audio.bmp");
  click(SystemSound, false);
  CHECK(!system && !mic);
  click(SystemSound);
  CHECK(system && !mic && indicators["system_audio"] && media.Packet("A", false, sound, 960));
  CHECK(!media.Packet("B", false, sound, 960) && !media.Packet("A", true, voice, 480));
  click(AdminMic);
  CHECK(mic && indicators["microphone"] && media.Packet("A", true, voice, 480) && played == 2);
  CHECK(media.Revoke("microphone") && !mic && system && !indicators["microphone"]);
  CHECK(!media.Toggle(true) && !media.Packet("A", true, voice, 480));
  SendMessageW(ui.hwnd, WM_KILLFOCUS, 0, 0);
  CHECK(!system && !mic && !indicators["system_audio"]);
  click(Picture);
  click(DisplayMenu);
  ViewerTest::Capture(ui.hwnd, dir / "35-remote.bmp");
  CHECK(!writes);
  click(ResolutionList);
  click(ModeChoice + 1);
  CHECK(d.current.width == 1280 && !ui.mapped && indicators["display_settings"]);
  frame();
  click(ScaleList);
  click(ModeChoice + 1);
  CHECK(d.scale_percent == 125 && !ui.mapped);
  click(Fit);
  CHECK(!ui.CanSend(true) && writes == 2 && ui.zoom == 0);
  frame();
  CHECK(ui.CanSend(true) && ui.Display().width == 1280);
  click(Picture);
  click(DisplayMenu);
  click(RestoreDisplay);
  CHECK(d == original.display && !indicators["display_settings"] && writes == 3);
  CHECK(media.Change(1, 1280, 720, 125));
  CHECK(media.Revoke("display_settings") && d == original.display);
  CHECK(!media.Change(1, 1280, 720, 125));
  CHECK(media.Toggle(false) && system);
  DestroyWindow(ui.hwnd);
  CHECK(!system && !media.Toggle(false));
  a.ClearAndClose();
  std::puts("manual audio, direction, focus, individual revocation, display remapping and restore OK");

  auto session = [&](bool control, MediaCapabilities other) {
    return MediaSession("A", control, extras, {monitor}, caps, other, ports);
  };
  auto view = session(false, caps);
  CHECK(!view.Toggle(true) && !view.Change(1, 1280, 720, 125) && view.Toggle(false));
  CHECK(view.Revoke("system_audio") && !system);
  auto legacy = caps;
  legacy.protocol = 1;
  auto unsupported = session(true, legacy);
  CHECK(!unsupported.Toggle(false) && !unsupported.Change(1, 1280, 720, 125));
  monitor.reversible = false;
  auto unsafe_display = session(true, caps);
  CHECK(!unsafe_display.State(1).display_reason.empty() && !unsafe_display.Change(1, 1280, 720, 125));
  monitor = original;
  monitor.traceable = false;
  auto unknown = session(true, caps);
  CHECK(!unknown.State(1).display_reason.empty() && !unknown.Change(1, 1280, 720, 125));
  monitor = original;
  auto call = session(true, caps);
  CHECK(call.Toggle(true) && call.Toggle(false) && call.Change(1, 1280, 720, 125));
  CHECK(call.Downgrade() && d == original.display && !mic && system && !call.Toggle(true));
  call.Stop();
  auto interrupted = session(true, caps);
  CHECK(interrupted.Change(1, 1280, 720, 125) && interrupted.Toggle(true));
  live = false;
  CHECK(!interrupted.Check() && d == original.display && !mic && !system);
  live = true;
  auto ended = session(true, caps);
  CHECK(ended.Change(1, 1280, 720, 125) && ended.Stop() && d == original.display);
  auto unplug = session(true, caps);
  CHECK(unplug.Change(1, 1280, 720, 125) && unplug.Toggle(false));
  monitor.topology = "layout-b";
  d.display_key = "replacement";
  const int prior = writes;
  CHECK(!unplug.Check() && !system && writes == prior && d.current.width == 1280);
  CHECK(!unplug.State(1).display_reason.empty());
  CHECK(SetThreadDesktop(old));
  CHECK(CloseDesktop(desk));
  std::puts("view, version, recovery capability, downgrade, lease loss, end and external replacement OK");
  return 0;
}

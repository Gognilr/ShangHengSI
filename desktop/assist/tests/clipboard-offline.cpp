// 两个内存剪贴板和原版包队列。无系统剪贴板、桌面采集、网络或系统输入。
#include "../upstream/agent/clipboard_bridge.h"
#include "../upstream/agent/viewer_window.cpp"
#include <stream_names.h>
#include <shlobj.h>
#include <deque>
#include <future>
#include <iostream>
#include "viewer-offline.h"

namespace shangheng::assist {
namespace fs = std::filesystem;
using namespace std::chrono_literals;
#define CHECK(x)                                           \
  do {                                                     \
    if (!(x)) {                                            \
      std::cerr << "check failed at " << __LINE__ << '\n'; \
      std::exit(1);                                        \
    }                                                      \
  } while (0)

struct Wire {
  struct Packet {
    bool to_admin;
    std::string stream, bytes;
  };
  std::deque<Packet> packets;
  std::mutex lock;
  int chunks = 0;
  auto Sender(bool to_admin) {
    return [this, to_admin](const char* stream, const std::string& packet) {
      std::lock_guard guard(lock);
      packets.push_back({to_admin, stream, packet});
      return 0;
    };
  }
  void Pump(ClipboardBridge& admin, ClipboardBridge& employee) {
    std::deque<Packet> pending;
    {
      std::lock_guard guard(lock);
      if (!packets.empty()) {
        pending.push_back(std::move(packets.front()));
        packets.pop_front();
      }
    }
    for (auto& p : pending) {
      if (p.stream == crossdesk::kClipboardFilesStream &&
          p.bytes.front() == crossdesk::kClipboardFileChunk)
        ++chunks;
      (p.to_admin ? admin : employee).Receive(p.stream, p.bytes.data(), p.bytes.size());
    }
    std::this_thread::sleep_for(2ms);
  }
};

std::string Read(const fs::path& path) {
  std::ifstream in(path, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), {}};
}

struct PasteTest {
  static int Run(const fs::path& dir) {
    const auto from = dir / "source";
    fs::create_directories(from / L"资料" / L"子目录");
    fs::create_directory(from / L"资料" / L"空目录");
    std::ofstream(from / L"资料" / L"子目录" / "b.txt") << "nested";
    const auto file = from / L"打印说明.pdf";
    const std::string sample(190000, 'X');
    std::ofstream(file, std::ios::binary) << sample;
    std::ofstream(from / "a.txt") << "alpha";
    const auto png = Read(dir / "sample.png");
    Wire wire;
    const std::vector<std::string> both{"clipboard", "files"};
    ClipboardBridge view("V", "view_only", both, wire.Sender(false));
    ClipboardBridge admin("A", "control", both, wire.Sender(false));
    ClipboardBridge employee("A", "control", both, wire.Sender(true));
    ClipboardItem words, shot, single, batch, folder;
    words.text = "虚构内容";
    shot.png.assign(png.begin(), png.end());
    single.paths = {file};
    batch.paths = {file, from / "a.txt"};
    folder.paths = {from / L"资料"};
    CHECK(!view.Copy(words) && !view.Copy(single) && wire.packets.empty());
    auto until = [&](auto done) {
      const auto start = GetTickCount64();
      while (!done()) {
        CHECK(GetTickCount64() - start < 5000);
        wire.Pump(admin, employee);
      }
    };
    int id = 0;
    for (bool reverse : {false, true}) {
      auto& src = reverse ? employee : admin;
      auto& dst = reverse ? admin : employee;
      ClipboardItem applied;
      std::atomic<bool> focused{true};
      PasteTarget target{"A",
                         {},
                         [&] { return focused.load(); },
                         [&](const auto& item) {
                           applied = item;
                           return true;
                         }};
      auto offer = [&](const ClipboardItem& item) {
        const int before = wire.chunks;
        if (&item == &folder) {
          // 自建 CF_HDROP 内存块，不打开系统剪贴板。
          auto path = item.paths.front().native();
          auto memory = GlobalAlloc(GHND, sizeof(DROPFILES) + (path.size() + 2) * sizeof(wchar_t));
          auto drop = static_cast<DROPFILES*>(GlobalLock(memory));
          CHECK(drop);
          drop->pFiles = sizeof(DROPFILES);
          drop->fWide = TRUE;
          memcpy(drop + 1, path.data(), path.size() * sizeof(wchar_t));
          GlobalUnlock(memory);
          CHECK(src.CopyDrop(memory));
          GlobalFree(memory);
        } else
          CHECK(src.Copy(item));
        until([&] { return dst.Pending(); });
        CHECK(before == wire.chunks);
      };
      auto begin = [&](bool drop = false) {
        return std::async(std::launch::async,
                          [&, drop] { return drop ? dst.Drop(target) : dst.Paste(target); });
      };
      auto finish = [&](auto pending) {
        until([&] { return pending.wait_for(0ms) == std::future_status::ready; });
        return pending.get();
      };
      auto fresh = [&] {
        target.directory = dir / std::to_string(++id);
        CHECK(fs::create_directory(target.directory));
      };
      // 虚构应用拒绝写入，不能回报成功或保留过期待粘贴对象。
      offer(words);
      auto denied = target;
      denied.write = [](const auto&) { return false; };
      CHECK(!dst.Paste(denied) && !dst.Pending());
      offer(words);
      CHECK(finish(begin()) && applied.text == words.text);
      offer(shot);
      CHECK(finish(begin()) && applied.png == shot.png);
      for (auto* item : {&single, &batch, &folder}) {
        fresh();
        offer(*item);
        if (item != &folder) {
          // 只有一次 Ctrl+V。原版请求通过管理视图送达后，目标应用交付本次焦点。
          ViewerWindow source;
          source.allow_control_ = source.running_ = true;
          source.on_input_ = [](auto&) { CHECK(false); };
          source.BindClipboard(src);
          ViewerUI view(source);
          view.mapped = true;
          CHECK(!view.PasteKey('V', MOD_CONTROL, false, false));
          CHECK(view.PasteKey('V', MOD_CONTROL, false, true));
          until([&] { return dst.FilePasteRequested(); });
        }
        CHECK(finish(begin(item == &folder)));
        if (item == &folder) {
          CHECK(Read(target.directory / L"资料/子目录/b.txt") == "nested");
          CHECK(fs::is_directory(target.directory / L"资料/空目录"));
        } else {
          CHECK(Read(target.directory / file.filename()) == sample);
          if (item == &batch) CHECK(Read(target.directory / "a.txt") == "alpha");
        }
        CHECK(!dst.Pending() && !dst.Progress().active);
      }
      if (reverse) continue;
      fresh();
      std::ofstream(target.directory / "a.txt") << "keep";
      offer(batch);
      CHECK(!finish(begin()) && Read(target.directory / "a.txt") == "keep");
      CHECK(!fs::exists(target.directory / file.filename()));
      target.directory = file;
      offer(single);
      CHECK(!finish(begin(true)) && Read(file) == sample);
      fresh();
      offer(single);
      auto wrong = target;
      wrong.session = "B";
      CHECK(!dst.Paste(wrong));
      dst.LoseFocus();
      CHECK(!dst.Pending() && !dst.Paste(target));
      dst.Focus();
      std::puts("collision, refused destination, wrong session and focus invalidation OK");
    }
    std::puts("both ways: text, PNG, lazy single, batch and folder drop OK");

    // 在隔离桌面用实际进度与取消回调驱动原生小卡，分块交付由本测试推进。
    auto old = GetThreadDesktop(GetCurrentThreadId());
    auto desk = CreateDesktopW((L"SI-Transfer-" + std::to_wstring(GetCurrentProcessId())).c_str(),
                               nullptr, nullptr, 0, GENERIC_ALL, nullptr);
    CHECK(desk && SetThreadDesktop(desk));
    ViewerWindow viewer;
    ViewerUI ui(viewer);
    viewer.running_ = true;
    viewer.info_ = {"林夏", "FIN-LAPTOP", 1, 1920, 1080};
    viewer.allow_control_ = true;
    viewer.BindClipboard(admin);
    CHECK(ui.Open());
    ui.dpi = 96;
    SetWindowPos(ui.hwnd, nullptr, 0, 0, 908, 578, SWP_NOZORDER | SWP_SHOWWINDOW);
    std::vector<uint8_t> frame(960 * 540 * 3 / 2, 128);
    for (int y = 0; y < 540; ++y)
      for (int x = 0; x < 960; ++x) {
        frame[y * 960 + x] = uint8_t(199 - y / 5 + ((y / 90 + x / 120) % 2) * 9);
        frame[960 * 540 + y / 2 * 960 + x] = x % 2 ? 96 : 149;
      }
    viewer.PushNv12Frame(frame.data(), frame.size(), 960, 540);
    auto win = ui.hwnd;
    auto capture = [&](const char* name) {
      RedrawWindow(win, nullptr, nullptr, RDW_UPDATENOW | RDW_INVALIDATE);
      ViewerTest::Capture(win, dir / name);
    };
    auto dest = dir / "target";
    CHECK(fs::create_directory(dest));
    std::atomic<bool> focused{true};
    PasteTarget target{"A", dest, [&] { return focused.load(); }, {}};
    for (int i = 0; i < 5; ++i) {
      focused = true;
      admin.Focus();
      CHECK(employee.Copy(single));
      until([&] { return admin.Pending(); });
      auto pending = std::async(std::launch::async,
                                [&] { return i == 0 ? admin.Drop(target) : admin.Paste(target); });
      until([&] { return admin.Progress().active; });
      if (i == 0) {
        until([&] { return admin.Progress().done > 0; });
        capture("25-paste.bmp");
        const auto b = ui.Bounds(CancelPaste);
        CHECK(b.w > 0);
        auto p = MAKELPARAM(b.x + 1, b.y + 1);
        SendMessageW(win, WM_LBUTTONDOWN, MK_LBUTTON, p);
        SendMessageW(win, WM_LBUTTONUP, 0, p);
      }
      if (i == 1) focused = false;
      if (i == 2) admin.LoseFocus();
      if (i == 4) admin.Revoke("files");
      until([&] { return pending.wait_for(0ms) == std::future_status::ready; });
      if (i == 3) {
        CHECK(pending.get() && Read(dest / file.filename()) == sample && !admin.Progress().active);
        capture("26-received.bmp");
        CHECK(ui.Bounds(CancelPaste).w == 0);
        target.directory = dest = dir / "retry";
        CHECK(fs::create_directory(dest));
        continue;
      }
      CHECK(!pending.get() && fs::is_empty(dest) && !admin.Progress().active);
      if (i == 4) {
        CHECK(!admin.Copy(single) && admin.Copy(words));
        until([&] { return employee.Pending(); });
        employee.Cancel();
        break;
      }
    }
    // 反向独立撤销，保留文件能力。
    employee.Revoke("clipboard");
    CHECK(!employee.Copy(words) && !employee.Copy(shot));
    CHECK(employee.Copy(single));
    ClipboardBridge other("A", "control", {"files"}, wire.Sender(false));
    auto wait = [&](auto done) {
      auto start = GetTickCount64();
      while (!done()) {
        CHECK(GetTickCount64() - start < 5000);
        wire.Pump(other, employee);
      }
    };
    wait([&] { return other.Pending(); });
    {
      auto paste = std::async(std::launch::async, [&] { return other.Paste(target); });
      wait([&] { return other.Progress().active; });
      other.Stop();
      CHECK(!paste.get() && fs::is_empty(dest));
      CHECK(!other.Copy(words) && !other.Copy(single));
    }
    CHECK(Read(file) == sample);
    DestroyWindow(win);
    viewer.ClearAndClose();
    CHECK(SetThreadDesktop(old));
    CloseDesktop(desk);
    std::puts("cancel, focus change, independent revocation and interruption OK");
    return 0;
  }
};
}  // namespace shangheng::assist

int wmain(int argc, wchar_t** argv) {
  if (argc != 2) return 2;
  return shangheng::assist::PasteTest::Run(argv[1]);
}

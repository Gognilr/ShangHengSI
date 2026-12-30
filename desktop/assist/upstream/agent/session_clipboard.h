#pragma once
#include "clipboard_bridge.h"
#include "input_injector.h"
#include <clipboard.h>
#include <drop_directory.h>
#include <future>

namespace shangheng::assist {

// 只在前台 Ctrl+V、拖放或本次远程 Ctrl+C 确认产生新内容时取快照，不注册系统监听。
class SessionClipboard {
  using Clip = crossdesk::Clipboard;
  ClipboardBridge& bridge_;
  InputInjector& input_;
  const std::string id_;
  const bool admin_;
  std::function<bool()> live_;
  std::future<void> transfer_;
  std::atomic<HWND> origin_{};
  std::atomic<DWORD> previous_{};
  std::atomic<ULONGLONG> deadline_{};
  std::shared_ptr<crossdesk::ClipboardFilePromise> published_;
  std::mutex lock_;
  POINT drop_{};
  HWND destination_{}, local_paste_{};

  bool CopyLocal(DWORD sequence) {
    if (!live_() || sequence != Clip::ChangeCount()) return false;
    if (IsClipboardFormatAvailable(CF_HDROP)) {
      if (!bridge_.Allows(true)) return false;
      uint64_t change = sequence;
      auto paths = Clip::GetFiles(&change);
      if (!paths || paths->empty()) return false;
      ClipboardItem item;
      for (auto& path : *paths) item.paths.push_back(std::filesystem::u8path(path));
      return sequence == Clip::ChangeCount() && bridge_.Copy(item);
    }
    if (!bridge_.Allows(false)) return false;
    if (auto text = Clip::TryGetText(); text && !text->empty())
      return sequence == Clip::ChangeCount() && bridge_.Copy({*text, {}, {}});
    uint64_t change = sequence;
    auto image = Clip::GetImage(change, {});
    return image && *image && change == Clip::ChangeCount() && bridge_.CopyImage(std::move(*image));
  }

  void ClearOffer() {
    if (published_ && Clip::OwnsFileOffer(published_)) Clip::ClearFileOffer();
    local_paste_ = nullptr;
    published_.reset();
  }

 public:
  SessionClipboard(ClipboardBridge& bridge, InputInjector& input, std::string id, bool admin,
                   std::function<bool()> live)
      : bridge_(bridge), input_(input), id_(std::move(id)), admin_(admin), live_(std::move(live)) {}
  ~SessionClipboard() {
    if (transfer_.valid()) transfer_.wait();
    ClearOffer();
  }

  void Expect(HWND window, DWORD previous) {
    std::lock_guard guard(lock_);
    destination_ = nullptr;
    origin_ = window;
    previous_ = previous;
    deadline_ = GetTickCount64() + (admin_ ? 5000 : 900);
  }

  void DropHere(int x, int y) {
    std::lock_guard guard(lock_);
    if (!admin_ || !live_() || !bridge_.Allows(true)) return;
    drop_ = {x, y};
    destination_ = GetAncestor(WindowFromPoint(drop_), GA_ROOT);
    origin_ = GetForegroundWindow();
    previous_ = GetClipboardSequenceNumber();
    deadline_ = GetTickCount64() + 5000;
  }

  bool DragOut() {
    POINT point{};
    if (admin_ || !live_() || !bridge_.Allows(true) || !input_.DragOrigin(point)) return false;
    auto paths = crossdesk::DragFilesAtPoint(point.x, point.y);
    return !paths.empty() && live_() && bridge_.Copy({{}, {}, std::move(paths)});
  }

  bool PasteFromViewer(void* drop) {
    std::lock_guard guard(lock_);
    if (!admin_ || !live_()) return false;
    deadline_ = 0;
    if (drop) return bridge_.CopyDrop(drop) && bridge_.RequestFilePaste();
    if (published_ && Clip::OwnsFileOffer(published_)) return false;
    if (!CopyLocal(GetClipboardSequenceNumber())) return false;
    bridge_.RequestFilePaste();
    return true;
  }

  void Blur() {
    std::lock_guard guard(lock_);
    deadline_ = 0;
    // 仅允许转入的那一个本机应用取走已复制的内容。切换到另一协助窗口立即取消。
    if (published_ && Clip::OwnsFileOffer(published_)) {
      auto window = GetForegroundWindow();
      wchar_t name[80]{};
      if (GetClassNameW(window, name, 80) && wcscmp(name, L"ShangHengAssistViewerWnd") &&
          (published_->IsImage() || Clip::CaptureFilePasteTarget().file_manager)) {
        local_paste_ = window;
        return;
      }
    }
    bridge_.LoseFocus();
    ClearOffer();
  }

  void Pulse() {
    std::lock_guard guard(lock_);
    if (local_paste_ && local_paste_ != GetForegroundWindow()) {
      bridge_.Cancel();
      ClearOffer();
    }
    if (published_ && (!published_->valid() || !live_() || !Clip::OwnsFileOffer(published_))) ClearOffer();
    if (!live_()) return;
    HWND window = GetForegroundWindow();
    if (!window || (!admin_ && !input_.Permitted(window))) return;
    if (deadline_ && window != origin_) deadline_ = 0;
    const bool expected = deadline_ > GetTickCount64() && window == origin_;
    if (!admin_ && expected) {
      auto seq = GetClipboardSequenceNumber();
      if (seq != previous_) {
        DWORD owner = 0, foreground = 0;
        GetWindowThreadProcessId(GetClipboardOwner(), &owner);
        GetWindowThreadProcessId(window, &foreground);
        if (owner && owner == foreground && CopyLocal(seq)) deadline_ = 0;
      }
    }
    if (!bridge_.Pending() || (admin_ && (!expected || previous_ != GetClipboardSequenceNumber()))) return;
    if (transfer_.valid() && transfer_.wait_for(std::chrono::seconds(0)) != std::future_status::ready) return;
    auto offer = bridge_.Offer();
    if (offer == published_ && published_) return;
    const auto seq = Clip::ChangeCount();
    auto current = [this, window] {
      return live_() && window == GetForegroundWindow() && (admin_ || input_.Permitted(window));
    };
    if (admin_ && destination_ && offer && !offer->IsImage()) {
      deadline_ = 0;
      transfer_ = std::async(std::launch::async, [this, current, pt = drop_, destination = destination_] {
        auto valid = [=] { return current() && GetAncestor(WindowFromPoint(pt), GA_ROOT) == destination; };
        if (valid()) bridge_.Drop({id_, crossdesk::DropDirectoryAtPoint(pt.x, pt.y), valid, {}});
      });
      destination_ = nullptr;
      return;
    }
    if (!admin_ && offer && !offer->IsImage()) {
      if (!bridge_.FilePasteRequested()) return;
      POINT point{};
      if (!GetCursorPos(&point) || GetAncestor(WindowFromPoint(point), GA_ROOT) != window) {
        bridge_.Cancel();
        return;
      }
      transfer_ = std::async(std::launch::async, [this, current, point] {
        if (current()) bridge_.Drop({id_, crossdesk::DropDirectoryAtPoint(point.x, point.y), current, {}});
      });
      return;
    }
    deadline_ = 0;
    if (offer) {
      if (!current() || seq != Clip::ChangeCount() || !Clip::SetFileOffer(offer)) return;
      published_ = offer;
      if (!admin_ && current()) input_.Paste(window, GetClipboardSequenceNumber());
    } else {
      bridge_.Paste({id_, {}, current, [&](const ClipboardItem& item) {
        uint64_t written = 0;
        return !item.text.empty() && current() &&
               Clip::TrySetText(item.text, seq, &written) == Clip::TextWriteResult::Written &&
               (admin_ || input_.Paste(window, DWORD(written)));
      }});
    }
  }
};
}  // namespace shangheng::assist

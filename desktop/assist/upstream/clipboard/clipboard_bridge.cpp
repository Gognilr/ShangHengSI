#include "../agent/clipboard_bridge.h"
#include <windows.h>
#include <shellapi.h>
#include <random>
#include <clipboard_file_transfer.h>
#include <filesystem_utf8.h>
#include <web_clipboard_protocol.h>

namespace shangheng::assist {
namespace {
namespace fs = std::filesystem;
namespace text = crossdesk::web_clipboard;
namespace ft = crossdesk::file_transfer;
using Transfer = crossdesk::ClipboardFileTransfer;
using Promise = crossdesk::ClipboardFilePromise;
using Receipt = crossdesk::ClipboardWriteReceipt;
using Guard = std::lock_guard<std::mutex>;
enum class Kind { None, Text, Picture, Files };

bool Directory(const fs::path& path) {
  if (!path.is_absolute() || path.root_name().native().size() != 2) return false;
  auto attr = GetFileAttributesW(path.c_str());
  return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) &&
         !(attr & FILE_ATTRIBUTE_REPARSE_POINT);
}

bool Absent(const fs::path& path) {
  return GetFileAttributesW(path.c_str()) == INVALID_FILE_ATTRIBUTES &&
         GetLastError() == ERROR_FILE_NOT_FOUND;
}

// 先在目标同卷的独占临时目录内恢复目录树。只发布完整的顶层项，绝不合并已有目录。
// 若发布时另一程序抢先创建同名文件，保留已经保存的完整项，报告本批未完成。
struct Staging {
  fs::path path;
  std::vector<fs::path> roots;
  ~Staging() {
    std::error_code ec;
    if (!path.empty()) fs::remove_all(path, ec);
  }
  bool Prepare(const fs::path& dest, const Promise& offer, const Promise::Files& cache,
               std::function<bool()> current) {
    if (!Directory(dest) || cache.paths.size() != offer.entries().size()) return false;
    for (auto& e : offer.entries()) {
      if (!ft::Session::IsSafeName(e.name)) return false;
      if (!e.parent) {
        auto name = crossdesk::PathFromUtf8(e.name);
        if (!Absent(dest / name)) return false;
        roots.push_back(name);
      }
    }
    const auto temp = dest / (L".si-" + std::to_wstring(std::random_device{}()) + L".partial");
    if (!CreateDirectoryW(temp.c_str(), nullptr)) return false;
    path = temp;
    SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_HIDDEN);
    std::map<uint32_t, fs::path> parents{{0, path}};
    size_t index = 0;
    for (auto& e : offer.entries()) {
      if (!current() || !parents.count(e.parent)) return false;
      auto out = parents.at(e.parent) / crossdesk::PathFromUtf8(e.name);
      if (e.directory) {
        if (!CreateDirectoryW(out.c_str(), nullptr)) return false;
        parents.emplace(e.id, out);
      } else {
        auto in = crossdesk::PathFromUtf8(cache.paths.at(index));
        if (!CopyFileExW(in.c_str(), out.c_str(), &Continue, &current, nullptr,
                         COPY_FILE_FAIL_IF_EXISTS))
          return false;
      }
      ++index;
    }
    return !roots.empty();
  }
  static DWORD CALLBACK Continue(LARGE_INTEGER, LARGE_INTEGER, LARGE_INTEGER, LARGE_INTEGER, DWORD,
                                 DWORD, HANDLE, HANDLE, LPVOID context) {
    return (*static_cast<const std::function<bool()>*>(context))() ? PROGRESS_CONTINUE
                                                                   : PROGRESS_CANCEL;
  }
};
}  // namespace

struct ClipboardBridge::State {
  const std::string session;
  const Send send;
  mutable std::mutex lock;
  bool clipboard, files, stopped = false, focused = true;
  uint64_t revision = 1;
  Kind kind = Kind::None;
  Kind outgoing = Kind::None;
  std::string words;
  text::Assembler assembler;
  std::shared_ptr<Promise> offer;
  std::shared_ptr<Receipt> request;
  uint32_t token = 0;
  bool consuming = false;
  PasteProgress progress;
  std::map<uint32_t, std::pair<uint64_t, uint64_t>> sending;
  std::unique_ptr<Transfer> transfer;

  State(std::string id, const std::string& mode, const std::vector<std::string>& extras,
        Send transport)
      : session(std::move(id)), send(std::move(transport)) {
    auto granted = [&](const char* key) {
      return !session.empty() && mode == "control" && send &&
             std::find(extras.begin(), extras.end(), key) != extras.end();
    };
    clipboard = granted("clipboard");
    files = granted("files");
    if (!clipboard && !files) return;
    transfer = std::make_unique<Transfer>(
        [this](const std::string& packet) {
          Guard guard(lock);
          if (stopped || (!Transfer::IsRevocation(packet) && !Allowed(outgoing) && !Allowed(kind)))
            return -1;
          return send(crossdesk::kClipboardFilesStream, packet);
        },
        [this](bool image) -> std::optional<uint64_t> {
          Guard guard(lock);
          if (!Allowed(image ? Kind::Picture : Kind::Files)) return {};
          return revision;
        },
        [this](std::shared_ptr<Promise> value, uint64_t rev, uint32_t batch) {
          Guard guard(lock);
          auto type = value->IsImage() ? Kind::Picture : Kind::Files;
          if (rev != revision || !Allowed(type) || !transfer->Current(batch)) {
            value->Cancel();
            transfer->CancelReceive(batch);
            return;
          }
          ClearIncoming();
          ClearOutgoing();
          kind = type;
          token = batch;
          offer = std::move(value);
          offer->SetRequest([this, batch] { transfer->Paste(batch); });
        },
        [this](uint32_t id, const std::string& name, uint64_t size, uint64_t bytes,
               ft::Status status) {
          Guard guard(lock);
          if (outgoing != Kind::Files || !files || consuming) return;
          if (status == ft::Status::Idle)
            sending[id] = {size, 0};
          else if (status == ft::Status::Sending && sending.count(id)) {
            sending[id].second = bytes;
            progress = {true,
                        sending.size() == 1 ? name : std::to_string(sending.size()) + " 个文件"};
            for (auto& [_, entry] : sending) {
              progress.total += entry.first;
              progress.done += entry.second;
            }
          } else if (sending.erase(id) && sending.empty())
            progress = {};
        },
        [this](const Transfer::ReceiveProgress& p) {
          Guard guard(lock);
          if (!consuming || p.token != token || p.image) return;
          if (p.status == ft::ReceiveStatus::Failed || p.status == ft::ReceiveStatus::Cancelled)
            progress = {};
          else {
            progress.done = p.received;
            progress.total = p.total;
          }
        },
        files);
  }

  bool Allowed(Kind k) const {
    return !stopped && focused && (k == Kind::Files ? files : k != Kind::None && clipboard);
  }
  void ClearIncoming(bool discard = true) {
    ++revision;
    if (offer && discard) {
      offer->Cancel();
      transfer->CancelReceive(token);
    }
    token = 0;
    offer.reset();
    words.clear();
    kind = Kind::None;
    if (consuming) progress = {};
    consuming = false;
    assembler.Cancel();
  }
  void ClearOutgoing() {
    if (outgoing != Kind::None) transfer->Copy({});
    request.reset();
    outgoing = Kind::None;
    sending.clear();
    if (!consuming) progress = {};
  }
};

ClipboardBridge::ClipboardBridge(std::string session, const std::string& mode,
                                 const std::vector<std::string>& extras, Send send)
    : state_(std::make_unique<State>(std::move(session), mode, extras, std::move(send))) {}
ClipboardBridge::~ClipboardBridge() { Stop(); }

// 按原版 platform/windows/clipboard.cpp 的 CF_HDROP 顺序读取已交付的清单。
bool ClipboardBridge::CopyDrop(void* handle) {
  {
    Guard guard(state_->lock);
    if (!state_->Allowed(Kind::Files)) return false;
  }
  auto drop = static_cast<HDROP>(handle);
  auto count = drop ? DragQueryFileW(drop, 0xffffffff, nullptr, 0) : 0;
  if (!count || count > 128) return false;
  ClipboardItem selection;
  for (UINT i = 0; i < count; ++i) {
    auto size = DragQueryFileW(drop, i, nullptr, 0);
    if (!size) return false;
    std::wstring name(size + 1, 0);
    if (DragQueryFileW(drop, i, name.data(), size + 1) != size) return false;
    name.resize(size);
    selection.paths.emplace_back(name);
  }
  return Copy(selection);
}

bool ClipboardBridge::Allows(bool files) const {
  Guard guard(state_->lock);
  return state_->Allowed(files ? Kind::Files : Kind::Text);
}

std::shared_ptr<crossdesk::ClipboardFilePromise> ClipboardBridge::Offer() const {
  Guard guard(state_->lock);
  return state_->Allowed(state_->kind) ? state_->offer : nullptr;
}

bool ClipboardBridge::CopyImage(crossdesk::ClipboardImage image) {
  auto& s = *state_;
  Guard guard(s.lock);
  if (!s.Allowed(Kind::Picture) || !image) return false;
  s.ClearIncoming();
  s.ClearOutgoing();
  s.outgoing = Kind::Picture;
  s.transfer->Copy({}, std::move(image));
  return true;
}

bool ClipboardBridge::Copy(const ClipboardItem& item) {
  auto& s = *state_;
  Guard guard(s.lock);
  if (s.stopped || !s.focused || !s.transfer) return false;
  s.ClearIncoming();
  s.ClearOutgoing();
  if (int(!item.paths.empty()) + int(!item.png.empty()) + int(!item.text.empty()) != 1)
    return false;
  if (!item.text.empty()) {
    return s.clipboard && text::SendText(item.text, 0, text::kChunkBytes, [&](const auto& frame) {
             return s.send(crossdesk::kClipboardStream, frame) == 0;
           });
  }
  if (!item.png.empty()) {
    if (!s.clipboard) return false;
    auto image = crossdesk::ClipboardImage::FromPng(item.png.data(), item.png.size());
    if (!image) return false;
    s.outgoing = Kind::Picture;
    s.transfer->Copy({}, std::move(image));
    return true;
  }
  if (!s.files) return false;
  std::vector<std::string> paths;
  for (const auto& path : item.paths) {
    if (!path.is_absolute() || path.root_name().native().size() != 2) return false;
    paths.push_back(crossdesk::PathToUtf8(path));
  }
  s.outgoing = Kind::Files;
  s.transfer->Copy(std::move(paths), {}, s.revision);
  return true;
}

void ClipboardBridge::Receive(const std::string& stream, const char* data, size_t size) {
  auto& s = *state_;
  Guard guard(s.lock);
  if (!data || !size || s.stopped || !s.focused || !s.transfer) return;
  if (stream == crossdesk::kClipboardFilesStream) {
    s.transfer->Receive(data, size);
  } else if (stream == crossdesk::kClipboardStream && s.clipboard) {
    auto value = s.assembler.ReceiveText({data, size}, text::kMaxTextBytes);
    if (!value.empty()) {
      s.ClearIncoming();
      s.ClearOutgoing();
      s.kind = Kind::Text;
      s.words = std::move(value);
    }
  }
}

bool ClipboardBridge::Pending() const {
  auto& s = *state_;
  Guard guard(s.lock);
  return !s.consuming && s.Allowed(s.kind) && (!s.offer || s.offer->valid());
}

bool ClipboardBridge::RequestFilePaste() {
  auto& s = *state_;
  Guard guard(s.lock);
  if (s.outgoing != Kind::Files || !s.Allowed(s.outgoing)) return false;
  if (!s.request || s.request->state != Receipt::State::Pending)
    s.request = s.transfer->PrepareFilePaste(s.revision);
  // 已选择本会话的文件，即使请求失败，也不能回退成粘贴目标电脑的其他内容。
  return true;
}

bool ClipboardBridge::FilePasteRequested() const {
  auto& s = *state_;
  Guard guard(s.lock);
  if (s.consuming || s.kind != Kind::Files || !s.Allowed(s.kind) ||
      !s.transfer->Current(s.token)) return false;
  auto request = s.transfer->IncomingFilePaste(s.token);
  return request && request->state == Receipt::State::Pending;
}

bool ClipboardBridge::Drop(const PasteTarget& target) { return Consume(target, true); }

bool ClipboardBridge::Paste(const PasteTarget& target) { return Consume(target, false); }

bool ClipboardBridge::Consume(const PasteTarget& target, bool files_only) {
  auto& s = *state_;
  std::unique_lock guard(s.lock);
  if (files_only && s.kind != Kind::Files) return false;
  if (s.consuming || !s.Allowed(s.kind) || target.session != s.session || !target.current ||
      !target.current())
    return false;
  auto rev = s.revision;
  auto offer = s.offer;
  auto type = s.kind;
  auto request = type == Kind::Files ? s.transfer->IncomingFilePaste(s.token) : nullptr;
  s.consuming = true;
  auto valid = [&] {
    return s.revision == rev && s.Allowed(type) && target.current() &&
           (!offer || (offer->valid() && s.transfer->Current(s.token)));
  };
  auto current = [&] {
    Guard check(s.lock);
    return valid();
  };
  auto finish = [&](bool result) {
    if (request) request->state = result ? Receipt::State::Applied : Receipt::State::Rejected;
    // 成功回执由原版工作线程带批次号发回。此时先撤下本地入口，不能抢发取消包。
    if (s.revision == rev) s.ClearIncoming(!request || !result);
    return result;
  };
  if (type == Kind::Text) return finish(target.write && target.write({s.words, {}, {}}));
  if (type == Kind::Files) {
    if (!Directory(target.directory)) return finish(false);
    auto& entries = offer->entries();
    auto count =
        std::count_if(entries.begin(), entries.end(), [](const auto& e) { return !e.parent; });
    s.progress = {true, count == 1 ? entries.front().name : std::to_string(count) + " 项"};
  }
  guard.unlock();
  std::shared_ptr<Promise::Files> cache;
  while (current() && !(cache = offer->WaitFor(std::chrono::milliseconds(25)))) {
    if (!offer->valid()) break;
  }
  Staging staging;
  bool prepared = bool(cache);
  if (prepared && type == Kind::Files) {
    try {
      prepared = staging.Prepare(target.directory, *offer, *cache, current);
    } catch (const std::exception&) {
      prepared = false;
    }
  }
  guard.lock();
  if (!prepared || !valid()) return finish(false);
  if (type == Kind::Picture) return finish(target.write && target.write({{}, cache->png, {}}));
  for (const auto& name : staging.roots) {
    if (!valid() ||
        !MoveFileExW((staging.path / name).c_str(), (target.directory / name).c_str(), 0))
      return finish(false);
  }
  return finish(true);
}

PasteProgress ClipboardBridge::Progress() const {
  Guard guard(state_->lock);
  return state_->progress;
}

void ClipboardBridge::Cancel() {
  auto& s = *state_;
  Guard guard(s.lock);
  if (s.consuming || s.kind != Kind::None)
    s.ClearIncoming();
  else
    s.ClearOutgoing();
}

void ClipboardBridge::LoseFocus() {
  auto& s = *state_;
  Guard guard(s.lock);
  s.focused = false;
  s.ClearIncoming();
  s.ClearOutgoing();
  if (s.transfer) s.transfer->Revoke();
}

void ClipboardBridge::Focus() {
  Guard guard(state_->lock);
  state_->focused = true;
}

void ClipboardBridge::Revoke(const std::string& extra) {
  auto& s = *state_;
  Guard guard(s.lock);
  if (extra == "clipboard") {
    s.clipboard = false;
    s.assembler.Cancel();
  }
  if (extra == "files") s.files = false;
  if (s.kind != Kind::None && !s.Allowed(s.kind)) s.ClearIncoming();
  if (s.outgoing != Kind::None && !s.Allowed(s.outgoing)) s.ClearOutgoing();
}

void ClipboardBridge::Stop() {
  auto& s = *state_;
  {
    Guard guard(s.lock);
    s.stopped = true;
    s.ClearIncoming();
    s.ClearOutgoing();
  }
  if (s.transfer) s.transfer->Stop();
}
}  // namespace shangheng::assist

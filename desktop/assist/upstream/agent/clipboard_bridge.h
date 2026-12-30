#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <vector>

namespace crossdesk { struct ClipboardImage; class ClipboardFilePromise; }

namespace shangheng::assist {

// 仅接受本次复制事件提供的一种格式。不监听系统剪贴板，也不接收远端绝对路径。
struct ClipboardItem {
  std::string text;
  std::vector<uint8_t> png;
  std::vector<std::filesystem::path> paths;
};

struct PasteTarget {
  std::string session;
  std::filesystem::path directory;
  // 由目标应用绑定窗口、位置和本次焦点代次。写入回调不得回调传输对象。
  std::function<bool()> current;
  std::function<bool(const ClipboardItem&)> write;
};

struct PasteProgress {
  bool active = false;
  std::string label;
  uint64_t done = 0, total = 0;
};

class ClipboardBridge {
 public:
  using Send = std::function<int(const char*, const std::string&)>;
  ClipboardBridge(std::string session, const std::string& mode,
                  const std::vector<std::string>& extras, Send send);
  ~ClipboardBridge();
  bool Copy(const ClipboardItem& item);
  bool Allows(bool files) const;
  bool CopyImage(crossdesk::ClipboardImage image);
  std::shared_ptr<crossdesk::ClipboardFilePromise> Offer() const;
  // Windows 提供的 CF_HDROP。借用句柄，绝不通知来源执行移动。
  bool CopyDrop(void* drop);
  void Receive(const std::string& stream, const char* data, size_t size);
  bool Pending() const;
  bool RequestFilePaste();
  bool FilePasteRequested() const;
  // 仅在目标发出一次明确动作后由消费线程调用。不能在窗口或 RTC 回调线程等待文件。
  bool Paste(const PasteTarget& target);
  bool Drop(const PasteTarget& target);
  PasteProgress Progress() const;
  void Cancel();
  void LoseFocus();
  void Focus();
  void Revoke(const std::string& extra);
  void Stop();

 private:
  struct State;
  bool Consume(const PasteTarget& target, bool files_only);
  std::unique_ptr<State> state_;
};
}  // namespace shangheng::assist

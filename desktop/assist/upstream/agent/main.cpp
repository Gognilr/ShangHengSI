#include <fcntl.h>
#include <io.h>
#include <windows.h>

#include <string>

#include "display_probe.h"
#include "protocol.h"
#include "session_runner.h"

namespace {

using shangheng::assist::kExitConfigInvalid;
using shangheng::assist::kExitOk;

std::string WideToUtf8(const wchar_t* ws) {
  if (!ws || !*ws) return {};
  const int len = WideCharToMultiByte(CP_UTF8, 0, ws, -1, nullptr, 0, nullptr,
                                      nullptr);
  if (len <= 1) return {};
  std::string out(static_cast<size_t>(len - 1), '\0');
  WideCharToMultiByte(CP_UTF8, 0, ws, -1, out.data(), len - 1, nullptr,
                      nullptr);
  return out;
}

bool ParseCliWide(int argc, wchar_t* argv[], std::string& mode,
                  std::string& config_path) {
  // 严格只接受 --mode 与 --config，拒绝一切额外参数（防止凭据经 argv 传入）
  for (int i = 1; i < argc; ++i) {
    if (wcscmp(argv[i], L"--mode") == 0 && i + 1 < argc) {
      mode = WideToUtf8(argv[++i]);
    } else if (wcscmp(argv[i], L"--config") == 0 && i + 1 < argc) {
      config_path = WideToUtf8(argv[++i]);
    } else {
      return false;
    }
  }
  return (mode == "probe" || mode == "session") && !config_path.empty();
}

}  // namespace

int wmain(int argc, wchar_t* argv[]) {
  // 强制 stdio 二进制模式，避免 Windows CRLF 破坏 NDJSON 帧
  _setmode(_fileno(stdin), _O_BINARY);
  _setmode(_fileno(stdout), _O_BINARY);

  std::string mode;
  std::string config_path;
  if (!ParseCliWide(argc, argv, mode, config_path)) {
    shangheng::assist::EmitProbeResult(false, "invalid_cli_arguments", {});
    return kExitConfigInvalid;
  }

  shangheng::assist::RuntimeConfig config;
  std::string config_err;
  if (!shangheng::assist::LoadRuntimeConfig(config_path, config, config_err)) {
    if (mode == "probe") {
      shangheng::assist::EmitProbeResult(false, config_err, {});
    } else {
      shangheng::assist::EmitError("", "CONFIG_INVALID", config_err, true);
    }
    return kExitConfigInvalid;
  }

  if (mode == "probe") {
    // 纯离线显示器元数据枚举：零联网、零截屏、零监听、零缩略图
    const auto displays = shangheng::assist::EnumerateDisplaysOffline();
    shangheng::assist::EmitProbeResult(true, "", displays);
    return kExitOk;
  }

  return shangheng::assist::RunSessionMode(config_path, config);
}

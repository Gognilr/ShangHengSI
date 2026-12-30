#include "display_probe.h"

#include <windows.h>

#include <algorithm>
#include <cstdint>
#include <cwchar>
#include <string>
#include <vector>

namespace shangheng::assist {
namespace {

using GetDpiForMonitorFn = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);

std::string WideToUtf8(const std::wstring& w) {
  if (w.empty()) return {};
  const int len = WideCharToMultiByte(CP_UTF8, 0, w.c_str(),
                                      static_cast<int>(w.size()), nullptr, 0,
                                      nullptr, nullptr);
  if (len <= 0) return {};
  std::string out(static_cast<size_t>(len), '\0');
  WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()),
                      out.data(), len, nullptr, nullptr);
  return out;
}

uint32_t QueryMonitorScalePercent(HMONITOR monitor) {
  static HMODULE shcore = LoadLibraryW(L"shcore.dll");
  static auto get_dpi =
      shcore ? reinterpret_cast<GetDpiForMonitorFn>(
                   GetProcAddress(shcore, "GetDpiForMonitor"))
             : nullptr;
  if (get_dpi) {
    UINT dpi_x = 96;
    UINT dpi_y = 96;
    // MDT_EFFECTIVE_DPI = 0
    if (SUCCEEDED(get_dpi(monitor, 0, &dpi_x, &dpi_y)) && dpi_x > 0) {
      return static_cast<uint32_t>((dpi_x * 100u + 48u) / 96u);
    }
  }
  return 100;
}

struct EnumContext {
  std::vector<DisplayMeta> displays;
};

BOOL CALLBACK MonitorEnumProc(HMONITOR hmon, HDC, LPRECT, LPARAM lparam) {
  auto* ctx = reinterpret_cast<EnumContext*>(lparam);
  MONITORINFOEXW info{};
  info.cbSize = sizeof(info);
  if (!GetMonitorInfoW(hmon, &info)) return TRUE;

  DisplayMeta meta;
  meta.device = info.szDevice;
  meta.left = info.rcMonitor.left;
  meta.top = info.rcMonitor.top;
  meta.right = info.rcMonitor.right;
  meta.bottom = info.rcMonitor.bottom;
  meta.is_primary = (info.dwFlags & MONITORINFOF_PRIMARY) != 0;

  DEVMODEW dm{};
  dm.dmSize = sizeof(dm);
  if (EnumDisplaySettingsW(info.szDevice, ENUM_CURRENT_SETTINGS, &dm) &&
      dm.dmPelsWidth > 0 && dm.dmPelsHeight > 0) {
    meta.width = dm.dmPelsWidth;
    meta.height = dm.dmPelsHeight;
  } else {
    meta.width = static_cast<uint32_t>(std::max(0, meta.right - meta.left));
    meta.height = static_cast<uint32_t>(std::max(0, meta.bottom - meta.top));
  }

  meta.scale_percent = QueryMonitorScalePercent(hmon);
  meta.screen_id = "Display" + std::to_string(ctx->displays.size());
  const std::string dev_name = WideToUtf8(info.szDevice);
  meta.label = meta.is_primary
                   ? ("主屏 (" + dev_name + ")")
                   : ("副屏 " + std::to_string(ctx->displays.size() + 1) +
                      " (" + dev_name + ")");
  ctx->displays.push_back(std::move(meta));
  return TRUE;
}

}  // namespace

std::vector<DisplayMeta> EnumerateDisplaysOffline() {
  EnumContext ctx;
  EnumDisplayMonitors(nullptr, nullptr, MonitorEnumProc,
                      reinterpret_cast<LPARAM>(&ctx));
  return ctx.displays;
}

bool FindDisplayById(const std::vector<DisplayMeta>& displays,
                     const std::string& screen_id, DisplayMeta& out) {
  for (const auto& d : displays) {
    if (d.screen_id == screen_id) {
      out = d;
      return true;
    }
  }
  return false;
}

bool IsSecureDesktopOrLocked(std::string& reason_out) {
  reason_out.clear();
  HDESK desk = OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS);
  if (!desk) {
    // 无法打开交互输入桌面通常意味着处于 UAC 安全桌面 / Winlogon 锁屏
    reason_out = "uac_secure_desktop";
    return true;
  }
  wchar_t name[128] = {};
  DWORD needed = 0;
  const bool ok = GetUserObjectInformationW(desk, UOI_NAME, name,
                                            sizeof(name), &needed) != FALSE;
  CloseDesktop(desk);
  if (!ok) {
    reason_out = "uac_secure_desktop";
    return true;
  }
  if (_wcsicmp(name, L"Default") != 0) {
    reason_out = (_wcsicmp(name, L"Winlogon") == 0) ? "screen_locked"
                                                    : "uac_secure_desktop";
    return true;
  }
  return false;
}

}  // namespace shangheng::assist

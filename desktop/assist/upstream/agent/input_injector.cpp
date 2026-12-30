#include "input_injector.h"

#include <windows.h>

#include "absolute_mouse_coordinates.h"
#include "windows_keyboard_input.h"
#include "display_probe.h"
#include <algorithm>
#include <cmath>
#include <string>

namespace shangheng::assist {

namespace {
bool EmployeeWindow(HWND window) {
  wchar_t name[80]{};
  return GetClassNameW(GetAncestor(window, GA_ROOT), name, 80) &&
         wcscmp(name, L"ShangHengEmployeeAssistV2") == 0;
}
}

void InputInjector::Configure(const std::vector<DisplayMeta>& displays, bool allow_control) {
  std::lock_guard<std::mutex> lock(mutex_);
  displays_ = displays;
  allow_control_ = allow_control && !stopped_ && !displays.empty();
}

void InputInjector::ReleaseHeld() {
  for (const auto& [_, key] : keys_) {
    auto up = crossdesk::BuildWindowsKeyboardInput(key.key_code, false, 0, key.extended);
    SendInput(1, &up, sizeof(INPUT));
  }
  keys_.clear();
  for (auto& [_, up] : releases_) SendInput(1, &up, sizeof(INPUT));
  releases_.clear();
}

void InputInjector::DowngradeToViewOnly() {
  std::lock_guard<std::mutex> lock(mutex_);
  allow_control_ = false;
  ReleaseHeld();
}

void InputInjector::StopAll() {
  stopped_ = true;
  DowngradeToViewOnly();
}

bool InputInjector::OnApprovedScreen(HWND window) const {
  MONITORINFOEXW info{};
  info.cbSize = sizeof(info);
  if (!window || EmployeeWindow(window) ||
      !GetMonitorInfoW(MonitorFromWindow(window, MONITOR_DEFAULTTONULL), &info)) return false;
  return std::any_of(displays_.begin(), displays_.end(), [&](const auto& d) {
    return d.device == info.szDevice && d.left == info.rcMonitor.left && d.top == info.rcMonitor.top &&
           d.right == info.rcMonitor.right && d.bottom == info.rcMonitor.bottom;
  });
}

bool InputInjector::Permitted(HWND window) {
  std::lock_guard lock(mutex_);
  std::string reason;
  return allow_control_ && !stopped_ && !IsSecureDesktopOrLocked(reason) && OnApprovedScreen(window);
}

bool InputInjector::DragOrigin(POINT& point) {
  std::lock_guard lock(mutex_);
  if (!allow_control_ || !releases_.count("left") || !OnApprovedScreen(GetForegroundWindow())) return false;
  point = drag_origin_;
  return GetAncestor(WindowFromPoint(point), GA_ROOT) == GetForegroundWindow();
}

bool InputInjector::Paste(HWND target, DWORD sequence) {
  std::lock_guard lock(mutex_);
  std::string reason;
  if (!allow_control_ || stopped_ || displays_.empty() || IsSecureDesktopOrLocked(reason) ||
      !target || target != GetForegroundWindow() || !OnApprovedScreen(target) ||
      sequence != GetClipboardSequenceNumber()) return false;
  INPUT keys[] = {crossdesk::BuildWindowsKeyboardInput(VK_CONTROL, true, 0, false),
                  crossdesk::BuildWindowsKeyboardInput('V', true, 0, false),
                  crossdesk::BuildWindowsKeyboardInput('V', false, 0, false),
                  crossdesk::BuildWindowsKeyboardInput(VK_CONTROL, false, 0, false)};
  if (GetAsyncKeyState(VK_CONTROL) < 0) return SendInput(2, keys + 1, sizeof(INPUT)) == 2;
  return SendInput(4, keys, sizeof(INPUT)) == 4;
}

bool InputInjector::HandleRemoteInputJson(const nlohmann::json& j,
                                          bool& coord_mismatch) {
  std::lock_guard<std::mutex> lock(mutex_);
  coord_mismatch = false;
  if (stopped_.load(std::memory_order_acquire) ||
      !allow_control_.load(std::memory_order_acquire)) {
    return false;
  }
  if (!j.is_object() || !j.contains("kind") || !j["kind"].is_string()) {
    return false;
  }
  if (displays_.empty()) return false;
  std::string reason;
  if (IsSecureDesktopOrLocked(reason) || EmployeeWindow(GetForegroundWindow())) {
    ReleaseHeld();
    return false;
  }
  const std::string kind = j["kind"].get<std::string>();
  const auto it = std::find_if(displays_.begin(), displays_.end(), [&](const auto& d) {
    return j.contains("screen_id") ? j.at("screen_id") == d.screen_id : displays_.size() == 1;
  });
  if (it == displays_.end()) {
    ReleaseHeld();
    allow_control_ = false;
    coord_mismatch = true;
    return false;
  }

  if (kind == "mouse_move" || kind == "mouse_down" || kind == "mouse_up" ||
      kind == "mouse_wheel") {
    if (!j.contains("nx") || !j.contains("ny") || !j["nx"].is_number() ||
        !j["ny"].is_number()) {
      return false;
    }
    const double nx = j["nx"].get<double>();
    const double ny = j["ny"].get<double>();
    if (!std::isfinite(nx) || !std::isfinite(ny) || nx < 0 || nx > 1 ||
        ny < 0 || ny > 1) {
      coord_mismatch = true;
      allow_control_.store(false, std::memory_order_release);
      return false;
    }
    const auto& d = *it;
    const int width = d.right - d.left;
    const int height = d.bottom - d.top;
    if (width <= 0 || height <= 0) {
      coord_mismatch = true;
      allow_control_.store(false, std::memory_order_release);
      return false;
    }
    const int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    const int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    const int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    const int vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw <= 1 || vh <= 1) {
      coord_mismatch = true;
      allow_control_.store(false, std::memory_order_release);
      return false;
    }

    const int px = crossdesk::MouseDisplayCoordinate(float(nx), d.left, width);
    const int py = crossdesk::MouseDisplayCoordinate(float(ny), d.top, height);
    if (EmployeeWindow(WindowFromPoint({px, py}))) {
      ReleaseHeld();
      return false;
    }
    const LONG abs_x = crossdesk::NormalizeAbsoluteMouseCoordinate(px, vx, vw);
    const LONG abs_y = crossdesk::NormalizeAbsoluteMouseCoordinate(py, vy, vh);

    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwExtraInfo = crossdesk::kInjectedMouseInputMarker;
    input.mi.dx = abs_x;
    input.mi.dy = abs_y;
    input.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE |
                       MOUSEEVENTF_VIRTUALDESK;

    if (kind == "mouse_down" || kind == "mouse_up") {
      if (!j.contains("button") || !j.at("button").is_string()) return false;
      const std::string btn = j.at("button").get<std::string>();
      const bool down = (kind == "mouse_down");
      if (btn == "left") {
        input.mi.dwFlags |= down ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP;
      } else if (btn == "right") {
        input.mi.dwFlags |= down ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_RIGHTUP;
      } else if (btn == "middle") {
        input.mi.dwFlags |=
            down ? MOUSEEVENTF_MIDDLEDOWN : MOUSEEVENTF_MIDDLEUP;
      } else if (btn == "back" || btn == "forward") {
        input.mi.dwFlags |= down ? MOUSEEVENTF_XDOWN : MOUSEEVENTF_XUP;
        input.mi.mouseData = btn == "back" ? XBUTTON1 : XBUTTON2;
      } else return false;
      if (!down && !releases_.count(btn)) return false;
      if (!SendInput(1, &input, sizeof(INPUT))) return false;
      if (down) {
        input.mi.dwFlags = btn == "left" ? MOUSEEVENTF_LEFTUP :
            btn == "right" ? MOUSEEVENTF_RIGHTUP : btn == "middle" ? MOUSEEVENTF_MIDDLEUP : MOUSEEVENTF_XUP;
        releases_[btn] = input;
        if (btn == "left") drag_origin_ = {px, py};
      } else releases_.erase(btn);
      return true;
    } else if (kind == "mouse_wheel") {
      if (!j.contains("delta") || !j.at("delta").is_number_integer()) return false;
      input.mi.dwFlags |= MOUSEEVENTF_WHEEL;
      input.mi.mouseData = static_cast<DWORD>(j.value("delta", 0));
    }
    return SendInput(1, &input, sizeof(INPUT)) == 1;
  }

  if (kind == "key_down" || kind == "key_up") {
    if (!OnApprovedScreen(GetForegroundWindow())) {
      ReleaseHeld();
      return false;
    }
    if (!j.contains("vk") || !j["vk"].is_number_unsigned()) return false;
    const uint32_t vk = j["vk"].get<uint32_t>();
    if (vk == 0 || vk >= 256) return false;
    if (vk == VK_PACKET || (j.contains("extended") && !j.at("extended").is_boolean())) return false;
    const bool down = kind == "key_down";
    crossdesk::KeyboardKey key{int(vk), 0, j.value("extended", false)};
    if (!down && !keys_.count(key.Id())) return false;
    if (vk == VK_DELETE && GetAsyncKeyState(VK_CONTROL) < 0 && GetAsyncKeyState(VK_MENU) < 0)
      return false;
    auto input = crossdesk::BuildWindowsKeyboardInput(key.key_code, down, 0, key.extended);
    if (!SendInput(1, &input, sizeof(INPUT))) return false;
    crossdesk::UpdatePressedKey(keys_, key, down);
    return true;
  }

  return false;
}

}  // namespace shangheng::assist

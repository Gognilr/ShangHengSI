#include "input_injector.h"

#include <windows.h>

#include <algorithm>
#include <cmath>
#include <string>

namespace shangheng::assist {

void InputInjector::Configure(const DisplayMeta& target_display,
                              bool allow_control) {
  std::lock_guard<std::mutex> lock(mutex_);
  display_ = target_display;
  stopped_.store(false, std::memory_order_release);
  allow_control_.store(allow_control, std::memory_order_release);
}

void InputInjector::DowngradeToViewOnly() {
  allow_control_.store(false, std::memory_order_release);
}

void InputInjector::StopAll() {
  allow_control_.store(false, std::memory_order_release);
  stopped_.store(true, std::memory_order_release);
}

bool InputInjector::HandleRemoteInputJson(const nlohmann::json& j,
                                          bool& coord_mismatch) {
  coord_mismatch = false;
  if (stopped_.load(std::memory_order_acquire) ||
      !allow_control_.load(std::memory_order_acquire)) {
    return false;
  }
  if (!j.is_object() || !j.contains("kind") || !j["kind"].is_string()) {
    return false;
  }
  const std::string kind = j["kind"].get<std::string>();

  if (kind == "mouse_move" || kind == "mouse_down" || kind == "mouse_up" ||
      kind == "mouse_wheel") {
    if (!j.contains("nx") || !j.contains("ny") || !j["nx"].is_number() ||
        !j["ny"].is_number()) {
      return false;
    }
    const double nx = j["nx"].get<double>();
    const double ny = j["ny"].get<double>();
    if (!std::isfinite(nx) || !std::isfinite(ny) || nx < -0.05 || nx > 1.05 ||
        ny < -0.05 || ny > 1.05) {
      coord_mismatch = true;
      allow_control_.store(false, std::memory_order_release);
      return false;
    }
    DisplayMeta d{};
    {
      std::lock_guard<std::mutex> lock(mutex_);
      d = display_;
    }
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

    const double cx = std::clamp(nx, 0.0, 1.0);
    const double cy = std::clamp(ny, 0.0, 1.0);
    const double px = d.left + cx * (width - 1);
    const double py = d.top + cy * (height - 1);
    const LONG abs_x = static_cast<LONG>(
        std::clamp(((px - vx) * 65535.0) / (vw - 1), 0.0, 65535.0));
    const LONG abs_y = static_cast<LONG>(
        std::clamp(((py - vy) * 65535.0) / (vh - 1), 0.0, 65535.0));

    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dx = abs_x;
    input.mi.dy = abs_y;
    input.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE |
                       MOUSEEVENTF_VIRTUALDESK;

    if (kind == "mouse_down" || kind == "mouse_up") {
      const std::string btn = j.value("button", "left");
      const bool down = (kind == "mouse_down");
      if (btn == "left") {
        input.mi.dwFlags |= down ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP;
      } else if (btn == "right") {
        input.mi.dwFlags |= down ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_RIGHTUP;
      } else if (btn == "middle") {
        input.mi.dwFlags |=
            down ? MOUSEEVENTF_MIDDLEDOWN : MOUSEEVENTF_MIDDLEUP;
      }
    } else if (kind == "mouse_wheel") {
      input.mi.dwFlags |= MOUSEEVENTF_WHEEL;
      input.mi.mouseData = static_cast<DWORD>(j.value("delta", 0));
    }
    return SendInput(1, &input, sizeof(INPUT)) == 1;
  }

  if (kind == "key_down" || kind == "key_up") {
    if (!j.contains("vk") || !j["vk"].is_number_unsigned()) return false;
    const uint32_t vk = j["vk"].get<uint32_t>();
    if (vk == 0 || vk >= 256) return false;
    INPUT input{};
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = static_cast<WORD>(vk);
    input.ki.dwFlags = (kind == "key_up") ? KEYEVENTF_KEYUP : 0;
    if (j.value("extended", false)) input.ki.dwFlags |= KEYEVENTF_EXTENDEDKEY;
    return SendInput(1, &input, sizeof(INPUT)) == 1;
  }

  return false;
}

}  // namespace shangheng::assist

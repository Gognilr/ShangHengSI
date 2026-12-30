#include "protocol.h"
#include "pairing.h"
#include <openssl/sha.h>

#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>

#include <algorithm>
#include <set>
#include <array>
#include <cctype>
#include <charconv>
#include <chrono>
#include <cstring>
#include <iostream>
#include <mutex>

namespace shangheng::assist {
namespace {

std::mutex& StdoutMutex() {
  static std::mutex mutex;
  return mutex;
}

std::string Trim(std::string s) {
  auto not_space = [](unsigned char c) { return !std::isspace(c); };
  s.erase(s.begin(), std::find_if(s.begin(), s.end(), not_space));
  s.erase(std::find_if(s.rbegin(), s.rend(), not_space).base(), s.end());
  return s;
}

std::wstring Utf8ToWide(const std::string& s) {
  if (s.empty()) return {};
  const int len = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.c_str(),
                                      static_cast<int>(s.size()), nullptr, 0);
  if (len <= 0) return {};
  std::wstring out(static_cast<size_t>(len), L'\0');
  if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.c_str(),
                          static_cast<int>(s.size()), out.data(), len) <= 0) {
    return {};
  }
  return out;
}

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

bool ParseIpBytes(const std::string& raw, bool& is_v6,
                  std::array<uint8_t, 16>& bytes) {
  bytes.fill(0);
  std::string clean = Trim(raw);
  if (clean.empty()) return false;
  if (clean.size() >= 2 && clean.front() == '[' && clean.back() == ']') {
    clean = clean.substr(1, clean.size() - 2);
  }
  const auto pct = clean.find('%');
  if (pct != std::string::npos) {
    clean.resize(pct);
  }
  struct in_addr v4 {};
  if (inet_pton(AF_INET, clean.c_str(), &v4) == 1) {
    is_v6 = false;
    std::memcpy(bytes.data(), &v4, 4);
    return true;
  }
  struct in6_addr v6 {};
  if (inet_pton(AF_INET6, clean.c_str(), &v6) == 1) {
    is_v6 = true;
    std::memcpy(bytes.data(), &v6, 16);
    return true;
  }
  return false;
}

bool PrefixMatch(const std::array<uint8_t, 16>& ip,
                 const std::array<uint8_t, 16>& net, int prefix_len) {
  const int full = prefix_len / 8;
  const int rem = prefix_len % 8;
  for (int i = 0; i < full; ++i) {
    if (ip[static_cast<size_t>(i)] != net[static_cast<size_t>(i)]) return false;
  }
  if (rem > 0) {
    const uint8_t mask = static_cast<uint8_t>(0xFFu << (8 - rem));
    if ((ip[static_cast<size_t>(full)] & mask) !=
        (net[static_cast<size_t>(full)] & mask)) {
      return false;
    }
  }
  return true;
}

bool ReadFileUtf8(const std::string& path, std::string& out) {
  out.clear();
  const std::wstring wpath = Utf8ToWide(path);
  if (wpath.empty()) return false;
  HANDLE h = CreateFileW(wpath.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
  if (h == INVALID_HANDLE_VALUE) return false;
  constexpr size_t kMaxBytes = 1024 * 1024;
  char buf[4096];
  DWORD n = 0;
  bool ok = true;
  while (ReadFile(h, buf, sizeof(buf), &n, nullptr)) {
    if (n == 0) break;
    if (out.size() + n > kMaxBytes) {
      ok = false;
      break;
    }
    out.append(buf, n);
  }
  CloseHandle(h);
  if (!ok) out.clear();
  return ok && !out.empty();
}

std::string DirnameUtf8(const std::string& path) {
  const auto pos = path.find_last_of("\\/");
  if (pos == std::string::npos) return ".";
  if (pos == 0) return path.substr(0, 1);
  return path.substr(0, pos);
}

bool IsAllowedStopReason(const std::string& reason) {
  static const char* const kAllowed[] = {
      "admin_cancelled",   "target_rejected", "admin_ended",
      "target_ended",      "idle_timeout",    "screen_locked",
      "connect_failed",    "client_exit",     "uac_secure_desktop",
      "display_changed",   "lease_expired",   "shell_exiting"};
  for (const char* r : kAllowed) {
    if (reason == r) return true;
  }
  return false;
}

}  // namespace

int64_t UnixNowSeconds() {
  return std::chrono::duration_cast<std::chrono::seconds>(
             std::chrono::system_clock::now().time_since_epoch())
      .count();
}

void SecureClearString(std::string& s) {
  if (!s.empty()) {
    SecureZeroMemory(s.data(), s.size());
    s.clear();
  }
}

bool FileExistsUtf8(const std::string& path) {
  const std::wstring wpath = Utf8ToWide(path);
  if (wpath.empty()) return false;
  const DWORD attrs = GetFileAttributesW(wpath.c_str());
  return attrs != INVALID_FILE_ATTRIBUTES &&
         (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

std::string ResolvePathRelativeToConfig(const std::string& config_path,
                                        const std::string& raw_path) {
  const std::string p = Trim(raw_path);
  if (p.empty()) return {};
  const bool is_abs =
      (p.size() >= 2 && std::isalpha(static_cast<unsigned char>(p[0])) &&
       p[1] == ':') ||
      (p.size() >= 2 && p[0] == '\\' && p[1] == '\\') || p[0] == '/';
  if (is_abs) return p;
  return DirnameUtf8(config_path) + "\\" + p;
}

bool IsValidCidr(const std::string& raw_cidr) {
  const std::string cidr = Trim(raw_cidr);
  const auto slash = cidr.find('/');
  if (slash == std::string::npos) return false;
  bool is_v6 = false;
  std::array<uint8_t, 16> net{};
  if (!ParseIpBytes(cidr.substr(0, slash), is_v6, net)) return false;
  const std::string prefix_str = cidr.substr(slash + 1);
  if (prefix_str.empty() ||
      prefix_str.find_first_not_of("0123456789") != std::string::npos) {
    return false;
  }
  int prefix = -1;
  const auto res = std::from_chars(
      prefix_str.data(), prefix_str.data() + prefix_str.size(), prefix);
  const int max_bits = is_v6 ? 128 : 32;
  return res.ec == std::errc{} &&
         res.ptr == prefix_str.data() + prefix_str.size() && prefix >= 0 &&
         prefix <= max_bits;
}

bool IsIpInCidrs(const std::string& ip_str,
                 const std::vector<std::string>& cidrs) {
  if (cidrs.empty()) return false;
  bool ip_v6 = false;
  std::array<uint8_t, 16> ip{};
  if (!ParseIpBytes(ip_str, ip_v6, ip)) return false;
  for (const auto& raw_cidr : cidrs) {
    const std::string cidr = Trim(raw_cidr);
    const auto slash = cidr.find('/');
    if (slash == std::string::npos) continue;
    bool net_v6 = false;
    std::array<uint8_t, 16> net{};
    if (!ParseIpBytes(cidr.substr(0, slash), net_v6, net) || net_v6 != ip_v6) {
      continue;
    }
    const std::string prefix_str = cidr.substr(slash + 1);
    int prefix = -1;
    const auto res = std::from_chars(
        prefix_str.data(), prefix_str.data() + prefix_str.size(), prefix);
    const int max_bits = ip_v6 ? 128 : 32;
    if (res.ec != std::errc{} ||
        res.ptr != prefix_str.data() + prefix_str.size() || prefix < 0 ||
        prefix > max_bits) {
      continue;
    }
    if (PrefixMatch(ip, net, prefix)) return true;
  }
  return false;
}

bool IsPrivateOrLoopbackIp(const std::string& ip_str) {
  bool is_v6 = false;
  std::array<uint8_t, 16> b{};
  if (!ParseIpBytes(ip_str, is_v6, b)) return false;
  if (!is_v6) {
    if (b[0] == 10) return true;
    if (b[0] == 172 && b[1] >= 16 && b[1] <= 31) return true;
    if (b[0] == 192 && b[1] == 168) return true;
    if (b[0] == 127) return true;
    if (b[0] == 169 && b[1] == 254) return true;
    if (b[0] == 100 && b[1] >= 64 && b[1] <= 127) return true;
    return false;
  }
  // ::1 loopback
  bool is_loopback = true;
  for (int i = 0; i < 15; ++i) {
    if (b[static_cast<size_t>(i)] != 0) is_loopback = false;
  }
  if (is_loopback && b[15] == 1) return true;
  // fc00::/7 ULA
  if ((b[0] & 0xFE) == 0xFC) return true;
  // fe80::/10 link-local
  if (b[0] == 0xFE && (b[1] & 0xC0) == 0x80) return true;
  return false;
}

bool IsPublicIpLiteral(const std::string& ip_str) {
  bool is_v6 = false;
  std::array<uint8_t, 16> b{};
  if (!ParseIpBytes(ip_str, is_v6, b)) return false;
  return !IsPrivateOrLoopbackIp(ip_str);
}

bool ValidateSignalingWssUrl(const std::string& raw_url,
                             const std::vector<std::string>& allowed_cidrs,
                             std::string& host_out, int& port_out,
                             std::string& err) {
  host_out.clear();
  port_out = 443;
  const std::string url = Trim(raw_url);
  if (url.rfind("wss://", 0) != 0) {
    err = "signaling_wss_url must start with wss://";
    return false;
  }
  if (url.find_first_of("\r\n\t ") != std::string::npos) {
    err = "signaling_wss_url contains invalid whitespace";
    return false;
  }
  const std::string rest = url.substr(6);
  const auto path_pos = rest.find_first_of("/?#");
  const std::string authority =
      path_pos == std::string::npos ? rest : rest.substr(0, path_pos);
  if (authority.empty()) {
    err = "signaling_wss_url missing host";
    return false;
  }
  if (authority.find('@') != std::string::npos) {
    err = "signaling_wss_url must not contain userinfo";
    return false;
  }
  if (authority.front() == '[') {
    const auto close_br = authority.find(']');
    if (close_br == std::string::npos) {
      err = "signaling_wss_url has malformed IPv6 literal";
      return false;
    }
    host_out = authority.substr(1, close_br - 1);
    if (close_br + 1 < authority.size()) {
      if (authority[close_br + 1] != ':') {
        err = "signaling_wss_url has malformed port";
        return false;
      }
      const std::string port_str = authority.substr(close_br + 2);
      int p = 0;
      const auto res = std::from_chars(port_str.data(),
                                       port_str.data() + port_str.size(), p);
      if (res.ec != std::errc{} ||
          res.ptr != port_str.data() + port_str.size() || p < 1 || p > 65535) {
        err = "signaling_wss_url has invalid port";
        return false;
      }
      port_out = p;
    }
  } else {
    const auto colon = authority.rfind(':');
    if (colon != std::string::npos) {
      host_out = authority.substr(0, colon);
      const std::string port_str = authority.substr(colon + 1);
      int p = 0;
      const auto res = std::from_chars(port_str.data(),
                                       port_str.data() + port_str.size(), p);
      if (res.ec != std::errc{} ||
          res.ptr != port_str.data() + port_str.size() || p < 1 || p > 65535) {
        err = "signaling_wss_url has invalid port";
        return false;
      }
      port_out = p;
    } else {
      host_out = authority;
    }
  }
  if (host_out.empty()) {
    err = "signaling_wss_url missing host";
    return false;
  }

  bool is_v6 = false;
  std::array<uint8_t, 16> parsed_ip{};
  if (ParseIpBytes(host_out, is_v6, parsed_ip)) {
    if (IsPublicIpLiteral(host_out)) {
      err = "signaling_wss_url points to a public IP address";
      return false;
    }
    if (!allowed_cidrs.empty() && !IsIpInCidrs(host_out, allowed_cidrs)) {
      err = "signaling_wss_url IP is outside allowed_cidrs";
      return false;
    }
  }
  return true;
}

bool LoadRuntimeConfig(const std::string& config_path, RuntimeConfig& out,
                       std::string& err) {
  std::string content;
  if (!ReadFileUtf8(config_path, content)) {
    err = "unable to read offline config file";
    return false;
  }
  const auto j = nlohmann::json::parse(content, nullptr, false);
  if (j.is_discarded() || !j.is_object()) {
    err = "invalid JSON in offline config file";
    return false;
  }
  if (!j.contains("signaling") || !j["signaling"].is_object() ||
      !j.contains("network") || !j["network"].is_object()) {
    err = "missing signaling or network section";
    return false;
  }
  if (!j.contains("schema_version") || j["schema_version"] != 2 ||
      !j["signaling"].contains("connect_window_seconds") || j["signaling"]["connect_window_seconds"] != 20) {
    err = "请更新远程协助配置";
    return false;
  }
  const auto& sig = j["signaling"];
  const auto& net = j["network"];
  if (!sig.contains("wss_url") || !sig["wss_url"].is_string() ||
      !sig.contains("trusted_ca_pem_path") ||
      !sig["trusted_ca_pem_path"].is_string()) {
    err = "missing signaling.wss_url or signaling.trusted_ca_pem_path";
    return false;
  }
  out.wss_url = Trim(sig["wss_url"].get<std::string>());
  out.trusted_ca_pem_path =
      Trim(sig["trusted_ca_pem_path"].get<std::string>());
  if (sig.contains("client_agent_header") &&
      sig["client_agent_header"].is_string()) {
    out.client_agent_header =
        Trim(sig["client_agent_header"].get<std::string>());
  }
  if (sig.contains("connect_window_seconds") &&
      sig["connect_window_seconds"].is_number_unsigned()) {
    out.connect_window_seconds = sig["connect_window_seconds"].get<uint64_t>();
  }
  if (!net.contains("allowed_cidrs") || !net["allowed_cidrs"].is_array() ||
      net["allowed_cidrs"].empty()) {
    err = "network.allowed_cidrs must be a non-empty array";
    return false;
  }
  out.allowed_cidrs.clear();
  for (const auto& item : net["allowed_cidrs"]) {
    if (!item.is_string()) {
      err = "network.allowed_cidrs contains non-string entry";
      return false;
    }
    const std::string cidr = Trim(item.get<std::string>());
    if (!IsValidCidr(cidr)) {
      err = "network.allowed_cidrs contains invalid CIDR";
      return false;
    }
    out.allowed_cidrs.push_back(cidr);
  }
  std::string host;
  int port = 443;
  if (!ValidateSignalingWssUrl(out.wss_url, {}, host, port, err)) {
    return false;
  }
  if (out.trusted_ca_pem_path.empty()) {
    err = "signaling.trusted_ca_pem_path must not be empty";
    return false;
  }
  if (j.contains("capture_and_input") && j["capture_and_input"].is_object()) {
    const auto& cap = j["capture_and_input"];
    if (cap.contains("max_stream_height") &&
        cap["max_stream_height"].is_number_unsigned()) {
      out.max_stream_height = cap["max_stream_height"].get<uint32_t>();
    }
    if (cap.contains("fallback_stream_height") &&
        cap["fallback_stream_height"].is_number_unsigned()) {
      out.fallback_stream_height =
          cap["fallback_stream_height"].get<uint32_t>();
    }
  }
  return true;
}

bool ParseStartSession(const nlohmann::json& j, const std::string& config_path,
                       StartSessionCmd& out, int& exit_code, std::string& err) {
  exit_code = kExitConfigInvalid;
  static const char* const kRequired[] = {
      "type",
      "session_id",
      "role",
      "granted_mode",
      "screen_id",
      "signaling_wss_url",
      "trusted_ca_pem_path",
      "allowed_cidrs",
      "local_expected_ip",
      "peer_expected_ip",
      "connect_deadline_unix",
      "protocol", "topology_version", "authorization_verified", "extras", "displays",
      "status_bar_visible_confirmed"};
  for (const char* f : kRequired) {
    if (!j.contains(f)) {
      err = std::string("start_session missing required field: ") + f;
      return false;
    }
  }
  if (!j["session_id"].is_string() || !j["role"].is_string() ||
      !j["granted_mode"].is_string() || !j["screen_id"].is_string() ||
      !j["signaling_wss_url"].is_string() ||
      !j["trusted_ca_pem_path"].is_string() ||
      !j["allowed_cidrs"].is_array() || !j["local_expected_ip"].is_string() ||
      !j["peer_expected_ip"].is_string() ||
      !j["connect_deadline_unix"].is_number_integer() ||
      !j["topology_version"].is_string() || j["protocol"] != 2 ||
      j["authorization_verified"] != true || !j["extras"].is_array() || j["extras"].size() > 5 ||
      !j["displays"].is_array() || j["displays"].empty() || j["displays"].size() > 32 ||
      (j["role"] == "target" && j["status_bar_visible_confirmed"] != true)) {
    err = "start_session has invalid field types";
    return false;
  }

  out.session_id = Trim(j["session_id"].get<std::string>());
  out.role = Trim(j["role"].get<std::string>());
  out.granted_mode = Trim(j["granted_mode"].get<std::string>());
  out.screen_id = Trim(j["screen_id"].get<std::string>());
  out.signaling_wss_url = Trim(j["signaling_wss_url"].get<std::string>());
  out.trusted_ca_pem_path = Trim(j["trusted_ca_pem_path"].get<std::string>());
  out.local_expected_ip = Trim(j["local_expected_ip"].get<std::string>());
  out.peer_expected_ip = Trim(j["peer_expected_ip"].get<std::string>());
  out.connect_deadline_unix = j["connect_deadline_unix"].get<int64_t>();
  out.topology_version = j["topology_version"].get<std::string>();
  if (out.topology_version.size() != 64 ||
      out.topology_version.find_first_not_of("0123456789abcdef") != std::string::npos ||
      out.screen_id.rfind("Display", 0) != 0 ||
      out.screen_id.size() < 8 || out.screen_id.size() > 10 ||
      out.screen_id.find_first_not_of("0123456789", 7) != std::string::npos) return false;

  if (out.session_id.empty()) {
    err = "session_id must not be empty";
    return false;
  }
  if (out.role != "admin" && out.role != "target") {
    err = "role must be admin or target";
    return false;
  }
  if (out.granted_mode != "view_only" && out.granted_mode != "control") return false;
  std::set<std::string> unique;
  for (const auto& value : j.at("extras")) {
    if (!value.is_string() || (value != "clipboard" && value != "files" &&
        value != "system_audio" && value != "microphone" && value != "display_settings") ||
        (out.granted_mode == "view_only" && value != "system_audio") ||
        !unique.insert(value.get<std::string>()).second) return false;
    out.extras.push_back(value.get<std::string>());
  }
  unique.clear();
  for (const auto& value : j.at("displays")) {
    if (!value.is_object() || !value.contains("screen_id") || !value.at("screen_id").is_string() ||
        !value.contains("is_primary") || !value.at("is_primary").is_boolean()) return false;
    for (auto field : {"width", "height", "scale_percent"})
      if (!value.contains(field) || !value.at(field).is_number_unsigned() ||
          value.at(field) < 2 || value.at(field) > 65535) return false;
    DisplayMeta d;
    d.screen_id = value.at("screen_id").get<std::string>();
    if (d.screen_id.size() < 8 || d.screen_id.size() > 9 || d.screen_id.rfind("Display", 0) != 0 ||
        d.screen_id.find_first_not_of("0123456789", 7) != std::string::npos ||
        (d.screen_id.size() == 9 && d.screen_id[7] == '0') || std::stoi(d.screen_id.substr(7)) >= 32 ||
        !unique.insert(d.screen_id).second) return false;
    d.width = value.at("width");
    d.height = value.at("height");
    d.scale_percent = value.at("scale_percent");
    d.is_primary = value.at("is_primary");
    out.displays.push_back(d);
  }
  if (out.displays.front().screen_id != out.screen_id) return false;
  if (out.role == "admin" && j.contains("viewer")) {
    const auto& v = j["viewer"];
    if (!v.is_object() || !v.contains("name") || !v.at("name").is_string() ||
        !v.contains("device") || !v.at("device").is_string() ||
        !v.contains("width") || !v.at("width").is_number_unsigned() ||
        !v.contains("height") || !v.at("height").is_number_unsigned() ||
        v.at("width") < 2 || v.at("width") > 65535 ||
        v.at("height") < 2 || v.at("height") > 65535) return false;
    out.viewer_name = v.at("name").get<std::string>();
    out.viewer_device = v.at("device").get<std::string>();
    out.display_width = v.at("width").get<uint32_t>();
    out.display_height = v.at("height").get<uint32_t>();
  }
  out.allowed_cidrs.clear();
  for (const auto& item : j["allowed_cidrs"]) {
    if (!item.is_string()) {
      err = "allowed_cidrs must contain strings";
      return false;
    }
    const std::string cidr = Trim(item.get<std::string>());
    if (!IsValidCidr(cidr)) {
      err = "allowed_cidrs contains invalid CIDR";
      return false;
    }
    out.allowed_cidrs.push_back(cidr);
  }
  if (out.allowed_cidrs.empty()) {
    err = "allowed_cidrs must not be empty";
    return false;
  }

  // 安全校验：信令地址必须为 wss:// 且拒绝公网 IP
  std::string host;
  int port = 443;
  if (!ValidateSignalingWssUrl(out.signaling_wss_url, out.allowed_cidrs, host,
                               port, err)) {
    exit_code = kExitTlsOrUrlRejected;
    return false;
  }

  // 安全校验：trusted_ca_pem_path 必须非空且可读
  if (out.trusted_ca_pem_path.empty()) {
    err = "trusted_ca_pem_path must not be empty";
    exit_code = kExitTlsOrUrlRejected;
    return false;
  }
  const std::string resolved_ca =
      ResolvePathRelativeToConfig(config_path, out.trusted_ca_pem_path);
  if (!FileExistsUtf8(resolved_ca)) {
    err = "trusted_ca_pem_path file does not exist";
    exit_code = kExitTlsOrUrlRejected;
    return false;
  }
  out.trusted_ca_pem_path = resolved_ca;

  // 安全校验：local_expected_ip / peer_expected_ip 必须是局域网地址且在 allowed_cidrs 内
  if (IsPublicIpLiteral(out.local_expected_ip) ||
      !IsIpInCidrs(out.local_expected_ip, out.allowed_cidrs)) {
    err = "local_expected_ip is public or outside allowed_cidrs";
    exit_code = kExitTlsOrUrlRejected;
    return false;
  }
  if (IsPublicIpLiteral(out.peer_expected_ip) ||
      !IsIpInCidrs(out.peer_expected_ip, out.allowed_cidrs)) {
    err = "peer_expected_ip is public or outside allowed_cidrs";
    exit_code = kExitTlsOrUrlRejected;
    return false;
  }

  const int64_t now = UnixNowSeconds();
  if (out.connect_deadline_unix <= now || out.connect_deadline_unix > now + 20) {
    err = "connect_deadline_unix already expired";
    exit_code = kExitDirectConnectFailed;
    return false;
  }

  exit_code = kExitOk;
  return true;
}

bool ParseDowngradeMode(const nlohmann::json& j, DowngradeModeCmd& out,
                        std::string& err) {
  if (!j.contains("session_id") || !j["session_id"].is_string() ||
      !j.contains("granted_mode") || !j["granted_mode"].is_string()) {
    err = "downgrade_mode missing required fields";
    return false;
  }
  out.session_id = j["session_id"].get<std::string>();
  out.granted_mode = j["granted_mode"].get<std::string>();
  if (out.granted_mode != "view_only") {
    err = "downgrade_mode only allows view_only";
    return false;
  }
  return true;
}

bool ParseSyncLease(const nlohmann::json& j, SyncLeaseCmd& out,
                    std::string& err) {
  if (!j.contains("session_id") || !j["session_id"].is_string() ||
      !j.contains("granted_mode") || !j["granted_mode"].is_string() ||
      !j.contains("status_bar_visible_confirmed") ||
      !j["status_bar_visible_confirmed"].is_boolean() ||
      !j.contains("should_stop") || !j["should_stop"].is_boolean()) {
    err = "sync_lease missing required fields";
    return false;
  }
  out.session_id = j["session_id"].get<std::string>();
  out.granted_mode = j["granted_mode"].get<std::string>();
  if (out.granted_mode != "view_only" && out.granted_mode != "control") return false;
  out.status_bar_visible = j["status_bar_visible_confirmed"].get<bool>();
  if (j.contains("viewer_id") && j["viewer_id"].is_string())
    out.viewer_id = j["viewer_id"].get<std::string>();
  if (j.contains("handoff")) out.handoff = j["handoff"];
  out.should_stop = j["should_stop"].get<bool>();
  if (j.contains("end_reason") && j["end_reason"].is_string()) {
    out.end_reason = j["end_reason"].get<std::string>();
  }
  return true;
}

bool ParseStopSession(const nlohmann::json& j, StopSessionCmd& out,
                      std::string& err) {
  if (!j.contains("session_id") || !j["session_id"].is_string() ||
      !j.contains("reason") || !j["reason"].is_string()) {
    err = "stop_session missing required fields";
    return false;
  }
  out.session_id = j["session_id"].get<std::string>();
  out.reason = j["reason"].get<std::string>();
  if (!IsAllowedStopReason(out.reason)) {
    err = "stop_session reason is not allowed";
    return false;
  }
  return true;
}

void EmitJsonLine(const nlohmann::json& obj) {
  const std::string line = obj.dump(-1, ' ', false,
                                    nlohmann::json::error_handler_t::replace);
  std::lock_guard<std::mutex> lock(StdoutMutex());
  std::fwrite(line.data(), 1, line.size(), stdout);
  std::fputc('\n', stdout);
  std::fflush(stdout);
}

std::string TopologyVersion(const std::vector<DisplayMeta>& displays) {
  nlohmann::json all = nlohmann::json::array();
  for (const auto& d : displays)
    all.push_back({d.screen_id, d.label, d.is_primary, d.left, d.top, d.right,
                   d.bottom, d.width, d.height, d.scale_percent});
  auto bytes = all.dump();
  unsigned char digest[SHA256_DIGEST_LENGTH];
  SHA256(reinterpret_cast<const unsigned char*>(bytes.data()), bytes.size(), digest);
  return Hex(digest, sizeof(digest));
}

void EmitProbeResult(bool available, const std::string& reason,
                     const std::vector<DisplayMeta>& displays) {
  nlohmann::json arr = nlohmann::json::array();
  for (const auto& d : displays) {
    arr.push_back({{"screen_id", d.screen_id},
                   {"label", d.label},
                   {"width", d.width},
                   {"height", d.height},
                   {"scale_percent", d.scale_percent},
                   {"is_primary", d.is_primary}});
  }
  nlohmann::json out = {{"type", "probe_result"},
                        {"available", available},
                        {"component_version", kComponentVersion},
                        {"protocol", 2}, {"topology_version", TopologyVersion(displays)},
                        {"modes", {"view_only", "control"}},
                        {"extras", {"clipboard", "files", "system_audio", "microphone", "display_settings"}},
                        {"reason", reason.empty() ? nlohmann::json(nullptr)
                                                  : nlohmann::json(reason)},
                        {"displays", arr}};
  EmitJsonLine(out);
}

void EmitConnecting(const std::string& session_id) {
  EmitJsonLine({{"type", "connecting"},
                {"session_id", session_id},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitConnected(const std::string& session_id,
                   const std::string& granted_mode,
                   const std::string& screen_id, const std::string& peer_ip,
                   bool direct_udp_encrypted, uint32_t capture_width,
                   uint32_t capture_height) {
  EmitJsonLine({{"type", "connected"},
                {"session_id", session_id},
                {"granted_mode", granted_mode},
                {"screen_id", screen_id},
                {"peer_ip", peer_ip},
                {"direct_udp_encrypted", direct_udp_encrypted},
                {"capture_width", capture_width},
                {"capture_height", capture_height},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitModeChanged(const std::string& session_id,
                     const std::string& granted_mode, bool enforced_locally) {
  EmitJsonLine({{"type", "mode_changed"},
                {"session_id", session_id},
                {"granted_mode", granted_mode},
                {"enforced_locally", enforced_locally},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitCaptureDegraded(const std::string& session_id,
                         const std::string& reason,
                         bool downgraded_to_view_only) {
  EmitJsonLine({{"type", "capture_degraded"},
                {"session_id", session_id},
                {"reason", reason},
                {"downgraded_to_view_only", downgraded_to_view_only},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitUacOrLocked(const std::string& session_id, const std::string& reason) {
  EmitJsonLine({{"type", "uac_or_locked"},
                {"session_id", session_id},
                {"reason", reason},
                {"frame_cleared", true},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitScreenChanged(const std::string& session_id,
                       const std::string& reason) {
  EmitJsonLine({{"type", "screen_changed"},
                {"session_id", session_id},
                {"reason", reason},
                {"frame_cleared", true},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitError(const std::string& session_id, const std::string& code,
               const std::string& message, bool fatal) {
  EmitJsonLine({{"type", "error"},
                {"session_id", session_id},
                {"code", code},
                {"message", message},
                {"fatal", fatal},
                {"timestamp_unix", UnixNowSeconds()}});
}

void EmitStopped(const std::string& session_id, const std::string& reason,
                 bool frame_cleared, bool capture_stopped, bool input_stopped,
                 bool invite_revoked) {
  EmitJsonLine({{"type", "stopped"},
                {"session_id", session_id},
                {"reason", reason},
                {"frame_cleared", frame_cleared},
                {"capture_stopped", capture_stopped},
                {"input_stopped", input_stopped},
                {"invite_revoked", invite_revoked},
                {"timestamp_unix", UnixNowSeconds()}});
}

}  // namespace shangheng::assist

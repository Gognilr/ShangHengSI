#pragma once

#include <memory>
#include <string>
#include <nlohmann/json.hpp>
#include <openssl/evp.h>

namespace shangheng::assist {

inline std::string Hex(const unsigned char* bytes, size_t count) {
  std::string out;
  constexpr char digits[] = "0123456789abcdef";
  for (size_t i = 0; i < count; ++i) {
    out += digits[bytes[i] >> 4];
    out += digits[bytes[i] & 15];
  }
  return out;
}

inline bool DeviceId(const std::string& id) {
  return id.size() == 9 && id[0] != '0' &&
         id.find_first_not_of("0123456789") == std::string::npos;
}

// 对齐原版 runtime/device_login.cpp 的挑战。受管进程只保留本次会话的密钥，
// 不接入原版可信设备库、固定密码、记住身份或自动重登。
class DeviceLogin {
  using Json = nlohmann::json;
  enum class Phase { Initial, Challenge, Result, Done };
  Phase phase_ = Phase::Initial;
  std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)> key_{
      EVP_PKEY_Q_keygen(nullptr, nullptr, "ED25519"), EVP_PKEY_free};
  std::string id_, pub_;
  Json request_;

 public:
  const std::string& id() const { return id_; }
  void AsViewer() {
    if (phase_ == Phase::Done && DeviceId(id_)) {
      id_ = "C-" + id_;
      phase_ = Phase::Initial;
    }
  }
  Json Prepare(Json request) {
    unsigned char pub[32];
    size_t n = sizeof(pub);
    if (!key_ || phase_ != Phase::Initial ||
        EVP_PKEY_get_raw_public_key(key_.get(), pub, &n) != 1 || n != sizeof(pub)) return nullptr;
    pub_ = Hex(pub, n);
    request["user_id"] = id_;
    request["device_key"] = {{"version", 1}, {"public_key", pub_}};
    request.erase("reconnect_token");
    request.erase("reconnect_version");
    request.erase("session_resume_version");
    request.erase("diagnostic_id");
    phase_ = Phase::Challenge;
    return request_ = request;
  }
  Json Answer(const Json& j) {
    if (phase_ != Phase::Challenge || j.value("user_id", "?") != id_ ||
        j.value("device_key_version", 0) != 1 || j.value("password_required", true)) return nullptr;
    auto nonce = j.value("nonce", "");
    if (nonce.empty()) return nullptr;
    auto data = Json::array({"crossdesk.device-login.v1", id_, pub_, nonce}).dump();
    std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> ctx{EVP_MD_CTX_new(), EVP_MD_CTX_free};
    unsigned char signature[64];
    size_t n = sizeof(signature);
    if (!ctx || EVP_DigestSignInit(ctx.get(), nullptr, nullptr, nullptr, key_.get()) != 1 ||
        EVP_DigestSign(ctx.get(), signature, &n,
                       reinterpret_cast<const unsigned char*>(data.data()), data.size()) != 1 ||
        n != sizeof(signature)) return nullptr;
    request_["device_key"]["nonce"] = nonce;
    request_["device_key"]["signature"] = Hex(signature, n);
    phase_ = Phase::Result;
    return std::move(request_);
  }
  bool Accept(const Json& j) {
    if (phase_ != Phase::Result || j.value("status", "") != "success" ||
        j.value("device_key_version", 0) != 1) return false;
    auto assigned = j.value("user_id", "");
    if (id_.empty()) {
      assigned = assigned.substr(0, assigned.find('@'));
      if (!DeviceId(assigned)) return false;
      id_ = assigned;
    } else if (assigned != id_) return false;
    phase_ = Phase::Done;
    return true;
  }
};

class OnceInvite {
  using Json = nlohmann::json;
  std::string sid_, host_, viewer_, generation_;

  bool Matches(const Json& j, const std::string& action) const {
    return j.value("user_id", "") == host_ && j.value("action", "") == action &&
           j.value("type", "") == "device_invite" && j.value("status", "") == "success" &&
           j.value("request_id", "") == action + "-" + sid_;
  }

 public:
  OnceInvite(std::string sid, std::string host, std::string viewer)
      : sid_(sid), host_(host), viewer_(viewer) {}
  const std::string& generation() const { return generation_; }
  Json Request(const std::string& action) const {
    Json request = {{"type", "device_invite"}, {"action", action},
                    {"request_id", action + "-" + sid_}};
    if (action == "issue") request["mode"] = "once";
    if (action == "revoke") request["invite_id"] = generation_;
    return request;
  }
  bool Issued(const Json& j) {
    if (!generation_.empty() || !Matches(j, "issue") || j.value("mode", "") != "once" ||
        j.value("remaining_uses", 0) != 1 || j.value("code", "").size() != 8) return false;
    generation_ = j.value("invite_id", "");
    return !generation_.empty();
  }
  Json Offer(const Json& j) const {
    return {{"viewer_id", viewer_}, {"host_id", host_},
            {"invite_id", generation_}, {"code", j.at("code")}};
  }
  bool Used(const Json& j) const {
    return !generation_.empty() && j.value("type", "") == "device_invite" &&
           j.value("action", "") == "used" && j.value("user_id", "") == host_ &&
           j.value("invite_id", "") == generation_ && j.value("remaining_uses", -1) == 0;
  }
  bool EmptyReply(const Json& j, const std::string& action) const {
    return Matches(j, action) && !generation_.empty() && j.value("invite_id", "").empty();
  }
};
}  // namespace shangheng::assist

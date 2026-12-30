// 虚构信令回执，仅在内存验证设备登录和一次邀请的代次。无套接字、无画面。
#include "pairing.h"
#include <cassert>
using namespace shangheng::assist;

int main() {
  DeviceLogin login;
  using Json = nlohmann::json;
  auto prepare = [&]() { return login.Prepare({{"type","login"}}); };
  auto first = prepare();
  assert(first["user_id"] == "" && first["device_key"]["public_key"].get<std::string>().size() == 64);
  Json challenge = {{"type","login_challenge"},{"user_id",""},{"device_key_version",1},
                    {"password_required",false},{"nonce","synthetic"}};
  auto proof = login.Answer(challenge);
  assert(proof["device_key"]["signature"].get<std::string>().size() == 128);
  assert(login.Answer(challenge).is_null());
  Json success = {{"type","login"},{"status","success"},{"device_key_version",1},{"user_id","123456789"}};
  assert(login.Accept(success));
  login.AsViewer();
  auto viewer = prepare();
  assert(viewer["user_id"] == "C-123456789");
  assert(viewer["device_key"] == first["device_key"]);
  assert(login.Answer(challenge).is_null());
  challenge["user_id"] = viewer["user_id"];
  assert(login.Answer(challenge).is_object());
  assert(!login.Accept(success));
  success["user_id"] = viewer["user_id"];
  assert(login.Accept(success));
  assert(prepare().is_null());  // 不自动重登

  OnceInvite once("session", "123456789", "C-234567890");
  Json ack = {{"type","device_invite"},{"status","success"},{"user_id","123456789"},
              {"request_id","issue-session"},{"action","issue"},{"mode","once"},
              {"invite_id","generation"},{"code","ABCDEFGH"},{"remaining_uses",1}};
  assert(once.Issued(ack));
  assert(!once.Issued(ack));
  Json used = {{"type","device_invite"},{"action","used"},{"user_id","123456789"},
               {"invite_id","old"},{"remaining_uses",0}};
  assert(!once.Used(used));
  auto revoke = once.Request("revoke");
  assert(revoke["invite_id"] == "generation");
  Json reply = {{"type","device_invite"},{"status","success"},{"action","revoke"},
                {"user_id","123456789"},{"request_id","revoke-old"}};
  assert(!once.EmptyReply(reply, "revoke"));
  reply["request_id"] = revoke["request_id"];
  assert(once.EmptyReply(reply, "revoke"));
  assert(!once.EmptyReply(reply, "status"));
  reply["action"] = "status";
  reply["request_id"] = once.Request("status")["request_id"];
  reply["invite_id"] = "still-present";
  assert(!once.EmptyReply(reply, "status"));
  reply.erase("invite_id");
  assert(once.EmptyReply(reply, "status"));
  used["invite_id"] = "generation";
  assert(once.Used(used));
}

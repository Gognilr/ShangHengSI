// 与 pairing-loopback.mjs 通过匿名管道交互。只编入测试，不链接采集、输入或 MiniRTC。
#include "pairing.h"
#include <windows.h>
#include <iostream>

using namespace shangheng::assist;
using Json = nlohmann::json;

static Json Receive() {
  std::string line;
  if (!std::getline(std::cin, line)) throw 1;
  return Json::parse(line);
}

static void Send(const Json& wire) {
  if (!wire.is_object()) throw 1;
  std::cout << wire.dump() << std::endl;
}

static void Login(DeviceLogin& login) {
  Send(login.Prepare({{"type","login"}, {"heartbeat_version",1}, {"heartbeat_profile","desktop"},
                      {"join_delivery_version",1}, {"ice_config_version",1}}));
  Send(login.Answer(Receive()));
  if (!login.Accept(Receive())) throw 1;
}

int main() try {
  if (GetFileType(GetStdHandle(STD_INPUT_HANDLE)) != FILE_TYPE_PIPE ||
      GetFileType(GetStdHandle(STD_OUTPUT_HANDLE)) != FILE_TYPE_PIPE) return 2;
  DeviceLogin host, viewer;
  Login(host);
  Login(viewer);
  if (viewer.id() == host.id()) return 3;
  viewer.AsViewer();
  Login(viewer);
  OnceInvite first("first", host.id(), viewer.id());
  Send(first.Request("issue"));
  if (!first.Issued(Receive())) return 4;
  for (const std::string action : {"revoke", "status"}) {
    Send(first.Request(action));
    if (!first.EmptyReply(Receive(), action)) return 5;
  }
  OnceInvite second("second", host.id(), viewer.id());
  Send(second.Request("issue"));
  auto ack = Receive();
  if (!second.Issued(ack) || second.generation() == first.generation()) return 6;
  auto offer = second.Offer(ack);
  Send({{"type","join_transmission"}, {"request_id","1"}, {"user_id",offer.at("viewer_id")},
        {"transmission_id",host.id() + "@invite:" + offer.at("code").get<std::string>()}});
  auto consumed = Receive();
  if (first.Used(consumed) || !second.Used(consumed)) return 7;
  auto joined = Receive();
  if (joined.at("type") != "user_join_transmission" || joined.at("status") != "success" ||
      joined.at("user_id") != viewer.id() || joined.at("transmission_id") != host.id()) return 8;
  Send(second.Request("status"));
  if (!second.EmptyReply(Receive(), "status")) return 9;
  return 0;
} catch (...) {
  return 10;
}

#ifndef SHANGHENG_ASSIST_AGENT_SESSION_RUNNER_H_
#define SHANGHENG_ASSIST_AGENT_SESSION_RUNNER_H_

#include <string>

#include "protocol.h"

namespace shangheng::assist {

// 运行 --mode session --config <path>，返回 protocol.json 规定的退出码。
int RunSessionMode(const std::string& config_path, const RuntimeConfig& config);

}  // namespace shangheng::assist

#endif

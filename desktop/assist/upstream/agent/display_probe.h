#ifndef SHANGHENG_ASSIST_AGENT_DISPLAY_PROBE_H_
#define SHANGHENG_ASSIST_AGENT_DISPLAY_PROBE_H_

#include <string>
#include <vector>

#include "protocol.h"

namespace shangheng::assist {

// 纯离线显示器元数据枚举（零联网、零截屏、零监听、零缩略图）
std::vector<DisplayMeta> EnumerateDisplaysOffline();

bool FindDisplayById(const std::vector<DisplayMeta>& displays,
                     const std::string& screen_id, DisplayMeta& out);

// 判断当前输入桌面是否处于 UAC 安全桌面 / 锁屏状态
bool IsSecureDesktopOrLocked(std::string& reason_out);

}  // namespace shangheng::assist

#endif

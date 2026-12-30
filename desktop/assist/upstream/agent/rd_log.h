#pragma once
// 已锁定的原版模块只作本地库使用，禁止其记录设备、剪贴板、路径和音频数据。
#define LOG_INFO(...) ((void)0)
#define LOG_WARN(...) ((void)0)
#define LOG_ERROR(...) ((void)0)
#define LOG_DEBUG(...) ((void)0)

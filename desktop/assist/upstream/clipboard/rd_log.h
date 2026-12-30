#pragma once
// 上游剪贴板工作线程不写原版客户端日志。结果由传输状态和本机写入回执提供。
#define LOG_WARN(...) ((void)0)
#define LOG_INFO(...) ((void)0)

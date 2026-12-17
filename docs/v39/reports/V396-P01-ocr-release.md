# V396-P01 · OCR 双包发布兼容补验

2026-12-17｜基线 `7da4bc4a` → 修复 `37cd6b04`｜独立候选，待验收。补充[原专项报告](V396-P01-invoice-print-parity.md)的发行遗留，未改原报告。

- **复现与修复**：旧 `deploy/scripts/build_release.sh` 在仅有 OCR 双包时退出 1，报「须含标准安装包」。现在 `--windows-release` 从唯一的 `windows/ShanghengInvoice_<版本>_x64_ocr-setup.exe` 取三段版本，只配套同版本的 `_x64_ocr-portable.zip`。两包各须在 `evidence/windows.sha256` 唯一列出并通过复制后复算；兼容 CRLF、双空格与 Git Bash 的 `*文件名`，两种写法重复同样拒绝。标准版即使在源目录也不收录。
- **入口**：`deploy/Caddyfile` 只允许 `/downloads/windows/` 下的 `ShanghengInvoice-x64-ocr-setup.exe` 和 `ShanghengInvoice-x64-ocr-portable.zip`。保留登录页安装入口、发票管家双入口及 `/api/v1/invoice/windows-client` 的 `version.json`；正式桌面通道不变。
- **Windows 本机虚构包**：Git Bash 抽取实际参数解析、暂存调用和汇总校验段，13/13 符合预期，脚本退出 0。仅双包、混有旧包、未传可选参数均退出 0；前两例仅落两份字节一致的文件及正确客户端版本清单。缺任一包、缺清单、缺条目、摘要不符、畸形或重复条目、混版、多安装包和非法版本共 10 例均退出 1，未产出版本及总校验清单。`bash -n` 与 `git diff --check` 均退出 0。
- **路由**：本机 Caddy 2.11.7 断网容器中原配置 `adapt` 退出 0；原站点路由不改，仅改为容器内 HTTP 回环以免签发，`validate` 和 12 项请求检查退出 0。OCR 两包、发票版本接口及桌面安装信息、更新清单、签名占位、安装包共 7 项返回 200，核对响应内容、禁缓存和附件头；磁盘有文件的两条标准直链、版本化直链、清单直链与缺失 OCR 包共 5 项均返回 404。
- **边界**：沿用版本化发布目录，`build-all.js` 的裸 `dist/` 不是发布根目录；历史服务器包预检兼容项未改。未跑整套模型与镜像构建、真实安装、签名或 HTTPS 现场验收；未合并、发布、部署或访问生产。无新增待决项，本卡下一步为人工验收。

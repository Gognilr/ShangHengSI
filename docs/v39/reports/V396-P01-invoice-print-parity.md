# V396-P01 · 发票排版打印同版收尾

2026-12-14 · 云端验收候选，待用户复核。基线 `c94c9ece`；代码与测试提交 `d421cb2ff66f09b125940c486a484b349eba8052`，验证树 `13467e4eff0540bc646af893e90bdadf2bf695a7`。只改卡内单机脚本、前端和测试，不改 Rust、服务端、OA 或生产。

- **单机版**：列表排序不再拦截单票纸型选择。先确定分组、显示舞台再测量；舞台从零尺寸恢复、图片加载后无尺寸时重绘。「全部」沿用各组纸幅和布局分页，单页、网格均标页码及纸型；待确认仅看原页，通用保存、打印重试和分组输出均不能取得混纸任务。
- **商衡 Web / 桌面共用页面**：A4 横、竖和凭证独立记忆；支持单票改组、组级自定义、常驻快捷布局、多拼默认裁线、同组排序、旋转、批量份数及删除、查重、混纸网格、缩放、选中拖动微调。只移出本次排版，不删清单或原件；整组输出需选定纸型，提交不等于出纸。金额按清单来源关联、以整数分汇总，副本不翻倍，缺失不补零。查重仅标记，不自动删除，见 [V39Q-38](../open_questions.md)。
- **发行**：`node fapiao-print-master/scripts/build-all.js` 默认只构建 `ShanghengInvoice-x64-ocr-setup.exe` 与 `ShanghengInvoice-x64-ocr-portable.zip`。登录页固定 OCR 安装版，管家次入口仅 OCR 便携版。**这不是上线**：`deploy/scripts/build_release.sh:27–47` 的 `--windows-release` 仍要求含标准版的四个版本化文件和校验清单，不能直接接收此次两包；`deploy/Caddyfile:82` 仍放行历史标准直链，旧文件存在时仍可访问。两处超出本卡，正式发布前须另行调整，不代表继续维护标准版。

**复核**（Node 24、Chromium 148，虚构票面、模拟接口及桌面桥）：

- `node fapiao-print-master/scripts/test-regressions.js` 默认 65 项；分别加 `--groups`、`--papers`、`--workspace` 为 20、10、4 项，均回读 PASS、退出 0。含真实鼠标按下、隐藏舞台切组恢复、混纸比例与禁止输出。`node --check fapiao-print-master/scripts/build-all.js` 通过。
- `npm --prefix frontend run build` 退出 0（大块体积提示）；`node --test frontend/src/components/invoice/print/paperGroups.test.mjs` 4/4。旧横竖混组断言随新卡改为独立组，增加跨页副本和相同目标纸幅不合并。
- 指定 `CHROME_BIN`、外置 `playwright-core` 后，`node --test frontend/tests/invoice-print-browser.cjs frontend/tests/invoice-folder-browser.cjs` 2/2。真实导入 PDF、校验下载 PDF 尺寸、模拟打印、核对分组操作和金额。人工走查 1366/1440 浅深主题，调整批量控件对齐与窄格标签，底栏可见；未运行外部 Impeccable 工具。
- 未做 Windows OCR 构建、原生 WebView2、实物打印机换纸与现场出纸；未合并、签发、部署。

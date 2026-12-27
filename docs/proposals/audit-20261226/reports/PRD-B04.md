# PRD-B04 · 图片区域、OCR 计数与覆盖说明

**2026-12-27 已完成，限隔离工程验收。** Codex 独立会话 `/root/prd_b04`，调度指定 gpt-6.3-astra / medium。分支 `work/production-remediation-20261226`，接续 `4b6542bc`。依据 P2-02、R09、W04、[B01](PRD-B01.md) 与 [A03](PRD-A03.md)。沿用 `60bf75ac` 及六处在途代码。普通审核与定位 `d393b078`，界面 `2c542231`，标书 `218c3bce`。用户先后批准补改 bid/model.py 和 bid/checks.py、bid/conclusion.py，详见 [Q07](../open_questions.md#q07)。无迁移，不改原件、权限、配额及本地判定。

**证据索引**　PowerShell 5.1，Docker aireview-backend-test（2da877d9cc7e，Python 3.12.15、pytest 9.1.1），aireview-test / aireview-test-db（aireview-db:dev，PG 16.15、pgvector 0.8.7，结束已恢复 exited）。下表名称对应 `%TEMP%/si-b04-resume/<名称>.ps1` 实际命令和同名 .log 末行回读退出码。按计划 `docker run --pull never --rm` 挂本仓 backend，使用隔离库及 `pytest -q`，仅虚构输入和 MockTransport。SHA256SUMS 摘要 `9CAB4478CE4E179A3C84B135F356444A784468906CC5EE26846F02666F880AC6`，含日志、截图、命令和 dist.sha256。

| 验收 | 改前、改后与证据 | 判定 |
|---|---|---|
| 共用基线 | `%TEMP%/si-prd-inventory-959acf7223f642a9a1d004902b74fc77/focused.txt` 六份 SHA-256 全符，60bf75ac 到起点仅文档。四条 B04 均通过，原命令 6 过 3 败，退出 1。七图真实本地 OCR 和普通报告沿用，区域排序、标书覆盖变更另复验。三项遗留归 B05、A02、C01。 | 逐例复用 |
| 1 区域及请求 | boundary0（1 败 3 过，1）证实共用图顺序 P3/P1/P2 且漏第 13 处，PDF 四页重复页眉页脚同步、延后及 Excel 隐藏行仍审、隐藏表本地均通过。reg（5 过，0）验证 P1/P2/P3、末锚点、嵌套合并格与浮图、原件 Word 锚定、延后 PDF 及普通实收。golden0（`test_redaction_golden.py -k prd_b04`，6 过，0）验证替换、映射与复检。bid0（1）预览和实收含文本框，旧片段可生成。bidreg（3 过，0）核新补查仅正文、旧待发退回重备且零发送，已完成历史仍可查。 | 通过 |
| 2 计数、确认与导出 | review0（1）验收助手把最长 OCR 标记设作我方，补明示虚构签约方并加遮住断言。review1（1）加稿漏算无字图，reg 原输入改后占 2 个名额。bid0 中途仍显示旧数且 2 图误列 2 页。bidreg 验证分次落库及检查快照。两入口 7 图按有效、无字、损坏、尺寸、超限、区域分别 1/1/1/1/1/2，最终待识别 0，正文标记每请求一次，页眉与文本框不入请求，原件回读相同。普通本地、审核与标书 Word 列明位置并提醒人工核章。snapshot0（1）补算中断时实时结果混入旧报告，snap（3 过，0）原例、标书导出、相邻扫描补算通过。 | 通过 |
| 界面 | build（Node 24.14.1，`npm --prefix frontend run build`，0，Vite 大分块提示）。Edge 159 无头、模拟 API，`/review/new?task=demo` 与 `/bid/demo`，键盘展开、定位 P4/TB1/H1、标书抽屉详情、焦点与控制台。browser0（1）浅色 1366×768 两入口通过，夜幕参数误用 dark。browser1（1）改为 night 后 1366×768 夜幕、1440×900 双主题均通过，额外普通 1024×768 页宽超 256px（App.vue 原有 1280 下限），列表自身无溢出。browser2（0）标书 1024×768 单验无溢出。四张 1366 截图见证据目录。 | 目标窗口通过 |

**十条已自查**　①结论顺序未动 ②异常规则未动 ③需核实用 6px 圆点及 600 字重 ④沿用令牌 ⑤主按钮未增 ⑥金额与对齐未动 ⑦明细可展开 ⑧未增页面和依赖 ⑨原结果文案未动 ⑩窗口如上。仅改文件状态与确认页，无新增结果页差异。未验旧版结论与报价整页、真实材料、云模型、WebView2 和现场。DOCX 无固定页码，按现有节点定位，缺锚点按区域查原件。历史未记录的分母不推算。未跑整仓，保留 Q07 业务签认、B07 独立回放与 Z。下一组 PRD-B05（含 B06）依赖 B01、A03，由总调度另派。

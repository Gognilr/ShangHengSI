# PRD-D04 · 报价横表与助手比价（进行中，未签认）

基线为收齐 PRD-00、B05/B07 的隔离候选 `3249148e77c5275d375134fcfe685debc59f8878`，原树干净。调度指定云端工作树 `parallel/d04`，执行者 quote_comparison；只读复用前卡的授权文件范围，不代签 D01 的项目或历史状态。对应 P2-10、P2-12、Q13。产品末次 `8984d135efee29a8113cd53fffe3e2fd6225ee99`。无数据库变更、下载、真实材料/模型、推送、合并、部署或企业密钥操作。

| 验收 | 改前证据与候选范围 | 核验结论 |
|---|---|---|
| D04 §1 口径和来源 | 基线 pricing.py:470–483 同名取首、匹配少按行补、单价缺失取合价。现按编码/名称/规格、标段、单位、币种、单价类别与税费分组；未知、重复、倍率不明、缺价和单家独有保留来源与原因，非正单价不入比值。固定价另报；三家三对复核中发现并修复匹配索引被尾数结果覆盖。金额总价未知/不同币种不确定比较；费率非币种价格，旧费率路径保留。 | 静态检查通过；同输入正反例未运行，不签。 |
| D04 §2 全量 | 改前首家主表[:300]，界面/Excel 再限 300。现汇总各家所有已识别报价表，包括有名称的缺单价列；有识别缺口不等于覆盖全文件。既有 owner 检查/加密结果/导出权限未改。全量分母、不可比数、每格位置与理由供分项表和 Excel 共用，界面先筛后分页（50/页，候选显示参数，非业务批准）；排序按稳定键，不按投标人高低排序。旧快照无法证明分母时明确提示重查，不补写旧数据。Excel 全量读已存候选，超 Excel 物理单表上限明确停止。 | 305行逐项导出、末页定位、跨页筛选、换首家及三家三对为**待验断言**，无截图、无实测吞吐。 |
| D05 §1 助手归属及导出 | 原 normalize 只核文件序号、全任务代号类型/存在性；同文件换行、跨家合法代号均可能产生错误最低价。助手 purpose=assist 的成功调用有 id，但 gateway.py 仅为 review/chat 留当次还原映射；service.py 以当前映射计算展示及导出。仅增加现有测试文件的严格正反例；**助手产品未改，现网问题不能视为解决**。 | 旧行为静态可追，新增同输入测试在旧实现预期不满足；未执行，不写成实测失败。未禁用合法比价，不造历史快照。 |

**复验证据。** 三个后端入口共用 `test_v38_bid_and_consistency.py::d04_quote_lines`，生成器源码 SHA-256 `393121f0b43f9532ab50f87be934c8cc589f96f985a2b5cd1ca2920a5ab04cda`：甲1–301、乙302–1，K008/009/010规格/单位/标段分叉，K011乙无单价，K302乙独有，K001/002合法同价异品。预期报价并集305、不可比8，两家可比297；增第三家第二张表K998另测。助手在同一批资料中跨家交换K003、甲内交换K004/005，要求不能排名、正常末项可复算、导出位置/数值一致且后加映射不改旧轮。测试全部虚构，线上真实材料不在范围。

- E1 此候选 `git diff --check 3249148e..HEAD`、6处变更 Python 的 `ast.parse`、`node --check frontend/tests/bid-review-workspace.cjs` 各 exit 0；仅静态，不推断业务通过。
- E2 Node v24.24.0 的 `npm --prefix frontend run build` exit 127（vue-tsc 不存在，无锁定 node_modules）；Playwright-core 可解析，真实 Chromium 文件、Docker CLI/socket 检查各 exit 1。未联网装件、未用宿主 Python 试跑后端。无真实界面截图、浅/夜幕和1024/1366窗口均未验。
- E3 待在约定 Docker Python 3.12 + PG/pgvector 隔离环境用同版运行：`tests/test_v38_bid_and_consistency.py::test_d04_union_preserves_all_sources_without_positional_or_total_fallback`、`tests/test_bid_report.py::test_d04_quote_union_at_check_and_excel_routes`、`tests/test_bid_checks.py::{test_local_check_two_similar_pricing_compliance,test_shared_external_names_typos_and_fractional_tails,test_dismiss_reopen_and_signing,test_total_compare_low_price_and_pattern}`（花括号表示四个节点），另核原费率合法对照 `tests/test_bid_report.py::test_quote_shapes_through_check_and_word`。D01 已有证据仅可复用不受影响的断言；总调度去重。D05 未修，另验 `tests/test_assistant_compare.py::test_d05_confirmed_file_and_row_codes_at_assistant_and_export`；保留旧 Decimal 和 XLSX 断言。前端锁定构建后跑 `frontend/tests/bid-review-workspace.cjs`。本组源码：bid/pricing.py、export/bid_xlsx.py、BidPricingMatrix.vue、api/bid.ts；测试四个后端文件和一处浏览器脚本，未改 D01 共享后端文件。
- **十条已自查（源码层）**：1结论在前、2未匹配/未识别分列、3不增等级、4用原令牌、5无新增主按钮、6后端 Decimal 格式化、7计数/理由/来源常显、8不增菜单/图表/依赖、9不改已有标准文案、10沿用版心但窗口/色彩/截图未验。Q13正式口径、页面与导出规模仍待采购/财务确认；总价税费混合及费率口径不由分项测试证明。
- **D05最小授权缺口**：需总调度另批 gateway 的一次比价成功调用证据（仅实际发出、已授权文件行的既有加密映射/既有保留期）及 assistant/service 的 compare 展示/导出读取（同任务、同所有者、同成功调用、未过期）；旧缺证据逐格标为待核。不得把所有助手消息一概保存、使用当前表补历史、新增签名/密钥或放宽历史规则。上述两处未改；不签 D05/U01/Z，不同步 main。

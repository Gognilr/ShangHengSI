# 商衡 SI · 虚构样本、改前基线与严格评测口径

**任务卡**　PRD-B01 · **日期**　2026-12-26 · **依据**　[P2-14](AUDIT.md#p2-14) · [R10](TRACE.md#r10) · **停点**　[Q07](open_questions.md#q07)  
[主线计划](PLAN.md#prd-b01) · [验证基线](baseline.md) · [虚构反例集](../../backend/tests/fixtures/eval_fidelity/audit_cases.yaml) · [工具说明](../../backend/tools/README.md)

## 1. 固定环境、模型替身与 Q07 工程阈值

| 项目 | 固定口径 |
|---|---|
| 开发分支与起始 SHA | `work/production-remediation-20261226` @ `d698b70a8bd9af821d491fc1ecf276f9be0d0832`（`PRD-00` 完成后基线） |
| 隔离运行环境 | Docker `aireview-backend-test`（Python `3.12.15` / pytest `9.1.1`）+ `aireview-test` 网络 + `aireview-test-db`（PG `16.15` + `pgvector 0.8.7`） |
| 模型替身 | `mock-model`（`backend/tools/mock_llm_server.py` 与测试内 `httpx.MockTransport`）；严禁调用真实云端模型 |
| 评测库与数据隔离 | 离线评测仅允许 `APP_ENV=development` 且 `DATABASE_URL` 指向 `aireview_eval_*` 或 `aireview_test_*`；评分工具只读金标，禁止用预测修改答案 |
| Q07 工程默认阈值（待业务签认） | 固定虚构反例集中：① 未经许可敏感出站 = **0**；② 错人/错值还原 = **0**；③ 已知确定性严重误判 = **0**；④ 单列误遮、漏审、未运行组件（OCR/NER/真实模型）与各自分母；⑤ 无有效分母标 `not_evaluable`（`N/A`），不下总体覆盖结论，绝不算满分 |

## 2. 冻结的虚构样本集与分母清单

所有样本均为仓库内虚构材料，配对基线定义冻结于 [`backend/tests/fixtures/eval_fidelity/audit_cases.yaml`](../../backend/tests/fixtures/eval_fidelity/audit_cases.yaml)，并新增脱敏配对标注 [`prd_b01_audit_mix.txt` / `.yaml`](../../backend/tests/fixtures/redaction_golden/prd_b01_audit_mix.yaml) 纳入 `test_redaction_golden.py` 与 `test_a03_outbound.py` 回归。

| 类别 | 样本 ID（数量） | 虚构文件与 SHA-256（前 12 位） | 真实运行 vs 模拟 / 未运行范围 | 应遮盖 / 保留 / 还原 / 应审页 / 预期问题 / 结论分母 |
|---|---|---|---|---|
| 中文虚构合同 | `contract_cn_01`（1） | `eval_fidelity/cn_01.docx`（`3b895a149d32`）+ `cn_01_finance.xlsx`（`598363a42e87`） | 本地规则：真实；模型：模拟；NER：未运行；OCR：不适用 | 漏检 5 / 误报保留 4 / 还原 3 / 应审页 1 / 问题 6 / 结论 7 |
| 英文虚构合同 | `contract_en_07`（1） | `eval_fidelity/en_07.docx`（`53707e6c2be5`） | 本地规则：真实；模型：模拟；NER：未运行；OCR：不适用 | 漏检 3 / 误报保留 3 / 还原 3 / 应审页 1 / 问题 6 / 结论 7 |
| 分层表格 | `layered_table_quotation`（1） | `xlsx/quotation.xlsx`（`fcf014d18af2`）+ `redaction_golden/prd_b01_audit_mix.yaml` | 本地规则与 NER：真实（`eval_precision` / golden）；模型：模拟；OCR：不适用 | 漏检 4 / 误报保留 5 / 还原 2 / 应审页 1 / 问题 1 / 结论 2 |
| 扫描页（含留空 OCR 页） | `scanned_pdf_ocr_blank`（1） | `ocr_eval/v351_correction.yaml`（`677bd4001762`）+ `stamp_page.jpg`（`5a8945af84d5`） | 本地规则：真实；OCR 与模型：模拟；NER：未运行 | 漏检 3 / 误报保留 2 / 还原 2 / 应审页 2（含第 2 页留空 OCR）/ 问题 1 / 结论 2 |
| 招标补遗 | `bid_addendum_01`（1） | `bid/scenario_golden.yaml`（`684f47d23e4e`） | 本地规则：真实；模型：模拟；NER：未运行；OCR：不适用 | 漏检 2 / 误报保留 3 / 还原 2 / 应审页 2 / 问题 1 / 结论 2 |
| 多家报价 | `multi_quote_01`（1） | `bid/pricing_labels.json`（`fbf45eb5d540`） | 本地规则：真实；模型：模拟；NER：未运行；OCR：不适用 | 漏检 3 / 误报保留 5 / 还原 3 / 应审页 3 / 问题 1 / 结论 2 |

**新增脱敏配对标注实测（`prd_b01_audit_mix`，546 字）**：
- `test_redaction_golden.py -k prd_b01_audit_mix`：6/6 通过（16 项 `must_replace` 召回 100%，13 项 `must_keep` 在脱离替换区间外零误遮，零自检补替换闭环）。
- `eval_precision.py --golden prd_b01_audit_mix`（含真实本地 ONNX NER）：标注保留项误替换 `1/22`（误遮率 `0.045455`，每千字 `1.83`，`NER=executed`）。

## 3. 严格评测口径与各维度分母定义

为解决 P2-14，`backend/tools/fidelity_metrics.py` 保留旧 `score()` 指标供趋势对照，新增 `score_strict()` 与 `repeat_stability()`：

| 维度 | 分子 / 分母定义 | 无分母或未运行处理 |
|---|---|---|
| 一对一问题精确率与召回率 | 最大二分 1:1 匹配：每条预测至多命中一项金标，须同时满足 `req_ids` 相交、`locs` 相交、证据字段（`quote`/`title`/`problem`，不含 `suggestion`）命中关键词与引文摘录、且金额及单位一致。`precision = strict_hits / predicted_total`，`recall = strict_hits / expected_total`；另按 `category` 分列分子分母。 | 分母为 0 返回 `null`/`N/A` |
| 错定位与引文定位准确率 | `req_ids` 相交且含关键词但 `locs` 不相交计入 `wrong_location_count`，不计命中。 | 分母为 0 返回 `null` |
| 金额/单位错误与严重误报 | 数值紧跟单位不符（如 `500元` ≠ `500万元`）计入 `amount_unit_error_count` 且不计命中；未进入严格 1:1 匹配的 `high` 预测计入 `severe_false_positives`。 | 分母为 0 返回 `null` |
| 严格要求结论一致率 | 严格区分 `ok`、`na`、`issue`、`unable`、`unanswered`（未答）；`ok` 与 `na` 不再等价，单列 `ok_na_swap_count` 与 `unanswered_count`。 | 分母为 0 返回 `null` |
| 覆盖率与未覆盖页 | 对照 `expected_pages`、`covered_pages` 与 `blank_ocr_pages`；漏审页与有意留空 OCR 页均计入 `uncovered_pages`，扣减 `coverage_rate`。 | 分母为 0 返回 `null` |
| 错还原明细 | 对照预期实体、文件与位置，分列 `wrong_person`、`wrong_value`、`cross_file`、`unrestored`、`duplicate_restore` 与 `error_rate`。 | 分母为 0 返回 `null` |
| 重复运行稳定性 | `repeat_stability()` 比较同样本多轮运行在结论、位置集合与严重度集合上的一致率。 | 轮次 < 2 或分母为 0 返回 `null` |
| 人工核查耗时与组件范围 | 记录 `review_cost_seconds` 与 `manual_check_items`（错定位 + 金额单位错 + 严重误报 + 未覆盖 + 错还原 + 未答）；显式列出 `not_run_components`（`ocr`/`ner`/`real_model` 等），任一未运行组件不计通过。 | 无有效分母标 `not_evaluable` |

## 4. 改前旧口径 vs 改后严格口径（同输入实测对照）

复算命令（Docker 内只读运行，不调用真实模型）：
`docker run --rm -v "${PWD}/backend:/srv/backend" aireview-backend-test python tools/fidelity_metrics.py --audit-cases tests/fixtures/eval_fidelity/audit_cases.yaml`

| 用例 ID（反例类型） | 改前旧 `score()` 实测 | 改后严格 `score_strict()` 实测 | 降分与诊断原因 |
|---|---|---|---|
| `baseline_perfect`（正常全对对照） | `recall=1.0`，`agreement=1.0` | `recall=1.0`，`precision=1.0`，`verdict_agreement=1.0`，`cov=1.0`，`rest_err=0`，`status=partial_unrun` | 指标全对，但因 `ner`/`real_model` 未运行标 `partial_unrun`，不伪称全栈通过 |
| `same_keyword_wrong_loc`（同关键词错位置） | `recall=1.0`（误判命中） | `recall=0.0`，`precision=0.0`，`wrong_loc=1`，`severe_fp=1` | 关键词仅在 `suggestion` 且 `locs` 错位，严格口径判错定位并计严重误报 |
| `one_pred_matches_two_gold`（一条匹配两项） | `recall=1.0`（2/2 重复计数） | `recall=0.5`（1/2），`precision=1.0` | 1:1 最大匹配限制单条预测至多命中一项金标 |
| `ok_na_swapped`（`ok` 与 `na` 互换） | `agreement=1.0`（视为等价） | `verdict_agreement=0.3333`（1/3），`ok_na_swap=2` | 区分 `ok` 与 `na`，互换不再算一致 |
| `missing_verdict_unanswered`（未答） | `agreement=0.3333`（未单列未答） | `verdict_agreement=0.3333`，`unanswered=2` | 缺失结论单列为 `unanswered`，不与 `ok`/`na` 混同 |
| `wrong_amount_or_unit`（金额/单位错） | `recall=1.0`（未核单位） | `recall=0.0`，`precision=0.0`，`amt_unit_err=1`，`severe_fp=1` | 金标 `500万元` 误写成 `500元`，判金额单位错并计严重误报 |
| `blank_ocr_page_missing`（有意留空 OCR 页/漏一页） | `recall=1.0`，`agreement=1.0`（无覆盖惩罚） | `cov_rate=0.5`，`uncovered_pages=[2]`，`blank_ocr_pages=[2]` | 第 2 页留空 OCR 页明确标为未覆盖，覆盖率降至 0.5 |
| `wrong_restoration_and_severe_fp`（错还原 + 严重误报） | `recall=1.0`，`agreement=1.0` | `precision=0.5`，`severe_fp=1`，`rest_err=2`（错人 1、错值 1） | 无证据高危发现计严重误报，错人错值还原独立计量 |
| `unrun_components_and_zero_denom`（无分母 + 未跑组件） | 抛出 `ZeroDivisionError` | `evaluable=false`，`status=not_evaluable`，全部分数 `null`，`not_run=[mock_model, ner, ocr, real_model]` | 无有效分母不崩溃也不算满分，未跑项显式单列 |

## 5. 供下游 B02–B05 复用的证据边界与停点

- **B02（数字账号与编号文字）**：复用 `prd_b01_audit_mix` 与 `audit_cases.yaml` 的漏检/误报分母及 `eval_leak.py` 按类别分子分母输出，验收未经许可高风险串出站 = 0。
- **B03（保留词审批与局部放行）**：复用本基线的 Q07 零出站阈值与 `test_a03_outbound.py` 端到端出站复检入口。
- **B04（图片区域、OCR 计数与覆盖）**：复用 `scanned_pdf_ocr_blank` 与 `coverage` 未覆盖页口径（留空/失败 OCR 页必须计入未覆盖，不计成功）。
- **B05（所选文件范围与历史报告）**：复用 `review_scope`（预期文件/页/节点）与 `restoration` 串文件错误统计口径。
- **留存停点（Q07）**：本基线仅使用虚构材料与本地/模拟运行；真实模型、真实 OCR 扫描件质量及业务正式阈值签认留待后续授权与 `PRD-Z` 汇总，不得以模拟分数替代真实模型或人工验收结论。

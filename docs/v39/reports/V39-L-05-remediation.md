# V39-L-05｜R1～R4 整改回执 · 待本地复验

2026-12-17 · 云端 GPT-6.3 Astra（persistent）· 仅 `work/v3.9-acceptance`。远端和干净起点均为 `1d1e023fa483141cbafa6c9a7a695d6d672d17a9`，已确认包含 `7d454eb`、`e7b1aed`、`e76baf8`。代码尖端 `9eda372fe460153338cad64ce828c2d9b0b0b9aa`，其后仅本回执和计划记录。先提交回归 `22322d2`，再修复。[独立复验单](V39-L-05-review.md)的 155 项、4 项浏览器、0080 升降级与两份 Word 均属旧候选，不计入本轮。

|问题及复现|根因与修复|本轮结论|
|---|---|---|
|R1 高 · CASE 0：10,000 元只引到 10，原判相符|原判断只看末位相邻字符。改为检查引文两端是否切进同一数值，识别半/全角千分位、小数、比例和金额/期限单位，不删标点。完整值与普通句读作正例。|按原始日志和源码追踪，已加回归；待 Docker。|
|R2 高 · MERGE：同一条意见下出现相符和不一致|原有 detached 仅阻止错取引文。现分列当前与“来自合并前的另一条意见，当前文字无法对应”，保留警告、时间与原文快照；同段、跨段、沿用时分别重映射已发及本地索引、候选序号，不另存原句。|卡片红转绿。实际合并、增量落库与 Word 双产物待 Docker。|
|R3 中 · CASE 11～14：建议混成原文|原文冒号后整段误作引语。仅直比可靠独立引述；不带引号的多句、混入建议或边界不明则待核，不截第一句。明确引号内完整对比，包括第二句错误。|按原始日志和源码追踪，已加回归；待 Docker。|
|R4 中 · CASE 7/8：第一条候选冒充第三条依据|不再取快照首项。冲突优先“引用来源待核对”，纯候选标“仅有参考候选”；页面、报告与批注区分意见引用、已发参考候选。单独 LAW 号保留为原话，历史缺关系不推断。|折叠、展开、候选、混合、旧记录红转绿；导出待 Docker。|

**改动。** `backend/app/laws/citations.py`（5be643c、98ca5f2、9bc57a9、6bd0f92），`backend/app/export/{report_docx,annotated_docx}.py`（04a91a5、11e5477、9eda372），`frontend/src/api/runs.ts`、`components/{FindingCard,LawEvidence}.vue`（71c0ee5、9eda372），对应下列测试。复用 0080，不迁移、不回填、不重判历史。未改查阅与维护权限、任务归属、脱敏、外发复检、模型、严重度或准入；无发布、合并、部署、生产操作或 L-06。

**实测。** `npm --prefix frontend run build`（vue-tsc、Vite）退出 0，有大分块提示。生产构建 + 离线 Chromium 148、虚构同源响应：基线新增断言退出 1；修复后 `node --test frontend/tests/law-evidence-browser.cjs frontend/tests/law-reader-browser.cjs` 3/3、退出 0，补齐纯编号后仅复验前者 1/1、退出 0。见包内 merged / conflict 浅色 1280×720、深色 1440×900 截图。5 个 Python 文件仅 AST 语法检查、`git diff --check` 均退出 0。无宿主后端执行。

**矩阵（[§7](../V39-L-05-cloud.md)）**：02 数字/意见边界待验；07 候选、08 合并前端通过，分块/流式/增量待验；01 相符、04 无引文、05 仅目录、09 版本替换、10 阅读权限、11 双定位仅复核界面；03 条号、06 多版本未重跑；12 只验证同源请求，助手与 Word 待验。未跑原生 Chrome、WebView2 或全仓。

**下一步。** 云端 `docker inspect aireview-test-db` 退出 127，pytest 未启动、无退出码，无本轮查询耗时或 DOCX。请在有完整离线模型资源的仓库根目录用 PowerShell 5.1 核对隔离库后运行以下 13 个测试函数。若镜像、网络或 pgvector 不符即停，不换生产库；核对 0 失败、0 跳过及退出码后再签收。

```powershell
if ((docker inspect aireview-test-db --format '{{.Config.Image}} {{.State.Status}}') -ne 'aireview-db:dev running') { throw '未确认隔离库' }
if ((docker exec aireview-test-db psql -U postgres -d postgres -Atc "SELECT name FROM pg_available_extensions WHERE name='vector'") -ne 'vector') { throw '缺 pgvector' }
$checks = 'tests/test_law_citations.py tests/test_annotated_export.py::test_r2_r4_merged_sources_survive_delta_and_word tests/test_annotated_export.py::test_law_consistency_in_history_word_and_assistant tests/test_delta_review.py::test_delta_review_three_drafts tests/test_review_job.py::test_t45_review_refs_snapshot_and_dropped tests/test_review_job.py::test_streamed_finding_is_readonly_then_replaced_by_final tests/test_review_job.py::test_format_retry_removes_previous_streamed_findings tests/test_report_docx.py::test_t45_report_law_snapshot tests/test_law_refs.py::test_t44a_9_null_reference_snapshot_and_report'.Split(' ')
docker run --rm --pull=never --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -e PYTHONDONTWRITEBYTECODE=1 -v "${PWD}:/srv:ro" -w /srv/backend aireview-backend-test pytest -q -s -p no:cacheprovider @checks
$LASTEXITCODE
```

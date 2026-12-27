# PRD-C01 · 合同覆盖、复审、引用与执行恢复

[任务清单](../TASKS.md) · [执行与复用](../PLAN.md#rules) · [决定](../open_questions.md) · [C01 细则](../PLAN.md#prd-c01) · [C02 细则](../PLAN.md#prd-c02) · [C03 细则](../PLAN.md#prd-c03) · [C04 细则](../PLAN.md#prd-c04)

由总调度授权后将下方整段交给一个新会话。

```text
你是商衡 SI 的 PRD-C01 执行者，使用 Codex GPT-6.3 Astra Medium。按 C01 → C02 → C03 → C04 顺序，在本会话完成 9 组验收，只交一份 PRD-C01 回执。不得再委派或启动下一任务。

先完整阅读 AGENTS.md 及其指定的工程规范（当前为 docs/ENGINEERING.md，检出版本中如有 CLAUDE.md 也须完整阅读）。计划目录 docs/proposals/audit-20261226/。读 PLAN.md 第〇节及本组全部分项、TASKS.md、AUDIT.md 对应问题、TRACE.md、适用规格和设计、open_questions.md 及前置回执。核对 work/production-remediation-20261226、git log、实际起始 SHA 和已有差异。保护其他任务成果。
前置回执按主责号读取（reports/PRD-编号.md）　B05。另查上一组最新交接。原分项依赖在组内按顺序满足，跨组按 TRACE.md 对应分项查证。
用同一份长合同和附件建立分段分母，再做增量补审、引文定位和跨段核对，最后对同一批分组注入空白帧、并发抢额和中断恢复。
共享审核任务、提示、覆盖、校验、报告及浏览器输入。C03 新规则受 Q10 约束，C04 送达不明按 Q11 处理。复核 worker 线程失败。发送路径变化只复验 B07 受影响的入口。

【C01】统一请求分段预算与逐要求覆盖
依据　P2-07、P1-07 · R12

原分项依赖　PRD-B05、PRD-B06

决策与停点　Q10 分段覆盖与可判定范围

开工与次序　00 后可以先修现有分段漏答，切分预算需 B05 选材及 B06 排队版本。两项最终都按新分段联合验。

集中处理　由同一份分段计划给发送端和结果合并端提供分母。先在既有分段上复现漏答，再处理固定开销、超长节点与偏移，最后核对未返回项和已发现问题并存。
文件　backend/app/review/chunking.py、backend/app/review/prompt.py、backend/app/review/job.py、backend/app/review/service.py、backend/app/review/coverage.py、backend/app/review/clauses.py、backend/app/review/validate.py、backend/app/export/report_docx.py、frontend/src/components/result/RequirementList.vue、frontend/src/components/result/ReceiptStrip.vue、frontend/src/api/runs.ts。

实施
1. 分别计算正文上限和模型上下文预算，计入全部消息、分组要求、附件、范本、输出预留及保守余量。按可回查位置切分，保留原行及偏移，避开代号和结构边界。固定部分已超限时明确中止。
2. 以计划中的分组、要求、相关段为分母，区分已答、不适用、无法判断、未答和失败。合并时保留缺口与有效发现，统一计算轮次状态、回执、工作台与报告，避免缺口被成功片段覆盖。

验收
1. 超长表格、无换行段落、双语及大量要求下，每次请求满足两类预算。按来源偏移可重组完整原文，重叠段不重复报同一发现。无法满足的请求不发送，明确受影响范围。
2. 三段分别返回 ok、漏答、na，必须显示部分完成及第二段位置。另测已有严重项同时漏答、整段失败、全部答齐。回执、页面、Word 的缺口和问题总数一致。

【C02】让增量复审继承缺口并复评移位改字
依据　P1-07、P2-06 · R12、R13

原分项依赖　PRD-C01

决策与停点　Q10 分段覆盖与可判定范围

开工与次序　复用 C01 的缺口和 B05 的材料范围，先验证基准继承再核对移动与修改。

集中处理　将基准缺口和差异映射放进同一增量计划。复用一份有漏答的基准稿，依次回放不改、纯移动、移位改字和补审，核对旧发现及未覆盖位置。
文件　backend/app/review/delta.py、backend/app/review/job.py、backend/app/review/coverage.py、backend/app/review/service.py、backend/app/export/report_docx.py、frontend/src/components/ReRunDialog.vue、frontend/src/components/result/ReceiptStrip.vue、backend/app/review/drafts.py、backend/app/review/contract_compare.py、backend/app/review/prompt.py、backend/app/export/diff_docx.py、frontend/src/components/result/DiffRail.vue、frontend/src/views/ContractCompare.vue。

实施
1. 将基准缺口按来源映射到新材料，纳入本轮补查或明确继承。无法映射时要求全审或保留未覆盖。仅在相关要求和位置确有新答复后销项。
2. 分离位置关联与文字一致性。做保守规范化后比较，保留旧新位置、差异和关联要求。对比和增量复审复用变化分类，同时区分不确定匹配。

验收
1. 部分完成后无改动复审不能变为完整。补一处只消一处，另一处和既有严重发现仍在。删段或换附件后说明变化，页面和导出可回溯到基准轮。
2. 分别移动付款、交货、违约条款，纯移动与移动改字两个对照。后者在预览、请求、报告中均列变更并触发相关旧发现复评，纯移动保持准确关联。

【C03】核实引文位置和跨段冲突依据
依据　P2-04、P2-07 · R11、R14

原分项依赖　PRD-B05、PRD-C01

决策与停点　Q09 轮次、来源和历史回放、Q10 分段覆盖与可判定范围

开工与次序　取得 B05 选材结果就能先做引用定位。跨段事实核对须有 C01 覆盖结果及 Q10 范围批准。

集中处理　先统一原句、位置和证据等级，在此基础上核对正文与附件的两端事实。跨段新规则须单独取得 Q10 范围确认，未获批先交付引用修复并标明未做部分。
文件　backend/app/review/validate.py、backend/app/review/schema.py、backend/app/review/service.py、backend/app/review/job.py、backend/app/export/report_docx.py、backend/app/export/revised_docx.py、frontend/src/components/FindingCard.vue、frontend/src/components/result/FindingsRail.vue、frontend/src/api/runs.ts、backend/app/review/clauses.py、backend/app/review/coverage.py、backend/app/checks/consistency.py、backend/app/checks/service.py、frontend/src/components/result/LocalCheckList.vue。

实施
1. 仅在同版本、同文件的确切连续位置核实时标记逐字。保留实际命中位置和原句。多候选、跨段拼接、否定词、金额、比例、日期和对象变化显式降级，延续严格修订定位。
2. 先做本地有限规则。按主体、事项、日期、比例、单位、付款与结算、交付与验收、质保、责任上限及附件优先级组织事实，保留两端来源。遇定义不清、版本或谈判改动有争议时提示核查，不新增模型调用。

验收
1. 第二处唯一命中须跳到第二处。重复句、拼接、改否定或金额均不能冒充唯一核实。页面和 Word 给出相同状态，自动修订只作用于确认且定位符合要求的原句。
2. 跨段放入日期、定义、比例冲突和一组已被补充协议明确覆盖的旧值。有效冲突能定位两端，无法定夺的只提示，未选择附件不参与。公开实际覆盖的规则清单及尚未覆盖类别。

【C04】贯通请求配额、流式解析和中断恢复
依据　P2-08、P2-09 · R15

原分项依赖　PRD-B06、PRD-C01

决策与停点　Q11 配额与送达不明

开工与次序　00 后可先处理首帧空白与配额。完成组恢复须等配额、B06 规则版本、C01 覆盖依据。

集中处理　以同一实际发送为单位跟踪预占、解析、结算与恢复。先验证并发竞争，再消除虚假重试和核对分组恢复，每次只核对一份调用账。未知送达与明确未发送分开处理。
文件　backend/app/llm/usage.py、backend/app/llm/gateway.py、backend/app/admin/usage.py、backend/app/review/service.py、backend/app/review/job.py、backend/app/review/validate.py、backend/app/worker.py、backend/app/db/jobs.py、backend/app/review/coverage.py。

实施
1. 在数据库事务中对批准的计量维度做唯一预占，按同轮请求、失败未发、重试、已发、取消和超时区分结算。按实际调用记录费用，保持流式与普通路径一致。
2. 区分等待更多字符、合法结束和最终无效。读取前检查缓冲区边界，保留分片解析状态及已有的最终结构校验。
3. 在现有 PostgreSQL 队列内记录领取者、有效期和分组段进度，以轮次及输入摘要识别同一请求。恢复时区分未发、已提交、已完成和送达未知。未知保留人工核对与费用提示。

验收
1. 两个不同任务并发抢最后一次，只允许一个实际发送。同轮多分组不多扣次数，明确未发可释放，已发不重复结算。分别核对统计、费用、失败和撤销路径。
2. 首帧空格、连续换行和拆开的代码块标记后接合法 JSON，完整解析且仅一次调用。空流、截断、无效终帧均明确失败，不产生假完成或重复发现。
3. 首组成功后中断再启动，已完成组的实际请求仍为一次。尚未到期的执行任务不能被第二个领取者重复处理，送达未知暂停。恢复后分组、缺口、配额、费用与回执能对账。

【共用验证与边界】
适用 C01、C03、C04　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建该分项所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
适用 C01、C02、C03　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

Q09　禁止用最新映射、最新规则或整任务去填补缺失的范围与证据。
Q10　缺口不消失，不宣称完整审核。不得为容纳长文静默删正文、规则或放宽输出要求。
Q11　未知状态不自动重发，不重复收费或自动释放疑似已用额度。

验证入口按文件去重，共 21 个。按原分项范围选用，禁止批量照单重跑。仅在原分项确有需要时补充其允许的代表性业务用例，只读入口不得修改。
backend/tests/test_chunking.py（C01）
backend/tests/test_review_prompt.py（C01、C02，先查 B05 回执）
backend/tests/test_review_job.py（C01、C02、C03、C04，先查 B05 回执）
backend/tests/test_coverage.py（C01、C02）
backend/tests/test_review_validate.py（C01、C03、C04，先查 B05 回执）
backend/tests/test_review_unable.py（C01）
backend/tests/test_report_docx.py（C01、C02、C03，先查 B05 回执）
frontend/tests/review-result-filters-browser.cjs（C01、C03）
backend/tests/test_delta_review.py（C02）
frontend/tests/review-session-reads-browser.cjs（C02）
backend/tests/test_drafts.py（C02）
backend/tests/test_contract_compare.py（C02）
backend/tests/test_revised_docx.py（C03）
backend/tests/test_runs_api.py（C03，先查 B05 回执）
backend/tests/test_checks_consistency.py（C03）
backend/tests/test_checks_service.py（C03，先查 B05 回执）
backend/tests/test_gateway.py（C04）
backend/tests/test_gateway_stream.py（C04，先查 B07 回执）
backend/tests/test_admin_usage.py（C04）
backend/tests/test_worker.py（C04）
backend/tests/test_jobs.py（C04）

对照 PLAN.md 第〇节，先查已有证据。候选、环境、输入、依赖与断言一致且未受影响的通过项直接引用。沿用虚构样本，记录改前反例，改后以原输入复验并覆盖必要相邻路径。按具体用例去重，已选整文件时去掉重复单例。缺证据、变更或新失败时只补对应范围，说明原因，保留全部验收断言。

后端命令按 PLAN.md 第〇节选取本组受影响入口，一次传入去重后的相对路径或 pytest 节点。使用迁移时核对 test_migrations.py。前端改动在本组定稿后统一构建，按入口在真实浏览器核对。每条命令立即读取 $LASTEXITCODE。整仓仅在 Z 执行。

仅用隔离环境、虚构输入和模拟模型。PowerShell 下后端只在 Docker Python 3.12、aireview-backend-test、aireview-test 网络和 aireview-db 镜像的 pgvector 测试库运行。保持原件只读加密、非所有者 404、local_only 零外发、统一网关复检及既有法规同步边界。财务沿用 Decimal、ROUND_HALF_UP。禁止真实模型、外部下载、真实材料、生产、OA、企业密钥、新增外联与中间件。保护 AGENTS.md、工程规范、SPEC 和设计文档。禁止推送、合并、打标签、签发、发布或部署。

【交付】
只在各分项原文件范围内工作，文档、审批、迁移和只读边界逐项生效。范围外先报告。保留专门交付物。按授权小步提交，git add 只列具体文件，提交以 PRD-C01 开头，用英语或日语说明，正文可标原分项。
只更新 TASKS.md 主责 PRD-C01 一行、适用的 open_questions.md 决定并交 reports/PRD-C01.md 一页回执。按原分项和序号记录改动、条件、证据号、命令、回读退出码、复用来源、未验证项和风险。部分通过写进行中。完成后交回总调度，停在本组。
```

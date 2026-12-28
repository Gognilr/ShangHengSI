# PRD-C01 · 合同覆盖、复审、引用与执行恢复｜进行中

**2026-12-28，9 项均未签验。** 云端独立会话 `contract_quality`，按总调度分配，无法独立核验后台模型型号。卡源 `b62c092a`，批准分支 `work/production-remediation-20261226`；本组 `parallel/c01` 从干净候选 `3249148e77c5275d375134fcfe685debc59f8878`（相对卡源 25/0）开始。产品和回归冻结 `75251c4fa631a0faa8777673637e5891a13d890f`，无迁移、回填、外部下载或生产操作。依赖 [B05/B06](PRD-B05.md)、[B07](PRD-B07.md) 只用于已签范围；普通合同分段发送有改，不以 B07 历史模拟实收代替本轮。R11–R15、[Q10/Q11](../open_questions.md) 仍有停点。

| 原项 | 旧表现 → 候选行为及剩余判定（改前为源代码对照；有历史实跑者另注） |
|---|---|
| C01 §1 | 同一虚构 1500 字无换行段原可超过 1000 字预算；已按来源编号和脱敏正文偏移无重叠拆分，代码/结构不可拆时停发，长行全消息先本地预检、实际段仍过网关。正文界限≠模型上下文；固定消息、附件、输出预留与余量的总预算未实现。 |
| C01 §2 | 原聚合跳过未返回项；现按实际发送的要求组×段留有答/不适用/不能判/未答/失败。第一段严重、第二段漏答、末段 na：保留严重结论及第二段缺口，轮次 partial；要求、回执和 Word 共用缺口说明。缺运行、浏览器同页证据。 |
| C02 §1 | 未变新稿原可抹平基准部分完成；缺口现携来源轮、原位置、可证的新位置，旧 partial 无详细记录只提示全文复核。缺口不假消；增量输出尚不返回逐要求/段的新答复，未实现选择性补查销项。 |
| C02 §2 | 移动改字原可能发成“文字未改”，对照导出两列都取首片。现区分纯移动与改字，后者带旧/新脱敏内容、相关旧发现复评；对照两列分别重建。三稿同输入待跑。 |
| C03 §1 | 原近似匹配、取首位置；目前只认所选同文件真实正文唯一连续命中，命中位置置首。重复、跨段、汇总、截取否定或数值均降级；有效完整原句保留。新稿继承“逐字”还须在本稿匹配且完整原句快照一致；不改历史轮次。相邻有限词法护栏不是语义证明，修订另验。 |
| C03 §2 | 未增跨段规则；既有本地规则不等于新规则清单。首批日期/定义/比例等事实、新旧补充协议优先级与相关段须 Q10 决定；无新增模型调用。 |
| C04 §1 | 原 `usage` 计数后再调用；尚无跨任务并发预占/分类结算，不证明最后一次额度只发一条。 |
| C04 §2 | 首帧全空原可索引越界，现等待后续内容；同一模拟输出用连续换行与拆分代码围栏验证一次实发、一次落账、一个发现。终帧仍按原结构校验；未证明所有网络故障不重试。 |
| C04 §3 | 启动按零秒回收原可抢活任务；现在沿用 15 分钟有效租约。已运行失联的审核不整轮重发，终止并提示人工对账，旧领取不能覆盖队列终态。仅防 worker 重启重放；没有按已完成组自动续跑、送达状态账本或费用销对，网关原有超时重试仍需区分送达。原 worker 红例见 [PLAN 的已复现记录](../PLAN.md#reuse)，独立发票线程和 21 个 PG 工作线程的配置均有断言。 |

**E0 实际运行边界。** 云端 `git diff --check 3249148e..75251c4f` 和对这批 20 个改动 Python 源文件用 `ast.parse` 均 EXIT 0，仅静态。首次定向 `docker run --rm --pull=never --network aireview-test … aireview-backend-test … tests/test_review_validate.py::test_coverage_keeps_planned_holes_independently_of_best_verdict`：EXIT 127，Docker 未安装，pytest **未执行**。Node 24.24.0 的 `npm --prefix frontend run build`：EXIT 127，缺 vue-tsc；未下载、未启动浏览器。批准由总调度在三组合并 SHA 上一次隔离验证；本组不自行使用本机。旧输入和测试期待均保存在提交历史中，不把静态对照写成已取得改前失败、改后通过。

**E1 合并候选待跑（按 backend 为工作目录）：** 原锁定 Docker Python 3.12、pgvector、虚构模型，原件只读；一次 `python -m pytest -q <以下17个独立节点>`，严修订相邻节点最后。对比同一冻结源样本在 3249148e 与合并候选的行为；新测试节点不存在于旧树时，只移植相同测试输入与断言到隔离副本，不移植产品修复或更改旧树。逐例保留输入、模型接收计数、失败/跳过或真实退出码，不把前置异常算成业务反例。
```text
tests/test_chunking.py::test_oversized_unit_preserves_bounded_line_slices
tests/test_chunking.py::test_long_cell_keeps_bracketed_codes_whole_or_stops_without_truncating
tests/test_review_validate.py::test_coverage_keeps_planned_holes_independently_of_best_verdict
tests/test_review_validate.py::test_exact_quote_follows_second_location_and_rejects_changed_terms
tests/test_review_validate.py::test_contiguous_quote_cannot_clip_negation_amount_date_or_percentage
tests/test_review_validate.py::test_review_stream_blank_and_split_fence_does_not_repeat_dispatch
tests/test_review_job.py::test_chunk_gap_survives_serious_issue_in_receipt_requirements_and_word
tests/test_review_job.py::test_t12_chunked_review_success
tests/test_review_job.py::test_block_in_second_chunk_stops_run
tests/test_review_job.py::test_all_chunks_fail
tests/test_review_job.py::test_q72_finding_on_quote_summary_line
tests/test_drafts.py::test_ordered_pairing_uses_best_match_and_finds_real_short_move
tests/test_delta_review.py::test_base_gap_origin_survives_two_drafts_without_relabeling_as_answered
tests/test_delta_review.py::test_delta_review_three_drafts
tests/test_jobs.py::test_live_review_keeps_lease_and_expired_uncertain_run_is_never_requeued
tests/test_worker.py::test_default_worker_thread_groups
tests/test_revised_docx.py::test_preview_reasons_and_conflicts
```
**E2 浏览器待核。** 三组共用 Node24 正式 build 一次；临时真实 Chromium 执行 `frontend/tests/review-result-filters-browser.cjs`（1440×900 浅色、1366×900 深色），`frontend/tests/review-session-reads-browser.cjs`（1440×900），均使用虚构接口。原两脚本不证明新增缺口：另用 E1 同份三段结果核对要求/回执的缺口与 Word 一致、基准轮可回看、唯一第二处原文定位；记录实际环境及截图。

**授权与最小后续。** Q10 由合同负责人、模型管理员批准实际模型窗口、输出预留/安全余量、相关段和首次补查/跨段规则；`LlmModel.chunk_chars` 是正文字符、`max_tokens` 是输出，`extra_params` 会转交供应商，不能塞内部元数据。可先评估按模型存放在现有 `Setting.key/value` 的本地配置，未证明需要改模型表。Q11 由模型管理员、财务接口负责人确定计量维度、时区、预占有效期、取消与送达不明的批准人。无需等授权即可设计并验证“未知不自动重发”的传输分类、取锁和请求日志等防重复边界；不得先定财务结算政策。现有 `LlmCall.status` 仅 sent/blocked/error、run_id 非唯一且无分组段键；`ReviewRun` 仅 (task_id,run_no) 唯一，但有 receipt/coverage JSON；`Job` 有 locked_by/heartbeat_at/attempts/progress。应先验证复用轮次行锁和 JSON 逐组记输入摘要+成功 call_id、用有唯一主键的现有记录锁定每期/主体的额度。仅若并发与保留期实验证明不能满足再申请：`backend/app/db/models.py`、自实际 Alembic head 新建**一份**迁移、`backend/tests/test_migrations.py` 的新装/存量升级/恢复验证。未改模型管理权限、其他卡实现或旧迁移。未签发、合并、推送或发布。

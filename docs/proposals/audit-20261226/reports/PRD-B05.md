# PRD-B05 · 选材、规则与历史（进行中）

**2026-12-27 · 隔离工程候选，四项均未验收，不交 B07。** 会话 `/root/shangheng_production_dispatch62/b05_62`，调度指定 GPT-6.2 Astra Medium。唯一分支 `work/production-remediation-20261226`，干净非浅检出 `b62c092a1f4cd149eb9ceecc4b34d7af4d7ea749`，含 B04；源码/测试提交 `e95911a2`、`3cb66da0`、`2dbc6348`、`35a8133135fa3d69bd3e86c1e0f36cd62520b79d`。未推送、迁移或部署。B01 虚构样本/分母、A03 元数据/留存、B04 图片证据仅作上游依赖，不是本卡通过证据。Q04/Q09 未作新政策决定。

| 验收 | 已实施与改前依据 | 尚未证明 / 限制 |
|---|---|---|
| B05 §1 只选 A | 原 worker 装入全任务节点；范本按任务向量，法律取位置交集，本地校验只过滤主归属。现服务端保存非空文件 ID、材料版本，查有效性，核对 ID、SHA、解析版本、序号；检索、正文、引文、报价表注、所有检查位置和覆盖统计按范围。 | A/B 同句与独有标记、A+B、无效范围的模拟实收待跑；多段、增量、范本/法规同输入正反例与漏选来源仍需实证。 |
| B05 §2 历史 | 原 Word 直接取当前整任务检查。新 `/runs/{rid}/local-findings`（owned_run）与 Word 共用读取，核对确认时选材及检查摘要；原件已删、依据缺失或检查重算变更，明确不可回溯。 | 摘要不能恢复已覆盖行或未归属到具体节点的 L-12。完整加密检查快照、原件清理与普通/会话两个前端按轮入口待授权；页面与 Word 未联验。 |
| B06 §1 排队规则 | 原 worker 重建当前规则直接发送。现用有密钥的内容摘要比较确认时消息、公司要求/说明、立场、版本及材料；变化或缺失退回重新确认，不发送；同轮分段复用核对后的系统提示。没有改提示词内容。 | 模拟版本切换、队列恢复和 Word 待实跑。旧规则不尝试无依据重建。 |
| B06 §2 还原 | 原 snapshot_map 合并实时映射，结果页日期取当前表。现新轮仅保存出现在确认材料及说明中的映射；页面/Word 用该轮映射与日期，缺快照不补新代号，不用当前局部替换项补旧。 | 这是**轮次**而非每次实发快照；范本、重试与追问尚无成功调用 ID 到每项结果/聊天记录的可靠绑定，旧追问仍有当前表路径。不得作全通过结论。 |

**证据及待执行**　E1 `git diff --check b62c092..35a81331` 返回 0；E2 对该区间 13 个 Python 文件逐一 `ast.parse` 返回 0；各提交具体路径暂存且 `git diff --cached --check` 返回 0。E3 云端未发现 docker、podman、pwsh 或 Docker socket（socket 检查返回 1）；遵约不在宿主运行后端。**业务测试、迁移、前端和现场均未运行**。新增待验节点位于 `tests/test_session_review.py`：`test_queued_review_refuses_missing_selected_file`、`test_selected_session_material_limits_requests_and_quote_nodes`、`test_queued_rule_change_requires_reconfirmation`、`test_old_round_after_two_appends_keeps_its_sources`。第四项冻结 A 后实际追加 B/C、两次解析与确认、未知金额及不同日期、结果/Word 回看与他人 404 的虚构输入；完整持久回放实现后用同一输入复验。已有 `test_report_docx.py` 的 report_case 人工造轮且不写映射或材料快照；其部分期望仍依赖实时数据，不能删断言或列为通过。

**交回与停点**　B04 遗留 `test_runs_api.py::test_leaks_in_party_description_listed_and_keepable` 原输入将非我方主体国家设为虚构电话。B03 的 GET 列表把无节点的合成主体说明标为 OUT、可单点保留；POST 除 NOTE 外必须找到实际 DocNode，故 OUT 无法绑定而拦截。历史失败已知、本候选只静态定位；建议归 B03 将无定位的提示改为编辑来源，不能全局豁免。完整历史涉及两个前端调用者、专用加密列及原件/回执清理与隔离库验收，已交调度申请；禁止预支授权、历史回填及绕开专用测试环境。

**续作（用户批准最小范围）**　候选 `88bbb2dcee8e725a115c1fb1a0aabfa879642770` 增加迁移 0087：轮次本地检查 AES 密文、LLM 成功请求映射密文、追问与问题的 accepted call 关联，未回填历史。清理沿 A03，密钥轮换由现有 _enc 枚举覆盖。两个历史视图按轮加载，Word 共用同一 owner 路径；本地-only 仍按任务。合并问题保留内容来源，增量沿 prev_finding_id 查祖先，缺/失效调用不取新值；摘要、要求等合并结果仍只能保守处理跨请求独有代号、未实现逐字段精确复原。B05 §2 加密检查快照不因实时表重算覆盖；无明确节点的 L-12 仍需单独验证且不宣称全部纳入。Q04/Q09 权限、保留天数不变。新增迁移节点 `test_0087_review_evidence_upgrade_does_not_invent_historical_snapshots`。
**续作证据**　Node v24.24.0、锁定依赖，由总调度准备；`npm --prefix frontend run build` 退出0（4757 modules，vite 3.52s，大分块提示）；变更 Python AST 与暂存 diff 检查通过。Chrome 模拟接口试跑在启动阶段失败：/usr/bin/chromium 包装器存在而真实可执行文件缺失，浏览器退出127、node --test退出1，未进入页面/无截图。仓外 b05-round-browser.cjs 可供具备 Chrome 环境复用，不算验收。总调度已另准备平台正式 Docker 环境，产品 SHA 交接后安排迁移及聚焦用例；本会话未执行正式后端、迁移或浏览器业务断言。当前仍进行中，不推进 B07。

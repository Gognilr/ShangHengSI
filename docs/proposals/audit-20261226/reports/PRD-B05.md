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


## 总调度阶段回执（续作后，仍未验收）

核对 b62c092a1f4cd149eb9ceecc4b34d7af4d7ea749 → 产品候选 88bbb2dcee8e725a115c1fb1a0aabfa879642770 的真实 Git 差异；上次回执提交 0b43faa12d7d2dff6fb6e73c23dc62fd9e4e464e 仅增加续作说明。本段证据更新上表待授权、环境缺失等旧记录，不回写历史失败。用户已批准两处历史结果页面、最小加密轮次证据存储、按既有政策清理、相关模型和 0087 迁移及测试；未改变权限、保留期限或生产数据。额外 B03 主体 OUT 提示未获扩围，保留原阻断及原测试，不作静默放宽。

| 证据 | 实测命令/环境 | 返回值及结论 |
|---|---|---|
| E4 | Node 24，锁定 npm 安装（禁安装脚本、不改锁） | 0，117 包。产品候选前端构建 0（包含类型检查）；复用该产物，不重建。 |
| E5 | 原执行工作机 Chrome 启动/模拟浏览器测试 | Chromium 包装器存在、真实文件不存在，启动 127，node --test 1。未入页面，无截图。 |
| E6 | 平台另一独立云端配置，远端与检出均为 b62c092a…；Docker daemon 29.9.2 | 0。专用 aireview-test bridge internal=true 创建及查询均 0；两种基础镜像在无网络容器内版本核实为 Python 3.12.15、PostgreSQL 16.15，0。只属环境证据。 |
| E7 | 原 deploy/db Dockerfile 构建 aireview-db:dev | 1，首报 PostgreSQL 官方 APT 索引 HTTP 403 Forbidden（APT 100）；未安装锁定 pgvector 0.8.7。 |
| E8 | 原 backend/Dockerfile test target 构建 aireview-backend-test | 1，首报 PostgreSQL 官网签名公钥下载 HTTP 403（curl 22）。独立缺件：NER 和 embedding 合计 8 个原 SHA-256 清单文件未随 Git 检出。 |
| E9 | 同一独立云端正规私有 Library 文件接收 | 两份 v0 文件元数据可核对，但实际下载均 1，首报 proxy tunnel HTTP 403；无文件落盘、无接收端 SHA/候选检出。该云端 Chromium 156.0.8078.79 和 playwright-core 1.62.1 真版本查询 0，但未进入 B05 两入口，无截图。 |
| E10 | 检查同锁定已有标准镜像与仓库明示替代入口 | 未找到合规预构建 test/db 镜像。oneclick-isolated 无模型临时测试仅适用于升级/签发，不替代 B05。正式 V39 验收入口也显式拒绝缺原模型清单。未绕过约束、未重复建镜像。 |

**恢复点及必要交接**　当前产品候选 88bbb2dc 的本地增量 bundle（从 b62c092a 开始）已在发送端 `git bundle verify` 0，21,125 字节，SHA-256 `b28dfe494c690d4b39c5f90eb236b68eae2bb1b3f5e03136d1cbc70be1bd2351`。同版已有构建的静态 Web 资产及虚构测试入口归档 6,133,152 字节，SHA-256 `540cfc3276346ce34c4a3cacd6da4e11f3540f823ad67e237023c09deb70db40`。接收端待恢复平台正常私有文件传输，按文件哈希校验、核对增量前置 SHA 及实际候选，仅用于隔离复验；不得外发、推送或通过其他通道绕过 403。若使用已授权且合法可取得的同锁定标准测试镜像，先核镜像、容器内 Python 3.12 及 pgvector、专用无外部业务访问网络，方可执行下列同版聚焦测试（不重复本次已通过的前端构建，若产品差异影响则按需复验）。按工程规范设置虚构测试库和临时测试凭据，禁止生产/真实模型。

- 新库/升级 0086→0087、旧记录不猜回填与隔离恢复点：`tests/test_migrations.py`（含 `test_0087_review_evidence_upgrade_does_not_invent_historical_snapshots`）。
- 选材、实际模拟实收、轮次与 Word：`tests/test_session_review.py tests/test_review_job.py tests/test_standards_compare.py tests/test_law_refs.py tests/test_checks_service.py tests/test_review_validate.py tests/test_local_findings_api.py tests/test_report_docx.py tests/test_report_api.py tests/test_a03_outbound.py tests/test_runs_api.py::test_receipt_and_actual_sent_text`。按 PLAN 第〇节核已有不受影响的证据、去重后一次运行受影响范围；如聚焦失败，保留首错后修复并复验原输入，不盲重跑。后端测试与迁移仍 NOT RUN。
- 针对相同虚构多轮分别检查普通审核及会话结果页面：从最新→旧轮→最新、按轮专用接口、载荷及展示对应、迟到/不可用标记；在真实浏览器记录实际断言及主题/窗口，即便用模拟 API 也不得等同页面与 Word 后端联验。
- B06 真实逐请求精确还原：继续核对多段摘要及要求合并来源的完整性。现保守交集使部分独有代号不能精确复原，不是验收通过。L-12 无明确节点来源同样待验证。B03 遗留仅记录，原阻断不变，任何超范围纠偏需另授权后按原责任范围安排。

**调度结论**　继承七组有效交付；新增 B05 四项验收均尚未签认（未验并非四项失败），B05/B06 源码候选已保全，前端构建过关，正式业务与迁移门禁缺环境。仅待具备合规隔离镜像、原锁定清单、正常候选传输及浏览器入口后继续。B07 未启动。未操作生产、用户电脑、当地 Codex、真实模型、远端/main 或发布，不出具最终审核通过或生产放行结论。


**本机隔离实测与定向纠偏（候选 008a7ebd → facd6a7a）**　经用户单独授权，仅使用独立隔离检出、Python 3.12.15/锁定57项依赖、PG16.15+pgvector0.8.7、模拟模型及虚构资料。原定向 pytest 共196项：186通过、10失败、1警告，9843.85s（2:44:03），EXIT=1；四个新增 session_review 节点和 0087 迁移测试通过。完整日志 SHA256 `cb7153706db48502e0d137b2e5e34c8ecf381d5ee4468170828278d6312cda5e`。测试容器退出后自动删除，专属 DB 保留；主仓未改。真实本机 Chrome159+Playwright-core1.62.1，Node24，模拟 API：浅色1440×900、夜幕1366×900，两入口切换最新→旧轮，按序请求 `/runs/fictional-round/local-findings`→`/runs/older/local-findings` 各一次，旧轮独有标记一致、无页面错误及外部请求，退出0；未测返回最新/过期视图，不代替真实后端与现场联验。

10失败及定向修复：三个原 blocked 用例在确认摘要不匹配时过早成为 failed；现仅执行本机逐段复检，命中则原 blocked 状态、回执和位置，未命中/缺证明仍须重新确认且全程不得调用模型。三个旧明文断言（review_job×2、checks_service×1）及 A03 全样本 helper 改为合法解密读取、原裸列为空和密文非空断言；所有原安全检查保留，A03 历史失败记录证实已完成150个虚构轮次/600个模拟请求，复验同样本不缩减。三个旧报告用例的人工构造轮曾没有快照，现以实际当轮文件 ID/版本/材料映射作为 fixture，并独立验证缺范围/快照仍明确不可回溯、不借实时映射。聚合摘要与逐条要求正文/备注、制裁原因按对应接受响应保留调用 ID；差分继承旧要求正文和新结论来源独立，多调用合并仅还原一致且无歧义值；本轮生成的 L-12 无虚构定位并计入加密快照，下一轮重算不覆盖旧轮。B/C 历史样本加首段特有代号与原件过期验证。源码候选 `facd6a7a741c5cd960d9edd4c5033077e5c13357`：十一处静态 AST/diff 检查0，未改前端或迁移文件。纠偏后未运行后端，已交调度仅复验10个失败及上述实际影响的相邻用例（包括共享 helper 的 M6/V2b/receipt/OCR、聚合/真实维度、差分、历史/规则切换及 L12），不得由旧186通过推断新候选全部通过。无推送/发布/生产/真实模型；状态仍进行中，未进入 B07。


**首次定向复验与普通追问补验**　候选 `91058605` 在同一授权独立本机环境，25个节点展开26项，26 PASS/0失败、同一既有 StarletteDeprecationWarning，2659.48s（44:19）、EXIT=0；原10失败均修复，A03原150虚构轮/600模拟请求不缩减，并验M6/V2b/receipt、OCR、维度并发纠错、差分、规则切换、历史来源/到期/Word/他人404、选材及L12。日志 SHA256 `9bf2e14d00c6e40aafd60de2c3c8c4c541a534badf1e4dd6d1468ead9224d416`。普通追问同版新增5项补验，3过2败、320.35s（5:20）、EXIT=1，日志 SHA256 `33e54f5f93ade5ce7f124ac165a2bb2bedeb7b7608d4ff00eb654b7b0611deda`。回复标记、跨复审代号、他人404通过；T15旧明文断言失败，另历史算式缺真实项标签/币种（即时133333.33 USD、历史133333.33），不能签B05。专属 pytest 容器均自动清理，原隔离树与主仓无变化。

**普通追问最小纠偏**　候选 `15e8c2fb`、`d476cc4b87176bd8fc4af5b88db54c970157a1b5`（用户批准三文件）。T15合法回执解密且断言裸列空/密文有值。仅从实际发出正文服务端行首位置与本轮授权文件相交捕获当次金额标签、币种、位置；发送前冻结，成功回应后按同一合法调用、任务及 owner 绑定至既有加密 restore_enc 的专用元键，和消息同事务，任务/调用锁沿清理顺序；不交给模型、不新增数据库列或明文字段。即时及历史复用该证据，过期/清理/旧无来源/非正文无标签保守 unknown_code，不借实时节点或猜币种；普通旧文本无代号、日期可作为历史上下文，但仍过网关复检。原本地摘要 fixture 补真实 F1-P1 授权 file_id，未删原断言；新增所选A与未选B同码异币种、已选未发位置的独立反例，及历史重算、旧缺公式证据、原件清理/偏移回归。3 Python文件静态检查0、无前端/迁移变化。交总调度仅复验两个原失败、新增来源测试、普通历史十条、回复/跨复审/owner与 calc 默认纯函数回归，不机械重复196/26。纠偏后未跑正式后端，仍进行中；未启动 B07。

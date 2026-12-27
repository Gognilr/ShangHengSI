# 商衡 SI · 长期生产整改研发计划

**2026-12-27 接续版**　[任务清单](TASKS.md) · [调度](KICKOFF.md) · [原审核](AUDIT.md) · [追溯](TRACE.md) · [决定](open_questions.md)

<a id="rules"></a>
## 〇、范围与执行规则

前 6 项保留既有回执，PRD-B04 按断点继续。余下 20 张卡合为 9 个串行任务，覆盖 39 组验收。每组沿用第一张卡的编号。全程 16 个交付单元，覆盖 27 个原分项、53 组原验收、34 个审核问题及 13 处文档差异。只在 `work/production-remediation-20261226` 工作，排除工具箱及 TB。

原审核基线 `cc44a99a2ad6f2c12b1357960d1e1aedc7a55d9f`，执行基线 `f34d549fc27d9ca1503d15f0320b90eee88d2b25`。接续时按 [PRD-00](reports/PRD-00.md) 核对后续变化。原审查的人日预算只在 [TRACE](TRACE.md) 按路线计算一次。

### 一组一次派发

按[任务表](TASKS.md)逐行串行。每组一个新的独立 Codex 会话，使用 GPT-6.3 Astra Medium，总调度与终审使用 GPT-6.3 Astra Ultra。记录会话标识、实际设置或核实限制。每组一行状态、一份主责编号回执，可有多个小步提交。专门交付的证据表和矩阵仍按原路径保存。

| 唯一派发入口 | 原分项 | 共用输入与交付顺序 | 验收组数 |
|---|---|---|---:|
| [PRD-B05](prompts/PRD-B05.md) | B05 → B06 | 同一会话先审 A，再加 B、C，穿插规则改版、歧义代号和日期偏移。先确定该轮材料，再冻结入队规则和逐请求映射，最后同看模拟实收、旧轮页面及 Word。 | 4 |
| [PRD-B07](prompts/PRD-B07.md) | B07 | 由独立会话核对普通审核、会话、标书、追问和仅本地五个入口，形成 privacy-evidence.md。核验实际拼装请求、拦截与历史回放，独立判断每个分母。 | 1 |
| [PRD-A01](prompts/PRD-A01.md) | A01 → A04 | 以同一候选和制品摘要串起本地 CI、签名预检、配置差异、业务健康与恢复。先核命令及失败返回，再在隔离 VM 用临时测试密钥演练。 | 4 |
| [PRD-A05](prompts/PRD-A05.md) | A05 → A06 | 先修复水印并核实独立工具的预览、重载和打印。以同一版独立包连同主站、镜像及桌面制品核对声明、依赖和分发依据。 | 3 |
| [PRD-C01](prompts/PRD-C01.md) | C01 → C02 → C03 → C04 | 用同一份长合同和附件建立分段分母，再做增量补审、引文定位和跨段核对，最后对同一批分组注入空白帧、并发抢额和中断恢复。 | 9 |
| [PRD-D01](prompts/PRD-D01.md) | D01 → D02 → D03 | 复用同一组招标文件、补遗、投标人和证照。先逐要求判定，再补查并核准严重项，最后重算证据，核对处置继承与历史、工作台及 Word 计数。 | 8 |
| [PRD-D04](prompts/PRD-D04.md) | D04 → D05 | 用同一批含 301 行以上、错序、独有项、缺价及同价异品的多家虚构报价，走标书横表和智能助手两个入口，逐行核对文件归属、可比口径、排名与导出。 | 3 |
| [PRD-U01](prompts/PRD-U01.md) | U01 → U02 → U03 | 同机先测长文、大表和 PDF，再联合处理本轮范围、实发记录、引文跳转与可读性。界面定稿后，按各组证据逐项核定 W01～W13。 | 6 |
| [PRD-Z](prompts/PRD-Z.md) | Z | 由全新的独立会话冻结候选，核对所有前置报告、34 个问题、53 组验收和 13 处文档差异，执行唯一一次整仓门禁并出具 release-decision.md。 | 1 |

原卡的“完成依赖”指所需的分项成果。组内先验证被依赖的结果，再进入后续步骤。跨组直接查主责回执中对应分项的证据。原卡的“开工与次序”只在本组内生效。共用数据和代码一次处理，逐项保留原来的修改边界、只读入口、必交产物、迁移条件、验收及停点。例如 U03 仍仅核说明，A05 的主站测试入口仍只读。各分项单独批准的持久化需求按实际 head 串行处理，验收同一个最终迁移链。

<a id="handoff"></a>
### B04 断点与三项遗留

2026-12-27 核对的 HEAD 为 `60bf75ac5456d0fce0164c957cec121536d43815`。保留导出模块 bid_docx.py、report_docx.py，对应两份报告测试，以及 ConfirmWorkbench.vue、BidStatus.vue 六处工作区改动。另有项目规范与说明文件在途，提交时按路径隔离。

- 盘点复验在 Docker Python 3.12.15、pytest 9.1.1、PostgreSQL 16.15、pgvector 0.8.7 上运行。按 `test_prd_b04_*` 选中的区域、混合七图、标书导出、普通导出四例通过，A03 四身份与异常日志两例通过。合并命令 6 通过、3 失败，退出码 1。原始记录含六个文件 SHA-256，见本机临时目录 `si-prd-inventory-959acf7223f642a9a1d004902b74fc77/focused.txt`。核对候选、输入与环境后引用逐例结果。仅有缓存或构建产物时补缺失的证据。
- B04 需核标书延后 OCR 实际落库、确认页和原件定位、PDF 与 Excel 边界、模拟出站、构建与浏览器结果。已有依据的部分直接引用。按两条验收交付，附标书规范十条自查。

| 已复现失败 | 处理位置 | 复验边界 |
|---|---|---|
| `test_runs_api.py::test_leaks_in_party_description_listed_and_keepable` | B05 核对原输入与 OUT 的来源和接口返回，涉及 B03 实现则交回 B03 范围，B07 核验结论 | 保留单点授权，无法定位时验证拦截及提示，禁止改成全局放行 |
| `test_auth.py::test_create_admin_command` | A02 原范围核准显式授予的权限集，A01 引用处置结论 | 核对 invoice_audit_view 的权限预期，保留默认授权约束 |
| `test_worker.py::test_default_worker_thread_groups` | C01 的 C04 分项核对独立发票线程与 OCR 线程 | 复验受影响的线程与执行恢复场景 |

同一输入的失败记录可作改前反例。待修项按实际责任范围处理，修后必须用原输入验证。总调度核对遗留，未处理的失败在交接和 Z 逐项保留。合并任务没有扩大任何分项的改写权限。

<a id="reuse"></a>
### 合并验证与证据复用

1. 开始时按原编号与验收序号对照前序证据。记录候选 SHA、工作区差异摘要、镜像与依赖、虚构样本、入口、断言及结果。已有同候选、同环境、同输入且未受改动影响的通过项直接引用。不同提交先按实际差异确认所用实现和输入一致。仅文档、报告或状态变化不触发业务重跑。
2. 同一组用一批虚构输入留改前对照。改后只验证受影响的原反例和必要相邻路径。小步已有有效结果纳入回执。对剩余验证按用例去重，同一文件多个分项共用时一次收集、一次运行，用同一证据号关联全部对应结论。已选整文件时去掉重复的单例。仅参数不同且代表独立场景时保留各自断言。
3. 前端按同一份定稿产物集中构建，复用浏览器会话，保持各情形数据隔离。主题、窗口、操作路径和结果分别记录。迁移新装、存量升级与恢复分开判定。不同交付物、不同入口或不同验收条件各留证据。
4. 跨组先引用同条件通过项。依赖、实现、迁移、契约、输入或环境变化，出现新失败、证据缺口或需要独立验收时，只补实际受影响或缺失的场景，写明原因。B07 独立核对模拟实收，后续修改影响发送时只回放对应场景。Z 在冻结候选上执行一次整仓门禁，终审复用有效门禁证据。
5. 用例失败、跳过或证据不足须单列。禁止削弱断言、用模拟替代现场、对混合失败命令报通过。每份回执使用[共用证据格式](reports/README.md)。

20 个原分项的“验证入口”共列 101 次测试文件，按组去重后 78 次，涉及 60 个不同文件。下表列出跨组共用的 17 个文件。箭头表示证据传递方向，后续组只补有变化或尚未验证的部分。数字只统计列明入口，另有按需迁移、专项演练与 Z 门禁。

| 经手任务 | 共用测试文件 | 后续核对范围 |
|---|---|---|
| B05 → U01 | `test_session_review.py` | 本轮发送记录展示或会话读取发生变化 |
| B05 → C01 | `test_review_job.py`、`test_checks_service.py`、`test_review_validate.py`、`test_report_docx.py`、`test_review_prompt.py` | 分段、增量、引用、规则或报告语义变化 |
| B05 → C01 → U01 | `test_runs_api.py` | 按轮接口、权限或展示字段变化 |
| B05 → B07 | `test_redaction_golden.py`、`test_a03_outbound.py` | 核对独立模拟实收，已有相同 golden 情形直接引用 |
| B07 → C01 | `test_gateway_stream.py` | 流式帧、重试、配额与中断恢复影响实收 |
| B07 → D01 | `test_bid_original_access.py` | 标书来源、原件授权、缓存或导出入口变化 |
| C01 → U01 | `review-result-filters-browser.cjs`、`review-session-reads-browser.cjs` | 视图切换、定位、筛选、缺口回看变化 |
| D01 → D04 | `test_bid_checks.py`、`test_bid_report.py`、`bid-review-workspace.cjs`、`test_assistant_sessions.py` | 报价、行对齐、不可比项、比价归属或导出变化 |

### 每组执行契约

1. **先核授权。** 实施前完整阅读仓库根 `AGENTS.md` 及其指定的工程规范（当前为 `docs/ENGINEERING.md`，若检出版本仍有 `CLAUDE.md` 也须完整阅读），再读第〇节、当前卡、报告所列问题、对应设计与规格、待决事项、直接前置报告、当前差异和近期 git log。先查批准的分支与 SHA。旧阶段的分支名不得自动复用，未经指定不在 main 开发。任务卡和提示词本身不构成开工、联网、提交或发布授权。
2. **一次只承担一张卡。** 本批按[总调度接续提示词](KICKOFF.md)严格串行，每完成一张再新建一个独立执行任务。卡内能提前做的步骤仅指当前卡，不提前派发下一卡。所需前置结果须确实存在并可复用，具体步骤按卡内依赖判断。仅核对通过且适用的交付才可作为输入。仅现场或远端证据待补时，须由负责人界定哪些下游可使用工程结果，保留外部停点。串行安排以任务表为准。组内受阻先做独立且已授权的部分。当前组未交付时禁止开下一组。
3. **文件边界。** 所列路径相对仓库根。“拟新增”只在实施时创建。每组另允许更新本提案 `TASKS.md` 对应行、`open_questions.md` 本卡条目和 `reports/PRD-编号.md` 一页回执。专门交付文档已单列。验证入口均可只读，按卡内要求限制可改测试。如果需要其他路径、接口、权限或新增页面，先写明原因与最小范围并停下。保护无关在途改动。不得自行更改 `docs/ENGINEERING.md`、`CLAUDE.md`、`AGENTS.md`、`docs/SPEC.md` 和设计文档。
4. **先证实再动手。** 在同输入上验证改前行为，修复后用原输入和最近相邻路径复验。已有实现满足时保留复验依据，不重复开发。测试只选代表性样本，不加源码扫描、样式、脚本、容器或迁移降级测试。识别类仅用 golden 标注，还原和复检搭配 `test_a03_outbound.py`。不得削弱断言。既有预期若经批准改变，报告说明原值、新值和理由。
5. **业务边界。** 原件保持只读、加密及所有者授权，管理员亦不得代读他人任务。所有对外模型请求经过现有统一网关和复检，`local_only` 禁止发送。法律更新另走既有同步路径。无新增外联、本地大模型、队列中间件和常驻服务。保留获准的离线翻译模型和隔离。财务采用 Decimal、ROUND_HALF_UP。先核 Alembic 当前 head，迁移按分项串行分配版本号，不重写旧迁移。
6. **隔离验证。** 只用虚构材料和模拟模型。不得接触实际 OA、生产、业务密钥、真实标书或线上任务。真实模型、下载、远端运行、签发、迁移现场和实机试验各需对应授权。日志、报告和截图不得带入原文、账号凭据、金额、真实身份或内部地址。隔离 VM 演练不得对生产执行覆盖恢复。
7. **前端。** 先全文读 `docs/design/frontend.md`，遵守澄明二版“衡线”规范和现有信息架构。涉及标书结果先读 `docs/v34/design/bid-frontend-spec.md`，偏离须事前确认，回执附“十条已自查”。保持现有菜单和导航。Node 24 执行前端构建，实际浏览器核对相应状态，模拟与真实 WebView2 结论分开。
8. **证据和交接。** 记录批准范围、候选 SHA、环境、改前反例、命令、读取到的退出码、验收逐项实测、未测原因、剩余风险、决策和下一可执行卡。模板见[回执说明](reports/README.md)。状态按“进行中（日期，执行者，卡点）”或“已完成（日期，执行者，报告链接）”填写。只有获准提交时，按可运行小步用具体路径逐个暂存，提交说明以卡号开头，英语或日语写清变更。不自动推送、合并、打标签、部署或签发。

### 验证环境与命令

PowerShell 5.1 逐条执行。后端运行、迁移和测试只在 Docker Python 3.12 中，按当前工程规范配置 `aireview-backend-test`、`aireview-test` 网络和来自带 pgvector 的 `aireview-db` 镜像的 `aireview-test-db`。先确认环境已有且获准使用，缺失时按项目规则处理。下例只示范聚焦命令，具体测试文件见每张卡的提示词。

```powershell
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q tests/test_review_validate.py
$LASTEXITCODE
```

就地记录命令和退出码，回读后再报结论。整仓命令见 [Z 提示词](prompts/PRD-Z.md)。

### 原分项实施与验收

以下按原编号检索。分项中的“本卡”指当前分项的局部范围，验证入口供按影响选择。统一由主责会话执行和回写。

## 一、00 · 固定基线

<a id="prd-00"></a>
### PRD-00　固定候选、整改范围和验证基线

[已交付回执](reports/PRD-00.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[全局](AUDIT.md#audit-a) · [R01](TRACE.md#r01)
- **完成依赖**　无
- **决策与停点**　[Q01 候选、分支和签收人](open_questions.md#q01)
- **开工与次序**　只核对获准的候选，若分支、验收人或环境缺失，保留差异表并标为受阻。
- **集中处理**　在同一份基线表中记录审查 SHA、执行 SHA、差异、隔离条件、责任人和可复用证据。仅登记已获准的资源对照，无数据写未测。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/baseline.md`。
- **验证方式**　按本卡场景核对证据或隔离演练，不新增自动化套件。

#### 实施

1. 只记录批准的分支与 SHA、工作区差异、环境版本、依赖、负责人、数据与外联边界、可用回滚副本、六域验证矩阵。复核 34 条中受基线差异影响的每一项。

#### 验收

1. 基线表列出两个完整 SHA、变动文件、34 条判定及依据，定义可复用证据和失效条件。分支、验收人或可用隔离环境缺失时明示受阻，不开实现卡。

## 二、A 组 · 权限、留存与交付

<a id="prd-a01"></a>
### PRD-A01　补齐主线和 PR 的可核验 CI

[归入 PRD-A01 · 执行提示词](prompts/PRD-A01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-13](AUDIT.md#p1-13) · [R02](TRACE.md#r02)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q02 远端检查与仓库设置](open_questions.md#q02)
- **开工与次序**　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。
- **集中处理**　沿现有专项工作流核对实际触发事件，先核本地命令，再分开收集 PR、默认分支与分支保护的真实证据。远端未授权时停在本地结论。

#### 修改范围和验证入口

- **文件**　拟新增 `.github/workflows/product-checks.yml`、拟新增 `docs/proposals/audit-20261226/ci-matrix.md`。
- **验证方式**　按本卡场景核对证据或隔离演练，不新增自动化套件。

#### 实施

1. 保留现有 oneclick-isolated 用途。为实际默认分支和 PR 配置只读最小权限检查，覆盖前端构建、后端代表性业务测试、迁移及隐私样本。用可重现的 Python 3.12、pgvector 和 Node 环境，不用生产凭据。记录路径过滤、跳过语义及所需保护项。

#### 验收

1. 隔离环境先核工作流、命令和故障返回码。获授权后提供PR 的头部提交和默认分支实际提交各自对应的 SHA、真实运行链接及必需检查列表，说明合并后的 SHA 差异，失败样例确实阻断。无远端授权标为待远端核验，不制造提交。

<a id="prd-a02"></a>
### PRD-A02　闭合账号找回和历史原件授权

[已交付回执](reports/PRD-A02.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-12](AUDIT.md#p1-12) · [R03](TRACE.md#r03)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q03 账号恢复与材料授权](open_questions.md#q03)
- **开工与次序**　业务与安全负责人确认恢复矩阵后才允许进入实现。
- **集中处理**　先交一张找回权限矩阵。Q03 未签认时停在矩阵，不实施登录路径。签认后按同一矩阵一次修改管理端、本人入口、会话和设备撤销，并复验历史原件权限。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/recovery-policy.md`、`backend/app/admin/users.py`、`backend/app/auth/router.py`、`backend/app/auth/service.py`、`backend/app/auth/schemas.py`、`backend/app/security/sessions.py`、`backend/app/security/deps.py`、`backend/app/audit/service.py`、`frontend/src/api/admin.ts`、`frontend/src/api/auth.ts`、`frontend/src/views/settings/Users.vue`、`frontend/src/components/ChangePasswordDialog.vue`、`frontend/src/views/Login.vue`。
- **验证入口**　`backend/tests/test_admin_users.py`、`backend/tests/test_auth.py`、`backend/tests/test_admin_roles.py`、`backend/tests/test_bid_original_access.py`、`frontend/tests/account-organization-browser.cjs`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 列出本人、账号管理员、审批人、系统管理员对旧会话、设备、历史原件和派生文件的权限表。优先采用可独立核验本人的已有渠道，缺失时只允许冻结并转线下核验。明确恢复凭据的签发、时限、撤销、通知及审计。
2. 由后端执行身份确认、授权隔离、过期与一次性状态。旧接口停止接受管理员代设的可用登录密码，撤销旧会话及设备凭据，审计不落凭据。无可用渠道采用已批准的冻结流程。

#### 验收

1. 矩阵覆盖本人正常改密、他人发起、同人自批、重复申请、超时、无核验渠道、重新启用与离职。各情形均有服务端决定和历史材料可见性，业务与安全负责人确认方案后才能实施。
2. 用虚构甲乙账号与独立管理员验证。管理员不能单方取得甲的原件、预览、下载或导出，乙跨用户仍返回 404。正常本人恢复成功，旧会话、超时或已用凭据均失效，审计可追踪且无明文。

<a id="prd-a03"></a>
### PRD-A03　统一外发审计、正文留存和异常日志

[已交付回执](reports/PRD-A03.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-05](AUDIT.md#p1-05)、[P2-03](AUDIT.md#p2-03) · [R03](TRACE.md#r03)、[R10](TRACE.md#r10)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q04 回执正文、期限和密钥](open_questions.md#q04)、[Q05 升级信任、配置与恢复目标](open_questions.md#q05)
- **开工与次序**　权限、日志可分别查证。迁移前完成访问限制，并取得留存和恢复授权。
- **集中处理**　用同一批正常、拒发、上游异常和流中断记录追到管理端、本人回执、数据库与容器日志。先收紧访问，再按获批期限处理存量，最后以同一组标记检查清理、恢复和错误路径。Q04 或 Q05 未决时不碰存量和密钥。

#### 修改范围和验证入口

- **文件**　`backend/app/admin/data.py`、`backend/app/security/permissions.py`、`backend/app/review/service.py`、`backend/app/bid/results.py`、`backend/app/audit/service.py`、`frontend/src/api/admin.ts`、`frontend/src/views/settings/Data.vue`、`backend/app/llm/gateway.py`、`backend/app/review/job.py`、`backend/app/backup/retention.py`、`backend/app/security/rotate.py`、`backend/app/security/crypto.py`、`backend/app/backup/restore.py`、`backend/app/admin/settings_store.py`、`backend/app/main.py`、`backend/app/security/errors.py`、`backend/app/worker.py`、`backend/app/tasks/pipeline.py`、`backend/app/assistant/job.py`、`backend/app/bid/model.py`、`backend/app/db/session.py`、`backend/app/config.py`、`deploy/docker-compose.yml`。
- **验证入口**　`backend/tests/test_admin_data.py`、`backend/tests/test_admin_roles.py`、`backend/tests/test_runs_api.py`、`backend/tests/test_bid_original_access.py`、`backend/tests/test_gateway.py`、`backend/tests/test_gateway_stream.py`、`backend/tests/test_retention.py`、`backend/tests/test_rotate_key.py`、`backend/tests/test_backup_restore.py`、`backend/tests/test_log_safety.py`、`backend/tests/test_worker.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 逐项核对列表、详情、错误、原件与按轮回执的响应字段。移除常规审计接口的请求、响应、自由文本异常和可复原片段，保留状态、时间、字符计数与关联号。例外查阅需另经批准。
2. 按批准期限最小化留存。用既有加密设施保护需保留的请求、响应，去除非必要错误正文。分批迁移遗留明文，校验后再清旧字段，协调独立审计事务、计数、密钥轮换及备份还原。
3. 先用虚构标记检查服务器日志、SQLAlchemy 参数、数据库异常与嵌套堆栈。不虚构已发生泄露。逐层核对解析异常、输入校验、数据库异常、网关超时或异常响应、流中断、worker 失败。使用允许字段清单，限制堆栈和嵌套异常输出。独立检查日志、任务失败原因、审计和客户端四处。

#### 验收

1. 以本人、另一用户、仅审计、管理员四种身份核对成功、失败、拦截、已清理记录。非所有者不能取正文或错误片段，元数据不泄露，本人可查保留期内对应轮次，访问事件有据可查。
2. 在隔离库回放新旧、成功、失败、流式、撤销和到期记录。裸字段及错误中无虚构标记，合法解密回执一致，清理后不可读。中断重试、轮换及从备份恢复后重跑过期策略均有证据，不依赖回退到明文。
3. 四类失败中布置不同虚构标记，逐一检查上述四处及容器输出。原文、文件名、映射、密钥与上游回显零命中，均可用关联号定位失败阶段。若发现新落点在范围外，列明路径后停。

<a id="prd-a04"></a>
### PRD-A04　统一升级预检、配置保护和业务恢复

[归入 PRD-A01 · 执行提示词](prompts/PRD-A01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-14](AUDIT.md#p1-14)、[P2-15](AUDIT.md#p2-15) · [R04](TRACE.md#r04)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q05 升级信任、配置与恢复目标](open_questions.md#q05)
- **开工与次序**　签名预检和配置保护可先分别核对。两项通过后才做可用性与恢复联验。
- **集中处理**　按同一升级包走管理入口、宿主执行器及升级脚本。先分别验证签名和配置预检，再用同一虚拟机基线走升级、业务探针和恢复。快照人工确认、默认业务备份和签名核验分开留证。

#### 修改范围和验证入口

- **文件**　`backend/app/ops/server_upgrade.py`、`backend/app/ops/release_package.py`、`backend/app/ops/router.py`、`deploy/ops-agent/server_upgrade_runner.py`、`deploy/ops-agent/upgrade_agent.py`、`deploy/scripts/sign_server_release.py`、`frontend/src/components/ops/ServerUpgrade.vue`、`frontend/src/api/ops.ts`、`deploy/scripts/upgrade.sh`、`deploy/scripts/build_release.sh`、`deploy/scripts/lib.sh`、`deploy/Caddyfile`、`deploy/caddy/start.sh`、`docs/ops/运维说明.md`、`deploy/scripts/restore.sh`、`backend/app/ops/service.py`。
- **验证入口**　`backend/tests/test_server_upgrade.py`、`backend/tests/test_release_package.py`、`backend/tests/test_ops_upgrade.py`、`frontend/tests/ops-release-job-browser.cjs`、`backend/tests/test_backup_restore.py`、`backend/tests/test_ops.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　只在隔离 VM 用临时测试密钥和虚构配置演练，禁止动真实服务、正式密钥和生产库。

#### 实施

1. 沿页面实际触发路径核对两套升级入口。复用已签名发布清单与离线公钥，在执行前再次验证签名、对象摘要、版本、架构和增量基线。停用不符合约束的旧入口。密钥和真实签发均由负责人控制。 正式脚本与 SSH 手动入口采用同一校验和必需备份或快照策略，任一缺失在迁移前停止。 区分应用备份和运维人员确认的快照，注明无法由程序验证的部分。
2. 区分发行模板、托管配置与现场定制。预检差异并先备份，已知模板按规则升级，未知改动生成候选与差异并停在切换前。使文档、实际路径和回滚动作一致。
3. 升级前核对备份、镜像、磁盘、密钥、迁移链与配置快照。升级后验证数据库版本、后端、worker 消费、文件解密及离线虚构任务。异常时停止确认成功，按迁移可逆性分流到镜像回切或备份恢复。 只读复用现有 hosted_upgrade_vm.py 演练入口，不自动覆库。

#### 验收

1. 隔离 VM 使用临时测试信任根。合法全量和增量各通过一次。缺签、非信任签名、包不一致、基线不符时执行器均在写入前停止，任务有原因和审计记录。只有 SHA 相同也不能放行。
2. 在隔离 VM 走原始模板、已定制、配置校验失败、回退四条路径。保留域名与证书引用，冲突时当前站点仍可用，备份能恢复原文件及权限。记录前后摘要，不放现场配置。
3. 同版本 VM 留下正常升级、端口通但 worker 不消费、迁移后恢复三组结果。失败绝不显示成功，恢复后旧任务可读、新任务可处理，记录实际耗时、丢失窗口与批准目标的差距。 补测应用异常、转换失败和迁移中断。恢复后核对原件、映射、权限、报告和再次备份。

<a id="prd-a05"></a>
### PRD-A05　修复独立发票工具水印渲染

[归入 PRD-A05 · 执行提示词](prompts/PRD-A05.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-13](AUDIT.md#p2-13) · [R05](TRACE.md#r05)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　无新增业务决定，仍须核对执行授权
- **开工与次序**　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。
- **集中处理**　以独立打印包为交付单元，主站只作对照。单独记录独立预览、重绘与打印的证据，不随主站开发扩大范围。

#### 修改范围和验证入口

- **文件**　`fapiao-print-master/src/app.js`、`fapiao-print-master/src/layout.js`、`fapiao-print-master/scripts/test-regressions.js`。
- **验证入口**　`frontend/tests/invoice-print-browser.cjs`。入口只读。
- **专项要求**　核对独立工具 package.json 和 scripts/test-regressions.js，分别记录独立包与主站结果。

#### 实施

1. 让预览、重载与打印使用文本节点或画布文字。清点自定义水印、历史选项与布局重绘，保留位置、方向、换行和透明度。

#### 验收

1. 含尖括号、引号、连接符和多行的虚构文字按字面显示，不产生额外文档节点。执行独立工具既有回归及主站打印抽查，分别记录预览、打印件与已发行客户端的验证状态。

<a id="prd-a06"></a>
### PRD-A06　核准制品许可并校正随包声明

[归入 PRD-A05 · 执行提示词](prompts/PRD-A05.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-15](AUDIT.md#p1-15) · [R05](TRACE.md#r05)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q06 双授权与依赖交付](open_questions.md#q06)
- **开工与次序**　先核声明和交付范围，再对实际制品签收。许可待核时不放行对应制品。
- **集中处理**　以同一组离线包、镜像和客户端清单交叉核对依赖、权利来源和用户实际看到的说明。先形成证据，获权利人确认后再定文案，按制品分别给出交付结论。

#### 修改范围和验证入口

- **文件**　`frontend/src/components/AboutDialog.vue`、`frontend/public/licenses/THIRD-PARTY.txt`、`deploy/scripts/build_release.sh`、拟新增 `docs/proposals/audit-20261226/distribution-matrix.md`、`deploy/licenses/models/README.md`。
- **验证方式**　按本卡场景核对证据或隔离演练，不新增自动化套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 逐条比对根目录授权文件、三语 README、关于页、静态声明、打包清单和可访问源码渠道。处理旧 FSL 表述，区分项目许可证、商标、商业授权与组件许可证。不得自行修改授权条款。
2. 按实际镜像与包枚举版本、来源、哈希、链接或独立进程关系、许可文本、源码交付、模型权重、字体、PDFium、FFmpeg、SumatraPDF 和贡献者授权。分别登记使用场景与未覆盖的再授权权利。 逐一核对 ECharts、LibreOffice、PDF.js 及实际 FFmpeg 构建的许可证与随包声明。

#### 验收

1. 核对构建后页面和离线包解压内容。项目名称、适用许可、源码入口、商标和第三方例外在各载体一致，历史版本原有许可未被追溯改写。无正式口径则留待权利人确认。
2. 抽查实际二进制与清单可互证，每件有权利人或法务结论、通知与源码取得方式。任一义务不明则标记受影响发行物停止分发或剔除组件后重验，单独保留内网试验结论。

## 三、B 组 · 脱敏、选材与回放

<a id="prd-b01"></a>
### PRD-B01　统一虚构样本、改前基线和评测口径

[已交付回执](reports/PRD-B01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-14](AUDIT.md#p2-14) · [R10](TRACE.md#r10)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q07 样本与风险阈值](open_questions.md#q07)
- **开工与次序**　冻结并签认样本和分母后，允许 B02～B05 先使用该部分证据。评分未验不得把 B01 标为完成。
- **集中处理**　先冻结虚构金标、分母和原评分结果，再用同一输入校正匹配与评分。保留原始结果供后续复算。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/quality-baseline.md`、拟新增 `backend/tests/fixtures/eval_fidelity/audit_cases.yaml`、`backend/tools/fidelity_metrics.py`、`backend/tools/eval_review.py`、`backend/tools/eval_leak.py`、`backend/tools/eval_precision.py`、`backend/tools/README.md`。
- **验证入口**　`backend/tests/test_redaction_golden.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_eval_review.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。
- **专项要求**　离线评测按 backend/tools/README.md 要求使用独立评测库和模拟端点，不得指向联调库或生产。评分工具只读金标，不能用预测改答案。

#### 实施

1. 选择少量中英文虚构合同、分层表格、扫描页、招标补遗和多家报价。逐例标明应遮盖实体与位置、允许保留项、预期映射、应审范围、引文和严重度。固定模型替身、环境、样本摘要和漏检、误报、错还原各自分母。
2. 每个预测最多匹配一项金标，区分 ok、na、未答和位置不符。输出按类别的分子分母、精确率与召回率、错还原、严重误报、未覆盖、重复稳定性和人工核查耗时，保留旧指标用于可比性说明。

#### 验收

1. 对照一份有意留空的 OCR 页和一组相同关键词不同位置的引文，能分别标成未覆盖、错定位。每类记录样本数、真实运行与模拟范围，无法执行的模型项不计通过。
2. 同关键词错位置、一条匹配两项、ok 与 na 互换、金额单位错和漏一页都导致相应分项下降。无分母和未跑的 OCR、NER、真实模型分别标出，不能算满分。复算改前标注与改后结果。

<a id="prd-b02"></a>
### PRD-B02　一次核对数字账号与编号文字出站

[已交付回执](reports/PRD-B02.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-01](AUDIT.md#p1-01)、[P1-02](AUDIT.md#p1-02) · [R06](TRACE.md#r06)
- **完成依赖**　[PRD-B01](#prd-b01)
- **决策与停点**　[Q07 样本与风险阈值](open_questions.md#q07)
- **开工与次序**　需 B01 已签认的样本与分母，评分实现可随后补齐。
- **集中处理**　从正文数字和编号自由文字两处进入同一识别、拼接及发送链路。共用一组含表格、编号和普通数量的虚构样本，复检最终请求并回看原位置。

#### 修改范围和验证入口

- **文件**　`backend/app/redaction/engine.py`、`backend/app/redaction/suspects.py`、`backend/app/redaction/detect.py`、`backend/app/redaction/tables.py`、`backend/app/redaction/recheck.py`、`backend/app/parsing/docx.py`、`backend/app/tasks/pipeline.py`、`backend/app/redaction/outbound.py`、`backend/app/review/prompt.py`。
- **验证入口**　`backend/tests/test_redaction_golden.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_suspects.py`、`backend/tests/test_detect_bare_amounts.py`、`backend/tests/test_parse_docx.py`、`backend/tests/test_review_prompt.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

#### 实施

1. 覆盖字段与值分离、跨页表头、合并单元格、独立长数字、OCR 空格和大写金额。结合来源、列义和上下文区分账号、价格、普通数量与规格，不能判明时转人工确认。
2. 把安全的结构编号和可变文字分离。自由文字与正文同样识别、映射并接受完整请求复检。检查单独的编号字段落盘及预览回放，避免重复拼接。对存量未保护字段采用安全回退。

#### 验收

1. 在 DOCX、XLSX、扫描 PDF 逐一核对标记位置、确认页、最终完整模拟请求和还原。未经批准的高风险串零出站，正常数量和规格对照不误遮，金额不能参与错误的账号替换。
2. 常规“第一条”和多级 1.2.3 保持可读。夹带虚构公司、项目名的自定义编号在预览、模拟请求、外发记录和非必要明文字段均无未授权原值，本人能定位原始编号。

<a id="prd-b03"></a>
### PRD-B03　统一保留词审批和局部放行范围

[已交付回执](reports/PRD-B03.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-03](AUDIT.md#p1-03)、[P1-04](AUDIT.md#p1-04) · [R07](TRACE.md#r07)
- **完成依赖**　[PRD-B01](#prd-b01)
- **决策与停点**　[Q08 保留词和局部授权](open_questions.md#q08)
- **开工与次序**　需 B01 已签认的样本与分母，评分实现可随后补齐。
- **集中处理**　沿个人保留、共享审批、单次例外三种操作核对授权来源和有效期。统一执行优先级，跨用户审批与同值跨位置仍分别验证。不得将局部确认写成共享许可。

#### 修改范围和验证入口

- **文件**　`backend/app/redaction/keep_terms.py`、`backend/app/redaction/engine.py`、`backend/app/admin/redaction.py`、`frontend/src/components/settings/KeepTerms.vue`、`frontend/src/api/admin.ts`、`backend/app/redaction/leaks.py`、`backend/app/redaction/recheck.py`、`backend/app/redaction/outbound.py`、`backend/app/redaction/router.py`、`backend/app/llm/gateway.py`、`frontend/src/components/LeakPanel.vue`、`frontend/src/api/redaction.ts`。
- **验证入口**　`backend/tests/test_keep_terms.py`、`backend/tests/test_admin_redaction.py`、`backend/tests/test_redaction_golden.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_recheck.py`、`backend/tests/test_redaction_api.py`、`backend/tests/test_review_dispatch_gate.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 两个用户重复保留只能产生待审候选。移除未审批共享命中对默认识别的影响，梳理旧候选和缓存，撤销后及时失效。敏感词和强规则优先，审批不得展示其他用户原文。
2. 绑定材料版本、文件、节点、字符范围、内容指纹与本次发送授权。确认页复检和实际发送共用相同判断，无法对齐的片段保持拦截。旧的无位置许可不得等效成全局白名单。

#### 验收

1. 甲乙各保留同一虚构项目简称，丙仍遮盖。批准后仅在约定边界生效，撤销后新任务恢复遮盖。强规则同名仍受保护，前端状态和最终请求一致。
2. 同值两处及跨文件重复，确认第一处仍拦第二处。修改文档、重新分段、切换轮次后旧许可不得扩散，未通过时模拟发送次数为零。验证合法同轮重试与只检查模式。

<a id="prd-b04"></a>
### PRD-B04　让图片区域、OCR 计数和覆盖说明一致

[归入 PRD-B04 · 执行提示词](prompts/PRD-B04.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-02](AUDIT.md#p2-02) · [R09](TRACE.md#r09)
- **完成依赖**　[PRD-B01](#prd-b01)
- **决策与停点**　[Q07 样本与风险阈值](open_questions.md#q07)
- **开工与次序**　需 B01 已签认的样本与分母。先确认区域，再按区域核对识别数。
- **集中处理**　从同一份混合文档逐图建立来源、归属和状态，普通审核与标书复用同一口径。沿解析、确认、最终请求到导出逐项对照，分别验收区域边界与识别成功数。

#### 修改范围和验证入口

- **文件**　`backend/app/parsing/docx.py`、`backend/app/parsing/docx_images.py`、`backend/app/parsing/image.py`、`backend/app/parsing/model.py`、`backend/app/tasks/pipeline.py`、`backend/app/bid/pipeline.py`、`backend/app/redaction/outbound.py`、`backend/app/tasks/schemas.py`、`backend/app/export/report_docx.py`、`backend/app/export/bid_docx.py`、`frontend/src/components/ConfirmWorkbench.vue`、`frontend/src/components/bid/BidStatus.vue`、`frontend/src/api/tasks.ts`。
- **验证入口**　`backend/tests/test_parse_docx.py`、`backend/tests/test_parse_pdf_layout.py`、`backend/tests/test_parse_xlsx.py`、`backend/tests/test_image_ocr.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_redaction_golden.py`、`backend/tests/test_ocr_structure_gate.py`、`backend/tests/test_bid_report.py`、`backend/tests/test_report_docx.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

#### 实施

1. 沿嵌套表格、合并单元格与浮动图片传递区域、页和节点信息。按照现行规则处理未识别来源，保留本地原件回看。抽验 PDF 重复页眉、Excel 隐藏行与嵌套表格，不把图片或签章本身发往模型。
2. 按图统计识别有效文字、无字、失败、尺寸跳过、预算耗尽和区域排除，定义去重及分类优先级。把未覆盖位置提交确认页和报告，印章识别不作签章有效性结论。

#### 验收

1. 同一虚构串在正文、文本框、页眉页脚和两层表格中可分别定位，排除区域的 OCR 文字未进入请求，合格正文只出现一次。PDF 和 Excel 的未覆盖区域如实列出，不擅改其业务规则。
2. 一份混合样本涵盖证照、印章、损坏图、空白图、页眉、文本框及超限图。各互斥状态之和等于发现数，成功数只含有效文字。普通任务与标书提示、原件定位、导出一致。

<a id="prd-b05"></a>
### PRD-B05　让所选文件约束检索、校验和历史报告

[归入 PRD-B05 · 执行提示词](prompts/PRD-B05.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-06](AUDIT.md#p1-06) · [R08](TRACE.md#r08)
- **完成依赖**　[PRD-B01](#prd-b01)
- **决策与停点**　[Q09 轮次、来源和历史回放](open_questions.md#q09)、[Q04 回执正文、期限和密钥](open_questions.md#q04)
- **开工与次序**　需 B01 已签认的样本与分母。文件集合验证后即可供依赖选材的步骤复用。
- **集中处理**　先固定轮次可用的文件集合，统一约束范本、法条、正文、引文和跨文件校验，再冻结该轮检查与导出依据。复用 A、B、C 逐次追加的会话覆盖当前轮和旧轮。

#### 修改范围和验证入口

- **文件**　`backend/app/review/service.py`、`backend/app/review/job.py`、`backend/app/review/prompt.py`、`backend/app/review/validate.py`、`backend/app/redaction/engine.py`、`backend/app/standards/service.py`、`backend/app/standards/compare.py`、`backend/app/laws/retrieve.py`、`backend/app/checks/service.py`、`backend/app/review/coverage.py`、`backend/app/checks/router.py`、`backend/app/export/report_docx.py`、`backend/app/export/router.py`、`frontend/src/api/localFindings.ts`、`frontend/src/components/result/LocalCheckList.vue`。
- **验证入口**　`backend/tests/test_session_review.py`、`backend/tests/test_review_job.py`、`backend/tests/test_standards_compare.py`、`backend/tests/test_law_refs.py`、`backend/tests/test_checks_service.py`、`backend/tests/test_review_validate.py`、`backend/tests/test_local_findings_api.py`、`backend/tests/test_report_docx.py`、`backend/tests/test_report_api.py`、`backend/tests/test_runs_api.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 由服务端从该轮有效文件和材料版本建立范围，传给正文、范本候选、法律检索、本地检查、引用与覆盖统计。区分未指定、明确空集、已删或失权文件。范围缺失时先停止。 跨文件检查须验证全部来源，不仅核对主归属。
2. 持久化轮次对应的材料清单、版本和本地检查依据，页面与导出共用同一授权读取路径。对无可信范围的老记录标为无法回溯，禁止默认展示最新结果。

#### 验收

1. 在 A、B 放入同句和独有标记。单段、多段、范本、法规和补审均不含 B 的正文、前缀或位置，来自 B 的引文不能核实。空集及失效范围无调用，显式 A+B 可用两份。
2. 先仅审 A，再追加 B、C、多次重算并重开旧轮。旧页面和 Word 中的文件、问题、数值、引用及总数保持一致，删除或过期按政策显示不可用。另一用户无读取权限。

<a id="prd-b06"></a>
### PRD-B06　冻结排队规则与实际请求的还原依据

[归入 PRD-B05 · 执行提示词](prompts/PRD-B05.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-05](AUDIT.md#p2-05)、[P2-01](AUDIT.md#p2-01) · [R13](TRACE.md#r13)、[R08](TRACE.md#r08)
- **完成依赖**　[PRD-A03](#prd-a03)、[PRD-B05](#prd-b05)
- **决策与停点**　[Q09 轮次、来源和历史回放](open_questions.md#q09)、[Q04 回执正文、期限和密钥](open_questions.md#q04)
- **开工与次序**　00 后可先做排队版本。请求映射依赖 A03 的回执读写和 B05 的选材结果。
- **集中处理**　明确两个时间点。入队时固定审核规则与模板，实际发送时固定每个请求的映射和日期。共用一次版本切换与后加材料回放，分别验证旧规则、未知代号、日期及回执，禁止让新映射倒灌。

#### 修改范围和验证入口

- **文件**　`backend/app/review/service.py`、`backend/app/review/job.py`、`backend/app/review/requirements.py`、`backend/app/review/prompt.py`、`backend/app/admin/requirements.py`、`backend/app/export/report_docx.py`、`backend/app/redaction/engine.py`、`backend/app/redaction/restore.py`、`backend/app/redaction/dates.py`、`backend/app/chat/service.py`、`backend/app/llm/gateway.py`。
- **验证入口**　`backend/tests/test_admin_requirements.py`、`backend/tests/test_requirements.py`、`backend/tests/test_review_prompt.py`、`backend/tests/test_review_job.py`、`backend/tests/test_session_review.py`、`backend/tests/test_restore.py`、`backend/tests/test_redaction_dates.py`、`backend/tests/test_redaction_golden.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_runs_api.py`、`backend/tests/test_report_docx.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　仅增补 backend/tests/fixtures/redaction_golden/ 下本卡虚构 .txt 和 .yaml 配对标注，识别不另写测试函数。涉及还原和出站以 golden 和 test_a03_outbound.py 验证。

#### 实施

1. 复用已有要求快照，记录系统提示模板、企业要求与说明、内置规则、审核立场及版本摘要。worker 按确认时的版本恢复，快照缺失时暂停重新确认，禁止静默切换。 不改现有提示词内容。
2. 按实际请求冻结有效映射与日期关系，追问、范本补充的新增映射仅服务对应回复。已知代号严格按快照还原，未知、歧义或缺快照时保留显式标记。快照的加密和清理遵循原件策略。

#### 验收

1. A 版本入队，改成 B 再执行。各段、重试、回执及 Word 都采用 A，或重新确认后全用 B。快照缺失不给出伪造版本，历史轮次可解释。
2. 首轮出现未知金额代号，次轮恰好生成同代号。回看首轮页面和 Word 仍为未知。换主体、日期偏移、重复金额、追问和缺快照均不串用，已知值只还原一次。

<a id="prd-b07"></a>
### PRD-B07　独立复验最终请求、权限和历史还原

[归入 PRD-B07 · 执行提示词](prompts/PRD-B07.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-01](AUDIT.md#p1-01)、[P1-02](AUDIT.md#p1-02)、[P1-03](AUDIT.md#p1-03)、[P1-04](AUDIT.md#p1-04)、[P1-05](AUDIT.md#p1-05)、[P1-06](AUDIT.md#p1-06)、[P2-01](AUDIT.md#p2-01)、[P2-02](AUDIT.md#p2-02)、[P2-03](AUDIT.md#p2-03) · [R10](TRACE.md#r10)
- **完成依赖**　[PRD-B01](#prd-b01)、[PRD-A03](#prd-a03)、[PRD-B02](#prd-b02)、[PRD-B03](#prd-b03)、[PRD-B04](#prd-b04)、[PRD-B05](#prd-b05)、[PRD-B06](#prd-b06)
- **决策与停点**　[Q07 样本与风险阈值](open_questions.md#q07)、[Q09 轮次、来源和历史回放](open_questions.md#q09)
- **开工与次序**　须取得 B01 完整评分以及所列各卡的对应工程证据。只核查和回放，不改实现。
- **集中处理**　独立回放真实拼装后的模拟请求。按入口核对预览、授权、发送、异常和导出，只交付差异和证据。发现问题返负责卡按原输入复验，后续改到发送点时仅重放受影响样本。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/privacy-evidence.md`。
- **验证入口**　`backend/tests/test_redaction_golden.py`、`backend/tests/test_a03_outbound.py`、`backend/tests/test_review_dispatch_gate.py`、`backend/tests/test_gateway_stream.py`、`backend/tests/test_bid_original_access.py`。入口只读。

#### 实施

1. 在隔离实例用同一批虚构值走普通、会话、标书、追问和仅本地流程。对照解析、预览、全部提示消息、模型替身实收、错误日志、回执与重导出。涵盖解析失败、映射异常、策略切换和中途阻断。

#### 验收

1. 按入口、类型列出样本数与漏检、错还原、误遮和未覆盖数。未授权原值、跨文件错还原和仅本地调用均为零。预检拒绝时零发送，中途阻断须如实显示已发范围。无真实模型结论。

## 四、C 组 · 合同审核与任务执行

<a id="prd-c01"></a>
### PRD-C01　统一请求分段预算与逐要求覆盖

[归入 PRD-C01 · 执行提示词](prompts/PRD-C01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-07](AUDIT.md#p2-07)、[P1-07](AUDIT.md#p1-07) · [R12](TRACE.md#r12)
- **完成依赖**　[PRD-B05](#prd-b05)、[PRD-B06](#prd-b06)
- **决策与停点**　[Q10 分段覆盖与可判定范围](open_questions.md#q10)
- **开工与次序**　00 后可以先修现有分段漏答，切分预算需 B05 选材及 B06 排队版本。两项最终都按新分段联合验。
- **集中处理**　由同一份分段计划给发送端和结果合并端提供分母。先在既有分段上复现漏答，再处理固定开销、超长节点与偏移，最后核对未返回项和已发现问题并存。

#### 修改范围和验证入口

- **文件**　`backend/app/review/chunking.py`、`backend/app/review/prompt.py`、`backend/app/review/job.py`、`backend/app/review/service.py`、`backend/app/review/coverage.py`、`backend/app/review/clauses.py`、`backend/app/review/validate.py`、`backend/app/export/report_docx.py`、`frontend/src/components/result/RequirementList.vue`、`frontend/src/components/result/ReceiptStrip.vue`、`frontend/src/api/runs.ts`。
- **验证入口**　`backend/tests/test_chunking.py`、`backend/tests/test_review_prompt.py`、`backend/tests/test_review_job.py`、`backend/tests/test_coverage.py`、`backend/tests/test_review_validate.py`、`backend/tests/test_review_unable.py`、`backend/tests/test_report_docx.py`、`frontend/tests/review-result-filters-browser.cjs`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 分别计算正文上限和模型上下文预算，计入全部消息、分组要求、附件、范本、输出预留及保守余量。按可回查位置切分，保留原行及偏移，避开代号和结构边界。固定部分已超限时明确中止。
2. 以计划中的分组、要求、相关段为分母，区分已答、不适用、无法判断、未答和失败。合并时保留缺口与有效发现，统一计算轮次状态、回执、工作台与报告，避免缺口被成功片段覆盖。

#### 验收

1. 超长表格、无换行段落、双语及大量要求下，每次请求满足两类预算。按来源偏移可重组完整原文，重叠段不重复报同一发现。无法满足的请求不发送，明确受影响范围。
2. 三段分别返回 ok、漏答、na，必须显示部分完成及第二段位置。另测已有严重项同时漏答、整段失败、全部答齐。回执、页面、Word 的缺口和问题总数一致。

<a id="prd-c02"></a>
### PRD-C02　让增量复审继承缺口并复评移位改字

[归入 PRD-C01 · 执行提示词](prompts/PRD-C01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-07](AUDIT.md#p1-07)、[P2-06](AUDIT.md#p2-06) · [R12](TRACE.md#r12)、[R13](TRACE.md#r13)
- **完成依赖**　[PRD-C01](#prd-c01)
- **决策与停点**　[Q10 分段覆盖与可判定范围](open_questions.md#q10)
- **开工与次序**　复用 C01 的缺口和 B05 的材料范围，先验证基准继承再核对移动与修改。
- **集中处理**　将基准缺口和差异映射放进同一增量计划。复用一份有漏答的基准稿，依次回放不改、纯移动、移位改字和补审，核对旧发现及未覆盖位置。

#### 修改范围和验证入口

- **文件**　`backend/app/review/delta.py`、`backend/app/review/job.py`、`backend/app/review/coverage.py`、`backend/app/review/service.py`、`backend/app/export/report_docx.py`、`frontend/src/components/ReRunDialog.vue`、`frontend/src/components/result/ReceiptStrip.vue`、`backend/app/review/drafts.py`、`backend/app/review/contract_compare.py`、`backend/app/review/prompt.py`、`backend/app/export/diff_docx.py`、`frontend/src/components/result/DiffRail.vue`、`frontend/src/views/ContractCompare.vue`。
- **验证入口**　`backend/tests/test_delta_review.py`、`backend/tests/test_review_job.py`、`backend/tests/test_coverage.py`、`backend/tests/test_report_docx.py`、`frontend/tests/review-session-reads-browser.cjs`、`backend/tests/test_drafts.py`、`backend/tests/test_contract_compare.py`、`backend/tests/test_review_prompt.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 将基准缺口按来源映射到新材料，纳入本轮补查或明确继承。无法映射时要求全审或保留未覆盖。仅在相关要求和位置确有新答复后销项。
2. 分离位置关联与文字一致性。做保守规范化后比较，保留旧新位置、差异和关联要求。对比和增量复审复用变化分类，同时区分不确定匹配。

#### 验收

1. 部分完成后无改动复审不能变为完整。补一处只消一处，另一处和既有严重发现仍在。删段或换附件后说明变化，页面和导出可回溯到基准轮。
2. 分别移动付款、交货、违约条款，纯移动与移动改字两个对照。后者在预览、请求、报告中均列变更并触发相关旧发现复评，纯移动保持准确关联。

<a id="prd-c03"></a>
### PRD-C03　核实引文位置和跨段冲突依据

[归入 PRD-C01 · 执行提示词](prompts/PRD-C01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-04](AUDIT.md#p2-04)、[P2-07](AUDIT.md#p2-07) · [R11](TRACE.md#r11)、[R14](TRACE.md#r14)
- **完成依赖**　[PRD-B05](#prd-b05)、[PRD-C01](#prd-c01)
- **决策与停点**　[Q09 轮次、来源和历史回放](open_questions.md#q09)、[Q10 分段覆盖与可判定范围](open_questions.md#q10)
- **开工与次序**　取得 B05 选材结果就能先做引用定位。跨段事实核对须有 C01 覆盖结果及 Q10 范围批准。
- **集中处理**　先统一原句、位置和证据等级，在此基础上核对正文与附件的两端事实。跨段新规则须单独取得 Q10 范围确认，未获批先交付引用修复并标明未做部分。

#### 修改范围和验证入口

- **文件**　`backend/app/review/validate.py`、`backend/app/review/schema.py`、`backend/app/review/service.py`、`backend/app/review/job.py`、`backend/app/export/report_docx.py`、`backend/app/export/revised_docx.py`、`frontend/src/components/FindingCard.vue`、`frontend/src/components/result/FindingsRail.vue`、`frontend/src/api/runs.ts`、`backend/app/review/clauses.py`、`backend/app/review/coverage.py`、`backend/app/checks/consistency.py`、`backend/app/checks/service.py`、`frontend/src/components/result/LocalCheckList.vue`。
- **验证入口**　`backend/tests/test_review_validate.py`、`backend/tests/test_report_docx.py`、`backend/tests/test_revised_docx.py`、`backend/tests/test_runs_api.py`、`frontend/tests/review-result-filters-browser.cjs`、`backend/tests/test_checks_consistency.py`、`backend/tests/test_checks_service.py`、`backend/tests/test_review_job.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 仅在同版本、同文件的确切连续位置核实时标记逐字。保留实际命中位置和原句。多候选、跨段拼接、否定词、金额、比例、日期和对象变化显式降级，延续严格修订定位。
2. 先做本地有限规则。按主体、事项、日期、比例、单位、付款与结算、交付与验收、质保、责任上限及附件优先级组织事实，保留两端来源。遇定义不清、版本或谈判改动有争议时提示核查，不新增模型调用。

#### 验收

1. 第二处唯一命中须跳到第二处。重复句、拼接、改否定或金额均不能冒充唯一核实。页面和 Word 给出相同状态，自动修订只作用于确认且定位符合要求的原句。
2. 跨段放入日期、定义、比例冲突和一组已被补充协议明确覆盖的旧值。有效冲突能定位两端，无法定夺的只提示，未选择附件不参与。公开实际覆盖的规则清单及尚未覆盖类别。

<a id="prd-c04"></a>
### PRD-C04　贯通请求配额、流式解析和中断恢复

[归入 PRD-C01 · 执行提示词](prompts/PRD-C01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-08](AUDIT.md#p2-08)、[P2-09](AUDIT.md#p2-09) · [R15](TRACE.md#r15)
- **完成依赖**　[PRD-B06](#prd-b06)、[PRD-C01](#prd-c01)
- **决策与停点**　[Q11 配额与送达不明](open_questions.md#q11)
- **开工与次序**　00 后可先处理首帧空白与配额。完成组恢复须等配额、B06 规则版本、C01 覆盖依据。
- **集中处理**　以同一实际发送为单位跟踪预占、解析、结算与恢复。先验证并发竞争，再消除虚假重试和核对分组恢复，每次只核对一份调用账。未知送达与明确未发送分开处理。

#### 修改范围和验证入口

- **文件**　`backend/app/llm/usage.py`、`backend/app/llm/gateway.py`、`backend/app/admin/usage.py`、`backend/app/review/service.py`、`backend/app/review/job.py`、`backend/app/review/validate.py`、`backend/app/worker.py`、`backend/app/db/jobs.py`、`backend/app/review/coverage.py`。
- **验证入口**　`backend/tests/test_gateway.py`、`backend/tests/test_gateway_stream.py`、`backend/tests/test_admin_usage.py`、`backend/tests/test_review_job.py`、`backend/tests/test_review_validate.py`、`backend/tests/test_worker.py`、`backend/tests/test_jobs.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。

#### 实施

1. 在数据库事务中对批准的计量维度做唯一预占，按同轮请求、失败未发、重试、已发、取消和超时区分结算。按实际调用记录费用，保持流式与普通路径一致。
2. 区分等待更多字符、合法结束和最终无效。读取前检查缓冲区边界，保留分片解析状态及已有的最终结构校验。
3. 在现有 PostgreSQL 队列内记录领取者、有效期和分组段进度，以轮次及输入摘要识别同一请求。恢复时区分未发、已提交、已完成和送达未知。未知保留人工核对与费用提示。

#### 验收

1. 两个不同任务并发抢最后一次，只允许一个实际发送。同轮多分组不多扣次数，明确未发可释放，已发不重复结算。分别核对统计、费用、失败和撤销路径。
2. 首帧空格、连续换行和拆开的代码块标记后接合法 JSON，完整解析且仅一次调用。空流、截断、无效终帧均明确失败，不产生假完成或重复发现。
3. 首组成功后中断再启动，已完成组的实际请求仍为一次。尚未到期的执行任务不能被第二个领取者重复处理，送达未知暂停。恢复后分组、缺口、配额、费用与回执能对账。

## 五、D 组 · 招标依据、补查和报价

<a id="prd-d01"></a>
### PRD-D01　从多份招标材料提取要求并逐条判定

[归入 PRD-D01 · 执行提示词](prompts/PRD-D01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-09](AUDIT.md#p1-09)、[P1-08](AUDIT.md#p1-08) · [R16](TRACE.md#r16)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q12 招投标判断及处置](open_questions.md#q12)
- **开工与次序**　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。
- **集中处理**　复用同一组招标文件、补遗和双阈值承诺。先按文件重置章节并核对提取分母，再保留比较符与适用范围，最后按投标人和要求计算，不让同类要求共用首条结果。

#### 修改范围和验证入口

- **文件**　`backend/app/bid/requirements.py`、`backend/app/bid/extract.py`、`backend/app/bid/results.py`、`frontend/src/components/bid/BidRequirements.vue`、`frontend/src/components/bid/BidClauseSources.vue`、`backend/app/bid/checks.py`、`backend/app/bid/compliance.py`、`backend/app/bid/conclusion.py`、`backend/app/export/bid_docx.py`。
- **验证入口**　`backend/tests/test_bid_requirements.py`、`backend/tests/test_bid_projects.py`、`frontend/tests/bid-materials-browser.cjs`、`backend/tests/test_bid_checks.py`、`backend/tests/test_bid_conclusion.py`、`backend/tests/test_bid_report.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

#### 实施

1. 每份文件单独识别章节与区域，保留补遗、澄清、标段与来源位置。覆盖核查从原始显式标记独立计数，记录格式页等排除依据，不能让同一过滤器同时消去分子和分母。
2. 只消除无语义的格式差异。比较符、小数点、百分比、单位、正负号、否定、标段及适用范围参与区分。完全等价项保留所有来源，冲突补遗交人工判定适用关系。
3. 按投标人、标段、要求及其适用范围传递独立参数和原件证据。可复用事实提取，判定及原因逐条计算。没有明确适用关系或依据不足时进入人工核对。

#### 验收

1. 原招标文件末尾为投标文件格式页，下一份无标题补遗首句含否决标记。交换顺序仍提取首句，真正格式页有排除原因。去掉一项提取结果时覆盖检查会暴露缺口。
2. 压力 ≥1.5 MPa 和 ≤15 MPa 分别保存，纯排版重复可合并且每处均可定位。相同文字但不同标段不串用，冲突条件均可见。
3. 两项上限 30 天与 20 天，承诺 25 天，正反顺序均一项满足、一项不满足。换标段、缺原件时不套用判断。页面、清单和 Word 的编号、依据、位置相同。

<a id="prd-d02"></a>
### PRD-D02　核准证照候选、补查完整性和严重项依据

[归入 PRD-D01 · 执行提示词](prompts/PRD-D01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-11](AUDIT.md#p2-11)、[P1-10](AUDIT.md#p1-10) · [R17](TRACE.md#r17)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q12 招投标判断及处置](open_questions.md#q12)
- **开工与次序**　短页召回和重复补查可分别查证，证书严重度须在两条路径都打通后复核。
- **集中处理**　从真实准备入口选出证照短页，跟踪待答单元格、实际回答和最终等级。区分召回失败、答复缺失、证据不充分，统一执行本地与模型的证照门槛。

#### 修改范围和验证入口

- **文件**　`backend/app/bid/model.py`、`backend/app/bid/requirements.py`、`backend/app/bid/certificates.py`、`backend/app/bid/results.py`、`backend/app/bid/conclusion.py`、`backend/app/bid/extract.py`、`backend/app/export/bid_docx.py`、`frontend/src/components/bid/BidModelCheck.vue`、`frontend/src/api/bid.ts`、`backend/app/bid/checks.py`、`frontend/src/components/bid/BidEvidence.vue`。
- **验证入口**　`backend/tests/test_bid_model.py`、`backend/tests/test_bid_certificates.py`、`backend/tests/test_bid_requirements.py`、`backend/tests/test_bid_conclusion.py`、`backend/tests/test_bid_report.py`、`frontend/tests/bid-review-workspace.cjs`、`frontend/tests/bid-certificate-evidence.mjs`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

#### 实施

1. 识别关键要求实际涉及的证照种类，在正常检索遗漏时补短页候选。约束投标人、材料、具体证照、字数和调用预算。继续展示脱敏后的待发片段并服从材料变更和仅本地限制。
2. 冻结投标人、要求及材料版本的预期集合。验证完整性、唯一性、身份与证据后写入，旧说明和旧单元格同轮处理。漏答、重复、越界或失效的项标为待核，允许回看上轮决定。
3. 共用服务端证据判定。证书类别、招标原文明确要求指定日期有效、明确属于否决条件、可核查原件与适用日期均齐全，才允许将过期列为严重风险。任务日期冲突、补遗不明或 OCR 置信度低时提示人工核对。

#### 验收

1. 从项目补查准备入口进入，含资格语义的否决条款能带出相关证照短页，其他投标人的证照不能混入。无关条件和仅本地项目不新增调用，超预算明确说明遗漏。
2. 首次不响应但理由不足产生提示。重复补查分别返回空集、漏答、重复、错误身份和完整答案。前四种无严重升级且缺口可见，完整有效时方可完成。页面与报告按同一批次展示。
3. 有效、明确过期、同类多证、无否决条文、任务日期冲突、补遗改期、低置信度分别核对。本地、模型、页面与报告同判，缺必要证据时零确定性严重结论，始终保留人工决定。

<a id="prd-d03"></a>
### PRD-D03　统一证据处置、待核计数和导出

[归入 PRD-D01 · 执行提示词](prompts/PRD-D01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P1-11](AUDIT.md#p1-11)、[P3-02](AUDIT.md#p3-02) · [R17](TRACE.md#r17)、[R19](TRACE.md#r19)
- **完成依赖**　[PRD-D01](#prd-d01)、[PRD-D02](#prd-d02)
- **决策与停点**　[Q12 招投标判断及处置](open_questions.md#q12)
- **开工与次序**　00 后可先修处置继承，汇总需要 D01 和 D02 对应的已验结论。
- **集中处理**　用同一对投标人重算旧线索、增加新证据并逐步处置，先保证决定对应具体证据，再统一历史、工作台、结果和导出的统计。

#### 修改范围和验证入口

- **文件**　`backend/app/bid/conclusion.py`、`backend/app/bid/review_marks.py`、`backend/app/bid/results.py`、`backend/app/bid/similar.py`、`backend/app/export/bid_docx.py`、`frontend/src/components/bid/BidReviewRow.vue`、`backend/app/bid/service.py`、`backend/app/bid/router.py`、`backend/app/assistant/service.py`、`frontend/src/views/History.vue`、`frontend/src/components/bid/BidResults.vue`、`frontend/src/api/bid.ts`。
- **验证入口**　`backend/tests/test_bid_conclusion.py`、`backend/tests/test_bid_report.py`、`backend/tests/test_bid_original_access.py`、`frontend/tests/bid-review-workspace.cjs`、`backend/tests/test_bid_projects.py`、`backend/tests/test_assistant_sessions.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　仅持久化确有必要且已批准时，可改 backend/app/db/models.py，按当前 head 在 backend/app/db/alembic/versions/ 新建本卡所需的一份迁移，配套 backend/tests/test_migrations.py。先验证隔离库新装、升级、旧数据与恢复点，禁止改旧迁移。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

#### 实施

1. 将决定绑定到稳定的证据种类、文件版本、来源与内容。证据相同才继承，证据变化或旧记录不能判明时恢复待核并保留历史。合并展示也要保留每条的处置粒度。
2. 后端统一汇总来源，区分合并事项与原始明细、待核、已确认、已排除、需澄清及签章人工核对。定义哪些互斥，哪些独立计数，并标注报告筛选范围。

#### 验收

1. 保留两家投标人，排除甲线索后原样重算仍排除。增加乙线索后乙进入默认待核及 Word，甲历史未丢。撤销、顺序交换、跨项目和失权访问分别核验。
2. 新增、合并、排除、确认、澄清、撤销及处理签章后逐次刷新，工作台、历史、结果和同筛选导出一致。处理完待核为零，历史仍可查，不展示其他用户数量。

<a id="prd-d04"></a>
### PRD-D04　统一报价横表对齐、全量范围和导出

[归入 PRD-D04 · 执行提示词](prompts/PRD-D04.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-10](AUDIT.md#p2-10) · [R18](TRACE.md#r18)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q13 报价口径与规模](open_questions.md#q13)
- **开工与次序**　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。
- **集中处理**　先核对可比性，再由全体投标人的行集合统一输出页面、统计和 Excel。复用一份超过 300 行且包含错序、独有项与缺价的横表。

#### 修改范围和验证入口

- **文件**　`backend/app/bid/pricing.py`、`backend/app/bid/results.py`、`backend/app/bid/schemas.py`、`backend/app/export/bid_xlsx.py`、`frontend/src/components/bid/BidPricingMatrix.vue`、`frontend/src/components/bid/pricingBasis.ts`、`frontend/src/api/bid.ts`、`backend/app/bid/router.py`。
- **验证入口**　`backend/tests/test_bid_checks.py`、`backend/tests/test_bid_report.py`、`backend/tests/test_v38_bid_and_consistency.py`、`frontend/tests/bid-review-workspace.cjs`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。
- **专项要求**　标书界面另须通读 docs/v34/design/bid-frontend-spec.md。结构、文案、令牌和顺序照规范执行，偏离须事先确认，回执附“十条已自查”。

#### 实施

1. 明确编码、名称、规格、单位、币种、含税条件、标段及计价类型。歧义和缺值保留未匹配原因及来源，不用行号猜配，不以合价替代单价。只对可比项计算，采用 Decimal 和既定舍入规则。
2. 按全部纳入的投标人生成稳定的行集合，分别返回总数、已显示数、不可比数与剩余范围。界面分页或分批获取，完整导出独立读取全量。超出允许规模时明确中止或说明未覆盖范围。

#### 验收

1. 重名异规格、乱序、同名不同单位、单价缺失和不同标段均不误配。对照正确项可逐格定位并复算，预览、分析及 Excel 的不可比原因和参与统计分母一致。
2. 至少 301 行并安排非首家独有项，换首家后集合一致。能定位末行和独有项，页面计数、跨页筛选和 Excel 逐项核对，无重复或缺行。限量时清楚提示缺少数及取得方式。

<a id="prd-d05"></a>
### PRD-D05　核对工作台比价代号的文件与行归属

[归入 PRD-D04 · 执行提示词](prompts/PRD-D04.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-12](AUDIT.md#p2-12) · [R18](TRACE.md#r18)
- **完成依赖**　[PRD-B05](#prd-b05)
- **决策与停点**　[Q13 报价口径与规模](open_questions.md#q13)
- **开工与次序**　使用 B05 确认的文件范围。D04 的横表测试不能代替本卡。
- **集中处理**　该入口走助手任务和还原映射，与标书横表分开验证。以同一文件内互换、跨家互换和合法同价作为对照，在助手结果及其导出中核对归属。

#### 修改范围和验证入口

- **文件**　`backend/app/assistant/job.py`、`backend/app/assistant/compare.py`、`backend/app/assistant/export.py`、`backend/app/assistant/context.py`、`backend/app/redaction/engine.py`。
- **验证入口**　`backend/tests/test_assistant_compare.py`、`backend/tests/test_assistant_export.py`、`backend/tests/test_assistant_sessions.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。

#### 实施

1. 以文件、来源行、产品、价格类型和有效映射建立对应关系。展示与导出共用匹配结果，歧义只提示人工核对。保留合法重复金额场景，禁止仅凭金额相同推断归属。

#### 验收

1. 两家交换合法代号、同文件两行交换、相同金额不同产品均能区分。错配和证据不足不产生确定排名，合法对照可还原、复算并导出一致的数值及位置。

## 六、U 组 · 工作台和产品说明

<a id="prd-u01"></a>
### PRD-U01　把审核范围、实发记录和关键提示放在同一工作台核对

[归入 PRD-U01 · 执行提示词](prompts/PRD-U01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-16](AUDIT.md#p2-16)、[P3-01](AUDIT.md#p3-01) · [R20](TRACE.md#r20)
- **完成依赖**　[PRD-A03](#prd-a03)、[PRD-B06](#prd-b06)、[PRD-C01](#prd-c01)
- **决策与停点**　[Q04 回执正文、期限和密钥](open_questions.md#q04)、[Q14 阅读、性能及现场验收](open_questions.md#q14)
- **开工与次序**　00 后可以先查对比度。历史发送视图须等 A03 正文权限、B06 映射和 C01 覆盖结果。
- **集中处理**　沿经办人从确认范围、看实发记录、定位缺口到导出的路径复核状态、操作顺序和对比度。同一浏览器场景分别记录失败回退、视觉可读性与核查用时。

#### 修改范围和验证入口

- **文件**　`frontend/src/components/result/ResultCanvas.vue`、`frontend/src/components/ConfirmCanvas.vue`、`frontend/src/components/result/SentDrawer.vue`、`frontend/src/components/result/ReceiptStrip.vue`、`frontend/src/components/result/RailSummary.vue`、`frontend/src/components/workspace/RunResult.vue`、`frontend/src/api/runs.ts`、`backend/app/review/router.py`、`backend/app/review/service.py`、`frontend/src/components/result/FindingsRail.vue`、`frontend/src/components/ResultToolbar.vue`、`frontend/src/components/result/ExportButton.vue`、`frontend/src/components/assistant/WorkbenchHome.vue`、`frontend/src/styles/theme.css`。
- **验证入口**　`backend/tests/test_runs_api.py`、`backend/tests/test_session_review.py`、`frontend/tests/review-session-reads-browser.cjs`、`frontend/tests/review-result-filters-browser.cjs`、`frontend/tests/workbench-browser.cjs`、`frontend/tests/review-density-browser.cjs`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 标题区依次显示本轮材料、已审范围、缺口和下一个动作。分离三个视图及其加载、失败、已清理和无权限状态。按轮次和分段说明哪些是已记录的用户消息，分别说明失败、重试、未知、未发和部分显示。不得补造历史内容。 在原结果页复用已有原件、引用和处理入口，保留键盘跳转与筛选，不增加独立页面。
2. 遵守设计令牌。按真实背景选择正文颜色和字号，保留焦点、字号缩放、无动画及键盘操作。先检查现有令牌能否满足，避免为局部问题改动全局主题或添加装饰。

#### 验收

1. 改映射后回看旧轮，发送记录与模拟网关相应片段一致。映射加载失败、清理、部分成功、增量及无权限时均无错误原文回退。能从缺口定位并返回，处理与导出状态互不混淆。 从范围确认到核对依据、处置、下一项、导出逐步计时，记录未察觉缺口次数与卡住步骤。
2. 逐视图实测普通提示文字至少 4.5∶1，常规正文以 14px 规范为准。正常及放大字号下不截断关键动作、不仅靠颜色区分状态。附浏览器实测值、窗口和不同主题的手核记录。

<a id="prd-u02"></a>
### PRD-U02　集中优化长正文、大表和 PDF 定位

[归入 PRD-U01 · 执行提示词](prompts/PRD-U01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[P2-17](AUDIT.md#p2-17) · [R21](TRACE.md#r21)
- **完成依赖**　[PRD-00](#prd-00)
- **决策与停点**　[Q14 阅读、性能及现场验收](open_questions.md#q14)
- **开工与次序**　先确认所列依赖与授权，按卡内次序验证，使用同一组输入进行相邻回归。
- **集中处理**　同设备、同一批问题先测改前数据。正文网格和 PDF 页调度分别定位瓶颈，沿同一组跳转、切换及返回动作复测。没有证据的部分保留原实现。

#### 修改范围和验证入口

- **文件**　`frontend/src/components/ConfirmCanvas.vue`、`frontend/src/components/result/ResultCanvas.vue`、`frontend/src/components/result/FindingsRail.vue`、`frontend/src/components/workspace/ReviewPane.vue`、`frontend/src/components/DocPreview.vue`、`frontend/src/api/preview.ts`。
- **验证入口**　`frontend/tests/review-long-load-browser.cjs`、`frontend/tests/review-density-browser.cjs`、`frontend/tests/review-save-browser.cjs`、`frontend/tests/review-session-reads-browser.cjs`、`backend/tests/test_preview_api.py`。仅在确有必要时补充列出的业务用例，不得扩大到无关套件。
- **专项要求**　前端改动前须通读 docs/design/frontend.md。Node 24 运行 npm --prefix frontend run build，按相关入口用浏览器核对。记录主题、窗口和真实或模拟环境。

#### 实施

1. 先按同机同输入记录首屏、跳转、长任务和峰值内存。优先显示命中附近上下文，允许双向扩展。确有瓶颈再限制大表渲染窗口，保留合并格、行列标题、选区、键盘顺序和编辑偏移。
2. 测量加载顺序与跳转耗时。优先获取目标页和可见页信息，逐步修正占位高度，撤销旧请求或忽略过期结果，继续复用现有画布回收、文件授权和失效逻辑。

#### 验收

1. 在 2,000 段、含合并格大表、超长单段及 100 处问题样本上，首中尾定位准确，切换视图和返回不漂移，编辑和保存位置正确。报告同机前后测量与目标差距，未见收益不引入复杂渲染。
2. 300 页虚构 PDF 含混合页宽。首屏、首跳远页、连续点击、切文件和失权场景均核对。最后目标及高亮正确，返回保持位置，旧页不覆盖新页，连续操作后画布可回收。附 P95、峰值内存及低配实测状态。

<a id="prd-u03"></a>
### PRD-U03　逐项核定并校正 13 处说明差异

[归入 PRD-U01 · 执行提示词](prompts/PRD-U01.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[A7](AUDIT.md#a7) · [R23](TRACE.md#r23)
- **完成依赖**　[PRD-A02](#prd-a02)、[PRD-A04](#prd-a04)、[PRD-A06](#prd-a06)、[PRD-B07](#prd-b07)、[PRD-C01](#prd-c01)、[PRD-C03](#prd-c03)、[PRD-D03](#prd-d03)、[PRD-D04](#prd-d04)
- **决策与停点**　[Q01 候选、分支和签收人](open_questions.md#q01)、[Q06 双授权与依赖交付](open_questions.md#q06)、[Q05 升级信任、配置与恢复目标](open_questions.md#q05)
- **开工与次序**　00 后可先记录差异，按 W01～W13 逐项确认涉及的证据，写入前核实文档授权。与 Z 相关的发行状态留给最终候选复核。
- **集中处理**　先登记 W01–W13。每项用其负责卡实测核对，确认后只改授权范围内的用户和运维说明。保护文件交具体替换建议，留给 Z 核对。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/doc-reconciliation.md`、`README.md`、`README.zh-CN.md`、`README.ja.md`、`docs/ops/运维说明.md`、`docs/ops/服务器升级规范.md`。
- **验证方式**　按本卡场景核对证据或隔离演练，不新增自动化套件。

#### 实施

1. 按 TRACE 中 W01–W13 填写当前文字、实现、预期行为、修复或改文档的责任、建议替换段落、需决策人及证据。区分源码、已发布安装包、已部署现场和待签发候选。实现仍未通过的保留待核。
2. 仅改 W01–W13 已有证据且授权修改的说明。逐语核对桌面版本与发行地址、直接访问与账号恢复、许可范围、签名和配置差异处理。对受保护文件交付逐项替换建议，保持原文不动。

#### 验收

1. 13 项各有可用于合并的具体说明或明确待决条件。区分直接权限与找回身份、实际升级与文档流程、当前候选与历史发布。受保护文件零改动，交 Z 按最终证据复核。
2. 用户可按说明核对所见版本、适用授权及权限。按 VM 已验流程逐步核对升级、配置与恢复章节，未核实的状态无成功承诺。13 条都有已校正路径或待授权的具体建议和负责人。

## 七、Z · 同候选联合验收

<a id="prd-z"></a>
### PRD-Z　冻结同一候选并联合验收

[归入 PRD-Z · 执行提示词](prompts/PRD-Z.md) · [状态表](TASKS.md) · [原卡去向](TRACE.md#old-ids)

- **依据**　[全局](AUDIT.md#audit-a) · [R23](TRACE.md#r23)
- **完成依赖**　[PRD-A01](#prd-a01)、[PRD-A05](#prd-a05)、[PRD-C02](#prd-c02)、[PRD-C04](#prd-c04)、[PRD-D05](#prd-d05)、[PRD-U01](#prd-u01)、[PRD-U02](#prd-u02)、[PRD-U03](#prd-u03)
- **决策与停点**　[Q01 候选、分支和签收人](open_questions.md#q01)、[Q02 远端检查与仓库设置](open_questions.md#q02)、[Q05 升级信任、配置与恢复目标](open_questions.md#q05)、[Q06 双授权与依赖交付](open_questions.md#q06)、[Q07 样本与风险阈值](open_questions.md#q07)、[Q14 阅读、性能及现场验收](open_questions.md#q14)
- **开工与次序**　先核对所有直接及传递前置，核实适用的业务结论和未决现场范围。只验收，不夹带整改。
- **集中处理**　按实际候选和变更影响复核全链路。先查全部任务报告与 34 项风险，再按仓库命令整仓一次，最后区分工程、隔离 VM、现场、签发及用户验收。工具箱不参与。

#### 修改范围和验证入口

- **文件**　拟新增 `docs/proposals/audit-20261226/release-decision.md`、`docs/proposals/audit-20261226/doc-reconciliation.md`。
- **验证方式**　按联合验收顺序回读证据并在同一候选上执行整仓。
- **专项要求**　整仓后端使用仓库根挂载到 /srv，工作目录 /srv/backend，确保 deploy 和 frontend 可见。前端执行 npm --prefix frontend run build。保留失败项与未经许可的现场停点。

#### 实施

1. 核对所有前置卡、34 条问题与 13 条说明差异。冻结候选，在 Docker 按仓库 Z 规则执行一次整仓后端测试、前端构建和代表性联验，核对同 SHA 的 CI、许可清单与隔离升级恢复。逐项标明模拟、独立审核、真实 Windows、Word 或 WPS、低配机 24 小时、现场与用户验收状态。

#### 验收

1. 保留命令、环境、样本、制品摘要、退出码回读、失败与复验记录。签发前所有适用 P1 均有实证且无未决阻断。逐项写出可交付范围和不能放行原因。无真实批准只能给工程结论，不能签发、部署、覆盖生产、合并或打标签。

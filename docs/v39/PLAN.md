# V3.9 计划 · 正式桌面客户端、合同修订与本地文件生命周期、OA 发票防重报与轻量化运维

2026-12-11 · **V3.9.0 已部署，Windows 内网安装程序和签名更新通道已发布。** 服务端走 SSH 手工升级，数据库迁移到 `0070`。真实 OA、实物办公机和低配长时观察仍按各卡单列。见[生产升级记录](../acceptance/V3.9.0升级记录.md)。

2026-12-09 · **3.9.0 候选已通过 V39-Z 自动化联合验收，待用户及现场验收；未批准生产发布。** 公开发布基线为 V3.8.0；本轮在 `main@7ee8a90f` 基础上的独立分支 `work/v3.9-acceptance` 验收，未合并、未发布、未部署生产。A/D/I/O 各卡的范围与证据见下表：I 的双公司真实 OA/办公机试运行未过现场门槛，D-02 仍待实物办公机验证；O-03 两阶段已经隔离 VM 合成演练，不是生产批准。低配办公机 24h、正式签名包与用户放行须分别留证。架构蓝图见 [design/architecture.md](design/architecture.md)，问题与架构取舍见 [open_questions.md](open_questions.md)（`V39Q-01`～`V39Q-19`），增补依据见 [双端能力分配与本地文件生命周期增补规范](ShangHengSI_V3.9_双端能力分配_本地文件生命周期_轻量化及UI一致性增补规范.md)，致远 OA 现场五接口实测细节见 [致远 OA 接口配置与实测技术手册](ShangHengSI_V3.9_致远OA接口配置与实测技术手册.md)。目标发布版本号 `3.9.0`，标签 `v3.9.0`；正式客户端版本号与服务端主次版本对齐（首版 `3.9.0`，可独立发补丁）。

## 〇、范围、原则与规则

**目标收敛**：交付**一个轻量级正式客户端、一套统一前端与衡线 UI、一套服务端合同修订与可选本地原件闭环、一个企业发票查重库、一套轻量化运维能力**。
1. **第一批 A（正式桌面客户端、工作台改版与轻量化资源释放）**：基于 Rust + Tauri 2 + 受控内网同源 WebView2，与 Web 共享唯一 [`frontend/`](../../frontend) 源码与衡线视觉；支持出包注入默认服务器地址与内置公司公开 `root.crt` 实现开箱直达登录页、零手动导证，提供持久设备会话（默认 30 天）、系统托盘、开机自启、单实例、原生下载/打印、客户端签名更新，以及 **WebView2 前后台两级内存释放、无 Base64 原始二进制传输、PDF 离屏画布回收与低配办公机实机验证**；同步完成工作台首页改版（去 4 张重复模块大卡、中间聚焦「待你处理」、底部居中固定问答框，双端一次生效）。**目标：可用轻量级正式客户端在低配办公机上流畅替代浏览器完成全部日常商衡业务。**
2. **增补批 D（合同修订自动应用与本地文件生命周期闭环，分两步平滑插队，不阻塞既有主线）**：
   * **`V39-D-01`（服务端 DOCX 原生修订版）**：作为 Web 与 Desktop 共用的纯服务端文档修订能力，复用既有定位、还原与采纳/讨论稿机制，经用户确认后自动生成可接受/拒绝的 Word 原生修订稿（原件永远不改），绝不在客户端重复建设解析及修订引擎。
   * **`V39-D-02`（本地文件保留与跨端重关联）**：在保持核心计算 100% 留服务端的前提下，允许 Desktop 按需选择「本地保留」（初始默认仍为「服务器保留」，按账号与服务器记住上次选择），服务端采用独立磁盘加密临时区与可配 1～72 小时（默认 24 小时）仅业务活动刷新的空闲过期清理（不进长期备份、不伤历史结果与原文节点），支持缺件/改稿/换机/Web 跨端 SHA-256 重新关联闭环。
3. **第二批 I（致远 OA 同步与发票夹防重报）**：服务端只读同步授权范围内两家公司致远 OA 历史已结束报销单及电子发票附件，复用服务端单一 Python 发票解析引擎建立加密企业发票身份库；桌面端静默监听经办人本地固定目录，自动送检比对，正常静默、风险主动预警。**目标：不改变报销习惯，实现无感式重复报销防范。**
4. **第三批 O（管理员轻量化运维与受控半自动升级）**：复用现有系统状态、模型清单与备份页，通过 Ubuntu 宿主机受控执行器（Unix socket，不挂 Docker socket）提供主机资源、真实服务与模型状态、过期缓存清理（含已过期且无引用的临时原件区）、脱敏日志、白名单服务重启，以及离线更新包校验预检与受控半自动升级。**目标：减少信息中心日常维护的 SSH 操作。**

**分批独立验收**：第一批 A、`D-01`、第二批 I、`D-02` 各自验收后即可投入试用，**绝不被第三批 O 阻塞**；若实际开发中 `D-01` 遇到超出预期的技术阻塞，可向负责人提交顺延调整建议，**不得无故影响原定第二批 I（发票夹及 OA 防重报）功能**；第三批中远程触发升级保留独立架构停点（`V39-O-03`）。

**明确不做**：
* 不将服务端核心计算（解析/OCR/NER/Embedding/ASR/翻译/脱敏/修订引擎）迁移或复制至正式客户端；客户端不内置 Python、AI 模型、LibreOffice、PostgreSQL 或 SQLite。
* 不发起 OA 报销、不上传 OA 附件、不修改 OA 表单、不干预/拦截审批、不写 OA 数据库、不开发通用智能填单或 U8 对接。
* 不重写业务界面、不维护第二套 Vue 代码、不擅自新增左侧一级菜单、不改变独立发票工具 `fapiao-print-master/`（`com.shangheng.invoice`）的离线单机定位、不把旧 `/api/v1/invoice/batches`（`invoice_mem`）变成长期台账。
* 不做双向原件模式转换（`本地 ↔ 服务器`）、不做多文件逐文件混合下拉、不引 Windows File ID / USN 全盘扫描、不做 Word COM / WPS 插件或 PDF/扫描件原文自动修改、不重写合同对比/标书/纪要/翻译的既有原件保留语义。
* 不新增云端模型或本地 AI 模型、不替换既有技术栈（不引 Redis/Celery/SQLite 复杂中间件等）、不发任何发票/税号/金额/OCR 文本给云端模型。
* 不做 PVE 自动快照、不做任意远程 Shell/文件浏览、不做远程数据库恢复或重启数据库、不改变现有任务与会话的 `owner_id` 404 隔离规则。

**执行顺序（2026-12-08 修订定案，`V39Q-16`）**：
* **第一批 A**：`V39-A-00`（已完成）→ `V39-A-01`（已完成）→ `V39-A-02`（已完成）→ `V39-A-03`（已完成）→ `V39-A-04`（已完成，第一批 A 可交付试运行）
* **增补 D-01**：`V39-D-01`（Web/Desktop 共用服务端 DOCX 修订版交付；遇超预期阻塞可建议调整顺序，不阻塞 I）
* **第二批 I**：`V39-I-01` → `V39-I-02`（停点：商衡服务器实际出口复验 OA 样本）→ `V39-I-03` → `V39-I-04`（第二批 I 验收交付）
* **增补 D-02**：`V39-D-02`（停点：前置 UI 落位示意确认 → 本地原件生命周期与跨端重关联交付）
* **第三批 O**：`V39-O-01` → `V39-O-02` → `V39-O-03`（停点：测试 VM 演练与半自动升级决策）
* **收尾**：`V39-Z`（全批联合复核、低配与双端 UI 回归、规范合并、整仓全量一次与 3.9.0 候选归档，待授权发布与升级）

**开发与测试规则（严格沿用 V3.6～V3.8）**：
* 按卡串行验收。本轮按负责人要求在独立 `work/v3.9-acceptance` 分支交付，合并前负责人验收；开工只读 `docs/ENGINEERING.md`、`AGENTS.md`、本节、当前卡、[design/architecture.md](design/architecture.md)、相关 `V39Q` 条目、上一卡报告与 `git log`（I-02/I-03 另必读配套 OA 实测手册；前端卡必读 `docs/design/frontend.md`）。
* 提交说明以任务编号开头（英/日语），小步提交；`git add` 只暂存本卡具体路径，**保留工作区中不属于本卡的既有未提交改动**（`V39Q-09`）。
* 真实 OA 地址、账号、密码、token、真实发票/报销单号、银行账号、私钥绝不进仓库、日志或公开报告；仓库内测试一律用虚构样本与 Mock OA。
* 后端测试一律在 Docker Python 3.12 与带 pgvector 的 `aireview-db` 中跑本卡代表性专项；前端改动跑 `npm --prefix frontend run build`；Rust 桌面端跑本机 Windows 构建与单元测试；整仓全量测试只在 `V39-Z` 跑一次。
* 执行卡不改 `docs/SPEC.md`、`docs/ENGINEERING.md` 与 `AGENTS.md`，规范合并建议写入各卡一页报告（`docs/v39/reports/`），由 `V39-Z` 统一合并。
* 永不过度设计、过度测试：只写少量代表性用例，不为样式、措辞、部署脚本或穷举矩阵堆测试门禁。

---

## 一、任务表

| 编号 | 批次 | 任务与交付 | 依赖 | 执行模型与强度 | 验收停点 | 状态 |
|---|---|---|---|---|---|---|
| V39-00 | 规划 | 审查收敛、合并架构蓝图与 V3.9 研发计划编制 | 3.8.0 | NEON · high | 用户确认本计划与 `V39Q-10` 后开工 | 已确认（2026-12-08，本文件及 `open_questions.md`、`design/architecture.md`） |
| V39-A-00 | A | V3.8 结案后现状盘点与同源 WebView / 零手动验签 / 双侧会话 POC | 00 | NEON · high | 实测内置证书验签 vs NSIS 导证、打印/下载、隔夜模拟、重启与撤销；结论交用户确认 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-00.md](reports/V39-A-00.md)） |
| V39-A-01 | A | 正式桌面客户端骨架、出包预置地址/证书、平台适配层与持久设备会话 | A-00 | NEON · high | 开箱直达登录页免手导证书、唯一前端共享、登录/改密/强踢/停用双侧同步失效 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-01.md](reports/V39-A-01.md)） |
| V39-A-02 | A | 工作台首页改版、全业务兼容适配与原生能力（托盘、自启、单实例、通知） | A-01 | NEON · high | 工作台去大卡/中置待办/底置问答框；Web 与 Desktop 共有页面（含 V3.8 表格）走查一致 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-02.md](reports/V39-A-02.md)） |
| V39-A-03 | A | 正式客户端独立签名更新通道 | A-02 | NEON · high | 合法签名更新成功、非法签名拒绝、独立发票下载路径不受影响 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-03.md](reports/V39-A-03.md)） |
| V39-A-04 | A（增补） | 客户端轻量化、WebView2 后台资源释放、原始二进制传输、PDF 离屏画布回收与第一批 A 低配验收 | A-03 | NEON · high | 托盘挂起/长闲置重建不误伤录音与上传、零 Base64 保存、低配办公机进程树实测定案预算 | 实现和开发机基线已记录；4/8 GB 办公机 24h 未在本卡验证（[A-04 报告](reports/V39-A-04.md)），Z 单列。 |
| V39-D-01 | D（增补） | 合同审核建议自动应用与 DOCX 原生修订版闭环（Web + Desktop 共用服务端） | A-02 | NEON · high | 虚构合同正常/跨 run/冲突/拒止/双态校验通过；Word & WPS 可审阅；双端 UI 截图走查一致 | 服务端双态及共享 UI 专项完成；真实 Word/WPS 审阅与双端现场走查需单列（[D-01 报告](reports/V39-D-01.md)）。 |
| V39-I-01 | I | 企业发票身份库、HMAC 轮换扩展、显式权限与确定性查重核心 | A-01 | GPT-6.2 Astra · ultra | Alembic 迁移、`rotate.py` 轮换验通、四项权限默认不放权 | 已完成（2026-12-09，[V39-I-01.md](reports/V39-I-01.md)） |
| V39-I-02 | I | 致远 OA 五接口只读适配器、后台配置/诊断页与服务器出口实测 | I-01 | GPT-6.2 Astra · ultra | Mock 五接口通过 + 商衡服务器实际出口复验一个授权模板 | 进行中（2026-12-09，代码与 Mock 专项已通过，真实出口未验收，[V39-I-02.md](reports/V39-I-02.md)） |
| V39-I-03 | I | OA 历史与增量后台同步、支付复查、低优先级 OCR 与覆盖展示 | I-02 | GPT-6.2 Astra · ultra | 分窗幂等、未支付变已支付更新、跨单风险、OCR 避让主线 | 代码与 Mock 验收已完成（2026-12-09，真实同步未启用，受 I-02 现场停点约束，[V39-I-03.md](reports/V39-I-03.md)） |
| V39-I-09 | I | 在途监控与人工异常分区 | I-08 | Codex | 统计回归、浏览器走查、生产核对 | 已完成（2026-12-17，Codex，[报告](reports/V39-I-09.md)，已升级） |
| V39-L-01 | 法规 | 现行行政法规全文候选（lawsync/sync.py 与对应测试） | V391-F02 | Codex | 隔离同步测试 | 已完成（2026-12-17，Codex，[报告](reports/V39-L-01.md)，未部署） |
| V39-L-02 | 法规 | 后台连续补库、进度及统一确认 | V39-L-01 | Codex | 隔离专项 | 已完成（2026-12-17，Codex，[报告](reports/V39-L-02-04.md)，未部署） |
| V39-L-03 | 法规 | 行政法规参与审查与追问检索 | V39-L-01 | Codex | 隔离专项 | 已完成（2026-12-17，Codex，[报告](reports/V39-L-02-04.md)，未部署） |
| V39-L-04 | 法规 | 查阅权限、工具页及设置收录统计 | V39-L-01 | Codex | 隔离专项 | 已完成（2026-12-17，Codex，[报告](reports/V39-L-02-04.md)，未部署） |
| V39-L-05 | 法规 | [法规引用核验与原文追溯](V39-L-05-cloud.md)：A 确定性核验、B 快照与沿用、C 同版定位、D 报告/批注/助手、E 隔离验收 | V39-L-01～04 | GPT-6.3 Astra · persistent | 隔离专项、负责人验收；不合并、不发布、不补库 | [初版](reports/V39-L-05.md)通过既有专项；按[复验单](reports/V39-L-05-review.md)完成 R1～R4 代码整改（2026-12-17，GPT-6.3 Astra，[回执](reports/V39-L-05-remediation.md)），**已完成本机专项验收**（2026-12-17，Codex，[复验报告](reports/V39-L-05-recheck.md)）。R1～R4 全部通过，Docker 13/13、Chrome 专项及同记录回放、Word 报告与批注通过 |
| V39-L-06 | 法规 | [合同条款与法规适用条件比对](V39-L-06-cloud.md) | V39-L-05 | 云端 BOT，分卡配置见任务书 | 虚构样本、网页与 Word 同记录核对、负责人验收 | A～E 代码已交付（2026-12-17，GPT-6.3 Astra，[回执](reports/V39-L-06.md)）；**已完成本机专项验收**（2026-12-17，Codex，[复验报告](reports/V39-L-06-recheck.md)），01～12 全部通过，含同记录网页与 Word 核对及接入前后准入对照 |
| V39-I-08 | I | 查新隔离与附件兼容 | I-07 | Codex | 定向回归、现场试点、升级 | 已完成（2026-12-17，Codex，[报告](reports/V39-I-08.md)，已升级） |
| V39-I-07 | I | 在途目录连续翻页与积压续跑 | I-06 | Codex | 虚构集中发单、失败恢复、监控展示 | 已完成（2026-12-17，Codex，[报告](reports/V39-I-07.md)，未部署） |
| V39-I-06 | I | 在途参数自动识别与只读验证 | I-05 | Codex | 不保存、不启动，校验两条授权流程 | 已完成（2026-12-17，Codex，[报告](reports/V39-I-06.md)，未部署） |
| V39-I-05 | I | 预归档在途查重和撤销复查 | I-03 | Codex | 虚构样本验证发起、撤销、已支付保护与授权隔离 | 已完成（2026-12-17，Codex，[报告](reports/V39-I-05.md)，现场启用待验收） |
| V39-I-04 | I | 桌面端本机发票夹监听、加密离线队列、服务端查重与第二批 I 验收 | A-04、I-03 | NEON · high | 正常报销静默、重报/跨公司主动预警、断网重启补扫不丢不重 | 进行中（2026-12-09，GPT-6.2 Astra；Docker、托管 Windows、共享浏览器虚构样本通过；2026-12-17 Codex 完成[两流程 OA 分页与附件试点](reports/V39-I-04-field.md)，历史核对、识别异常与实物办公机仍待验收，[原报告](reports/V39-I-04.md)） |
| V39-D-02 | D（增补） | 本地文件保留模式、独立加密临时区、跨端 SHA-256 重关联与历史兼容闭环 | A-04、D-01 | GPT-6.2 Astra · ultra | 前置 UI 落位确认；临时区不进备份、1–72h 空闲防竞态清理、缺件/改稿/换机/Web 重关联与双端截图 | 代码与合成验收通过（2026-12-09；待办公机 / 实物介质现场验收，[报告](reports/V39-D-02.md)） |
| V39-O-01 | O | 系统运维只读监控、真实进程/模型状态、安全缓存清理与日志摘要 | I-01 | GPT-6.2 Astra · ultra | 复用系统状态/模型页、过期缓存（含过期临时原件）不伤业务库与在途文件 | 已完成（2026-12-09，代码与隔离容器 / 浏览器验收通过，宿主能力依 O-02，[报告](reports/V39-O-01.md)） |
| V39-O-02 | O | Ubuntu 宿主受控运维执行器与白名单服务受控重启 | O-01 | GPT-6.2 Astra · ultra | 无 Docker socket 挂 `app`、繁忙退避、重启恢复、测试 VM 演练 | 已完成（2026-12-09，一次性 Ubuntu VM、Docker 与共享界面通过；未启用生产运维，[报告](reports/V39-O-02.md)） |
| V39-O-03 | O | 离线更新包校验预检与受控半自动升级（含架构停点） | O-02 | GPT-6.2 Astra · ultra | 签名/SHA-256 预检、快照提示、`Caddyfile.new` 暂停、VM 演练 | 隔离验收通过（2026-12-09，两阶段；默认仅预检，另行启用的半自动升级在一次性 VM 实测。签发、生产与合并另行验收。[报告](reports/V39-O-03.md) / [联合 CI #16](https://github.com/Gognilr/ShangHengSI/actions/runs/48215336025)） |
| V39-Z | 收尾 | 全批联合复核、低配与双端 UI 回归、规范合并、版本 3.9.0、整仓全量与候选归档 | 全部前卡 | NEON · high | 全量退出码 0 + 前端/Rust 构建通过 + 24h 低配观察与截图核对；推标签与升级前问用户 | 已发布（2026-12-11，Codex，[升级与发布记录](../acceptance/V3.9.0升级记录.md)）。[候选联合验收](reports/V39-Z.md)与现场 OA、低配长时观察分开记录。 |
| V391-F01 | 3.9.1 实测修复 | A2、A3、B1、B2、B3、B4、B6、B9 | 3.9.1 验收分支 | Codex | 与同批任务统一走查 Windows 与 Web | 修复已完成，等待统一测试（2026-12-11，Codex，[V391-F01.md](reports/V391-F01.md)） |
| V391-F02 | 3.9.1 实测修复 | A4、B7、B8、C1、C2 | 3.9.1 验收分支 | Codex | 隔离 Mock OA、审计与设置界面、法规全文和权限矩阵 | 已完成本卡隔离验证（2026-12-11，Codex，[V391-F02.md](reports/V391-F02.md)），真实 OA 和联合发布另行验收。 |
| V391-C01 | 3.9.1 云端补修 | OA、文件保存、标书金额、法规、OCR、运维、遮罩范围 | 3.9.1 main bff71d4 | 云端协同 | 同一候选的改动路径专项；现场配置及新桌面包另验 | 云端代码已集成，构建及 7 项浏览器专项通过；待 Docker 与 Windows 原生（2026-12-11，[报告](reports/V391-C01-cloud-fixes.md)） |
| V391-C02 | 3.9.1 界面试点 | OA 动作反馈、意见栏保存和 Windows 托盘右键 | 041800ab | Sol 中等／高 | 同候选 Web、桌面桥和 Windows 原生托盘 | 已集成，前端 2/2 通过；原生托盘待验（2026-12-11，[报告](reports/V391-C02-visual-tray-joint.md)） |

> 注：表中“执行模型与强度”按现行习惯默认 `NEON · high`，具体单卡执行时用户可按需指派任意模型。

V39-Z 补验：合同对比默认同步滚动修复已完成（2026-12-10，Codex，前端构建与隔离浏览器回归通过，[报告](reports/V39-Z-contract-scroll.md)）。

V39-Z 补验：Windows 服务器设置白屏修复已完成（2026-12-10，Codex，本机主窗口与托盘通过打开、关闭和重开，企业预置直连、保存和恢复默认均进入实际服务端登录页，登录后工作台已实测，[报告](reports/V39-Z-server-settings.md)）。

V39-Z 补修：标书初审五类误报已完成（2026-12-10，Codex，五份专项测试共 110 项通过（合并前），[报告](reports/V39-Z-bid-false-positives.md)）。证书告警分级口径见 V39Q-21。

V39-Z 补修：V39Q-21 证书否决证据门与项目日期核对已完成（2026-12-10，云端 Docker 151 项通过，前端构建及证据定位 3/3 通过）；见[专项交付与验证](reports/V39-Z-bid-certificate-basis.md)。

V39-Z 补修：V39Q-22 标书核查台与跨家证据归因已完成（2026-12-10，Codex 云端，Docker 152 项通过，前端构建与 5 项专项通过，[报告](reports/V39-Z-bid-evidence-review.md)）。在独立分支待负责人验收，不自动合并。

V39-Z 补修：V39Q-23 工作台与审核结果界面小修已完成（2026-12-10，两路 GPT-6.2 Sol Ultra，云端前端构建与合成浏览器验证通过，[报告](reports/V39-HF-review-ui-polish.md)）。独立分支待验收。
V39-Z 补验：V39Q-24 证据质量与数据流向（2026-12-10，四路 GPT-6.2 Astra Ultra 云端实现，Docker 专项及前端构建与 Chromium 4 项通过，见[补验报告](reports/V39-Z-evidence-quality.md)）。OCR 同机纯 CPU 虚构冒烟 No-Go、线索试验未接入生产，独立分支待验收。
V39-Z 补修：V39Q-25 合同采纳直接另存工作稿（2026-12-10，GPT-6.2 Astra Ultra；云端已实现并专项验证，[报告](reports/V39-Z-contract-adopt-save.md)）。独立分支待验收，不合并、发布或覆盖原件。

V39-Z 补修：V39Q-28 双端版本更新说明已实现（2026-12-10，GPT-6.2 Astra Ultra，前端构建及合成浏览器专项通过，[交付记录](reports/V39-Z-release-notes.md)）。与实际生产升级、签发和原生壳验收分开。

---

## 二、实施卡

### 第一批 A · 正式桌面客户端

#### V39-A-00 · 现状盘点与同源 WebView / 双侧会话 POC

* **文件**：仓库内只写 `docs/v39/reports/V39-A-00.md` 与 `docs/v39/open_questions.md` 增补；POC 验证代码放仓库外本机目录或临时分支，**不改商衡生产代码**。
* **核查内容**：
  * 盘点 `frontend/src/` 全部网络、预览、下载、`window.open`、打印、路由入口及 `V3.8` 表格组件，输出 `frontend/src/platform/` 最小接口契约。
  * 核查 `fapiao-print-master/` 可复用与不可复用边界（确认 `com.shangheng.si` 无标识冲突、原生下载/打印桥接方案及第三方许可证）。
  * 核查 Windows WebView2 对内置公司公开 `root.crt` 的**两种零手动信任方案**：**首选**通过 WebView2 `ServerCertificateErrorDetected` 底层回调结合内置 `root.crt` 对锁定主机做严格密码学验签（免改系统根证书库，同时验证主文档、XHR 与 `<img>` 子资源）；**备选**由 NSIS 安装期静默自动写入 `LocalMachine\Root`。同时核查 `X-Frame-Options: DENY` / `SameSite=Lax` 在同源加载下的真实表现。
* **必测 POC 停点（不可跳过）**：
  * 在受控内网同源 WebView2 壳中端到端跑通：预置默认地址直达登录页（无证书警告弹窗、不手动导证）→ 登录 / 强制改密 / 401 / 403 → 上传进度（含大文件）→ 标书 `<img :src>` 预览 → 附件下载与打印 → V3.8 合并表格确认页。
  * **双侧会话联动必测**：验证 WebView2 会话与 Rust 独立设备凭据归属同一设备会话；**用缩短有效期模拟隔夜**、**实测电脑重启恢复**、**实测退出/改密/强踢/停用后两侧均被服务端 401 拒绝**。
* **产出与停点**：出具一页 POC 报告（含选定客户端版本号策略、平台适配接口、Tauri capability 最小清单），停下交用户确认后启动 `V39-A-01`。

#### V39-A-01 · 正式桌面客户端骨架、平台适配层与持久设备会话

* **文件**：
  * 新建 `desktop/`（`src-tauri/Cargo.toml`、`tauri.conf.json`、`capabilities/`、`src/{main,lib,config,session,tray}.rs` 等，按 `A-00` 定案）；
  * `frontend/src/platform/{contracts,web,desktop,index}.ts`、`frontend/src/stores/auth.ts`、`frontend/src/views/settings/Personal.vue`、`frontend/src/views/Login.vue`；
  * `backend/app/auth/{router,schemas,service}.py`、`backend/app/security/sessions.py`、`backend/app/admin/data.py`（设备会话有效期系统配置项，如有）、`backend/app/db/models.py`、一项 Alembic 迁移（`0065_...`）及 `backend/tests/test_auth.py`。
* **核心实现**：
  * 服务端新增受控桌面持久设备会话模型与签发/续期/撤销接口（默认 30 天，管理员可配 7–90 天，仅存令牌 SHA-256，与 WebView 会话归属同一逻辑设备；`Personal.vue` “登录设备”列表清晰区分桌面端与浏览器并支持单端踢出）；普通 Web 8 小时策略与 `touch=False` 规则不变。
  * Rust 客户端实现出包注入默认服务器地址与内置 `root.crt`（源码不含真实内网 IP/证书），双击打开直达登录页、零手动证书信任（按 `A-00` 选定方案落地，严禁“忽略全部证书错误”）；在登录页角落与托盘菜单提供低调的“服务器设置 / 切换服务器”本地窗口（切换自动注销并隔离缓存）；单主机白名单同源主窗口、Windows Credential Manager / DPAPI 设备凭据存取。
  * 不改动 `fapiao-print-master/` 与现有 Web 正常构建部署。
* **验收**：Docker 跑 `test_auth.py` 验证设备会话签发、续期、改密/停用/单端踢出同步失效；`npm --prefix frontend run build` 与 `desktop/` Windows 构建通过；本机实测安装后零手动配置直达登录页、非法证书被拒绝、改密、强制下线与切换服务器。

#### V39-A-02 · 工作台首页改版、全业务兼容适配与原生能力

* **文件**：`desktop/src-tauri/src/{tray,autostart,single_instance,notify,download,print}.rs`、`frontend/src/components/assistant/WorkbenchHome.vue`、`frontend/src/views/Assistant.vue`、`frontend/src/platform/` 及受原生下载/打印/`window.open` 影响的最小前端调用点（如 `frontend/src/utils/save.ts`、`frontend/src/views/ConfirmWorkbench.vue`、`frontend/src/components/invoice/print/useInvoicePrint.ts`）。
* **核心实现**：
  * **工作台首页改版（`V39Q-13`，Web 与桌面端共用）**：去掉与左侧栏重复的 4 张模块大卡片；顶部收紧为轻量化问候与出口信任条；中间聚焦「待你处理」清单（最多 5 条，保留迷你往返线与一键按钮，无待办时仅一行清爽空态提示不留死白）；底部居中固定工作台问答输入框（宽 760）+ 紧贴其上的 4 个快捷开始小胶囊，发出首条消息转入对话页时输入框位置原地不动。
  * 单实例锁（重复启动唤起主窗口）、关闭窗口最小化到托盘（首次提示行为）、托盘菜单（打开、发票夹状态占位、检查更新、服务器设置、退出登录、完全退出）与多维状态图标/文字提示。
  * 可选开机自启（默认关，未登录不访问企业数据）；原生保存对话框与打印体验适配；`window.open` 站内路径站内开窗、外链交系统浏览器。
  * 原生桌面通知脱敏（不展示完整票号/金额/人名，点击前先验会话与权限再跳转）。
* **验收**：同一虚构账号、相同数据、有效视口与浅色/夜幕主题下，对照走查 Web 与 Desktop 的登录、工作台、审核、合同对比、标书、纪要、翻译、发票管家、历史、设置（含 V3.8 表格确认页与预览导出），确认结构、样式与交互一致，零新增桌面业务页面副本。

#### V39-A-03 · 正式客户端独立签名更新通道

* **文件**：`desktop/src-tauri/{tauri.conf.json,src/update.rs}`、`deploy/Caddyfile`、`deploy/scripts/build_release.sh`（可选追加正式客户端发布参数，保持现有独立发票四包不变）、`backend/app/auth/router.py` 或 `/api/v1/client/version` 兼容接口、`frontend/src/platform/`。
* **核心实现**：
  * 复用内网 Caddy HTTPS 提供正式客户端独立发布目录与更新元数据（如 `/downloads/desktop/`，严禁影响既有 `/downloads/windows/ShanghengInvoice-*` 与 `/api/v1/invoice/windows-client`）。
  * 采用 Tauri updater 签名校验，签名私钥离线保管、不进仓库或服务器公开目录；拒绝未签名或验签失败包；不访问外网。
  * 元数据记录客户端版本、适用架构、最低兼容服务端版本；发现新版本提示更新说明，安装前安全停止后台任务并落盘队列；不兼容时明确提示不循环重启。
* **验收**：本机内网模拟合法签名升级成功、篡改包/签名错误被拒绝且保留原安装；核验既有独立发票四包下载路径 200 且 SHA-256 不变。

#### V39-A-04 · 客户端轻量化、WebView2 后台资源释放与第一批 A 低配实机验收

* **文件**：`desktop/src-tauri/src/{lib,tray,download,lifecycle}.rs`（按需拆分）、`desktop/src-tauri/build.rs`、`frontend/src/platform/{contracts,web,desktop}.ts`、`frontend/src/components/DocPreview.vue`、`frontend/src/components/meeting/MeetingRecorder.vue`（及上传/编辑态轻量忙态守卫上报）、`docs/v39/reports/V39-A-04.md`。
* **核心实现**：
  * **WebView2 前后台两级释放（`V39Q-18`）**：基于离线已备的 `webview2-com 0.38.2`，关闭主窗口进托盘（且无活动忙态守卫）时调用 `ICoreWebView2_19::SetMemoryUsageTargetLevel(LOW)` + `ICoreWebView2_3::TrySuspend()`；持续托盘长闲置（如 ≥15 分钟且无活动守卫）时销毁主窗口释放渲染进程，点击托盘后重建窗口并经 `V39-A-01` `resume-ticket` 无感恢复登录与最近路由；唤醒时 `Resume()` + 恢复正常内存级别。
  * **活动任务守卫**：前端通过最小 IPC 维护忙态引用计数（录音、上传、下载、确认页未保存编辑），活动期禁止挂起与销毁，不牺牲正在进行的工作；退出登录/撤销设备时立即清理可见敏感内容并停止后台请求。
  * **消除 Base64 保存拷贝**：将 `desktop_save_file` 升级为 Tauri 2 原始二进制 IPC（`tauri::ipc::RequestBody::Raw`）直接写盘，消除导出文件在 JS 与 Rust 间 Base64 膨胀与多次复制。
  * **前端大文档画布回收**：在 `DocPreview.vue` 补充离屏 `<canvas>` 视口窗口回收（保留可视页及前后各 4 页，滚远页清零像素缓冲，切换文件释放非当前 `pdfDocs`），复用既有懒加载路由与 `appearance.ts` 自动动效降级。
* **验收（第一批 A 交付停点）**：
  * 在真实低配办公机（4GB/8GB）与主流机上，按「商衡专属进程树（Rust + 商衡 WebView2 子进程）私有提交字节与工作集」实测并记录：冷启动、登录、普通合同审核、大型标书预览并退出后回落、托盘一级挂起与二级销毁释放及唤醒恢复耗时、连续开关窗口无持续内存泄漏、录音/上传中不误挂起，据此定案正式性能验收阈值；
  * `cargo test --offline`、`cargo build --offline` 与 `npm --prefix frontend run build` 通过。**至此第一批 A 独立验收，可交付试运行。**

---

### 增补 D-01 · 服务端合同审核建议自动应用（Web + Desktop 共用）

#### V39-D-01 · 合同审核建议自动应用与 DOCX 原生修订版闭环

* **文件**：
  * 新建 `backend/app/export/revised_docx.py`、复用 `backend/app/export/docx_anchor.py` / `annotated_docx.py`、`backend/app/export/router.py`、`backend/app/export/schemas.py`（如有）、新建 `backend/tests/test_revised_docx.py`；
  * `frontend/src/api/report.ts`、`frontend/src/components/result/ExportButton.vue`、`frontend/src/components/FindingCard.vue`、`frontend/src/components/workspace/RunResult.vue`、`frontend/src/views/ReviewResult.vue`、新建 `frontend/src/components/result/RevisionConfirmDialog.vue`（严格衡线样式与令牌）。
* **核心实现**：
  * **纯服务端唯一修订引擎（严禁客户端重复建设）**：复用 `docx_anchor.py` 的 `load_anchors` / `locate` / `split_runs`、`annotated_docx.py` 的原包部件逐字节保留机制，以及 `review/service.py` + `restore.py` 的 `use_discussed` / `clause=True` 还原检查。
  * **预检与生成双接口**：`POST /api/v1/runs/{rid}/revisions/preview` 与 `POST /api/v1/runs/{rid}/revisions/generate`（校验 `owner_id`、`use.export`、`file_sha256` 与轮次/问题归属）。仅修改 `word/document.xml`，构造全局唯一 `w:id` 的标准 `<w:del>` / `<w:ins>`（作者 `商衡SI`，继承原 `w:rPr` 格式），同段落无冲突多条按偏移倒序应用。
  * **确定性拒止与双态回环校验**：缺失型条款、未精确锚定、未还原/字面风险 `marks`（未经确认修正）、多段换行、同段重叠冲突一律拒绝猜改并返回明确原因码；生成后内存重开验证「拒绝新增修订 == 原文」「接受新增修订 == 预期正文」「其他部件逐字节不变」，失败 500 不输出文件；不落服务器长卷，审计 `export_revised` 仅记计数与原因类型。
  * **共享衡线 UI**：在既有 `ExportButton.vue` 下拉菜单新增「修订版：{文件名}」并在 `FindingCard.vue` 增加轻量联动入口；确认抽屉/弹窗仅展示所选条目原文/建议差异（红删青增 CSS 变量、衡青主按钮、灵紫 AI 标签）、冲突与不可应用原因；严格区分「服务端已生成」与「客户端已实际保存」，取消保存或失败绝不误报成功。
  * **防阻塞保护（`V39Q-16`）**：若实作中发现超出预期的 OOXML/兼容技术阻塞，立即向负责人汇报并建议顺延至第二批 I 之后，绝不无故影响发票夹及 OA 防重报节奏。
* **验收**：Docker 专项跑通 `test_revised_docx.py`（虚构合同覆盖单 run、跨 run、同段多条、重叠冲突、重复句上下文、表格单元格、缺失/未还原/域/超链接/已有修订拒止、双态回环校验与越权 404/403）；Word 与 WPS 实机打开确认修订痕迹可逐条接受/拒绝且原件未变；提供 Web/Desktop 浅色、深色、字号缩放与 1366/1440 真实运行截图走查一致。

---

### 第二批 I · 致远 OA 同步与发票夹防重报

#### V39-I-01 · 企业发票身份库、HMAC 轮换扩展、显式权限与查重核心

* **文件**：
  * `backend/app/db/models.py`、一项 Alembic 迁移（新增 `invoice_identities`、`invoice_sources`、`invoice_oa_connections`、`invoice_oa_templates`、`invoice_oa_orders`、`invoice_oa_attachments`、`invoice_order_links`、`invoice_sync_state`、`invoice_risk_events`）；
  * `backend/app/security/permissions.py`、`frontend/src/utils/permissions.ts`、`backend/app/security/{crypto,rotate}.py`；
  * 新建 `backend/app/invoice_folder/{__init__,identity,matcher,service,schemas,router}.py`；
  * `backend/tests/{test_permissions,test_rotate_key}.py` 及新建 `backend/tests/test_invoice_folder.py`。
* **核心实现**：
  * **四项显式权限**（`use.invoice_folder`、`content.invoice_audit`、`sys.invoice_oa`、`sys.ops`）：显式排除出 `BUILTIN` 默认角色；验证旧库升级、新装与角色补建均不自动授予任何已有角色；保持现有审核任务 `owner_id` 404 不变。
  * **身份与加密索引**：规范票号（数电 20 位 / 传统代码+号码等，全部字符串保前导零与负号、金额 `Decimal`），HKDF 派生域分离密钥计算 HMAC 索引，敏感票面字段 AES-256-GCM 加密；唯一身份键不含公司字段。
  * **主密钥轮换扩展**：同步扩展 `rotate.py` 的 `rotate_key()` 与 `verify_key()`，解密身份密文并重算 HMAC 索引，确保轮换前后历史查重零失配。
  * **确定性查重引擎与防误报规则**：按 [design/architecture.md](design/architecture.md) 4.3 节矩阵实现正常静默、本地重复、OA 已支付高风险、OA 已结束未确认支付提醒、本地既有票后续关联单张 OA 单静默更新、跨报销单风险（同单多附件不误报）、首次历史基线、迟到 OA 同步补发与识别失败不判通过；普通经办仅见最小命中证据，审计权限见两家公司全部风险；核实操作仅确认本次事件不删历史。
  * **独立入站解析接口**：复用 `backend/app/invoice/recognize.py` 做单票/受限批量入站解析，文件仅走内存或独立限额短时加密暂存，解析后即毁，不动旧 `/api/v1/invoice/batches` 与 `invoice_mem`。
* **验收**：Docker 专项跑通 `test_migrations.py`、`test_permissions.py`、`test_rotate_key.py` 与 `test_invoice_folder.py`（覆盖虚构数电/传统/红票/一文件多票/跨公司/主密钥轮换后查重命中/越权 403）。

#### V39-I-02 · 致远 OA 五接口只读适配器、后台配置诊断与服务器出口实测

* **文件**：
  * 新建 `backend/app/invoice_oa/{__init__,client,mapper,config_service,router}.py`；
  * `backend/tests/test_no_network_imports.py`（仅放行 `invoice_oa/client.py`）、新建 `backend/tests/test_invoice_oa.py`；
  * `frontend/src/api/invoiceOa.ts`、`frontend/src/views/settings/InvoiceOa.vue`、`frontend/src/router/index.ts`、`frontend/src/views/settings/SettingsLayout.vue`。
* **核心实现**：
  * 严格按配套 [致远 OA 实测技术手册](ShangHengSI_V3.9_致远OA接口配置与实测技术手册.md) 实现固定五条只读接口（`/rest/token`、`/rest/flow/FromFinish/{template}/{start}/{end}`、`/rest/flow/data/{flowId}`、两参数 `/rest/coll/attachments/{flowId}/0`、`/rest/attachment/file/{fileId}`），禁跨主机重定向、强校验仅允许配置的受控内网主机/协议/端口、64 位负数 ID 全程字符串、校验 HTTP 状态与业务 `success/code/message`、401 与 2248 分开处理、下载校文件头与长度；token 与密码绝不落日志、不回显。
  * CAP4 字段映射支持默认显示名与按模板覆盖，用 `电子发票附件.value` 精确匹配附件 `subReference` 取 `fileUrl`；不保存整份表单 JSON、不采银行账号与审批意见。
  * 设置页新增“发票与 OA”分页（`sys.invoice_oa`，衡线视觉）：连接配置、两公司模板与字段映射、测试连通前不覆盖有效密码、**分步诊断**（网络 → REST 登录 → 模板列表 → 样本正文 → 映射 → 附件列表 → 绑定人员登录 → 附件下载，空结果标“未验证”非通过）。
* **验收与停点**：
  * Docker Mock 测试覆盖成功、401、2248、空列表、附件 `subReference` 不匹配、非 PDF 错误页、跨主机重定向拦截与日志脱敏检查。
  * **现场停点**：在获授权的商衡服务器实际出口，使用专用只读绑定账号复验一个碳材料模板样本并记录脱敏回执（不落真实财务内容与凭据），确认通畅后进入 `V39-I-03`。

#### V39-I-03 · OA 历史与增量后台同步、支付复查与低优先级 OCR

* **文件**：`backend/app/invoice_oa/{sync,job}.py`、`backend/app/worker.py`（注册周期任务与低优先级 OCR 避让）、`backend/app/invoice_folder/service.py`、`frontend/src/views/settings/InvoiceOa.vue`、`frontend/src/views/Invoice.vue`（或共享风险/覆盖组件）、`backend/tests/test_invoice_oa_sync.py`。
* **核心实现**：
  * 复用 `worker` 队列与周期任务：支持按历史起始日期分窗全量拉取（可暂停/继续、断点持久化、边界重叠幂等去重、失败不推进覆盖游标）；增量默认 5 分钟回扫最近窗；未确认支付单据默认 30 分钟限流复查，近期已支付按日滚动复查；默认下载并发 1、退避重试、单模板故障不阻断另一模板。
  * 附件解析复用 `backend/app/invoice/recognize.py`：细分为**非发票跳过**、**暂不支持/待核验（加密/一页多票）**、**下载/系统失败（重试）**；附件下载走内存/短时加密暂存，解析完成即清理原件不落长卷。
  * **OCR 避让**：OA 历史附件需占 `worker.ocr_slot()` 时主动避让主线合同/标书任务，支持配置历史回溯 OCR 时段或限流；纯文字 PDF/XML/OFD 快速直通。
  * 同步完成后调用 `invoice_folder` 查重核心触发跨报销单风险与迟到历史风险；管理页与发票夹清晰展示“OA 历史覆盖起始日期”、最近成功时间与异常计数。
* **验收**：Mock 多窗口重入幂等、附件下载失败不推进覆盖、未支付变已支付自动更新状态、同单多附件不报多单、两单同票报跨单风险、单模板断线不影响另一模板、主线解析任务优先抢占 OCR 锁。

#### V39-I-04 · 桌面端本机发票夹监听、离线队列与风险预警（第二批 I 交付停点）

* **文件**：
  * `desktop/src-tauri/src/{watcher,queue,invoice_folder}.rs`；
  * `frontend/src/views/Invoice.vue`、`frontend/src/components/invoice/`（共享“发票夹”页签：监听状态、OA 覆盖范围、待处理风险、全部收录、识别异常、最小证据详情与核实操作）、`frontend/src/components/assistant/WorkbenchHome.vue`（将待处理发票查重风险汇入工作台中央「待你处理」清单）、`frontend/src/api/invoiceFolder.ts`、`frontend/src/platform/`。
* **核心实现**：
  * **本机目录监听**：每用户/每设备一个绑定根目录（可配递归，默认递归），检测并提示/拒绝网络映射盘（SMB/NAS）与越界符号链接；支持 PDF/OFD/XML/JPG/PNG（及沿用现有安全限制的 ZIP）；监听增删改重命名，防抖并校验文件写入稳定（锁定重试）后算 SHA-256；同文件目录内移动/重命名不重复收票，复制到新路径建立新收录事件，文件删除保留历史身份；不把商衡内部缓存写入用户监听目录。
  * **首次基线与补扫**：首次绑定目录建立历史基线不批量误报；休眠、断网、进程重启后自动补扫校对；离线待提交队列用轻量加密本地文件持久化（按服务器实例与用户隔离），重连且会话有效后自动续传。
  * **静默与预警**：正常不重静默；命中风险时写应用内待处理列表并触发脱敏桌面通知（批量异常合并通知），点击先校验会话与权限直达风险详情；同步将有权限用户的待处理发票风险汇入工作台中央「待你处理」区（点“去核实”直达证据抽屉）；Web 端持有权限时共用风险与证据组件，并明确标示“本地目录监听仅在正式桌面端可用”。
* **验收**：用虚构发票样本端到端实测：日常新票静默、重复复制提醒、重命名不报、删除留痕、写入未完成重试、断网入队重连补查、命中 OA 已支付/跨公司记录主动预警、本地既有票后续关联单张 OA 单静默更新；Web 与 Desktop 风险页共用组件无副本。**至此第二批 I 独立验收，可交付防重报试运行。**

---

### 增补 D-02 · 本地文件保留、独立加密临时区与跨端重关联

#### V39-D-02 · 本地文件保留模式、独立加密临时区与跨端 SHA-256 重关联闭环

* **文件**：
  * `backend/app/db/models.py`、一项 Alembic 迁移（`TaskFile` 新增 `storage_mode`、`temp_expires_at`、`temp_deleted_at`、`temp_last_used_at`）；
  * `backend/app/config.py`（`TEMP_FILES_DIR`）、`backend/app/tasks/{storage,pipeline,service}.py`、`backend/app/assistant/{router,schemas,service}.py`、`backend/app/export/{annotated_docx,revised_docx}.py`、`backend/app/admin/{settings_store,data}.py`（1–72 小时默认 24 小时临时原件空闲过期配置）；
  * `backend/app/backup/{references,restore,retention}.py`、`backend/app/security/rotate.py`、`backend/app/worker.py`（注册临时原件空闲清理周期任务）、`backend/tests/{test_migrations,test_backup,test_retention,test_rotate_key}.py` 及新建 `backend/tests/test_local_retention.py`；
  * `desktop/src-tauri/src/{file_binding,lib}.rs`、`desktop/src-tauri/build.rs`；
  * `frontend/src/platform/{contracts,web,desktop}.ts`、`frontend/src/views/{Review,Login}.vue`、`frontend/src/components/assistant/WorkbenchHome.vue`、`frontend/src/components/workspace/{ReviewPane,RunResult}.vue`、`frontend/src/components/DocPreview.vue`、`frontend/src/views/settings/Data.vue`。
* **开工前置停点**：先提交现有审核入口/结果页截图与新增保留方式控件、存储标记、缺件/冲突 `SiNotice` 的低成本落位示意，经负责人确认后再编码（`V39Q-19`）。
* **核心实现**：
  * **三维度独立与默认策略（`V39Q-17`）**：文件保留模式（`server`/`local`）与终端类型、AI 外发策略（含 `local_only`）完全独立；Desktop 新建审核初始默认「服务器保留」，可切换为「本地保留」并按账号与服务器实例记住上次选择（首次切换给明示对比说明，后续不重复弹窗）；Web 维持服务器保留且不展示不可用开关。
  * **独立加密临时区与解耦**：`storage_mode='local'` 原件及转换副本落入 `TEMP_FILES_DIR`（主密钥 AES-256-GCM 磁盘流式加密，不走 tmpfs 防 OOM，绝不入 `/data/files` 或长期备份包）；`backup/references.py`、`backup/restore.py` 与 `security/rotate.py` 同步解耦；临时清理仅置 `temp_deleted_at` 删除临时副本，不置 `original_deleted_at`、不清空 `DocNode.text_enc`，确保历史结果、原文节点、追问与报告导出全部正常。
  * **1–72 小时空闲过期与防竞态**：复用「设置 → 数据」数据保留期区块配置临时原件空闲过期时间（默认 24 小时，1–72 小时可调）；仅实际使用原件的业务活动刷新空闲时间（心跳与状态轮询绝不延长）；清理、在途引用与重传之间通过 `TaskFile` 行级锁与作业状态校验杜绝竞态。
  * **桌面端绑定、流式上传与全场景重关联**：Rust 侧以 DPAPI 加密持久化按 `server_origin + user_id` 隔离的本地绑定（绝不落日志、URL 或普通 JS 存储），支持原生选择、流式 SHA-256、WinHTTP 流式上传与打开文件/所在目录；完整覆盖原件匹配、移动/删除保留历史重关联、内容修改（SHA-256 变更）拒绝旧建议并引导新稿复审（`prev_file_id`）、U 盘/网络盘暂不可达保留绑定、换电脑及 Web 临时提供匹配原件（绝不隐式转长期保存）。
  * **最小文案修正（`V39Q-19`）**：新增界面统一使用「当前电脑」「公司服务器」「外部 AI」；对登录页、工作台及 `Review.vue` 做最小范围修正（如「原件不出公司内网」、文件审核入口「文件由公司内网服务器读取和脱敏；需要 AI 审核时，经你确认后仅发送脱敏内容。」），保留衡线视觉与 `local_only` 安全语义不变。
* **验收**：Docker 专项跑通 `test_local_retention.py`、`test_migrations.py`、`test_backup.py`、`test_retention.py`、`test_rotate_key.py`（覆盖临时区不进备份、在途不清理、轮询不续期、清理后历史/节点/报告完好、重传竞态保护、SHA-256 错稿拒绝、越权 404）；实测移动/删除/改稿/U盘离线/换机/Web 临时提供闭环；提交 Web 与 Desktop 浅色、深色、字号缩放、动效与缺件/冲突状态真实截图验收。

---

#### V39-I-09 · 在途监控与人工异常分区

* 范围为 invoice_oa 的 archive_scan、state 和同步测试，前端 invoiceSync、InvoiceSyncPanel、OaParameterHelp，本计划及报告。仅调整统计和展示，排除现场探测 09。
* 验证后合并推送升级。保留手动操作，区分自动检查和人工核对。

#### V39-I-08 · 查新隔离与附件兼容

* 范围为 backend/app 的 worker、db/jobs、invoice_oa 下的 client、sync、state、attachments、archive_scan、job 及相关测试，本计划、问题单与报告。
* 查新不阻塞于识别，确认异模板后停止重试，兼容 JFIF 与 ZIP 内错标图片。双流程现场通过后合并推送升级，OA 只读，排除 09。

#### V39-I-07 · 在途目录连续翻页与积压续跑

* 文件为 backend/app/db/models.py、迁移 0078，invoice_oa 下的 client、sync、archive_scan、config_service、job、state，相关专项测试，frontend/src/api/invoiceSync.ts、components/invoice/InvoiceSyncPanel.vue、views/settings/InvoiceOa.vue，运维配置说明、本计划、问题单与报告。
* 已授权模板按 100 条连续查新，分离发现和处理，持久去重、失败恢复、补扫及积压展示。只在本机隔离验证，禁止生产写入、部署和 09。

#### V39-I-06 · 在途参数自动识别与只读验证

* 文件为 backend/app/invoice_oa 下的 client.py、archive_check.py、config_service.py、router.py，backend/tests/test_invoice_oa.py，frontend/src/api/invoiceOa.ts、views/settings/InvoiceOa.vue、components/invoice/OaParameterHelp.vue，致远 OA 接入与 CIP 回调配置说明、本计划、问题单与报告。
* 自动识别只填草稿。保留手工配置。现场限已授权的两个流程，只读、内存验证，禁止部署、写入或执行 09。

#### V39-I-05 · 预归档在途查重和撤销复查

* 文件范围为 backend/app/invoice_oa 下的 client、config_service、sync、job、state，db/models.py、迁移 0077，invoice_folder/service.py、preview.py，相关专项测试，frontend/src/api/invoiceOa.ts、invoiceSync.ts、components/invoice 下的 OaParameterHelp.vue、InvoiceSyncPanel.vue、FolderEvents.vue、FolderInvoiceDrawer.vue 与 views/settings/InvoiceOa.vue，本计划、问题单和报告。
* 仅在隔离环境验证。新入口默认关闭，按模板匹配，撤销保留历史，已支付和状态不明交人工。现场启用另行确认。

### 第三批 O · 管理员轻量化运维与受控半自动升级

#### V39-O-01 · 系统运维只读监控、真实模型/服务状态与安全缓存清理

* **文件**：
  * 新建 `backend/app/ops/{__init__,service,cache,router}.py`；复用 `backend/app/admin/data.py` 与 `backend/app/local_models.py`；
  * `frontend/src/api/ops.ts`、`frontend/src/views/settings/Ops.vue`、`frontend/src/router/index.ts`、`frontend/src/utils/permissions.ts`、`frontend/src/views/settings/SettingsLayout.vue`；
  * `backend/tests/test_ops.py`。
* **核心实现**：
  * 设置页新增“系统运维”分页（`sys.ops`，遵循衡线视觉，原有“数据”与“模型”页不退化），按真实进程与部署状态展示：版本、运行时间、队列深度、CPU/内存/磁盘（容器内可读部分先展示，宿主机指标与服务容器状态在 `O-02` 接入执行器后自动补齐；无 GPU 不展示 GPU 探测）、本地模型清单及校验状态（`local_models.inspect_models`）、各缓存分类占用预估。
  * **安全缓存清理**：分类列出可再生过期缓存（如过期 `invoice_mem` 批次、过期临时解析残留、以及 `V39-D-02` 已过期且无在途引用的 `TEMP_FILES_DIR` 临时副本），清理前展示预计释放空间与影响说明，后端严格白名单路径校验，**严禁触碰在途 `/spool`、活跃临时原件、`files_data`、数据库、企业发票身份库与备份目录**；清理操作写审计日志。
* **验收**：普通账号与仅持业务权限账号请求 `/api/v1/admin/ops/*` 全部 403；清理过期缓存后验证 `files_data`、在途文件与企业发票身份库完好无损；前端构建通过。

#### V39-O-02 · Ubuntu 宿主受控运维执行器与白名单服务管理

* **文件**：
  * 新建 `deploy/ops-agent/{ops_agent.py,aireview-ops.service,install_ops_agent.sh}`（Python 标准库，无第三方重依赖）；
  * `deploy/docker-compose.yml`（仅挂载权限受限的宿主机 Unix socket 目录给 `app`，**绝不挂 Docker socket**）；
  * `backend/app/ops/{agent_client,service,router}.py`、`backend/tests/test_no_network_imports.py`（仅放行 `ops/agent_client.py` 的本地 Unix socket 通信）、`backend/tests/test_ops.py`；
  * `frontend/src/views/settings/Ops.vue`。
* **核心实现**：
  * **受控执行器**：Ubuntu systemd 管理，以最小可行权限监听受限 Unix socket；仅接受固定结构化 JSON 请求（`action`、`target_id`、`job_id`），白名单校验固定部署目录与商衡白名单服务（`app`、`worker`、`web`、`converter`、`transcriber`、`translator`，`db` 只读健康禁重启），通过固定 `argv` 执行，严禁 shell 拼接、任意路径或任意命令；任务状态持久化到宿主机独立目录（不依赖即将重启的 `app`），维护操作全局互斥。
  * **真实进程边界运维**：
    * 采集宿主机 CPU/内存/磁盘与白名单容器运行状态、只读脱敏日志摘要（限最近 N 行与长度，过滤密钥/token/敏感信息）；
    * `app`/`worker` 内的 NER/向量/OCR 明确提示“需受控重启所属服务”，绝不造假“卸载模型”按钮；`transcriber`/`translator` 按实际 Profile 启用状态提供启停/重启（未启用显示未部署不提供执行按钮，保留 `network_mode: none`）；
    * 受控重启前先查活动任务：默认繁忙时拒绝或等待收尾，管理员二次确认后执行并写审计；重启 `app`/`web` 前界面提示短暂断线并在恢复后回读执行结果。
* **验收**：单元测试验证非白名单目标/动作/越权参数全部拒绝；在测试 Ubuntu VM 上演练 systemd 部署、只读状态、脱敏日志、空闲与繁忙受控重启及断线重连查进度，确认 `app` 容器内无 Docker socket。

#### V39-O-03 · 离线更新包校验预检与受控半自动升级（含架构停点）

* **文件**：
  * `deploy/scripts/build_release.sh`（补充离线发布包签名生成步骤与文档说明）、`deploy/ops-agent/ops_agent.py`、`backend/app/ops/{update,router}.py`、`frontend/src/views/settings/Ops.vue`、`docs/ops/运维说明.md`、`backend/tests/test_ops.py`。
* **架构停点（先评估再决定半自动触发深度）**：
  * 第一阶段必做：**更新包上传/选择至专用暂存目录 + 完整预检**（核对版本、基础镜像沿用要求、可用磁盘空间、SHA-256 与离线发布包签名验证，拒绝未签名、路径穿越或非受控归档；展示清晰的前置检查清单：PVE 快照提醒、备份状态、升级影响与恢复手册指引）。
  * 第二阶段经评估与测试 VM 验证后启用：**受控半自动调用现有 `upgrade.sh`**——管理员完成二次确认（明确勾选已做 PVE 快照与停机窗口）后，由宿主执行器以维护互斥锁独立调用固定 `upgrade.sh`；脚本保持原保护机制，**若检测到 `Caddyfile.new` / `caddy/*.new` 变动立即标记暂停状态交由管理员人工核对**；客户端断线不影响执行，恢复后展示健康检查结果、回退说明与日志摘要（涉及不可逆迁移时不自动覆写库，仍按恢复手册操作）。若测试评估认为远程触发部署的运维风险或复杂度过高，则在本卡停点向用户汇报并停留在“预检 + SSH 指引”。
* **验收**：测试 VM 演练合法签名包预检与半自动升级、伪造/损坏签名包被拒绝、客户端断线任务继续、`Caddyfile` 变动时正确停在人工核对提示；严禁未获授权操作生产服务器。

---

### 收尾 · 联合验收与 3.9.0 候选交付

#### V39-Z · 集中复核、规范合并、版本 3.9.0、整仓全量与候选归档

* **文件**：`docs/v39/`、`docs/SPEC.md`、`docs/design/frontend.md`（同步更新 8.1/8.2/8.4 最小文案与工作台改版构图、8.4 修订版与存储标记、8.12/8.9 发票夹与运维入口）、`docs/ENGINEERING.md`、`AGENTS.md`、`docs/ops/运维说明.md`、`frontend/src/views/Login.vue` 及发布归档元数据。
* **交付与验收**：
  * 逐卡复核 A/D/I/O 全部报告、`open_questions.md` 与第三方许可证（含新桌面端 Rust/NSIS 依赖清单）；确认唯一前端源码无业务副本、无硬编码颜色、无敏感凭据或真实财务样本进入仓库、正式客户端零内置重型计算与 AI 模型。
  * 复核 `V39-A-04` 低配办公机实测与代表性长时托盘观察（建议 24h）及 `D-01`/`D-02`/A/I/O 联合回归与双端 UI 截图一致性。
  * 将 V3.9 最终变更（桌面客户端与轻量化资源生命周期、持久设备会话、DOCX 原生修订版、本地文件保留与独立加密临时区、企业发票夹与 OA 只读内网边界、四项显式权限、HMAC 轮换、宿主受控执行器与双更新通道）合并入 `docs/SPEC.md` 对应章节；同步更新 `SPEC.md`、`docs/ENGINEERING.md`、`Login.vue` 版本号为 `3.9.0`。
  * **在同一候选提交上集中验证一次**：
    * `npm --prefix frontend run build`（退出码 0）；
    * `desktop/` 与 `fapiao-print-master/` Windows 构建均通过（退出码 0）；
    * Docker Python 3.12 + `aireview-db`（pgvector）整仓全量 `pytest -q`（落盘并独立回读退出码 `0`）。
  * 按原规范构建 `3.9.0` 离线发布包（及自 `3.8.0` 的增量包）与正式桌面端签名安装包，校验 `SHA256SUMS`。出具 `docs/v39/reports/V39-Z.md` 后停下，等待用户授权推送 `v3.9.0` 标签及升级 `172.16.11.252`。

---

## 三、开工前确认记录

以下各项已于 2026-12-08 经用户确认（`V39Q-10`、`V39Q-13`、`V39Q-14`），正式启动 `V39-A-00`：

1. **计划范围与三批节奏**：认可按 **第一批 A（正式桌面客户端）→ 第二批 I（OA 与发票夹）→ 第三批 O（轻量化运维与半自动升级）→ V39-Z** 串行推进、分批验收。
2. **新增界面入口**：不新增左侧一级侧栏；同意在“发票管家”内新增“发票夹”页签，在“设置”内新增“发票与 OA”（`sys.invoice_oa`）与“系统运维”（`sys.ops`）两个分页。
3. **正式客户端基础设定**：同意应用标识暂定 `com.shangheng.si`、首期仅提供 Windows x64 NSIS 安装包、桌面持久设备会话默认 `30 天`（管理员可配 `7–90 天`）。

以下增补取舍已于 2026-12-08 经产品负责人确认（`V39Q-16`～`V39Q-19`），正式并入本计划：

4. **增补执行顺序**：确认采用 `A-03 → A-04（第一批交付）→ D-01（DOCX 修订版）→ I-01～I-04（第二批交付）→ D-02（本地原件生命周期）→ O-01～O-03（第三批交付）→ Z`；`D-01` 为双端共用服务端修订能力，遇超预期阻塞可建议顺延，不得无故影响发票夹及 OA 防重报。
5. **Desktop 默认保留模式**：采用方案 A——初始默认「服务器保留」，可切换为「本地保留」并按账号与服务器实例记住上次选择，首次切换明示差异、后续不重复弹窗；保留模式与终端类型、AI 外发策略相互独立。
6. **临时加密原件空闲过期**：默认 `24 小时`，管理员可在 `1～72 小时` 配置；仅实际使用原件的业务活动刷新空闲时间（心跳与轮询不续期），在途/处理中不清理，不进长期备份，不影响保留期内审核结果与讨论，重关联强制校验 SHA-256 并防清理/引用/重传竞态。
7. **文案、轻量化与 UI 一致性**：新增界面统一使用「当前电脑」「公司服务器」「外部 AI」，仅对登录页、工作台、文件审核入口做最小范围文案防误解修正（不做全站机械替换，不改 `local_only` 安全语义）；严守服务端唯一计算、客户端零重模型与《澄明二版·衡线》UI 一致性，新增界面验收附真实运行截图。

V39-Z 补修：V39Q-26/27 两项代码停点在联调候选 `684992c8` 修复并复验，V39Q-28 同一树通过前端及 Docker 联调；详情见[升级前复验](reports/V39-Z-release-stops.md)。整仓主线冒烟及正式签发、现场验收独立记录。

| 补修任务 | 内容 | 状态 |
| --- | --- | --- |
| V39-Z 3.9.1 | Windows 自动检查与应用内发布、管理员通知、发票夹和离线模型入口 | 已完成本地验收候选（2026-12-11，Codex，[报告](reports/V39-Z-391-acceptance.md)），待用户验收 |
| V391-P01 | 独立发票打印工具导入即分组、每组独立纸型与输出、区分同名多页票面 | 云端候选已验证（2026-12-11，[报告](reports/V391-P01-invoice-auto-groups.md)），Windows 原生与实际纸盒待验收 |
| OPS-U1～U4（后续版本） | 已批准服务器构建的签发暂存、同包公告、预检与一次执行确认 | 2026-12-12 独立云端开发候选，见[工作卡及隔离验收](reports/OPS-U-oneclick.md)。正式启用、Windows 现场及生产恢复验证单列。 |
| V393-I-QUICK | 企业发票夹 · 单票核验（仅查已同步的 OA 索引，不收录） | 2026-12-13 云端候选通过 Docker、Vue 和 Chromium [专项验收](reports/V393-I-QUICK.md)，Windows 实机、现场数据另验。 |
| V393-OA | 设置 · 后台同步启停、同址 HTTP 确认与撤回 | 已完成云端候选（2026-12-13，Astra，[隔离回执](reports/V393-OA-SYNC-SETTINGS.md)）；V39Q-11 真实现场另验。 |
| V396-P01 | 发票打印单机版收尾（单票改纸型/首帧预览/全部混纸型Tab）、OCR 唯一发行版收敛及商衡客户端发票排版打印模块对齐 | 已完成（2026-12-14，Codex，[云端专项报告](reports/V396-P01-invoice-print-parity.md)）；已完成（2026-12-17，Leevun，[OCR 双包发布兼容补验](reports/V396-P01-ocr-release.md)），待用户验收，Windows 原生与正式发布另验 |

---

#### V396-P01 · 发票打印单机版收尾、OCR 唯一发行版收敛与商衡客户端排版打印对齐

* **前置已完成（已提交至当前任务分支 `work/v396-invoice-print-parity`）**：
  * 单机版 `fapiao-print-master/` 已完成左侧完整列表与自动分组融合（全选、批量份数、一键 OCR、排序、列表/缩略图视图切换、当前组隔离批量删除与查重去重、同组上移/下移、单张旋转 90°/删除、双击详情弹窗）、主预览区融合（槽位拖拽/缩放/浮动微调工具条、单页/全部多列网格平铺切换、全部模式缩放联动与单击选中/双击切单页）、各分组独立布局记忆（多拼默认开启裁切线）、组级自定义纸张、样式 1 品牌青绿金额汇总、右下角「版权归李芮所有」、关于页作者赞赏二维码（`src/donate-qr.png`）、票据汇总标准 `.xlsx` 导出（Rust `write_binary_file`），31 项无头 Chromium 回归通过。
* **待完成工作（范围与文件）**：
  1. **单机版收尾修复（`fapiao-print-master/src/{app.js,group-print.js,layout.js,styles.css}`、`fapiao-print-master/scripts/test-regressions.js`）**：
     * 修复分组模式下列表单张发票纸张下拉框点不开的 Bug：`app.js` 中 `onListMouseDown` 放行 `select` 和 `.file-group-row`，避免 `e.preventDefault()` 拦截原生下拉菜单（补充真实鼠标 `mousedown` 回归测试）。
     * 排查并修复自动分组导入或切换分组后首帧右侧预览区偶发空白的问题（检查首帧尺寸/渲染时机与图片加载后重绘）。
     * 顶部纸型分组栏最前面新增 **「全部」** Tab（如 `全部 35 | A4 纵向 4 | 凭证纸 31`）：选中「全部」时左侧显示本批全部票据，右侧预览区（单页与全部平铺模式）按每张票各自所属纸型的真实宽高比例逐页渲染并在每页标注页码与纸型名称；顶部输出区提示切换到具体纸型组分别打印或另存 PDF，避免混纸型错打纸盒。
  2. **发行版收敛为仅维护 OCR 版（`frontend/src/views/{Login.vue,Invoice.vue}`、`fapiao-print-master/scripts/build-all.js`）**：
     * 后续不再出包和维护标准版，统一只提供 **OCR 安装版（`ShanghengInvoice-x64-ocr-setup.exe`）** 与 **OCR 免安装便携版（`ShanghengInvoice-x64-ocr-portable.zip`）**。
     * Web 登录页（`Login.vue`）下载入口固定挂 **OCR 安装版**；发票管家页（`Invoice.vue`）移除标准安装版与标准便携版入口，主下载按钮改为 **OCR 安装版**，次级下载只保留 **OCR 便携版**。
     * 同步调整 `fapiao-print-master/scripts/build-all.js`（默认仅构建 OCR 安装版与 OCR 便携版，或明确标记标准版停维）。
  3. **商衡客户端 / Web 端发票排版打印模块对齐单机版（`frontend/src/views/Invoice.vue`、`frontend/src/components/invoice/` 及配套样式/测试）**：
     * 参照单机版已定型交互，补齐商衡主系统「发票管家 → 排版打印」中被精简的能力：纸型自动分组（含「全部」混纸型总览 Tab、组级纸张修改含自定义、单票改组）、各分组独立记忆版面布局且底部快捷布局栏常驻可见、多拼默认开启裁切线、列表单张旋转 90°/删除/上移下移/全选/批量份数/当前组隔离批量删除与查重、预览「单页 / 全部（多列网格平铺，单击高亮、双击切单页、缩放联动）」与槽位微调交互、左下角样式 1 品牌青绿金额汇总，以及统一使用当前系统图标与《澄明二版·衡线》CSS 变量（严禁硬编码颜色）。
* **验收**：
  * `node fapiao-print-master/scripts/test-regressions.js --groups`、`--papers`、`--workspace` 全部通过；
  * `npm --prefix frontend run build` 退出码 0，并补充前端浏览器专项回归；
  * 输出简短报告 `docs/v39/reports/V396-P01-invoice-print-parity.md`，推送到分支 `work/v396-invoice-print-parity` 待用户验收，不直接合并 `main`。

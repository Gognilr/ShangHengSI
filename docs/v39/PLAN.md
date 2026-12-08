# V3.9 计划 · 正式桌面客户端、OA 发票防重报与轻量化运维

2026-12-08 · 状态：**`V39-A-02` 已完成，进入 `V39-A-03`**。基线为 `main` 的 `764807a8`（V3.8.0 已发布，标签 `v3.8.0`），正式服务器 `172.16.11.252` 现为 `3.8.0`（迁移 `0064_docx_grid.py`，见 [V38-Z 报告](../v38/reports/V38-Z.md)）。架构蓝图见 [design/architecture.md](design/architecture.md)，问题与架构取舍见 [open_questions.md](open_questions.md)（`V39Q-01` 起），致远 OA 现场五接口实测细节见 [致远 OA 接口配置与实测技术手册](ShangHengSI_V3.9_致远OA接口配置与实测技术手册.md)。目标发布版本号 `3.9.0`，标签 `v3.9.0`；正式客户端版本号与服务端主次版本对齐（首版 `3.9.0`，可独立发补丁）。

## 〇、范围、原则与规则

**目标收敛**：交付**一个正式客户端、一套统一前端、一个企业发票查重库、一套轻量化运维能力**。
1. **第一批 A（正式桌面客户端与工作台首页改版）**：基于 Rust + Tauri 2 + 受控内网同源 WebView2，与 Web 共享唯一 [`frontend/`](../../frontend) 源码与衡线视觉；支持出包注入默认服务器地址与内置公司公开 `root.crt` 实现开箱直达登录页、零手动导证，提供持久设备会话（默认 30 天）、系统托盘、开机自启、单实例、原生下载/打印与客户端签名更新；同步完成工作台首页改版（去 4 张重复模块大卡、中间聚焦「待你处理」、底部居中固定问答框，双端一次生效）。**目标：可用正式客户端替代浏览器完成全部日常商衡业务。**
2. **第二批 I（致远 OA 同步与发票夹防重报）**：服务端只读同步授权范围内两家公司致远 OA 历史已结束报销单及电子发票附件，复用服务端单一 Python 发票解析引擎建立加密企业发票身份库；桌面端静默监听经办人本地固定目录，自动送检比对，正常静默、风险主动预警。**目标：不改变报销习惯，实现无感式重复报销防范。**
3. **第三批 O（管理员轻量化运维与受控半自动升级）**：复用现有系统状态、模型清单与备份页，通过 Ubuntu 宿主机受控执行器（Unix socket，不挂 Docker socket）提供主机资源、真实服务与模型状态、过期缓存清理、脱敏日志、白名单服务重启，以及离线更新包校验预检与受控半自动升级。**目标：减少信息中心日常维护的 SSH 操作。**

**三批独立验收**：第一、二批各自验收后即可投入试用，**绝不被第三批阻塞**；第三批中远程触发升级保留独立架构停点（`V39-O-03`）。

**明确不做**：
* 不发起 OA 报销、不上传 OA 附件、不修改 OA 表单、不干预/拦截审批、不写 OA 数据库、不开发通用智能填单或 U8 对接。
* 不重写业务界面、不维护第二套 Vue 代码、不改变独立发票工具 `fapiao-print-master/`（`com.shangheng.invoice`）的离线单机定位、不把旧 `/api/v1/invoice/batches`（`invoice_mem`）变成长期台账。
* 不新增云端模型或本地 AI 模型、不替换既有技术栈（不引 Redis/Celery/SQLite 复杂中间件等）、不发任何发票/税号/金额/OCR 文本给云端模型。
* 不做 PVE 自动快照、不做任意远程 Shell/文件浏览、不做远程数据库恢复或重启数据库、不改变现有任务与会话的 `owner_id` 404 隔离规则。

**执行顺序**：
* **第一批 A**：`V39-A-00`（停点：POC 结论与接口定案）→ `V39-A-01` → `V39-A-02` → `V39-A-03`（第一批验收）
* **第二批 I**：`V39-I-01` → `V39-I-02`（停点：商衡服务器实际出口复验 OA 样本）→ `V39-I-03` → `V39-I-04`（第二批验收）
* **第三批 O**：`V39-O-01` → `V39-O-02` → `V39-O-03`（停点：测试 VM 演练与半自动升级决策）
* **收尾**：`V39-Z`（集中复核、规范合并、整仓全量一次与 3.9.0 候选归档，待授权发布与升级）

**开发与测试规则（严格沿用 V3.6～V3.8）**：
* 在 `main` 上串行，一次一卡，每卡单独开新会话；开工只读 `CLAUDE.md`、`AGENTS.md`、本节、当前卡、[design/architecture.md](design/architecture.md)、相关 `V39Q` 条目、上一卡报告与 `git log`（I-02/I-03 另必读配套 OA 实测手册；前端卡必读 `docs/design/frontend.md`）。
* 提交说明以任务编号开头（英/日语），小步提交；`git add` 只暂存本卡具体路径，**保留工作区中不属于本卡的既有未提交改动**（`V39Q-09`）。
* 真实 OA 地址、账号、密码、token、真实发票/报销单号、银行账号、私钥绝不进仓库、日志或公开报告；仓库内测试一律用虚构样本与 Mock OA。
* 后端测试一律在 Docker Python 3.12 与带 pgvector 的 `aireview-db` 中跑本卡代表性专项；前端改动跑 `npm --prefix frontend run build`；Rust 桌面端跑本机 Windows 构建与单元测试；整仓全量测试只在 `V39-Z` 跑一次。
* 执行卡不改 `docs/SPEC.md`、`CLAUDE.md` 与 `AGENTS.md`，规范合并建议写入各卡一页报告（`docs/v39/reports/`），由 `V39-Z` 统一合并。
* 永不过度设计、过度测试：只写少量代表性用例，不为样式、措辞、部署脚本或穷举矩阵堆测试门禁。

---

## 一、任务表

| 编号 | 批次 | 任务与交付 | 依赖 | 执行模型与强度 | 验收停点 | 状态 |
|---|---|---|---|---|---|---|
| V39-00 | 规划 | 审查收敛、合并架构蓝图与 V3.9 研发计划编制 | 3.8.0 | NEON · high | 用户确认本计划与 `V39Q-10` 后开工 | 已确认（2026-12-08，本文件及 `open_questions.md`、`design/architecture.md`） |
| V39-A-00 | A | V3.8 结案后现状盘点与同源 WebView / 零手动验签 / 双侧会话 POC | 00 | NEON · high | 实测内置证书验签 vs NSIS 导证、打印/下载、隔夜模拟、重启与撤销；结论交用户确认 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-00.md](reports/V39-A-00.md)） |
| V39-A-01 | A | 正式桌面客户端骨架、出包预置地址/证书、平台适配层与持久设备会话 | A-00 | NEON · high | 开箱直达登录页免手导证书、唯一前端共享、登录/改密/强踢/停用双侧同步失效 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-01.md](reports/V39-A-01.md)） |
| V39-A-02 | A | 工作台首页改版、全业务兼容适配与原生能力（托盘、自启、单实例、通知） | A-01 | NEON · high | 工作台去大卡/中置待办/底置问答框；Web 与 Desktop 共有页面（含 V3.8 表格）走查一致 | 已完成（2026-12-08，Gemini 4 Neon，[V39-A-02.md](reports/V39-A-02.md)） |
| V39-A-03 | A | 正式客户端独立签名更新通道与第一批 A 交付验收 | A-02 | NEON · high | 合法签名更新成功、非法签名拒绝、独立发票下载路径不受影响 | 待实施 |
| V39-I-01 | I | 企业发票身份库、HMAC 轮换扩展、显式权限与确定性查重核心 | A-01 | NEON · high | Alembic 迁移、`rotate.py` 轮换验通、四项权限默认不放权 | 待实施 |
| V39-I-02 | I | 致远 OA 五接口只读适配器、后台配置/诊断页与服务器出口实测 | I-01 | NEON · high | Mock 五接口通过 + 商衡服务器实际出口复验一个授权模板 | 待实施 |
| V39-I-03 | I | OA 历史与增量后台同步、支付复查、低优先级 OCR 与覆盖展示 | I-02 | NEON · high | 分窗幂等、未支付变已支付更新、跨单风险、OCR 避让主线 | 待实施 |
| V39-I-04 | I | 桌面端本机发票夹监听、加密离线队列、服务端查重与第二批 I 验收 | A-02、I-03 | NEON · high | 正常报销静默、重报/跨公司主动预警、断网重启补扫不丢不重 | 待实施 |
| V39-O-01 | O | 系统运维只读监控、真实进程/模型状态、安全缓存清理与日志摘要 | I-01 | NEON · high | 复用系统状态/模型页、过期缓存不伤业务库与在途 `/spool` | 待实施 |
| V39-O-02 | O | Ubuntu 宿主受控运维执行器与白名单服务受控重启 | O-01 | NEON · high | 无 Docker socket 挂 `app`、繁忙退避、重启恢复、测试 VM 演练 | 待实施 |
| V39-O-03 | O | 离线更新包校验预检与受控半自动升级（含架构停点） | O-02 | NEON · high | 签名/SHA-256 预检、快照提示、`Caddyfile.new` 暂停、VM 演练 | 待实施 |
| V39-Z | 收尾 | 三批联合复核、规范合并、版本 3.9.0、整仓全量与候选归档 | 全部前卡 | NEON · high | 全量退出码 0 + 前端/Rust 构建通过；推标签与升级前问用户 | 待实施 |

> 注：表中“执行模型与强度”按现行习惯默认 `NEON · high`，具体单卡执行时用户可按需指派任意模型。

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

#### V39-A-03 · 正式客户端独立签名更新通道（第一批 A 交付停点）

* **文件**：`desktop/src-tauri/{tauri.conf.json,src/update.rs}`、`deploy/Caddyfile`、`deploy/scripts/build_release.sh`（可选追加正式客户端发布参数，保持现有独立发票四包不变）、`backend/app/auth/router.py` 或 `/api/v1/client/version` 兼容接口、`frontend/src/platform/`。
* **核心实现**：
  * 复用内网 Caddy HTTPS 提供正式客户端独立发布目录与更新元数据（如 `/downloads/desktop/`，严禁影响既有 `/downloads/windows/ShanghengInvoice-*` 与 `/api/v1/invoice/windows-client`）。
  * 采用 Tauri updater 签名校验，签名私钥离线保管、不进仓库或服务器公开目录；拒绝未签名或验签失败包；不访问外网。
  * 元数据记录客户端版本、适用架构、最低兼容服务端版本；发现新版本提示更新说明，安装前安全停止后台任务并落盘队列；不兼容时明确提示不循环重启。
* **验收**：本机内网模拟合法签名升级成功、篡改包/签名错误被拒绝且保留原安装；核验既有独立发票四包下载路径 200 且 SHA-256 不变。**至此第一批 A 独立验收，可交付试运行。**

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

### 第三批 O · 管理员轻量化运维与受控半自动升级

#### V39-O-01 · 系统运维只读监控、真实模型/服务状态与安全缓存清理

* **文件**：
  * 新建 `backend/app/ops/{__init__,service,cache,router}.py`；复用 `backend/app/admin/data.py` 与 `backend/app/local_models.py`；
  * `frontend/src/api/ops.ts`、`frontend/src/views/settings/Ops.vue`、`frontend/src/router/index.ts`、`frontend/src/utils/permissions.ts`、`frontend/src/views/settings/SettingsLayout.vue`；
  * `backend/tests/test_ops.py`。
* **核心实现**：
  * 设置页新增“系统运维”分页（`sys.ops`，遵循衡线视觉，原有“数据”与“模型”页不退化），按真实进程与部署状态展示：版本、运行时间、队列深度、CPU/内存/磁盘（容器内可读部分先展示，宿主机指标与服务容器状态在 `O-02` 接入执行器后自动补齐；无 GPU 不展示 GPU 探测）、本地模型清单及校验状态（`local_models.inspect_models`）、各缓存分类占用预估。
  * **安全缓存清理**：分类列出可再生过期缓存（如过期 `invoice_mem` 批次、过期临时解析残留），清理前展示预计释放空间与影响说明，后端严格白名单路径校验，**严禁触碰在途 `/spool`、`files_data`、数据库、企业发票身份库与备份目录**；清理操作写审计日志。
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

* **文件**：`docs/v39/`、`docs/SPEC.md`、`docs/design/frontend.md`（同步更新 8.2 节工作台改版构图与 8.12/8.9 节发票夹、运维入口）、`CLAUDE.md`、`AGENTS.md`、`docs/ops/运维说明.md`、`frontend/src/views/Login.vue` 及发布归档元数据。
* **交付与验收**：
  * 逐卡复核三批报告、`open_questions.md` 与第三方许可证（含新桌面端 Rust/NSIS 依赖清单）；确认唯一前端源码无业务副本、无硬编码颜色、无敏感凭据或真实财务样本进入仓库。
  * 将 V3.9 最终变更（桌面客户端、持久设备会话、企业发票夹与 OA 只读内网边界、四项显式权限、HMAC 轮换、宿主受控执行器与双更新通道）合并入 `docs/SPEC.md` 对应章节；同步更新 `SPEC.md`、`CLAUDE.md`、`Login.vue` 版本号为 `3.9.0`。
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

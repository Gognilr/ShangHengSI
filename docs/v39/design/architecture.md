# 商衡 SI V3.9 · 合并架构设计蓝图

2026-12-08 · 状态：已确认并合并增补规范（基线 `main@764807a8`，当前已完成至 `V39-A-02` / `main@856aad6f`，Alembic `0065`）。

> 本文合并 [升级规范（UI 一致性修订版）](../ShangHengSI_V3.9_桌面客户端与OA发票查重及运维升级规范_UI一致性修订版.md)、[致远 OA 实测技术手册](../ShangHengSI_V3.9_致远OA接口配置与实测技术手册.md)、[架构审查意见答复与修订决策](../ShangHengSI_V3.9_架构审查意见答复与修订决策.md)、[最终工程约束与验收补充](../ShangHengSI_V3.9_最终工程约束与验收补充.md) 与 [双端能力分配、本地文件生命周期、轻量化及 UI 一致性增补规范](../ShangHengSI_V3.9_双端能力分配_本地文件生命周期_轻量化及UI一致性增补规范.md) 的最终有效口径（含 `V39Q-13`～`V39Q-19` 确认决策），供实施模型作为单一技术索引。致远 OA 现场五接口报文与排错细节仍直接查阅配套实测手册，本文不重复抄写。

---

## 1. 总体形态与架构

核心收敛：**一个正式客户端、一套统一前端、一个企业发票查重库、一套轻量化运维能力。**

```mermaid
flowchart TB
  W[商衡 Web：浏览器] --> C[Caddy HTTPS /api/v1]
  D[商衡 Desktop：Tauri 2 + 同源 WebView2] --> C
  D --- R[Rust 原生层：目录监听 / 加密队列 / 托盘 / 通知 / DPAPI 凭据 / 更新]
  R --> C
  C --> A[FastAPI app：现有业务 + 发票查重 API + 运维授权]
  A --> DB[(现有 PostgreSQL + pgvector)]
  A -. 权限受限 Unix Socket .-> E[宿主受控运维执行器 systemd]
  E --> S[白名单商衡 Compose 服务 / upgrade.sh]
  K[worker：现有队列 + OA 同步 + 统一发票解析] --> DB
  K --> OA[致远 OA：仅授权内网五条只读接口]
```

三种终端边界：
1. **商衡 Web**：保留全部既有在线业务；获授权后可看发票夹风险/历史证据与设置页，不伪造本地目录监听。
2. **商衡 Desktop**（新建 `desktop/`，应用标识拟 `com.shangheng.si`）：Windows x64 + WebView2 + NSIS；主窗口采用**受控内网同源 WebView** 加载经确认的企业商衡 HTTPS 站点，复用唯一 [`frontend/`](../../../frontend) 源码与衡线视觉；Rust 层仅提供本机原生能力与后台队列。
3. **商衡发票管家独立工具**（`fapiao-print-master/`，`com.shangheng.invoice`）：完全保持不登录、离线识别与打印定位，不合入桌面端、不接企业 OA 或账号体系。

---

## 2. 唯一前端源码与桌面同源安全边界

* **唯一源码**：[`frontend/`](../../../frontend) 是 Web 与 Desktop 唯一业务前端，沿用 [`docs/design/frontend.md`](../../design/frontend.md)（衡线）与 [`frontend/src/styles/theme.css`](../../../frontend/src/styles/theme.css) CSS 变量，不维护第二套 Vue 页面或桌面专用主题。
* **平台适配层**：新增 `frontend/src/platform/`（`contracts.ts`、`web.ts`、`desktop.ts`），作为业务页面检测桌面环境与调用受控原生能力的唯一集中入口，禁止在各业务页散布环境判断。
* **同源 WebView 安全与免配置直连约束**：
  * **出包注入默认地址与公开根证书**：公开源码仓库不写死真实公司 IP 或证书；构建企业桌面安装包时通过构建参数（如 `--server-url`、`--site-ca root.crt`）注入当前企业商衡 HTTPS 地址与公司公开根证书（纯公钥，不含私钥）。员工安装后双击**直达登录页，全程无需手工填地址或导入证书**。
  * **两条 HTTPS 信任策略（V39Q-14，V39-Z 负责人定案）**：WebView2 先使用 Windows 默认信任；同一已配置 HTTPS 来源遇到“颁发者不受信”时，才用公司公开根补充验证证书链、SAN、有效期和服务器认证用途。它**不是独占根钉扎**：其他 Windows 已信任 CA 为同一来源正常签发的证书可以通过。来源限制与证书处理器要在首次远端导航前就绪；两者未就绪留在本地，不全局忽略证书错误，不修改系统根库。
  * **Rust/WinHTTP 单独验证**：配置公司根时，原生请求必须按该根正向验证，不能仅凭 Windows 信任通过；未配公司根时才走系统默认 HTTPS。不得跨源跟随重定向或跨源发送凭据。公司根轮换须带外分发并核对，切换端点或根时清除旧放行缓存并隔离旧会话。页面能打开不代表原生下载/设备会话已通过，验收要分通道。详见 [V39Q-14 判定矩阵](../open_questions.md#v39q-14--客户端出包预置默认服务器地址与零手动证书信任)。
  * **切换服务器入口**：仅在登录页底部角落与托盘菜单保留低调的“服务器设置 / 切换服务器”入口（独立本地可信小窗）；切换服务器时必须注销旧会话、隔离本地缓存并重新登录。
  * 主业务窗口严格锁定单个已确认 HTTPS 来源，禁止导航至任意外部网页（外链交系统默认浏览器打开）；注意 Caddy 已启用 `X-Frame-Options: DENY` 与 `frame-ancestors 'none'`，不使用 `<iframe>` 嵌套。
  * Tauri 2 capability 仅向可信来源开放最小类型化命令（如目录选择、监听状态/启停、打开所在文件夹、通知跳转、下载/打印桥接与设备会话绑定触发），严禁任意文件路径、任意 URL 请求、任意命令执行。
  * 敏感本机配置（服务器切换、开机自启、监听根目录绑定、诊断）尽量在独立本地可信窗口或明确受限对话框中完成。
* **流式响应口径**：现有助手输出为 [`frontend/src/api/assistant.ts`](../../../frontend/src/api/assistant.ts) 的短轮询增量拉取（`GET .../messages/{mid}?offset=...`），无需额外 SSE 适配。
* **客户端轻量化与 WebView2 前后台分离（`V39Q-18`）**：
  * 核心计算 100% 保留在服务端，正式客户端严禁内置 Python 运行时、OCR、NER、Embedding、ASR、离线翻译模型、LibreOffice、PostgreSQL 或 SQLite。
  * **前后台两级资源释放**：关闭主窗口进托盘且前端无活动忙态守卫（录音、上传、下载、未保存编辑）时，立即调用 WebView2 `ICoreWebView2_19::SetMemoryUsageTargetLevel(LOW)` + `ICoreWebView2_3::TrySuspend()`；持续托盘长闲置且无活动守卫时，支持销毁主窗口（仅留 Rust 后台进程），再次点击托盘后重建主窗口并凭 `resume-ticket` 恢复登录态与最近路由。
  * **零 Base64 膨胀与前端内存回收**：桌面导出保存升级为 Tauri 2 原始二进制 IPC，本地文件上传与重关联由 Rust 直接流式读取磁盘计算 SHA-256 并经 WinHTTP 分块上传；[`frontend/src/components/DocPreview.vue`](../../../frontend/src/components/DocPreview.vue) 补充视口外离屏 `<canvas>` 像素回收，沿用路由懒加载、零 `<KeepAlive>` 与 [`appearance.ts`](../../../frontend/src/stores/appearance.ts) 自动动效降级。
* **UI 一致性与最小文案边界（`V39Q-19`）**：
  * 全部新增界面严格遵循 [`docs/design/frontend.md`](../../design/frontend.md)（衡青主操作、灵紫专属大模型、语义色按规范、零硬编码颜色），不新增一级菜单、不重构既有业务页面。
  * 新增界面统一区分**当前电脑**（员工 Windows 终端）、**公司服务器**（内网解析/脱敏/计算/审核/还原服务器）、**外部 AI**（模型网关访问的大模型）；仅对登录页、工作台与文件审核入口可能引发执行位置误解的文案做最小范围修正（如「原件不出公司内网」、文件审核入口「文件由公司内网服务器读取和脱敏；需要 AI 审核时，经你确认后仅发送脱敏内容。」），不做全站机械替换，不改 `local_only` 实际安全语义。

---

## 3. 双侧会话联动模型（WebView2 + Rust 后台）

现有 Web 会话（[`backend/app/security/sessions.py`](../../../backend/app/security/sessions.py)）保持 HttpOnly Cookie + CSRF + 8 小时空闲过期不变；为支持隔夜与开机自启后台查重，引入受控**桌面持久设备会话**：

1. **职责分离、生命周期绑定**：
   * WebView2 主窗口继续走原 HttpOnly Cookie + `X-CSRF-Token`，Rust 不读取网页 Cookie，不保存用户明文密码。
   * Rust 后台使用独立的受控设备凭据（高熵随机令牌，数据库仅存 SHA-256 哈希，不进入 JS、普通配置或日志），本机经 Windows Credential Manager / DPAPI 加密保护。
   * 两者绑定至同一可撤销的设备会话实体（归属服务端会话管理，在“设置 → 个人 → 登录设备”中清晰展示为桌面客户端并支持单端下线）。
2. **有效期与撤销**：
   * 设备会话默认有效期 **30 天**（支持系统管理员配置，如 7–90 天），不通过定时心跳延长普通 Web 8 小时会话。
   * 任一侧退出登录、用户修改密码、账号停用、管理员强制下线或设备会话被撤销时，**服务端立即同步吊销两侧会话与设备凭据**，Rust 后台立刻停止提交并清理敏感通知内容。
   * 管理员执行高风险运维/升级操作时，必要时要求重新输入密码或短时二次确认。
3. **离线与恢复**：会话过期或网络断连时，Rust 暂停服务端查重、保留加密待处理队列并标记“待查重”（绝不显示通过）；重新登录同一账号且权限有效后自动续传、幂等去重。

---

## 4. 企业发票夹、统一解析与主密钥轮换

### 4.1 职责分工（单一 Python 解析引擎）

| 环节 | 执行位置 | 关键约束 |
|---|---|---|
| 本地目录监听、防抖、写入稳定校验、SHA-256、离线加密队列、托盘与通知 | Rust 客户端 | 仅本地固定磁盘（拒/提示 SMB 与网盘）；禁跟随越界符号链接；队列用轻量加密持久化文件（不引入 SQLite） |
| 格式识别（XML/OFD/PDF/图片）、RapidOCR、票号归一化、OA 附件解析、跨公司查重 | 商衡服务端（复用 `backend/app/invoice/recognize.py`） | 独立入站路径，绝不借用会清上批的 `/api/v1/invoice/batches`；原文件仅短时内存/加密暂存，解析完即毁，不进持久原件卷、绝不发云端模型 |

### 4.2 数据模型与加密索引

在现有 PostgreSQL 中通过 Alembic 新增企业发票查重域（与旧 `invoice_mem` 彻底隔离，**纳入既有数据库持久化备份**）：

* `invoice_identities`：规范身份（数电 20 位号码 / 传统代码+号码 / 其他已核实规则）、**带域分离密钥的 HMAC 查重索引**、AES-256-GCM 加密的关键票面摘要、票种与置信状态；唯一身份键**不含公司字段**，使两家关联公司共用查重域。
* `invoice_sources`：本地收录或 OA 附件来源、owner_id/设备标识、文件 SHA-256、本地观察路径摘要或附件引用、首次观察时间、识别版本；支持一文件多票与一票多来源。
* `invoice_oa_connections` / `invoice_oa_templates`：OA 地址、适配器标识、加密 REST 密码、绑定只读 OA 人员登录名、两公司模板编号与可配置 CAP4 字段映射。
* `invoice_oa_orders` / `invoice_oa_attachments` / `invoice_order_links`：`flow_id` 与 `file_id` 一律文本存储（保留 64 位长整数与负号）；仅保存最小报销字段（申报编号、公司、支付状态、支付时间、申报日期，加密存必要敏感字段，不存整份 JSON、不采银行账号与审批意见）；多对多关联保证同单多附件不重复计单。
* `invoice_sync_state`：按模板记录分窗游标、已成功覆盖起始/结束日期、失败条目、下一次重试时间与未支付复查进度。
* `invoice_risk_events`：稳定幂等键（避免定时同步重复报警）、风险类型、等级、关联来源与报销单集合、处理状态、核实人/时间/说明。

**主密钥轮换硬约束（`V39-I-01` 必做）**：
* 现有 [`backend/app/security/rotate.py`](../../../backend/app/security/rotate.py) 仅重加密 `_enc` 结尾列，不会重算 HMAC 索引。
* 方案采用 **HKDF 从主密钥派生专用 HMAC 域密钥** 时，必须同步扩展 `rotate.py` 的 `rotate_key()` 与 `verify_key()`：轮换时解密规范身份密文、用新域密钥重算 `identity_hmac`（安全处理唯一索引更新）并在抽查中核验，确保主密钥轮换后历史查重库 100% 保持可匹配。

### 4.3 防误报核心判定矩阵

| 场景 | 判定与动作 |
|---|---|
| 新增本地票，与本地及已同步 OA 均不重 | 静默登记，文案“在已同步范围内暂未发现重复” |
| 已收录票再次复制/提交至另一路径 | 本地重复收票提醒（重命名/同目录移动不触发） |
| 新收录匹配 OA 已支付记录 | 高风险“历史已报销”，展示原报销单号、公司、支付日期与来源（注：以 OA 支付登记为准） |
| 新收录匹配 OA 已结束但未确认支付 | 中风险“历史报销申请”，不宣称已付款 |
| 本地既有票后续正常关联单张 OA 报销单 | 静默更新报销状态，不弹重复提醒 |
| 同票号出现在两张不同 OA 报销单 | 跨报销单风险（区分同公司/跨公司、已支付/未确认；同单多附件不误报） |
| 首次绑定目录导入历史文件 | 建立历史基线并静默关联已有 OA 支付单，不批量误报为新重报；保留多报销单与本地重复复核 |
| 初次 OA 历史导入晚于本地新收票 | 若历史 OA 单支付/存在时间早于本次本地收录且非基线文件，补发迟到历史风险 |
| 解析失败 / 覆盖不足 / 同步异常 | 标为“待核验 / 未完成查重”，绝不给绿色通过 |

---

## 5. 致远 OA 只读同步与资源调度

* **五条固定只读接口**（由 `backend/app/invoice_oa/client.py` 适配器写死，禁止用户配置任意路径或写入接口）：
  1. `POST /rest/token`（普通认证 & 附专用只读 `loginName` 人员绑定认证）
  2. `GET /rest/flow/FromFinish/{templateCode}/{start}/{end}`
  3. `GET /rest/flow/data/{flowId}?exportType=0&exportFormat=json`
  4. `GET /rest/coll/attachments/{flowId}/0`（**两参数路径**，严禁三参数 `/0/0`）
  5. `GET /rest/attachment/file/{fileId}?fileName=...`
* **网络出口与安全**：
  * `backend/app/invoice_oa/client.py` 经确认加入 [`backend/tests/test_no_network_imports.py`](../../../backend/tests/test_no_network_imports.py) 白名单；严格校验目标地址仅限管理员配置的受控内网主机/协议/端口（拒绝公网域名与跨主机重定向），禁止在日志、异常或响应中输出密码、token 或含 token 的 URL。
  * OA 绑定人员须使用企业新建的**专用最小权限只读账号**，避免与个人网页会话互踢或人员离职断链。
* **调度与并发隔离**：
  * 复用现有 `worker` 队列与周期任务；默认并发 1，初次历史按窗分批抓取并边界重叠幂等去重；常规增量默认 5 分钟，已知未确认支付单据默认 30 分钟复查，近期已支付按日滚动复查；单模板故障不阻塞另一模板；失败不推进覆盖游标。
  * 附件结果分为三类：**非发票跳过**（如行程单、截图）、**暂不支持/待核验**（加密 PDF、一页多票）、**下载或系统失败**（可重试并标覆盖不足）。
  * **OCR 避让**：OA 历史附件若需走 [`worker.ocr_slot()`](../../../backend/app/worker.py)（全局单锁），须按低优先级退避主线合同/标书解析任务（并支持配置历史回溯 OCR 时段限制）；纯文字 PDF/XML/OFD 不占 OCR 锁。

---

## 6. 权限点与菜单布局（显式授权、最小改动）

### 6.1 四项新增权限（全部默认不自动授权）

| 权限点 | 职责 | 默认分配 |
|---|---|---|
| `use.invoice_folder` | 本机发票夹绑定、提交查重、查看本人收录与命中时的最小脱敏证据 | 不自动授予任何内置角色 |
| `content.invoice_audit` | 查看两家授权公司全部企业发票风险事件与跨公司匹配证据、核实处理 | 不自动授予任何内置角色 |
| `sys.invoice_oa` | 配置致远 OA 连接、模板映射、诊断测试与同步控制（不含业务任务原文） | 不自动授予任何内置角色 |
| `sys.ops` | 查看商衡资源/服务/日志摘要、执行缓存清理、白名单服务重启与更新包操作 | 不自动授予任何内置角色 |

* 须同步调整 [`backend/app/security/permissions.py`](../../../backend/app/security/permissions.py) 的 `BUILTIN` 默认集合，**显式排除上述四项**，并确保旧库升级迁移、新装初始化与缺失角色补建均不会因 `use.*` / `content.*` / `sys.*` 前缀将其自动放权。
* 既有任务/会话 `owner_id` 404 隔离不变；管理员持有 `sys.ops` 或 `sys.invoice_oa` 也不自动拥有财务发票台账或他人审核内容权限。

### 6.2 页面与菜单入口（随计划一并送审）

* **左侧一级侧栏零新增**，维持现行 `工作台｜文件审查｜工具｜历史记录`。
* **工作台首页改版**（[`frontend/src/components/assistant/WorkbenchHome.vue`](../../../frontend/src/components/assistant/WorkbenchHome.vue)、Web 与桌面端共用）：去掉与左侧栏重复的 4 张大模块插画卡，改为**上：轻量问候与出口信任条 → 中：「待你处理」清单（第一批覆盖待确认/复检拦截/转写待校对/读取失败，第二批 I-04 汇入发票查重待核实风险；无待办时一行清爽提示不留死白）→ 下：固定在底部居中的工作台问答输入框 + 4 个快捷开始小胶囊**（发第一条消息转对话页时输入框原地不跳动）。
* **工具 → 发票管家**（[`frontend/src/views/Invoice.vue`](../../../frontend/src/views/Invoice.vue)）：保留原“批量识别与打印”不变；当用户持有 `use.invoice_folder` 或 `content.invoice_audit` 时，以页签方式增加“发票夹”（Web 端展示风险、覆盖范围与历史证据并明确标示本地监听仅正式桌面端可用；Desktop 端展示本地目录监听与风险处理）。
* **设置分页**（[`frontend/src/utils/permissions.ts`](../../../frontend/src/utils/permissions.ts) `SETTING_TABS`）：
  * 新增“发票与 OA”分页（`perms: ['sys.invoice_oa']`）：OA 连接、两公司模板与字段映射、诊断步骤、同步进度与历史覆盖起始日期。
  * 新增“系统运维”分页（`perms: ['sys.ops']`）：复用现有系统状态与模型清单，承载主机资源监控、真实服务/容器操作、缓存清理、脱敏日志与更新包管理（原有“数据”页保留备份/保留期/审计/外发记录不退化）。

---

## 7. 轻量化运维与双更新体系

* **先复用、按真实进程边界**：
  * 复用 `/api/v1/admin/system/status`、[`backend/app/local_models.py`](../../../backend/app/local_models.py) 与现有备份接口。
  * `app`/`worker` 内的 NER、bge-m3、RapidOCR 为进程内加载，无独立卸载接口时不造假按钮，明确提示“需受控重启所属服务”及影响的在途业务；`transcriber`/`translator` 按实际 Compose Profile 启用状态提供独立启停/重启；云端 LLM 仅保留测连与启停；`db` 首期只读健康监控，禁止远程重启或清库。
  * 缓存清理仅覆盖可再生的过期临时文件（含过期 `invoice_mem` 批次、以及 `V39-D-02` 中已过期且无在途任务引用的 `TEMP_FILES_DIR` 本地保留临时副本），严禁触碰在途 `/spool`、活跃临时原件、`files_data`、数据库、企业发票身份库及备份目录。
* **受控宿主执行器（第三批 O）**：
  * 部署在 Ubuntu 宿主机的轻量 Python 标准库 systemd 服务，仅监听权限受限的 Unix Domain Socket（挂载给 `app` 容器，**绝不把 Docker socket 挂给 `app`**；`app` 侧专用最小通信模块单独评估加入 `test_no_network_imports.py` 白名单）。
  * 仅接受结构化白名单动作（状态采集、安全日志摘要、白名单服务重启、过期缓存清理、更新包预检与受控升级调用），固定 argv 禁止 shell 拼接、路径穿越或任意命令；维护任务全局互斥，重启前先校验在途任务并走既有收尾机制；持久化任务状态使 `app`/`web` 重启后仍可查询结果。
* **双更新体系**：
  * **客户端更新（第一批 A）**：独立版本与 Tauri 签名更新通道，复用内网 Caddy HTTPS 发布目录（独立于 `/downloads/windows/ShanghengInvoice-*`），签名私钥离线保管，安装前安全落盘本地队列。
  * **服务器半自动升级（第三批 O）**：复用 `deploy/scripts/build_release.sh` 离线归档与 [`deploy/scripts/upgrade.sh`](../../../deploy/scripts/upgrade.sh)。管理员选择/上传更新包 → 校验版本、SHA-256、签名/来源、基础镜像与磁盘空间 → 显式提示完成 PVE 快照 → 管理员二次确认后由执行器调用 `upgrade.sh` → 若遇 `Caddyfile.new` / `caddy/*.new` 变动立即暂停交管理员人工核对 → 健康检查与恢复指引。在 `V39-O-03` 保留架构停点：若远程大包部署的风险或运维成本过高，则先交付更新包预检与操作指引，实际执行维持 SSH 运行 `upgrade.sh`。

---

## 8. 合同审核建议自动应用与 DOCX 原生修订版（`V39-D-01`）

`V39-D-01` 是 **Web 与 Desktop 共用的纯服务端确定性文档修订能力**，严禁在客户端重复建设文档解析或修订引擎；不依赖 `V39-D-02`，先在既有服务器保留模式下完整闭环：

* **复用现有 V3.8 底座**：
  * [`backend/app/review/prompt.py`](../../../backend/app/review/prompt.py) 已约束 `suggested_text` 为对 `quote` 的完整替换文字；[`validate.py`](../../../backend/app/review/validate.py) 已在入库时反投影 `Finding.quote_orig_enc`；
  * 复用 [`backend/app/export/docx_anchor.py`](../../../backend/app/export/docx_anchor.py)（`load_anchors`、`Anchors.locate`、`split_runs`）、[`annotated_docx.py`](../../../backend/app/export/annotated_docx.py)（仅替换 `word/document.xml`、原包其余 ZIP 部件逐字节保留）及 [`redaction/restore.py`](../../../backend/app/redaction/restore.py)（`use_discussed` 优先 + `clause=True` 还原与字面风险标记）。
* **确定性修订与严格拒止规则（宁可跳过，绝不猜改）**：
  * 仅生成新文件 `{stem}_商衡SI修订_{yyyyMMdd}.docx`，**原件永远不改**；输出标准 Word 原生修订痕迹（`<w:del>` / `<w:ins>`，作者 `商衡SI`，全局唯一递增 `w:id`，继承首删 run 的 `w:rPr` 格式），在服务器内存中即时生成并交付，不长期落盘。
  * 首期严格限定 DOCX 正文与可安全精确定位的普通表格单元格（`.doc`/`.wps`/`.rtf` 仅在转换副本定位一致性校验通过时输出 `.docx`）；PDF、扫描件、图片、Excel 维持审核报告与问题清单。
  * 满足以下任一条件即标记不可自动应用并返回明确原因码：`missing == True`（缺失型条款）、`cite_status != 'verified'` / 无 `quote_orig_enc` / `not anchor.precise`（含多处重复、跨段、位于超链接/域/内容控件/已有修订中）、建议文本含未还原或字面风险 `marks`（除非用户在确认弹窗人工修订并经服务端复检无残留代号）、多段换行不安全、或与同段落已选条目字符跨度重叠（`CONFLICT` 交用户择一或讨论合并）。
  * 同段落多条无冲突修订先完成全段跨度冲突检查，再按偏移**从右到左倒序**写入 XML；对引用过短或替换大幅膨胀的条目展示琥珀风险提示，由用户在确认窗对照上下文差异拍板。
* **生成后双态闭环校验**：内存重开生成包校验——① 拒绝本轮新增修订 ID 后的全文 == 原件全文（原有历史修订完好）；② 接受本轮新增修订 ID 后的全文 == 预期替换全文；③ 除 `word/document.xml` 外其余部件逐字节不变。任一不通过直接 500 拦截，不输出受损文件。
* **两段式接口与前端落位**：
  * `POST /api/v1/runs/{rid}/revisions/preview`：校验 `owner_id`、`use.export` 与轮次状态，返回每条问题的可应用判定、原因码、原文上下文与替换建议（绝不信任前端传入任意偏移）。
  * `POST /api/v1/runs/{rid}/revisions/generate`：校验 `file_sha256` 与选定条目/人工确认文本，生成并返回 `.docx` 及 `X-SI-Applied` / `X-SI-Skipped` 计数头；审计 `export_revised` 仅记轮次、文件序号、计数与原因类型，不记原文或路径。
  * 前端在既有 [`ExportButton.vue`](../../../frontend/src/components/result/ExportButton.vue) 下拉菜单新增「修订版：{文件名}」并在 [`FindingCard.vue`](../../../frontend/src/components/FindingCard.vue) 提供轻量联动入口，点击弹出衡线样式修订确认抽屉/弹窗；区分「服务端已生成」与「客户端已实际保存」，取消保存或写盘失败绝不提示成功。

---

## 9. 本地文件保留、独立加密临时区与跨端重关联（`V39-D-02`）

严格区分三个正交维度：**终端类型（Web/Desktop）**、**原件保留策略（`server`/`local`）**、**AI 外发策略（`ai`/`local_only`）**，聚焦文件/合同审核（统一工作台会话）打穿完整闭环：

* **存储与备份/保留期/轮换彻底解耦**：
  * `TaskFile` 经 Alembic 新增 `storage_mode`（`server` | `local`，默认 `server`，既有记录零改动）、`temp_expires_at`、`temp_deleted_at`、`temp_last_used_at` 等最小字段。
  * `storage_mode='local'` 的上传原件与旧格式转换副本存入独立磁盘加密临时目录（`TEMP_FILES_DIR`，主密钥 AES-256-GCM 流式落盘，**不走 RAM/tmpfs 防大文件 OOM，绝不进 `/data/files` 或持久化备份归档**）。
  * 同步更新 [`backup/references.py`](../../../backend/app/backup/references.py)、[`backup/restore.py`](../../../backend/app/backup/restore.py) 与 [`security/rotate.py`](../../../backend/app/security/rotate.py)，排除 `storage_mode='local'` 临时副本的持久化引用校验；`V39-O-01` 缓存清理白名单可清理已过期且无引用的临时副本。
  * **分离清理语义**：临时副本到期由 `worker` 清理仅置 `temp_deleted_at` 并删除磁盘临时原件与转换件，**绝不置 `original_deleted_at`、绝不清空 `DocNode.text_enc`**；审核结果、全文节点、问题、讨论稿与报告导出继续按既有保留期策略有效。
* **空闲过期与防竞态机制（`V39Q-17`）**：
  * 临时加密原件默认空闲过期时间 **`24 小时`**，管理员可在 **`1～72 小时`** 范围内配置（复用现有「设置 → 数据」保留期设置区块）。
  * **仅实际使用原件的业务活动刷新 `temp_last_used_at` / `temp_expires_at`**（上传、解析、原件预览、生成批注/修订、临时重传）；页面心跳、列表查询与状态轮询严禁延长有效期。
  * **防竞态保护**：清理任务、业务读取/生成（批注/修订/预览/重解析）与重新上传均先对 `TaskFile` 行加 `FOR UPDATE` 锁，并复查无 `queued`/`running` 作业引用；处理中或被在途任务引用的原件绝不清理。
* **客户端绑定与跨端重关联**：
  * Desktop 默认策略为 **「服务器保留」**，用户可在审核入口切换为「本地保留」并按 `server_origin + user_id` 记住选择（首次切换给简明对比说明，后续不重复弹窗）；Web 维持服务器保留且不展示不可用开关。
  * 本地绑定记录（`binding_id`、本地路径、原件 `file_sha256`、`size_bytes`、`last_verified_at`）按 `server_origin + user_id` 隔离并经 **Windows DPAPI 加密持久化**，绝不写入日志、URL、普通 JS 存储或随业务请求上传绝对路径。
  * 按需校验（打开相关任务、触发需原件操作前、重新关联后），零后台轮询：
    * 路径存在且流式 SHA-256 匹配 → 临时副本过期时经受控流式上传恢复临时副本后继续操作；
    * 文件移动或删除 → 保留审核历史与报告导出，就地 `SiNotice` 提示并提供「重新关联文件」；
    * 内容已修改（SHA-256 不匹配）→ 拒绝直接套用旧建议，引导重新选择原稿或作为新稿上传复审（复用 `prev_file_id` 多稿链）；
    * U 盘/网络盘暂不可达或文件锁定 → 区分暂时不可用，保留绑定并提示重试；
    * 换电脑或 Web 打开本地保留任务 → 如实展示「本地保留」与服务端临时副本状态，支持「临时提供匹配原件（校验 SHA-256）」完成本次修订/导出，**绝不隐式改为服务器长期保留**。

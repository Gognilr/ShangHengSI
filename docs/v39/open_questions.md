# V3.9 问题与决定

> 记录 V3.9（正式桌面客户端 · 发票夹与致远 OA 防重报 · 轻量化运维）的架构定案与待确认项。`V39Q-01`～`V39Q-10` 及 `V39Q-13`～`V39Q-14` 为 2026-12-08 已确认决策，`V39Q-11`～`V39Q-12` 为对应批次前需拍板的现场/运行参数。

## V39Q-01 · 实施基线与文档覆盖优先级

2026-12-08，V39-00。V3.8（PDF 与扫描件结构层升级）已于 2026-12-08 结案发布（`main` HEAD `764807a8`，标签 `v3.8.0`，正式服务器 `172.16.11.252` 升级为 `3.8.0`，Alembic head 仍为 `0064_docx_grid.py`，见 [V38-Z 报告](../v38/reports/V38-Z.md)）。
1. V3.9 实施以 `764807a8` 后的最新 `main` 为基线，保留 V3.8 全部表格结构与标书能力，不回退、不覆盖。
2. `docs/v39/` 下四份前置材料的有效优先级为：`最终工程约束与验收补充.md` > `架构审查意见答复与修订决策.md` > `桌面客户端与OA发票查重及运维升级规范_UI一致性修订版.md`；致远 OA 五接口实测细节以 `致远OA接口配置与实测技术手册.md` 为准。合并后的实施蓝图见 [design/architecture.md](design/architecture.md)。
3. 核查发现配套 OA 手册第 4 行链接与原主规范文件名差 `_UI一致性修订版` 后缀；原参考文档保持只读不改，实施索引统一从 `PLAN.md` 与 `design/architecture.md` 指向准确路径。

## V39Q-02 · 桌面端采用受控内网同源 WebView 与唯一前端源码

2026-12-08，V39-00。交叉核查现有前端源码发现：标书预览 [`frontend/src/api/bid.ts#L278`](../../frontend/src/api/bid.ts) 直接向 `<img>` 传入 `/api/v1/...` 相对路径、大文件/录音上传经 [`http.ts`](../../frontend/src/api/http.ts) XHR 支持至 520 MB、[`ConfirmWorkbench.vue`](../../frontend/src/views/ConfirmWorkbench.vue) 使用 `window.open`、助手输出为 [`assistant.ts`](../../frontend/src/api/assistant.ts) 短轮询而非 SSE。若将静态 Vue 打包进客户端再经 Tauri IPC 代理全部请求，既改造成本高又会制造双端前端版本漂移。

决定：
1. 主路线改为 **Tauri 2 + 受控内网同源 WebView2**，加载经用户配置并信任的企业商衡 HTTPS 站点；[`frontend/`](../../frontend) 保持 Web 与 Desktop 唯一正式前端，遵循衡线视觉规范，通过新增 `frontend/src/platform/` 集中适配少量原生能力。
2. 严禁给远程页面开放全局 Rust 权限：严格锁定单一可信 HTTPS 来源、限制外部导航、仅暴露最小类型化原生 IPC、敏感配置尽量在独立本地可信窗口完成；原生打印、下载、新窗口、公司 CA 证书信任在 `V39-A-00` 实测验证。
3. 独立发票工具 `fapiao-print-master/`（`com.shangheng.invoice`）维持离线单机定位不变。

## V39Q-03 · WebView2 与 Rust 后台双侧会话联动及持久设备会话

2026-12-08，V39-00。现有 [`backend/app/security/sessions.py`](../../backend/app/security/sessions.py) 固定 8 小时空闲过期且 Session Cookie 无 `Max-Age`，与员工隔夜（15 小时）后自动后台查重的体验冲突；同时 WebView2 的 HttpOnly Cookie 不能直接被 JS 读出供 Rust 后台使用。

决定：
1. Web 浏览器继续维持 8 小时空闲过期机制不变，不得用定时心跳延长普通 Web 会话。
2. 正式桌面客户端引入可撤销的**持久设备会话**（默认 30 天，管理员可配）：WebView2 保留现有 HttpOnly Cookie + CSRF，Rust 后台持有独立受控设备凭据（经 Windows Credential Manager / DPAPI 加密保护，不落明文密码、不进 JS 或日志），两者归属同一个可撤销的设备会话，生命周期严格一致。
3. 退出登录、修改密码、账号停用、管理员在“登录设备”强制下线时，服务端同步吊销两侧会话与设备凭据。`V39-A-00` 必须实测隔夜（缩短期限模拟）、电脑重启与撤销后服务端拒绝请求。

## V39Q-04 · 发票解析统一归服务端单一 Python 引擎

2026-12-08，V39-00。后端 [`backend/app/invoice/recognize.py`](../../backend/app/invoice/recognize.py) 已完整覆盖 XML、OFD、PDF 坐标套版、二维码校验与去红章 RapidOCR；同时维护 Rust `invoice-engine` 与 Python 两套企业解析引擎会导致异形票口径漂移和双倍维护成本。

决定：正式客户端仅负责本机固定磁盘目录监听、防抖、写入稳定检测、SHA-256 哈希、轻量加密待提交队列（不引入 SQLite）与风险通知；所有发票格式解析、OCR、票号提取、OA 附件解析与查重统一由服务端 Python 引擎完成。本地待检原件走独立短时限额加密暂存，解析完即毁，不进持久原件卷、绝不发往云端模型。既有 Web 发票管家 `/api/v1/invoice/batches` 与 `invoice_mem` 的不留记录行为保持不变。

## V39Q-05 · HMAC 查重索引与主密钥轮换同步扩展

2026-12-08，V39-00。核查 [`backend/app/security/rotate.py`](../../backend/app/security/rotate.py) 发现 `rotate_key()` 仅扫描 `_enc` 结尾列重加密 AES-GCM 密文，不会触碰 HMAC 索引列；若直接用主密钥派生 HMAC 做查重唯一索引，轮换主密钥后历史查重库将静默失配。

决定：`V39-I-01` 建立 `invoice_identities` 查重索引时，必须同步扩展 `backend/app/security/rotate.py` 的 `rotate_key()` 与 `verify_key()`，在轮换主密钥时解密规范身份密文、用新主密钥派生的域密钥重算并更新 HMAC 索引，且通过专门的轮换测试验证轮换前后历史发票仍能精确命中。

## V39Q-06 · 四项新增权限默认不自动授予任何角色

2026-12-08，V39-00。核查 [`backend/app/security/permissions.py#L41-L52`](../../backend/app/security/permissions.py) 发现内置角色按 `use.*`、`content.*`、`sys.*` 前缀自动汇总权限。

决定：
1. 不引入复杂多公司组织树数据权限，简化为四项独立权限点：`use.invoice_folder`（本机发票夹与本人最小命中证据）、`content.invoice_audit`（两家授权公司企业发票风险审计）、`sys.invoice_oa`（OA 连接与模板同步配置）、`sys.ops`（商衡服务器轻量化运维）。
2. 四项权限统一采用**显式授权**，显式从 `BUILTIN` 内置角色默认集合排除；旧库迁移、全新安装与缺失角色补建时均不自动授予普通用户、业务管理员或系统管理员。系统管理员仅拥有分配权限的能力，不自动获得财务发票查看权限。

## V39Q-07 · 致远 OA 只读边界、专用账号与 OCR 避让主线

2026-12-08，V39-00。
1. **网络导入白名单**：[`backend/tests/test_no_network_imports.py`](../../backend/tests/test_no_network_imports.py) 封禁 `llm/gateway.py` 与 `lawsync/client.py` 之外的一切网络库（含 `socket`）。V3.9 仅为 `backend/app/invoice_oa/client.py` 新增受控内网白名单例外（严格校验配置的内网主机/协议/端口、禁跨主机重定向、仅允许已实测五条只读路径），绝不作为通用出网例外。
2. **绑定人员隔离**：OA 附件下载须绑定企业新建的**专用最小权限只读 OA 账号**，不复用在职员工个人账号，避免会话互踢或人员变动断链。
3. **资源避让与覆盖分级**：OA 历史同步附件若需走全局单锁 `worker.ocr_slot()`，按低优先级避让主线合同/标书解析任务（并支持配置历史回溯 OCR 限流/时段）；非发票附件（行程单、审批截图等）正常跳过不报故障，加密/一页多票等解析异常单列为覆盖不足；界面明确展示“OA 历史覆盖起始日期”。

## V39Q-08 · 三批独立验收与运维/半自动升级边界

2026-12-08，V39-00。按 `CLAUDE.md`“永不过度设计不用于删减已确认功能”的约束，不取消管理员运维与服务器更新目标，但改为 **三批独立验收（A 客户端 → I OA 与发票夹 → O 轻量化运维与半自动升级）**，前两批不等待第三批即可投入使用。
1. **模型资源操作按真实边界**：`app`/`worker` 内的 NER、向量与 OCR 模型无独立卸载接口时，严禁造假按钮，明确展示“需受控重启所属服务”及在途任务影响；`transcriber`/`translator` 按实际启用的 Compose Profile 独立启停；云端模型仅支持测连与启停；`db` 首期只读健康。
2. **宿主执行器安全**：部署在 Ubuntu 宿主机的轻量 systemd 服务经权限受限 Unix Domain Socket 与 `app` 通信（不把 Docker socket 挂给 `app`；`app` 侧专用最小客户端模块在 O-02 单独评估白名单）；固定白名单 argv，不拼 shell、不提供远程终端。
3. **服务器升级先半自动**：复用 `build_release.sh` 与 `upgrade.sh`，含包完整性/签名预检、PVE 快照提示、遇 `Caddyfile.new`/`caddy/*.new` 暂停人工核对；`V39-O-03` 设架构评估停点，若安全可靠实现远程触发部署成本过高，则先保留更新包管理、预检与操作指引，实际执行维持 SSH 运行 `upgrade.sh`。

## V39Q-09 · 工作区既有未提交改动的隔离规则

2026-12-08，V39-00。规划时检测到当前工作区存在既有未提交改动（`fapiao-print-master/` 与 `frontend/src/views/ContractCompare.vue`）。V3.9 全阶段任务严格遵守只 `git add <本卡具体路径>`，不得暂存、回滚或修改工作区中不属于本卡的既有文件。

---

## 待确认项（实质决策，进入对应阶段前由用户拍板）

### V39Q-10 · 新增菜单/入口与桌面端基本参数（开工前确认）

状态：**已确认（2026-12-08）**。随 `docs/v39/PLAN.md` 确认生效：
1. **界面入口方案**（不新增左侧一级侧栏）：
   * `工具 → 发票管家` 内新增“发票夹”页签（持有 `use.invoice_folder` 或 `content.invoice_audit` 时显示）；
   * `设置` 内新增“发票与 OA”（`sys.invoice_oa`）和“系统运维”（`sys.ops`）两个管理分页（原有“数据”页保持不变）。
2. **正式客户端标识与会话默认策略**：
   * 应用标识暂定 `com.shangheng.si`（需在 `V39-A-00` 核查与现有安装环境无冲突）；
   * 桌面持久设备会话默认有效期 `30 天`（管理员可配区间暂定 `7–90 天`）；
   * 是否批准正式客户端默认安装包形式仅提供 Windows x64 NSIS 安装包（不另做便携版，避免与自启、凭据保护和自动更新冲突）。

### V39Q-11 · 致远 OA 生产对接与发票库政策（第二批 I 前确认）

状态：**待确认**。以下企业运行参数不进仓库，由管理员在测试/正式环境录入，但需在 `V39-I-02` 前确认政策口径：
1. 第二公司费用报销流程模板的实际编号及公司显示名；
2. 服务端实际访问 OA 的内网地址/端口、是否可启用 HTTPS（若暂只能用内网 HTTP，需明确确认受控网段与明文传输风险）；
3. OA 侧是否为商衡服务器出口 IP 放行，并已准备专用的最小权限只读绑定人员账号；
4. 历史报销首次同步起始日期（例如自 `2025-01-01` 起）及企业发票身份库的保留期限政策（如永久保留或按财年保留若干年）。

### V39Q-12 · 第三批 O 签名发布与受控升级停点（第三批 O 前确认）

状态：**待确认**。在完成第一、二批后，进入第三批 O 前最终确认：
1. 宿主运维执行器在测试虚拟机与 `172.16.11.252` 上的 systemd 部署与安装脚本纳入方式；
2. 客户端自动更新（Tauri updater）与服务器离线包的签名密钥管理方式（离线私钥保管人、公钥内置位置）；
3. `V39-O-03` 服务器升级是推进到“执行器半自动调用 `upgrade.sh`”，还是先停留在“更新包上传、校验、预检与 SSH 操作指引”。

---

## 补充已确认决策（2026-12-08 用户确认写入）

## V39Q-13 · 工作台首页改版（去模块大卡、居中待办、底置问答框）

2026-12-08，V39-00，**已确认**。现行 [`WorkbenchHome.vue`](../../frontend/src/components/assistant/WorkbenchHome.vue) 中 4 张 `208px` 模块大卡片（文件审核、标书初审、会议纪要、翻译）与左侧常驻导航栏高度重复，将真正需要用户立即处理的「待你处理」挤出首屏底部，且发消息转入对话页时输入框位置上下跳动。

决定（Web 与桌面端共用一次修改）：
1. 去掉工作台首页的 4 张模块大卡片；顶部收紧为轻量化问候与出口信任条。
2. 中间聚焦「待你处理」清单（最多 5 条，保留迷你往返线与一键直达按钮；无待办时仅显示一行清净的空态提示，不留大片死白）；第二批 `V39-I-04` 上线后，将「待处理发票查重风险」统一汇入该区。
3. 工作台问答输入框固定在底部居中（宽 760），上方紧贴保留 4 个快捷开始小胶囊；发第一条消息进入对话页时输入框位置原地不动，零跳动。
4. 在 `V39-Z` 同步更新 [`docs/design/frontend.md`](../design/frontend.md) 8.2 节工作台规范。

## V39Q-14 · 客户端出包预置默认服务器地址与零手动证书信任

2026-12-08，V39-00，**已确认**。为避免普通员工首次使用手输内网 IP 出错及手动导入/核对 CA 根证书的门槛，决定：
1. **公开源码不写死真实 IP 或公司证书**；构建企业桌面安装包时支持通过构建参数（如 `--server-url`、`--site-ca root.crt`）将当前企业商衡 HTTPS 地址与公司公开根证书（纯公钥，不含私钥）打入安装包只读配置。
2. **开箱直达登录页**：员工安装后双击打开直接加载默认服务器进入登录页，不再弹首次地址引导窗；仅在登录页底部角落和托盘菜单保留低调的「服务器设置 / 切换服务器」本地窗口入口（切换时自动注销、隔离缓存）。
3. **双层零手动严格证书校验（绝不提供“跳过/忽略全部证书错误”）**：
   * Rust 后台 HTTP 客户端直接以内置 `root.crt` 为唯一信任锚，不碰系统证书库。
   * WebView2 主界面在 `V39-A-00` 实测二选一：**首选**通过 WebView2 `ServerCertificateErrorDetected` 底层回调结合内置 `root.crt` 做严格密码学验签（免修改系统根证书库、安全范围仅限商衡主机）；**备选**由 NSIS 安装器在安装阶段静默自动导入本机受信任根证书存储（`LocalMachine\Root`）。仅服务器换发新证书且客户端尚未更新时退回内置提示页。
   * **V39-A-00 实测结论（2026-12-08）**：方案 1 已在真实 WebView2 `158.0.4370.61` 与 V3.8.0 Docker 栈实测通过（`ICoreWebView2_14::add_ServerCertificateErrorDetected` + CryptoAPI `hExclusiveRoot` + `CERT_CHAIN_POLICY_SSL`），主文档/XHR/`<img>`/下载/2MB 上传进度全部直通，伪造 CA（`0x800B0109`）、错误 SAN（`0x800B010F`）与跨源均返回 `CANCEL` 严格拒绝。推荐定案方案 1，免改系统根证书库，待用户确认。

## V39Q-15 · Tauri 2 远端同源 IPC 显式声明与重启无感恢复机制

2026-12-08，V39-A-00。POC 实测发现两项工程定案：
1. **Tauri 2 远端 IPC 白名单机制**：当主窗口加载远端 HTTPS 来源（`capabilities[].remote.urls`）时，Tauri 2 默认拒绝所有自定义 `#[tauri::command]`（报错 `not allowed. Plugin not found`）。`V39-A-01` 必须在 `desktop/src-tauri/build.rs` 中通过 `tauri_build::AppManifest::new().commands(&[...])` 显式列出最小原生命令，并在 capability 中仅对锁定的单一企业 HTTPS 来源按 `allow-<cmd>` 逐条放行。
2. **重启/隔夜 WebView2 会话恢复机制**：现有 Web 会话 Cookie 无 `Max-Age`，重启后 WebView2 会丢失会话 Cookie。实测采用 **Rust 后台从 Windows Credential Manager（DPAPI 加密）读取设备令牌 → 换取短时单次 `resume-ticket` → WebView2 换发绑定同一 `device_session_id` 的 HttpOnly Cookie**，实测通过隔夜模拟、重启恢复及退出/改密/强踢/停用四类撤销双侧同步 401，且不存明文密码、不读网页 Cookie。

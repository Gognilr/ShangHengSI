# 工作台核对与 W01–W13 说明校正（候选草稿，未签收）

核查点：隔离分支 parallel/u01，源码 3249148e77c5275d375134fcfe685debc59f8878，原整改基线 b62c092a。编号按 [审查 A7](AUDIT.md#a7) 和 [TRACE](TRACE.md)。A7 的 cc44a99a 是旧审查点，不是下表当前行为。下文为建议，不更新用户手册、工程规范、许可原文或运维规程。

**怎样读证据**：源码声明 ≠ 已分发包 ≠ 已部署现场。以下“回执”只继承该回执实际环境、输入和结论。未对照安装包清单或现场版本，本稿不提供下载地址，不承诺升级成功。回执均在本目录 reports/；B05 以末尾最终限定结论为准，不取开头的历史“进行中”代替。

| 编号、现有说法与目标文件 | 已见实现或证据（路径相对仓库根） | 建议替换内容或具体待决条件；责任与签认 |
|---|---|---|
| W01 旧审查称 AGENTS.md 限定 V3.9；本检出已改按阶段授权 | AGENTS.md「任务入口」、docs/ENGINEERING.md「阶段与授权」、reports/PRD-00.md | 不把临时分支写成永久规则。本期交接可写：“整改基于 work/production-remediation-20261226；并行分支仅作候选，不代表签发或部署。”00/U03核对；受保护文件无必要不改，若需改由 Z/负责人审批。 |
| W02 旧 CLAUDE.md、docs/SPEC.md 首页以早期版本和迁移代表当前 | 本检出无 CLAUDE.md；工程入口为 docs/ENGINEERING.md；SPEC 首页仍标 V3.9.0。backend/app/db/alembic/versions/0087_review_evidence.py 已存在，B05 有迁移证据。 | “V3.9.0 为历史规格；本候选源码含 0087 轮次证据迁移。实际库版本以该库迁移回读为准。”00/U03；Z 对最终 head、制品与部署记录分别确认，不能据文件名推断现场。 |
| W03 三语 README 首屏及源码版本段：3.9.6 | desktop/src-tauri/{tauri.conf.json,Cargo.toml}：3.2612.12；fapiao-print-master/src-tauri/tauri.conf.json：3.7.1，00 回执同值。README.md / README.zh-CN.md / README.ja.md 第 7、198 行的版本及设置入口待校正。frontend/src/utils/permissions.ts（release-notes 独立页签）、frontend/src/router/index.ts、frontend/src/components/settings/ReleaseHistory.vue（当前服务器版本）、frontend/src/components/ReleaseAnnouncement.vue 均指向设置 → 版本更新。 | 三语共同口径：“本次检出中 Windows 主客户端源码版本 3.2612.12，独立发票打印工具 3.7.1。登录后从账号菜单打开「设置 → 版本更新」，查看「当前服务器版本」；下载安装版另核安装包版本。”不以桌面版本替代服务端标题。U03/Z 向发行负责人核正式链接、包名、摘要、签发状态，再同步三语标题与下载说明。 |
| W04 SPEC「仅正文」未分清文字与图像识别 | backend/app/parsing/{docx,docx_images,image}.py；B04 回执§1–2 在普通/标书入口核对文本框与页眉图像、未识字与损坏计数；B07 实收是限定样本。 | “图片本身不发给模型。正文区域可用的 OCR 文字仍须脱敏、复检；非正文不因此纳入。无法识读、未处理的位置请核对原件，不能据此判定无问题。”B04/B07 证据限定，Z 提 SPEC 修订，业务负责人核范围。 |
| W05 SPEC 提示词示例 2026.11-10 | backend/resources/prompts/system.md 标 2026.11-11；B05/B06 最终回执§1 验排队规则变化重确认及零发送。 | “模板版本取本轮实际模板，本候选源码为 2026.11-11；确认依据变化须重新确认，不能按今天的模板补写历史。”B06/U03 核证，Z 提 SPEC 替换；上线版另核。 |
| W06 SPEC 段长硬上限、未做全局一致性 | 起点 backend/app/review/chunking.py 仍注明长单行独占且不行内切；未收到 C01/C03 最终回执。 | 不把超限改写为允许行为。C01 实测超长单行/重试后按实际计量单位说明上限；C03 单列跨段检查覆盖、引用与未覆盖，不称“全文一致”。C01/C03 负责人交证后 Z 校正规格。 |
| W07 SPEC 称所有汇总、校验均只取所选 | backend/app/review/{job,service}.py、backend/app/standards/service.py；B05 最终回执及 B07 限定实收；旧轮、过期、非本人分别处理。 | “本轮以确认时所选材料为范围。旧轮按留存的轮次及成功请求证据回看；无法证明或已清理的内容不以当前材料替补。”B05/B07 负责；仅对回执覆盖路径使用，不推及尚未验收的 C01 范围视图或所有历史。 |
| W08 SPEC 声称证照短页保底 | backend/app/bid/{requirements,model}.py；A7 发现完整入口资格集合不全，不以孤立函数已有判断视为修复。 | 暂用限制：“请核对原件上的证照要求、主体和有效期，未列出不代表满足。”D02（D01组）交完整入口的短页、缺证/有证反例与引文证据后，由标书负责人确认保底范围。 |
| W09 SPEC 强线索列严重、只有‘不是问题’ | backend/app/bid/conclusion.py 与 review_marks.py：有提示与 dismissed/confirmed/clarify 三种人工记录；状态存在不证明重算继承正确。 | “跨家线索用于人工核对，不等于串标认定。请记录排除、确认或需澄清。”重算后何时保留、何时重审，待 D03（D01组）用同证据和变更证据联验；业务负责人核准后 Z 更新规格。 |
| W10 SPEC 主要列 Word | backend/app/bid/router.py 的 report 路由：owner、use.bid、use.export、checked；scope 支持 full、clues、pricing_xlsx、clarify_docx。frontend/src/views/BidProject.vue 的导出按钮及下拉项与四种 scope 对应；路由不是成品验证。 | “初审完成后，在本人有权限的项目中选择「导出问题清单」「只导出跨家线索」「导出报价核对表（Excel）」或「导出拟澄清事项草稿（Word）」。”须 D04/D03 对四份实物的过滤、人工状态、金额及统计逐项对齐再定稿；未断言所见筛选会自动传给导出。 |
| W11 SPEC / 中文 README 的‘管理员不能看’ | backend/app/admin/users.py、backend/app/auth/{service,router}.py；A02 实验：旧代设密码 403、无渠道冻结、不同人员审批、本人码、吊销旧凭据，非本人原件 404。frontend/src/utils/permissions.ts、frontend/src/views/settings/Users.vue、frontend/src/views/Login.vue 核对上述入口与文案。A03 另核审计调阅。 | “管理员直接访问他人任务同样返回 404。账号找回不是授权查看其他账号：须由账号管理员从「设置 → 账号」发起账号恢复、另一位账号管理员审批，本人在批准后 15 分钟内通过登录页「使用本人恢复码找回」亲自重设密码；没有恢复渠道只冻结。审计调阅、宿主机及主密钥权限另计。”A02/A03；Q03 企业线下核验与离职交接由业务/安全负责人定。不宣称管理员在任意主机身份下均无法读取。 |
| W12 docs/ops/{运维说明,服务器升级规范}.md 原规则未与所有入口实测对齐 | deploy/scripts/upgrade.sh、deploy/ops-agent/server_upgrade_runner.py；A01/A04 仅隔离 API/受控入口等证据；配置差异、Caddy、正式备份恢复尚无同版 VM 完整回执。 | 候选警示：“人工确认的恢复点与制品签名校验是两步，不可互替。未核实签名、现场配置差异或恢复点，停止升级；不要自行覆盖配置或自动覆库。”实际升级、回退次序、耗时和丢失窗口须 A04 同版 VM 联验及运维负责人确认，不把历史 SSH 操作写作当前成功流程。 |
| W13 关于页、第三方说明、三语 README 与根授权 | frontend/src/components/AboutDialog.vue、frontend/public/licenses/THIRD-PARTY.txt、COMMERCIAL_LICENSE.md、converter/Dockerfile；根文件写 AGPL-3.0-only 或另行书面商业授权，不足以证明任一成品内 FFmpeg 构建与再分发条件。 | “项目授权与所附第三方组件分开核对；以对应制品附带的许可、组件清单及取得的书面授权为准。”A06（A05组）按源码、镜像、桌面包提交依赖/构建凭证；权利人/Q06 决定可交付范围，未明的制品暂停对外交付。不自行改证书、许可原文或关于页。 |

## 可独立复核的工作台色值（不是运行验收）

frontend/src/components/assistant/WorkbenchHome.vue 第175、244行：外发说明 .dock-note 是操作文字，标准倍率为 12.5px，使用 --si-ink-4。frontend/src/styles/theme.css 浅色 11/14/24/25 行、深色 157/160/170/171 行。用不透明令牌的 sRGB 值逐通道归一化，c≤0.04045 时取 c/12.92，否则取 ((c+0.055)/1.055)^2.4；L=0.2126R+0.7152G+0.0722B，比值=(L亮+0.05)/(L暗+0.05)。

| 前景（当前 → 候选） | 对照底色（画布 / 卡片） | 当前比值（画布 / 卡片） | 候选比值（画布 / 卡片） |
|---|---|---|---|
| 浅色 #94A0B2 → #5E6B7E | #F3F6F9 / #FFFFFF | 2.44 / 2.65 | 4.99 / 5.41 |
| 深色 #5E6A7B → #8E9AAB | #0B0F14 / #121820 | 3.50 / 3.25 | 6.74 / 6.25 |

当前四种组合均低于 4.5；在纯色背景上可考虑现有 --si-ink-3，但不能保证浅色叠层。以上不是渐变、叠层的实际像素或浏览器 computed style。实测时在浅/深、1366/1440宽、标准/放大、无动画下核对焦点、截断、失败/清理/无权限和跳转；ReceiptStrip .strip 与 RailSummary .coverage 都有单行裁切，是否遮住关键信息须看实际宽度，不预判失败。SentDrawer 的成功回复字段不代表所有尝试均已送达。待 C01 核定范围后再联验三视图和缺口 → 依据 → 处置 → 导出，用时与漏察次数不得预填。

**U01 局部候选（静态）**：沿 WorkbenchHome .hub-dock → .hub → Assistant.vue .assistant-page → MainLayout.vue .main 核对：前三级没有不透明底色，工作区画布有可关闭的顶部径向浅光。以 theme.css 两个渐变中心最大 alpha 叠在画布上作为保守组合（浅 0.0936 / 0.072，深 0.1404 / 0.1152；非实际同点像素），得到浅约 RGB(213,228,239)、深约 RGB(29,51,64)。ink-3 在最保守浅底约 4.18，故选正文令牌 --si-ink-2。实际局部修改 .dock-note：ink-4/12.5px → ink-2/--si-font-body；浅色画布/白卡 9.55/10.35，深色画布/卡片 12.21/11.33，最大组合色约 7.99/8.37。标准/较大/特大字号分别 14/14.98/15.96px，行高 22/23.54/25.08px。说明是普通 p，无 hover/disabled 或焦点行为；不动相邻按钮、输入区和焦点样式。文字正常换行，无固定高度或省略；底部区域 flex:none，中间待办 min-height:0 且纵向可滚动，但窄窗和特大字号的整体可见性仍须浏览器实测；未宣称无截断。Assistant.vue 对话页另有同名样式，但不在本次局部授权，不改。未改全局主题。未进行构建或浏览器验收。

**U02 / 移交**：未在同机浏览器运行长文、大表、300 页混宽 PDF，性能基线、P95、内存与低配结果均未测。沿用 A01 的启动器无浏览器二进制证据，不重复失败启动；先备齐同机隔离浏览器与同输入再测，不上窗口化或页面调度改造。未改 README、受保护文件或全局布局；应用只改上述工作台说明的局部样式。本稿不是 U01–U03 六项签收或 Z 的发布决定。

## U01/U02 云端续查与最小补验条件（未签收）

- 构建：Node 24.24.0、npm 11.21.3 在位；本树与共享 SHSI 树均未见 frontend/node_modules、frontend/dist；npm cache ls 退出0但无缓存条目，vite 查找退出1。既有 A01 冻结前端归档（49aa0c78）回读 SHA256 为 `0bfe62f86b428a6d9cdcfc637883c0bc83d36fdb301100d056014217fd7815cb`，与 A01 回执一致。该归档与本树的前端差异是 WorkbenchHome.vue 的局部样式，故不能用旧制品代替新构建；未安装依赖或借外网构建。
- 浏览器：沿用 A01 启动器 127 及独立浏览器无法访问隔离回环地址的正式记录，本次仅静态确认 /opt/codex/browsers 内仍无浏览器核心，没有重复启动。独立平台云浏览器尝试打开不含产品内容的 data: 局部样式核对引导页，策略拒绝非 HTTP(S) URL，未能渲染任何页面；不绕过策略、不公开端口、不将源码发送到外站。没有实际 DOM、截图、computed style、交互或性能测量证据。最小补验条件是同一隔离环境预置完整 Chromium 及锁定依赖，或平台明确批准隔离私有制品和模拟 API 的可达通路；否则须另行授权用户主机的隔离浏览器（现有其他组授权不覆盖 U）。
- 已知 1024×768 问题：KICKOFF 122 行及 App.vue 91 行，body min-width:1280px（SPEC 21），算式 1280−1024=256px；复用 B04 的既有横滚观察，不是新一次实测。界面规范要求 1366/1440 宽，不能把标书 1024 的历史通过推及普通审核。改变 App.vue 及最低支持宽度属于 U01 卡外，须按 KICKOFF 第十二节获明确授权。最小方案：如确认支持 1024，则只在证实全局 body 下限是原因后调整下限/断点，并逐页验证普通审核与标书的按钮与三栏布局、键盘、滚动及 1366/1440 相邻回归；现不改全局或承诺 1024 可用。
- U02 既有入口：review-density-browser.cjs 使用 900 段、202 问题、首尾交错点击、缺定位 F1-P9999，另验密集同处和键盘；尚不足卡定 2000 段、100 分散问题、超长单段和合并格大表。review-session-reads-browser.cjs 负责换稿、失败重试、用户隔离；review-save-browser.cjs 负责原生保存路径；review-long-load-browser.cjs 为 180 段模拟会议/翻译/流式读及 P03 资源/长任务窗口，不是合同大表或 300 页混宽 PDF。backend/tests/test_preview_api.py 仅作为后端预览入口；DocPreview.vue 静态可见全部页尺寸逐页获取、可见页观察及远页画布回收，不能据此判定瓶颈。后续采用同一冻结的虚构样本，扩展现有适用入口的合成输入（2000段、100分散位置、合并格/超长段、300页混宽 PDF），先采基线，再仅按实测瓶颈调整；记录首屏、首跳、P95、峰值内存、最终目标、高亮/返回、旧请求与失权；未取得同版构建浏览器不得进入性能优化。

# 商衡SI（ShangHeng SI）

[English](README.md) | **简体中文** | [日本語](README.ja.md)

企业商务文件 AI 智能审查助手：在公司局域网内使用的商务文件初审工具，适用于合同、报价单、订单、询价函和各类函件。

**V3.9.6 源码候选，尚未发布。** [版本说明](backend/app/auth/release_notes.json)

文件由公司内网服务器解析、校验并**自动脱敏**。使用外部模型时，网关复检后发送脱敏文本，不发送原件；服务器还原结果后再展示。Windows 的“本地保留”指原件保留位置，不代表仅在这台电脑上计算。

> ⚠️ 本工具只做**初审**，结果不能代替法务、合规和业务人员的审核。

## 工作流程

```text
上传文件 → 内网服务器解析与校验 → 自动脱敏 → 用户确认 → 云端大模型初审
        → 内网服务器还原并显示问题清单 → 追问与按问题讨论
        → 导出 Word 报告 / 问题清单 / 批注版
```

1. **上传**：可上传多个文件。工作台和文件审核新建会话时不提供外发策略开关。
2. **内网处理**：解析为统一的文档模型；本地校验金额、合计、日期、币种等；把企业名称、人名、金额、账号、电话等替换为“客户\_A”“\[金额\_1]”之类的代号。
3. **确认**：用户确认哪一方是“我方”，查看脱敏摘要，并预览实际将发送的文本。
4. **AI 审核**：模型对每一条审核要求给出结论，列出问题，并附位置编号和逐字引用的原文；引用是否准确在内网校验。
5. **查看结果**：问题清单显示还原后的真实名称，审核进行中流式呈现；可以继续追问（追问内容同样先脱敏再发送），按单个问题讨论并采纳讨论稿，导出 Word 报告、问题清单或批注版。模型回复带引用锚点，点击后以浮层显示引用来源（知识库、历史记录或法规）。

已有的 `local_only` 任务只做内网校验，不调用外部模型。单证核对先在内网进行；允许调用模型时，缺项可能由外部模型从脱敏文本中补取。

## 功能模块与新版亮点

侧栏按“一事一入口”分组（V3.4）：

| 模块 | 说明 |
|-|-|
| 工作台 | 按模块查看待确认事项，异常与发票待核实事件单列。在同一会话里就文件提问、按意见讨论。 |
| 文件审核 | 上述文件审核流程（首页 `/review`） |
| 合同对比 | 比对和导出 Word 对照表时，两稿均上传到公司内网服务器临时比对，不加入审核历史。 |
| 标书初审 | 招标方对 3～5 家投标文件做资格、符合性审查与串标线索初审（V3.4 新增） |
| 会议纪要 | 会议录音在本地转写并生成纪要 |
| 翻译 | 文件与粘贴文本翻译，本地运行 |
| 发票管家 | 本机识别国内发票，生成清单并排版打印：按 A4 / 凭证纸分组出纸、每组确认后继续，可存 PDF、导出 Excel 清单；另有 Windows 桌面客户端「商衡发票管家」。批次内容仅在内存中暂存并自动清除。 |
| 历史记录 | 全部历史审核任务与会话（V3.2 起由“审核历史”改称） |

### V3.9.6 候选版变化

- **企业发票夹**：直接核验一张发票，不加入清单。核验只查已同步的 OA 记录，未查到不代表未报销。Windows 已绑定目录的用户可在「我的发票」查看收票状态，风险提醒与收录记录分开显示。网页版可查本人历史，不监听本机目录。
- **OA 设置**：按公司查看实际同步进度和排队、重试状态。管理员可按报销单号选择样本核对详情与附件，诊断不会导入数据或启动同步。
- **法规全文**：分开统计全库、现行有效法规和本页的全文数量。管理员可分批同步符合条件的法规，核对后确认入库。升级不自动补齐全文。
- **Windows 主客户端**：企业安装包可在构建时预设服务器地址，仅在没有自定义地址时使用，已保存的地址和证书设置不变。独立发票打印工具不变。

### V3.9.5 变化

[开发计划](docs/v395/PLAN.md) · [逐项验证进度](docs/v395/TASKS.md)

- **审核与保存**：分开说明本轮审核范围、已处理意见和可写入的修改。同一处的多条意见可以展开，筛选后保留原编号。只生成可写部分时，其余改动仍需核对。网页发起下载不等于已保存到电脑。
- **回稿核对**：选定参考稿和要核对的改法后，可逐条比对回稿中能可靠定位的文字。新增内容和例外条款需另看，文字一致不代表已核对全文或符合要求。
- **待办与发票**：工作台和侧栏共用待确认数量。超过五项可带着条件进入历史记录，读取失败时可以单独重试。发票专岗按权限进入对应页面，Ctrl+K 可搜索“发票”。
- **处理范围**：识别为页眉、页脚的内容留在内网供查看，不发给外部模型。「本人历史收录」可按日期和报销状态跨页筛选；当前目录仍只筛本页，OA 报销判定不变。
- **Windows 客户端**：从 3.9.5 客户端起，发现更高版本的人工下载包时，可提示前往浏览器登录页下载。提示本身不会安装软件。应用内安装仍需通过签名校验并由你确认。

V3.7.x 亮点

- **发票打印上线（V3.7.0）**：发票管家新增离线排版打印，清单与打印版面共用同一批文件，按 A4 / 240×140mm 凭证纸分组出纸、每组确认后才继续，支持手动配纸、左装订、PDF 保存与 Excel 导出；配套 Windows 桌面客户端「商衡发票管家」（Tauri，标准版与 OCR 版）随仓发布，V3.7.1 完成双端界面优化，V3.7.2 补齐网页端自动配纸与预览联动。
- **出口复检加固（V3.7.3）**：普通审核与会话审核的发送前复检全流程实测——拦截、定位替换、单独复检、明确确认后才入队。
- **DOCX 表格保真（V3.7.3）**：横跨、纵跨、嵌套表的脱敏、还原与批注都落回原格。
- V3.7.3 已于 2026-12-05 正式发布，生产服务器完成升级并通过现场核验（发票打印实测纸幅、目标打印机出纸）。

V3.6.0 亮点

- **澄明二版「衡线」**用往返线统一显示本机处理、遮住、复检、模型和还原进度。
- **文件审核**首次送审后保持代号稳定，各轮按保存的对照表还原。
- **合同对比**改进多稿对齐，覆盖页眉、页脚与文本框，支持导出 Word 对照表。

V3.5.1 质量修复

- 现场录音草稿按账号隔离；备份核对数据库引用的原件，缺件包在恢复切换前被拒绝。
- 标书结果与 Word 按同一次扫描覆盖发布，结果页可更正唱标价；批注按所选轮次的文件归属。
- 文件审核重开回到审核，确认脱敏与送审一步完成；只加附件不再自动续发提问。确认页可就地校对 PDF 扫描文字。
- 合同对比、单证同额异币、翻译停止状态、历史筛选、备份空间告警、知识库失败重传与合同沉淀状态一并修正。

V3.5.0 亮点

- **澄明界面**采用衡线标志，提供浅色、深色、三档字号与四档动效。
- **文件审核**支持会话内多稿对比，可只复审有变化的条款及上轮未决问题。PDF 与扫描件可导出 Word 问题清单。
- **标书初审**在开标时给经办人员列出严重问题与原件证据，先做本机检查，再按需对尚待判断的 ★ 或否决要求做模型补查。
- **本机处理**补充表格列头脱敏、标书图像凭证识别与信用证日期、金额核对。专职人员可沉淀脱敏后的审核条文和标书要求。

## 安全与隐私设计

- **唯一出网点**：只有 `backend/app/llm/gateway.py` 可以访问外网。网关依次执行：每月调用上限检查 → 出口复检 → 发送 → 记录 `llm_calls`。
- **出口复检**：发送前再扫描一遍，检查对照表中的全部真实值，以及未替换的电话、邮箱、账号、证件号、金额；发现即拦截，不发送。
- **只发文本**：不向模型发送图片和原文件。
- **加密存储**：原件、对照表、敏感字段用主密钥做 AES-256-GCM 加密。
- **严格的归属校验**：所有任务接口都校验所有者，非本人（包括管理员）一律返回 404。
- **日志干净**：日志中不出现原文、真实名称、金额和 API 密钥。

## 适用文件

| 类型 | 例子 |
|-|-|
| 合同 | 销售合同、采购合同、框架协议 |
| 报价单 | 报价单、形式发票 |
| 订单/供货单 | 采购订单、供货单 |
| 询价函 | 询价函、RFQ |
| 函件 | 供货函、承诺函、通知函、索赔函等 |

支持格式为 DOCX、PDF（文字版和扫描件）、XLSX、JPG、PNG；旧版 Office 格式由离线的 converter 服务在本地转换（见系统架构）。

审核维度：表述、逻辑、法律、合规与制裁、商务。

## 技术栈

| 层 | 选型 |
|-|-|
| 前端 | Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router |
| 后端 | Python 3.12、FastAPI、Uvicorn、Pydantic v2 |
| 数据库与任务队列 | PostgreSQL 16（同时用 `SELECT … FOR UPDATE SKIP LOCKED` 承担任务队列） |
| ORM 与迁移 | SQLAlchemy 2、Alembic、psycopg 3 |
| 解析 | python-docx + lxml、openpyxl、pdfplumber、RapidOCR（PP-OCRv6 模型，onnxruntime CPU 推理） |
| 桌面客户端 | Tauri 2 + 原生 HTML/CSS/JS（商衡发票管家，`fapiao-print-master/`） |
| 加密 | cryptography（AES-256-GCM）、argon2-cffi（argon2id） |
| 大模型 | 任意 OpenAI 兼容的 Chat Completions 接口（如 DeepSeek），只在网关中通过 `httpx` 调用 |
| 部署 | Docker Compose v2、Caddy 2（HTTPS 与静态文件） |

## 系统架构

7 个服务，全部运行在一台 Ubuntu Server 24.04 虚拟机中，定义见 `deploy/docker-compose.yml`：

```text
员工浏览器（局域网，HTTPS）
  └─> web     Caddy：前端静态文件 + 转发 /api
        └─> app     FastAPI：全部接口、追问对话
              ├─> db      PostgreSQL：数据 + 任务队列
              └─> /data/files（加密原件，共享卷）
worker    解析、OCR、本地校验、脱敏、AI 审核、备份、定时清理
          └─> 云端大模型接口（唯一允许的出站地址）
converter / transcriber / translator
          离线辅助服务，完全不接网络（network_mode: none），
          只通过共享的 /spool 卷与 worker 交换文件
          （旧格式转换、录音转写、本地翻译）
```

## 目录结构

```text
backend/    FastAPI 应用、worker、Alembic 迁移、资源文件、测试
frontend/   Vue 3 单页应用
fapiao-print-master/  商衡发票管家 Windows 桌面客户端（Tauri）
converter/  离线旧格式转换服务（不接网络）
transcriber/ 离线录音转写服务（不接网络）
translator/ 离线本地翻译服务（不接网络）
deploy/     docker-compose.yml、Caddyfile、.env.example
docs/       SPEC.md（完整规格）、TASKS.md（任务清单）、open_questions.md、design/、
            各版本目录（v2/ … v373/）、acceptance/（安装与升级记录）、ops/（运维说明）
```

## 快速开始（开发环境）

需要 Docker（含 Compose v2）；开发前端还需要 Node.js。后端的运行、测试和迁移一律在 Docker 中进行。以下为 PowerShell 写法，在 bash 中把 `${PWD}` 换成 `$(pwd)`。

```powershell
# 构建运行镜像，生成开发用主密钥（目标文件已存在时会拒绝覆盖）
docker build -t aireview-backend:dev --target runtime backend
docker run --rm -v "${PWD}/deploy/secrets:/out" aireview-backend:dev python -m app.cli gen-key --out /out/master_key

# 准备环境变量文件，然后填写 POSTGRES_PASSWORD
# （本机 80/443 被占用时，把 HTTP_PORT/HTTPS_PORT 改为 8080/8443）
copy deploy\.env.example deploy\.env

# 启动整套系统（app 启动时自动执行 alembic upgrade head）
docker compose -f deploy/docker-compose.yml up -d --build
```

前端开发服务器（`/api` 代理到已启动的系统）：

```powershell
npm --prefix frontend ci --include=dev
npm --prefix frontend run dev        # http://localhost:5173
```

运行后端测试：

```powershell
docker build -t aireview-backend-test --target test backend
docker network create aireview-test
docker run -d --name aireview-test-db --network aireview-test -e POSTGRES_PASSWORD=test postgres:16.15
docker run --rm --network aireview-test -e TEST_DATABASE_URL=postgresql://postgres:test@aireview-test-db:5432/postgres -v "${PWD}/backend:/srv/backend" aireview-backend-test pytest -q
```

`deploy/.env`、`deploy/secrets/`、`deploy/backup/` 都不进仓库。

## 项目状态

本分支新增与 Web 共用界面的 Windows 客户端、服务端生成的 Word 原生修订版、按需本地保留与同指纹原件重关联，以及含只读 OA 接入的企业发票夹。文件仍由公司服务器解析。[D-02](docs/v39/reports/V39-D-02.md) 与 [I-04](docs/v39/reports/V39-I-04.md) 区分了合成样本验证和现场办公机、OA 试运行。

宿主运维按需启用；服务器签名升级须独立启用执行器、明确确认，Caddy 有差异先暂停复核。[O-03](docs/v39/reports/V39-O-03.md) 的一次性 Ubuntu VM 已验证虚构工作负载切换。

服务器版本以运行时的 `APP_VERSION` 为准，登录后可在「设置 → 个人 → 版本更新」查看。仓库中 [Windows 客户端](desktop/src-tauri/tauri.conf.json) 和[独立发票打印工具](fapiao-print-master/src-tauri/tauri.conf.json) 的源码版本分别为 3.9.6 和 3.7.1，不代表现场安装包已更新。Windows 实机升级与本机写盘、真实 OA 试点、低配电脑长时观察和用户验收仍需分别验证。

## 文档

- [docs/SPEC.md](docs/SPEC.md)：完整的产品与开发规格
- [docs/TASKS.md](docs/TASKS.md)：任务拆分与进度
- [docs/open\_questions.md](docs/open_questions.md)：规格未写明的细节及其决定
- `docs/acceptance/`：生产服务器的安装与升级记录；`docs/ops/`：运维说明（安装、升级、备份与恢复）
- [ENGINEERING.md](docs/ENGINEERING.md) / [AGENTS.md](AGENTS.md)：AI 编程助手在本仓库中工作时遵守的规则

## 许可证 / License

本项目源码采用双授权发布：**GNU Affero General Public License v3.0 only（AGPL-3.0-only）**，详见 [LICENSE](./LICENSE)，另有商业授权可选：

- 你可以在 AGPL-3.0 条款内自由查看、使用、修改、再分发本源码，包括在自己组织内部部署使用；
- 通过网络向用户提供修改版服务时，AGPL-3.0 要求向这些用户提供对应源码；
- 不想履行 AGPL-3.0 义务的（例如闭源分发、闭源 SaaS/托管、OEM 集成进闭源产品），请见 [COMMERCIAL_LICENSE.md](./COMMERCIAL_LICENSE.md) 申请商业授权；
- 「商衡SI / ShangHengSI」名称与标识不包含在源码许可之内，见 [TRADEMARK.md](./TRADEMARK.md)。

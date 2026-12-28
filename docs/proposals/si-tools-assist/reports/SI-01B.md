# SI-01B 完成回执 · 工具箱界面、CAD 与发票复用

- **基线与分支**：基于 `feat/si-tools-assist@0c45b918`（上游 `main@1babff92`）
- **提交范围**：仅提交 `toolbox/web/`、`toolbox/release/`、3 处发票本机组件最小适配及本回执，未修改主站登录权限、平台桥、审查服务或工作区既有未跟踪提案文件。

## 实际变更文件

- `toolbox/web/`：
  - 工程与构建：`package.json`、`package-lock.json`、`.npmrc`、`tsconfig.json`、`vite.config.ts`、`index.html`、`.gitignore`、`scripts/sync-assets.mjs`、`scripts/fetch-cad-fonts.mjs`、`public/favicon.svg`、`public/cad-assets/fonts/fonts.json`
  - 样式与垫片：`src/styles/theme.css`（遵循澄明二版浅色令牌）、`src/shims/{platform,save,invoiceTypes}.ts`（零主站桌面桥/工作文件夹/认证耦合）
  - 核心页面与接口：`src/main.ts`、`src/App.vue`、`src/api/toolbox.ts`、`src/composables/useToolboxState.ts`、`src/utils/fileRouting.ts`、`src/components/FilePicker.vue`、`src/views/Home.vue`、`src/views/PdfTools.vue`、`src/views/CadViewer.vue`、`src/views/InvoiceEntry.vue`
  - 测试：`tests/toolbox.test.ts`
- `frontend/src/components/invoice/print/`（最小适配，主站默认行为不变）：
  - `InvoiceLayout.vue`、`InvoiceSummaryModal.vue`：新增可选 `ephemeralPrefs?: boolean`，匿名模式下偏好仅驻留当前页内存，不读写 `localStorage`。
  - `useInvoicePrint.ts`：Web 浏览器打印调起提示文案统一为“已打开打印窗口”。
- `toolbox/release/OFFLINE-ASSETS.md`：记录静态包结构、MLightCAD 固定包版本与 14 个离线字库 SHA-256 摘要。

## 交付位置与关键实现

1. **同一静态包交付三入口**：`toolbox/web/dist/`（与 SI-01A `toolbox/deploy/compose.yml` 挂载路径 `/srv/toolbox-web:ro` 及 `Caddyfile` CSP 完全一致），按需异步加载 PDF、CAD、发票工作台。
2. **首页与零自动上传**：`Home.vue` + `FilePicker.vue` 采用澄明浅色三栏布局，无账号/历史/协助入口。选文件仅本机分类：DWG/DXF 进 CAD，OFD/XML 进发票，PDF 与图片由用户明确二选一。
3. **PDF 工作台**：直连 SI-01A `/api/toolbox/v1`（`/capabilities` 读取集中配额、`POST /jobs`、`POST /jobs/{id}/input`、`GET /jobs/{id}`、`GET /jobs/{id}/result`、`DELETE /jobs/{id}`）；`job_token` 仅存内存走 `X-Toolbox-Job-Token`，口令当次提交后立即清零，支持 12 项白名单操作、排队/取消、压缩前后体积与下载倒计时。
4. **CAD 看图与矢量出图**：锁定 `@mlightcad/cad-simple-viewer@1.9.0`、`@mlightcad/libredwg-converter@3.17.9`、`@mlightcad/cad-pdf-plugin@1.9.0` / `@mlightcad/cad-pdf-core@1.9.0`，资源基址固定为同源 `/cad-assets/`（含本地 Worker/WASM 与 14 个中文字体/SHX）。矢量出图调用 `acexPdfExportDatabase`（与 `cpdf` 同源），绝不使用截图冒充，缺字/缺外参明示且不外联。
5. **发票打印复用**：`InvoiceEntry.vue` 直接引用 `frontend/src/components/invoice/localSources.ts` 与 `print/` 组件（传 `rows=[]`、`ephemeralPrefs=true`），匿名入口限定散件格式（PDF/OFD/XML/JPG/JPEG/PNG）并按集中配额累计核限，不复制发票模块。

## 验证结果

- **代表性单元测试**（`npm --prefix toolbox/web run test`）：**4 passed (4)** — 覆盖文件本机分类零上传、SI-01A 匿名 API 契约与凭据隔离、复用 `localSources` + `readInvoiceXml` 零网络请求、虚构含 100 mm 标尺与中文标注 DXF 由 `@mlightcad/cad-pdf-core` 真矢量引擎输出 `%PDF-` 且零外联。
- **类型检查与生产构建**（`npm --prefix toolbox/web run build`）：`sync:assets` + `vue-tsc --noEmit` + `vite build` 全部通过，产出 `toolbox/web/dist/`；产物中 `index.html`、`invoice-print/`、`cad-assets/workers/`、`cad-assets/fonts/` 齐全，检索 `/api/v1/auth`、`/api/v1/assist`、`/api/v1/invoices` 泄露计数为 `0`。
- **主站回归检查**（`npm --prefix frontend run typecheck`）：`vue-tsc --noEmit` 0 错误通过。

## 未验项与交接说明

1. **真实 Stirling-PDF 容器端到端联调**：依赖 SI-01A 待备齐的 `Stirling-PDF-0.46.2.jar` 与完整 `compose.yml` + `Caddyfile` 启动后，从浏览器实测一轮完整上传/处理/下载即删。
2. **纸样校尺与双入口目测对比**：实体打印机 100 mm 标尺误差校核（≤ 1 mm）、复杂真实 DWG 浏览器渲染与登录/匿名发票入口同批虚构票据可视化对比留待现场确认。
3. **转入 SI-02A**：下一任务进入商衡主站后端 `backend/app/assist/`（登录后远程协助授权、在线设备与审计），与匿名工具箱完全独立，禁止将任何协助能力注册到匿名站点。

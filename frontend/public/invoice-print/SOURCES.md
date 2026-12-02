# 发票票面引擎 · 来源与许可

| 内容 | 版本与本地来源 | 许可及发布位置 |
|---|---|---|
| OFD 图层、XML 字段、网格及页脚布局 | 用户提供的 `fapiao-print-all/fapiao-print-web` Web 3.6.3，分别参考 `js/ofd-client.js`、`js/xml-client.js`、`js/layout.js`、`js/print.js` | [MIT · TicketChan](LICENSE-fapiao-print.txt)。适配源码位于 `frontend/src/components/invoice/print/` |
| PDF.js 与 worker | 主站锁定的 `pdfjs-dist 6.4.299`。模块随 Vite 打包，worker 由 `pdfjs-dist/build/pdf.worker.min.mjs?url` 生成同源静态资源 | [Apache-2.0](LICENSE-pdfjs.txt) |
| CMap、标准字体、ICC 和图像解码器 | 同一版本 `pdfjs-dist` 的 `cmaps/`、`standard_fonts/`、`iccs/`、`wasm/`。图像解码器随 WASM 及 JS 回退一并发布 | 分别见各子目录中的 `LICENSE*`。按 PDF.js 预期的文件名发布 |
| PDF 组装 | 提供包 `vendor/pdf-lib.min.js`，与本机已安装的 `pdf-lib 1.17.1` 发行文件字节一致 | [MIT](LICENSE-pdf-lib.md)。`pdf-lib.mjs` 为同源 ESM 包装 |
| OFD 解包 | 提供包 `vendor/jszip.min.js`，与本机已安装的 `jszip 3.10.1` 发行文件字节一致 | [JSZip MIT](LICENSE-jszip.md) 与 [pako MIT](LICENSE-pako.txt)。`jszip.mjs` 为同源 ESM 包装 |
| OFD 文字、XML 字段、页脚和水印 | 主站已有 SI Sans，Noto Sans SC 的 WOFF2 子集。来源与散列见 `frontend/src/assets/fonts/SOURCES.md` | SIL OFL 1.1。站点随 `/licenses/OFL-SI-Sans.txt` 发布全文 |

供应包 JSZip 原始 SHA-256 为 `ACC7E41455A80765B5FD9C7EE1B8078A6D160BBBCA455AEAE854DE65C947D59E`，pdf-lib 原始 SHA-256 为 `0F9A5CAD07941F0826586C94E089D89B918C46E5C17CF2D5A3C6F666E3BC694F`。ESM 包装保留原库及其许可说明，去掉 PDF-lib 的调试映射引用。PDF.js 的 QuickJS 脚本执行资源未引入，票面路径没有表单脚本执行入口。分发仅需站点已有依赖以及本目录资源。

`useInvoicePrint()` 由工作页持有。用 `setSources([{ id, file }])` 接入本批原件，以 `faces` 的来源和 1 基页码建立 `PrintPlacement`。版式交给 `InvoicePrintPreview.vue`，`exportPdf`、`savePdf` 与 `print` 共用同一拼版逻辑。显式清批时调用 `clear()`，Vue 作用域销毁时自动清理。排版视图组件可卸载、重挂载，工作页实例继续持有本批来源。导出 PDF 内的文字采用页面图像，保留打印版式。

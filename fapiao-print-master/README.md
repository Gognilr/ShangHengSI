# 商衡发票管家 · Windows

商衡发票管家是商衡SI V3.7 的独立 Windows 应用。桌面源码导入自发票酱（TicketChan，erma0/fapiao-print）的本地交付基线 c6fe752（2.7.2），保留原有 Tauri 2、Rust、原生 HTML/CSS/JS 及打印链路。上游版权和 MIT 许可见 [LICENSE](LICENSE)、程序「设置与关于」和安装时的许可页。窗口及程序图标来自商衡SI「衡线」标志。

## 使用

1. 从顶部「添加票据」（Ctrl+O）或拖入 PDF、OFD、XML、JPG、PNG、BMP。XML 结构化原件可参与汇总。
2. 在左侧队列勾选输出项，点行可定位已排入的预览槽位。队列支持筛选、排序及列表和缩略图切换。「票据汇总」支持字段编辑、CSV 和批量重命名。
3. 使用「纸张与排版」调整纸型、方向、网格、相纸、边距、切割线、水印及页脚。预览工具条缩放屏幕显示，选中票面可调整它的版面缩放、对齐、旋转及排版份数。选「规格 → 自定义」填好宽高后，点「保存为常用纸型」。在「规格」里选中常用项可重命名或删除；自动分组时也能在「输出纸型」保存和套用，仅作用于当前组。
4. 使用「打印设备」选择打印机、整版打印份数、单双面及打印模式。原有 PDF 阅读器、弹窗确认、PDFium 和 SumatraPDF 入口均可选。从顶部打印（Ctrl+P）或保存 PDF。窄窗口通过「打印参数」打开右栏。
5. 从发票酱迁移时，先在原程序导出设置 JSON，再在本应用「设置与关于」中导入。两个应用使用独立的安装和 WebView2 数据目录。企业版由管理员离线分发。安装包与便携 ZIP 均自带 PDFium、SumatraPDF 及许可。首次启动检测到缺少 WebView2 时直接运行随包的微软离线安装程序。

## 本地构建

Windows 构建使用 Rust MSVC 工具链、Node.js 和 Tauri CLI。安装和便携产物使用 ASCII 文件名 ShanghengInvoice_<版本>_x64 加对应后缀。轻量版可读取有文字层的 PDF、OFD 和 XML。OCR 版另需原有 PP-OCRv6 / MNN 构建与模型组件，可识别图片和扫描发票。

本地开发使用已安装的 WebView2。构建完整离线包前，将下列已核验文件放入 `src-tauri/tools/`。三份大文件保存在本地组件库。PDFium chromium/7834 及其许可随源码提供。

| 文件 | 来源 | SHA-256 |
|---|---|---|
| `SumatraPDF.exe` | SumatraPDF 3.6.1 官方 x64 便携包中的 EXE | `719f689b34f47be8ca105ce8484948474dafde0e106bab599e4a89326070c3d0` |
| `SumatraPDF-3.6.1-source.tar.gz` | SumatraPDF 官方 3.6.1rel 源码归档，随包分发 | `1dd2d727f7591d6eb34a2d99787fbcc9125062583128b1340b300fbea5b3cb24` |
| `MicrosoftEdgeWebView2RuntimeInstallerX64.exe` | Microsoft Evergreen Standalone Installer，x64，安装程序版本 1.3.319.41 | `45769d66809a9652050f8a91ab5329881b65cc4123fe7c733841deefbef91bf6` |

~~~
npm ci --include=dev
npm run dev
npm run build
npm run build:ocr
npm run build:all
npm test -- --workspace
~~~

专项使用本机 Chrome 或 Edge 走查工作台。完整桌面前端回归运行 npm test，可用 TICKETCHAN_TEST_BROWSER 指定浏览器路径。

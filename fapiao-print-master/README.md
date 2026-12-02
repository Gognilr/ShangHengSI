# 商衡发票管家 · Windows

商衡发票管家是商衡SI V3.7 的独立 Windows 应用。桌面源码导入自发票酱（TicketChan，erma0/fapiao-print） 的本地交付基线 c6fe752（2.7.2），保留原有 Tauri 2、Rust、原生 HTML/CSS/JS 及打印链路。上游版权和 MIT 许可见 [LICENSE](LICENSE)、程序「设置与关于」和安装时的许可页。窗口及程序图标来自商衡SI「衡线」标志。

## 使用

1. 从顶部「添加票据」（Ctrl+O）或拖入 PDF、OFD、XML、JPG、PNG、BMP。XML 结构化原件可参与汇总。
2. 在左侧队列勾选输出项，点行可定位已排入的预览槽位。队列支持筛选、排序及列表和缩略图切换。「票据汇总」支持字段编辑、CSV 和批量重命名。
3. 使用「纸张与排版」调整纸型、方向、网格、相纸、边距、切割线、水印及页脚。预览工具条缩放屏幕显示，选中票面可调整它的版面缩放、对齐、旋转及排版份数。
4. 使用「打印设备」选择打印机、整版打印份数、单双面及打印模式。原有 PDF 阅读器、弹窗确认、PDFium 和 SumatraPDF 入口均可选。从顶部打印（Ctrl+P）或保存 PDF。窄窗口通过「打印参数」打开右栏。
5. 从发票酱迁移时，先在原程序导出设置 JSON，再在本应用「设置与关于」中导入。两个应用使用独立的安装和 WebView2 数据目录。企业版由管理员离线分发。应用内没有联网更新、组件下载或在线查验入口。PDFium 或便携 SumatraPDF 由管理员放入程序同目录的 tools 文件夹。

## 本地构建

Windows 构建使用 Rust MSVC 工具链、Node.js 和 Tauri CLI。运行时需要已安装 Microsoft Edge WebView2。安装和便携产物使用 ASCII 文件名 ShanghengInvoice_<版本>_x64 加对应后缀。轻量版可读取有文字层的 PDF、OFD 和 XML；OCR 版需要另备原有 PP-OCRv6 / MNN 构建与模型组件，可识别图片和扫描发票。

~~~
npm ci --include=dev
npm run dev
npm run build
npm run build:ocr
npm run build:all
npm test -- --workspace
~~~

专项使用本机 Chrome 或 Edge 走查工作台。完整桌面前端回归运行 npm test，可用 TICKETCHAN_TEST_BROWSER 指定浏览器路径。

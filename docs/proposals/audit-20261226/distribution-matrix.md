# 商衡 SI · 制品与权利证据矩阵（Q06，未签收）

**基准**：工程底版 `3249148e77c5275d375134fcfe685debc59f8878`，独立水印工程候选 `967745a60f1a88be2184713b9c015a6470af4766`（新增原生打印保护，仅源码；真实安装件待核）。本表是交付前核对单，不是授权、法律意见、最终 NOTICE 或发布批准。全部版本描述仅适用于该候选；历史版不追溯。仅记录隔离试验，不批准生产或新的内网部署。

## 分件结论

| 拟交付件及使用方式 | 可复用证据；已实际看到的材料 | 阻断、下一步与责任 |
|---|---|---|
| 源码／修改版网络服务 | 根 LICENSE、COMMERCIAL_LICENSE.md 和中英日 README 一致：本项目源码 AGPL-3.0-only，商业权利须另行书面取得。CLA.md 为贡献规则，不是每笔贡献的有效授权证明；TRADEMARK.md 单列标志。文档源入口为 https://github.com/Gognilr/ShangHengSI 。未推送的本候选不能假设已可由客户在该入口取得。 | AboutDialog.vue:73、THIRD-PARTY.txt:3 仍写 FSL；不直接改正式声明。权利人逐版本确认范围、贡献历史、标志、可交付对应源码快照与获取方式，再由发行负责人逐终端验收。**本候选对外暂停**。 |
| 主站（前端静态资源／web 镜像） | [A01 回执](reports/PRD-A01.md) 的 Node 24 构建摘要 `0bfe62f86b428a6d9cdcfc637883c0bc83d36fdb301100d056014217fd7815cb`，经本次对实物重算相同，49aa0c78..本候选的 frontend 无差异。485 个安全常规条目解包为 476 文件、9 目录。Vite 打包至 Caddy 2.11.7；构建层 Node/Vite 与发给浏览器的 JS、字体、WASM 分开。 | 实际 dist 中 index-BwRljBHD.js（SHA-256 13afffd85d71c200eeea95558b6ee4f86451b0c7b56259a1e6f4106080557aa3）依然含 FSL；licenses/THIRD-PARTY.txt（57078c0057802b80c9d660b12f995877e51be29d1215a118846bd8dfb7ff87d4）同时含 FSL 和未经实物核准的 FFmpeg LGPL。无同版镜像 ID 或实机网页证据；仍须核真实镜像、权利人签字与 ECharts 等通知。**对外暂停**。 |
| 服务器离线全量包／增量包 | build_release.sh 输出 SHA256SUMS、images/images.txt；增量另记基准镜像及 ID 到 images/reuse.txt。可选独立 OCR 下载与正式桌面下载要分开。A01 的临时合成小包/6 个断言不等于交付包。 | 未取得同候选归档及全量／复用镜像；需分别对外层压缩包、清单、镜像配置、实际安装软件、源代码通道、各 NOTICE 取证。打包脚本复制模型说明但不直接打包根权利文件；现有验包路径白名单只收特定 licenses/models 路径，不得塞入新路径后绕过校验。**两种均暂停对外**。 |
| 正式 Windows 桌面 3.2612.12／WebView2 | desktop/src-tauri/tauri.conf.json 只列 DLL、版本、PDFium-LICENSE，未列该声明末行要求查阅的 licenses/。核实 checkout 两份 DLL 为相同 x64 PE 文件、150.0.7834.0，SHA-256 `a487e1d2a18f164adc3a17aacee158787fa86049e6d91d3712b0a43f745e6905`。 | 独立工具目录有 15 份 PDFium 附属许可，正式桌面目录未见；不能只附构建者 MIT 代替 PDFium 与第三方全文。取得安装包及解包后文件、版权材料、WebView2 实际分发关系；必要的打包改动另批。**对外暂停**。 |
| 独立发票工具 3.7.1：OCR 安装 EXE、便携 ZIP；旧轻量版另列 | 上游 TicketChan 2.7.2 @c6fe752 的 MIT 副本（fapiao-print-master/LICENSE）、设置页与本地 Rust 工程；产品标志、后续贡献、嵌入组件不等于 MIT 自动覆盖。build-all.js 当前仅制 OCR 两件；NSIS 配置与 ZIP 复制工具／模型目录走不同逻辑。 | 两件分开解包核哈希，分别查 DLL/NOTICE、对应 Sumatra 源码、WebView2 离线安装器、MNN/模型及安装时说明，同版本再验水印。签署人：权利人、法务、发行负责人均未签。**两件均暂停对外；旧轻量版未重验，不能借用结论**。 |

## 组件证据与实物缺口

| 组件／结合方式 | 版本、来源、证据位置 | 尚缺交付实证 |
|---|---|---|
| ECharts／zrender、Vue／Element Plus 等打入前端 | frontend/package-lock.json：ECharts 6.1.0 Apache-2.0、zrender 6.1.0 BSD-3-Clause、Vue 3.5.44／Element Plus 2.14.7 MIT、@lucide/vue 1.57.0 ISC。锁文件保留完整 tarball SRI `integrity` 与来源，各文件正文不得用 SPDX 缩写替代。 | ECharts 在简表缺项；核实际用到的模块、NOTICE、传递依赖。lightningcss 等仅在构建层的工具须按真实发货内容区别。 |
| PDF.js／同源 worker、CMap、字体、ICC、解码 WASM | pdfjs-dist 6.4.299 Apache-2.0，frontend/public/invoice-print/SOURCES.md 与 LICENSE-pdfjs、cmaps/LICENSE、两份 standard_fonts/LICENSE、iccs/LICENSE 和六份 wasm/LICENSE 已存在。pdf-lib 1.17.1／JSZip 3.10.1 的本地封装 SHA-256 分别为 `e106cf42564f2c72b004408d5a853e6d5d874c0bddaf1e1c5e25fd60c00d6148`、`3500c0cb8381d96f42bc30ecc38f7df7de5ce72b1e3b374db8a1ce86f74d295c`。 | 主站简表未列 PDF.js；本次 dist 中 15/15 个 invoice-print/LICENSE*（递归）及上述两项 ESM 已和源文件逐字节核对。仍须核镜像及适用义务。 |
| SI Sans／Mono（随静态资源分发） | frontend/src/assets/fonts/SOURCES.md 给上游版本、原 TTF 与许可 SHA；此树 102 个 WOFF2，Mono 文件 SHA-256 `44aa235331bf872f554d4735b871b6a289cf79eda7ce4bad04d6dbee0bbaa455`。两份 OFL 文本在 frontend/public/licenses。 | 实际 dist 两项 OFL 与源码逐字节相同；102/102 字体按 SHA 匹配（99 独立文件；004、097、098 三片内嵌 CSS，解码后匹配）。剩生产镜像／用户界面入口及签收。 |
| converter 独立进程 | converter/Dockerfile 钉 Debian FFmpeg 7:7.1.5-0+deb13u1、LibreOffice Writer/Calc 4:25.2.3-2+deb13u9，非 backend 嵌入库。 | 未取实际镜像。留存对应镜像 ID、dpkg-query、ffmpeg -version/-buildconf/-L、各实际包 /usr/share/doc 下版权、补丁与对应版本源码提供方案。FFmpeg 不可笼统定 LGPL；LibreOffice 不可用“独立进程”代替分发义务核实。 |
| DB／backend／worker／web | db：postgres:16.15 + pgvector 0.8.7-1.pgdg13+1；backend/worker 共用 python:3.12.15-slim-trixie 业务镜像，含 FastAPI 0.143.1、ONNX Runtime 1.31.0、RapidOCR 3.10.0；web 的 Caddy 等系统依赖另计。 | 交付镜像内包清单、底层 OS、许可与源码通道尚未核；这些版本是构建输入，不是实物签收。 |
| 模型／转换权重／推理进程 | deploy/models.yaml 固定各来源、用途及具体版本。NER、embedding、ASR、MT 的逐文件预期值分别见 backend/models/{ner,embedding}/MANIFEST.sha256、transcriber/models/asr/MANIFEST.sha256、translator/models/mt/MANIFEST.sha256；OCR 三个 ONNX 哈希在 models.yaml。模型目录只有清单，未处理真实权重。 | 分件核 GLiNER、BGE、OCR、FireRed VAD/AED/Punc、pyannote segmentation、CAM++、Hy-MT2；以发行镜像中权重匹配预期散列并补权重来源、基本模型与转换权、NOTICE、再分发权。项目代码 LICENSE 不能代替权重的条款。 |
| 可选 transcriber／translator 镜像 | transcriber：sherpa-onnx 2.0.1、ONNX Runtime 1.31.0、kaldi-native-fbank 1.22.5；translator：独立 llama-server 与 GGUF。Hy-MT2-7B-Q6_K.gguf 预期 `88ef0aba59952a4cfe4be36cb5baf797dbb370bc60e9dcbd7297036021e52831`；已读 mt/LICENSE（腾讯权重）与 LLAMA-CPP-LICENSE（引擎），正文 SHA-256 分别为 `746750afa6af28fe4f8b326751ad2a40c700d2e5c459c0a1f6a2e76d99ace224`、`94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d`。 | 启用／未启用的包分开登记，不把可选依赖写成必装。 |
| Windows 独立进程与 DLL | 两份 PDFium DLL 见上；独立包 resources 指向各依赖 notice。fapiao-print-master/README.md 对 SumatraPDF 3.6.1 EXE／3.6.1rel 对应源码／Microsoft WebView2 x64 离线安装器 1.3.319.41 分别列 SHA。offline.conf.json 列三者及 SumatraPDF-COPYING（仓内正文 GPLv3），Rust 以独立进程调用 Sumatra。ocr.conf.json 另列两份 MNN 权重及字符表。 | 3 个离线大文件、安装归档、OCR 权重未供实测；核实际可运行二进制与源码逐项配对、完整许可证及渠道，另核微软再分发依据。独立程序≠全包一律 GPL 或一律 MIT。 |

**候选文字（不生效）**：“本版本项目源码的许可见随版本提供的 LICENSE。仓库当前提供 AGPL-3.0-only 及另行书面商业授权说明；商标和第三方组件另依各自条款。对应源码、第三方声明及适用的源码取得方式，以与本制品相匹配的清单为准。”签收前不开通发布；取得实物后填**每件 SHA-256／镜像 ID、对应源版本及取得渠道、通知位置、签署人、日期和授权覆盖范围**。同一项目的授权不覆盖未知第三方；剔除不明确组件后须针对新实物重验。

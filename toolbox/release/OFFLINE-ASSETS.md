# 匿名工具箱离线交付与回退 · TB2-04-R2

归档根目录为 `E:\GitHub\商衡SI\.codex-tmp\TB2-04-R2-cc37201b`。每版只交付表中三个 tar，分开放在 `v1` 和 `v2`。仓库保留本说明和 [机器清单及解档校验工具](tb2-r2/)。不要复制整个工作目录。没有证书、私钥、测试材料、主站构建、主站卷或源代码挂载。以下命令供独立 Z 在断外网的隔离项目执行。此处尚未签发、部署或完成整包切换。

| 归档 | 字节 | SHA-256 |
|---|---:|---|
| `v1/config.tar` | 10752 | `5656d1b52327906fd84a31e6953569a1ae4ab33f9d5ccd2fc8e152eada589826` |
| `v1/static.tar` | 45367296 | `2a1c5c9368251a71ef0d03dc5dd4b5c0b3bb4c433ff350a2c2fb73ad1399ff46` |
| `v1/images.tar` | 366022144 | `267fc8917e92ad87e946594251ac518324c452d6d453cdaa8efd4e3b4a4d92ec` |
| `v2/config.tar` | 17920 | `f633b45eeda3611bf6089e68d759ea5e26f534b6cb4e0fc0e2b83719fc378cac` |
| `v2/static.tar` | 45898752 | `635eb398bd2b33006835b4d710a8a43fecb8d22c5ff6a43f87d337a9e1da480f` |
| `v2/images.tar` | 890753536 | `287e76ea7629d9b66861413a1c14bcf4c5c54434148a74e880c1e287b42ed671` |

## 清单与构建来源

- [归档](tb2-r2/archives.tsv)、[旧版全部文件](tb2-r2/v1-files.tsv)、[新版全部文件](tb2-r2/v2-files.tsv) 按相对路径、字节数、完整 SHA-256 和来源组记录。`static.tar` 解出 `dist/`，`config.tar` 解出 `deploy/`。旧版 242+4 件，新版 243+6 件。`images.tar` 是 Docker 保存的 Linux/amd64 镜像，含本机使用的 OCI 索引。每版的 `deploy/images.tsv` 把归档专用别名对应到原镜像和完整摘要。见 [镜像及来源](tb2-r2/images.tsv)，字节数为 Docker inspect 的 Size，与 tar 长度分列。`deploy/pin.yml` 覆盖到 `仓库名@sha256:完整值`，不使用基础文件的可变标签。
- [构建输入](tb2-r2/inputs.tsv) 对应两个 Git 提交，包括共享发票组件依赖锁、独立工具箱锁、Vite 配置、资产同步脚本、后端镜像配方和依赖。前端使用本机离线 Node 24.14.1、npm 11.11.0、Vite 8.3.4，`npm_config_offline=true`，执行 `npm --prefix toolbox/web run build`（同步离线资源、vue-tsc、Vite）。两套的两份锁逐字节对应，未安装或下载依赖。`toolbox/web/dist` 仅作构建出口。切换必须使用各自解出的目录。
- **旧版** `b7814e7325c1104966563227d8d18ebcb069302a`。旧静态未留存，先在 `legacy/` 用 git archive 提取该提交的 `toolbox/{web,deploy,release}`、`frontend/src`、`frontend/package-lock.json` 和 `frontend/public/invoice-print`，分别连接两项匹配的本机 node_modules，按该版清单验 14 个离线字体后补入。使用旧版 Vite 配置和共享组件离线重建，记录见 `old.ps1`、`oldbuild.log`。这是旧源码重建件，未宣称与遗失产物逐字节相同。入口 `ca9c308c4bc031a0b2f0487c00a6772334add565779d8b9333d7af7eaec2c9cf`。Compose 与 Caddyfile 原件按 git blob 校验，旧 API 和 PDF 为原留存镜像，Caddy 为旧配置同版本 2.11.7 本机固定镜像。另附本卡生成的 pin 与镜像映射。旧 web 原来只接 internal，覆盖文件为它另加回环发布所需的 toolbox_edge，保留原内部网络。新旧 edge 均关闭 IP 伪装，仅 web 发布到 127.0.0.1。
- **新版** `cd3e92a44b671b47a657a66fef0c4866635c25b4`，入口 `3a4772006ed34c07f4c3c9dc0f069c4afb4cf7f3bce2a506d1c1cd6d8eab2b8d`。使用本提交的基础、Office、OCR 三份 Compose 与 Caddyfile。镜像沿用 01 的 `9f1de95d`、02 的 `a174fb0c` 和 03-R1 的 `989cde44`，未换原标签，排除 `c5df77ac`。三份引擎卷和 API 卷依次为 PDF 352、Office 256、OCR 128、API 288 MiB，总计 1024 MiB，API/引擎不接 edge。隔离候选只读挂载静态，验证过 v2 的 34 项就绪。
- 两套按 `tar -cf <版>/static.tar -C <版> dist`、`tar -cf <版>/config.tar -C <版> deploy`、`docker image save --output <版>/images.tar <本版全部 archiveTag>` 生成。记录见交付根的 `commands.tsv`、`exit.tsv`、`save.ps1`、`manifests.ps1` 和 `verify-v*.log`。原文件集与实际构建逐件核过，独立空目录解档复核无缺件、多件、错件。

## 版本与许可对应

[依赖台账](tb2-r2/dependencies.tsv) 按组件列版本、包声明和对应位置。两个 package-lock 中非 dev 条目按锁各列，供查共享与独立依赖，包含可选依赖，不表示所有条目都进入了分块。API 和识别为镜像内 Python 分发元数据。系统包列主要引擎、字体和 qpdf，完整基础层保留镜像内的版权说明。[引擎文件](tb2-r2/engine-assets.tsv) 单列每个 JAR 和模型的容器内路径、字节数及完整摘要，按组件接到镜像表。

| 文件清单的 origin 或镜像 | 来源与声明 |
|---|---|
| web、web+cad、web+invoice、compose、TB2-04-R2 | 对应版本工具箱代码与本库配置。pin、images.tsv 由本卡据实物生成。入口、业务 JS/CSS、图标、运行时、vendor、ui-ep 等按该版 Vite 配置分块，开源依赖见台账。Caddy 2.11.7 为 Apache-2.0。 |
| web+cad、@mlightcad/cad-simple-viewer、@mlightcad/libredwg-converter | MLightCAD 候选 `955e5bd40caabdf892d1f5b7998778778114841d`。查看器及矢量渲染 1.9.0 MIT，mtext Worker 来自查看器 dist。DWG Worker 和 WASM 来自 converter 3.17.9，libredwg-web 0.10.2，均 GPL-3.0。新版取景裁切用锁内 pdf-lib 1.17.1 MIT。 |
| cad-data-index、cad-data-binaries | SI-01B `80aa71897219ef7e5a1e4b1321fbc55e3fdb236b` 选用 mlightcad/cad-data，沿用既有 MIT 索引记录。`fonts.json` 以 LF 实物 3445 字节为准。9 SHX 和 5 WOFF 按清单逐件核，未获得每个字体二进制单独的再分发许可文本，不能用索引许可代替。 |
| fapiao-print、jszip+pako、pdf-lib、pdfjs-dist、pdfjs-dist/licenses | `frontend/public/invoice-print` 的 206 件专用资产随包保留 `SOURCES.md` 和各目录 `LICENSE*`。适配依据 fapiao-print-web 3.6.3 MIT，JSZip 3.10.1 与 pako、pdf-lib 1.17.1 MIT。PDF.js 6.4.299 和 Worker 为 Apache-2.0，CMap、ICC、标准字体、解码器 WASM/回退的单独条款见对应目录。 |
| API、PDF | Python 3.12。Stirling-PDF 0.46.2 两版同一 JAR，均与本机 vendor 逐字节相符。`BOOT-INF/classes/static/3rdPartyLicenses.json` 的 271 条依赖声明已入表。当前离线 JAR 中未核得该版本主程序独立分发条款。qpdf 11.9.0、Temurin 21 及字体按镜像内发行说明和 copyright 保留。 |
| Office、OCR | LibreOffice 26.8.3.1 及字体详见台账。OCR 复用原镜像，三件 ONNX 与 `deploy/models.yaml` 及 `rapidocr-3.10.0.dist-info/licenses/MODEL_LICENSES.md` 逐件相符，RapidOCR 和对应 PaddleOCR 权重标明 Apache-2.0，保留各自权利人声明。 |

当前归档供隔离核验。对外分发前须另核字体、Stirling-PDF 原版条款及各组件声明、源码提供等义务。未据来源猜测许可，也未联网补件。

## 独立复核的离线导入与切换

在仓库根运行，使用 PowerShell 7.4+、Docker Desktop containerd 镜像存储（本机 Engine 29.9.3，Compose 5.7.0）。选空闲回环端口，确保专用项目名无现有容器、网络和卷，使用独立临时目录。先断外网，以下导入每版一次。解档校验脚本只读归档，在不存在的目标目录创建文件，不执行镜像或切换。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$pkg = (Resolve-Path '.codex-tmp/TB2-04-R2-cc37201b').Path
$project = 'tb2z' + [guid]::NewGuid().ToString('N').Substring(0,10)
$work = (New-Item -ItemType Directory -Path ".codex-tmp/$project").FullName
$env:TOOLBOX_BIND_IP = '127.0.0.1'
$env:TOOLBOX_HTTPS_PORT = '18594'
$env:TOOLBOX_SITE_ADDRESS = 'localhost'
$env:TOOLBOX_CERTS_DIR = (New-Item -ItemType Directory -Path "$work/certs").FullName
openssl req -newkey rsa:2048 -nodes -x509 -days 1 -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost' -keyout "$work/certs/site.key" -out "$work/certs/site.crt"
foreach ($version in 'v2','v1') {
    & ./toolbox/release/tb2-r2/Expand-OfflineArchive.ps1 -PackageRoot $pkg -Version $version -Destination "$work/$version"
    $rows = Import-Csv "$work/$version/deploy/images.tsv" -Delimiter ([char]9)
    foreach ($row in $rows) {
        $current = docker image ls --no-trunc --format '{{.ID}}' $row.archiveTag
        if ($current -and $current -ne $row.digest) { throw '专用镜像名冲突' }
    }
    docker image load --input "$pkg/$version/images.tar"
    foreach ($row in $rows) {
        $ref = $row.archiveTag.Split(':')[0] + '@' + $row.digest
        if ((docker image inspect $ref --format '{{.Id}}') -ne $row.digest) { throw $ref }
    }
}
function Select-ToolboxPackage([ValidateSet('v1','v2')]$Version) {
    $env:TOOLBOX_WEB_DIST = "$work/$Version/dist"
    $dir = "$work/$Version/deploy"
    $argsList = @('compose','-p',$project,'-f',"$dir/compose.yml")
    if ($Version -eq 'v2') { $argsList += @('-f',"$dir/compose.office.yml",'-f',"$dir/compose.ocr.yml") }
    $argsList + @('-f',"$dir/pin.yml")
}
$co = Select-ToolboxPackage v2
docker @co config --quiet
docker @co up -d --pull never --no-build
docker @co ps
```

待服务就绪，宿主 HTTPS 核对入口及静态摘要、`/api/toolbox/v1/capabilities?api_version=2` 和一件实际取件。停止本项目提交，等任务完成、确认取件或取消已清理，检查四区无材料，确认项目名后才执行下一段。停收和清理同样适用于旧版和最终停用。

```powershell
docker @co down --volumes
$co = Select-ToolboxPackage v1
docker @co config --quiet
docker @co up -d --pull never --no-build
docker @co ps
# 等旧 web 和引擎就绪。核旧入口，默认 capabilities 的 12 项及一件取件，停收、清理并再核项目名。
docker @co down --volumes
$co = Select-ToolboxPackage v2
docker @co up -d --pull never --no-build
docker @co ps
# 核新版入口与 34 码，停收且无在途或残留后才停本次隔离项目。
docker @co down --volumes
```

用全新浏览器上下文核每次切换，防止缓存混淆版本。记录各步命令、项目名、来源、状态和回读退出码，最后移除本次生成的临时私钥。不得触碰原镜像、其他项目和现场。

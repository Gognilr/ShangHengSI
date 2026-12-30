# 匿名工具箱二期离线运行与打包清单（TB2-04-R1 同版汇总）

- **静态产物目录**：`toolbox/web/dist/`（直接只读挂载至 `toolbox/deploy/compose.yml` 的 `/srv/toolbox-web:ro`，零源码挂载）
- **独立工程与锁文件**：`toolbox/web/package.json`、`toolbox/web/package-lock.json`、`toolbox/web/.npmrc`（本轮零新增 npm 依赖，零改动主站 `frontend/`）
- **同版前端生产构建核心摘要（`TB2-04-R1`）**：
  - `dist/index.html`（798 B）：SHA-256 `6b34eeedb8f0f91a373e3b21396bee2a24a465e9db369a48098580b7a5c49718`
  - `dist/assets/index-sO5yV-as.js`（61,635 B）：SHA-256 `bbbec7adb96809cd03489edfd4e6aeaf3f97c82f633512b6aa5287d57c157c3d`
  - `dist/assets/index-8IYcfk67.css`（21,061 B）：SHA-256 `8f69e632829911fc7b1bfd221d592dec1ebfc7be01f0d3438982809edc591600`
  - `dist/cad-assets/workers/libredwg-parser-worker.js`（237,813 B）：SHA-256 `e024632325fe346a195c11c6cab393f442394aec88567dd015213e0ee302d98a`
  - `dist/cad-assets/workers/libredwg-web.wasm`（7,885,334 B）：SHA-256 `832809c95264a6258ff2896c4967b6eed330cf9c1af2b41b8f93aeb9fccb222b`
  - `dist/cad-assets/workers/mtext-renderer-worker.js`（1,464,848 B）：SHA-256 `8be41ee2d68227a596a547a4ffb1feae686ff59f0ce2eef11e9729853e2aed39`
- **同版离线运行镜像清单（四区 tmpfs 严格合计 1024m = 288m api + 352m pdf + 256m office + 128m ocr，过渡卷已移除）**：
  - `caddy:2.11.7`（`685ae3d7c34d`，93.1 MB，Apache-2.0）：匿名站 HTTPS 443 入口与静态包托管（`toolbox_edge` + `toolbox_internal`）
  - `shangheng-toolbox-api:dev`（`0b584bfb1e94`，245 MB，`python:3.12.15-slim-trixie`，`10001:10001`）：承接 `TB2-01-R1` / `TB2-02-R1` / `TB2-03-R1` 全部后端代码（含 `office_check_core.py` 同源校验、v1=12 / v2=34 能力表、202 cancelling 确认清理与按步预算）
  - `shangheng-toolbox-pdf:0.46.2`（`8792003388e3`，1.01 GB，同 `:dev`，`10002:10002`，`network_mode: none`）：内置 Stirling-PDF v0.46.2 JAR（SHA-256 `8062b24ae248fc119a57dd7448bb0896a97fb01c719cd99546da84a0062cc8b5`）+ `qpdf 11.9.0` 矢量横纵 A4/裁剪
  - `shangheng-toolbox-office:dev`（`404a8720f633`，1.0 GB，`10003:10003`，`network_mode: none`）：LibreOffice `4:26.8.3.1-0+deb13u1`（MPL-2.0）+ `fonts-noto-cjk=1:20240730+repack1-1`（SIL OFL 1.1）、`fonts-wqy-microhei=0.2.0-beta-4`（Apache-2.0/GPLv3 font exception）、`fonts-liberation=1:2.1.5-3`（SIL OFL 1.1）+ 同源 `office_check_core.py`
  - `shangheng-toolbox-recognition:dev`（`6aff37254751`，811 MB，`10004:10004`，`network_mode: none`）：6 个同源纯解析模块 + `pypdfium2==5.14.0`（Apache-2.0/BSD-3）+ `fonts-wqy-microhei` + 锁定 RapidOCR `3.10.0`（Apache-2.0）三模型（与 `deploy/models.yaml` 逐位一致：`PP-OCRv6_det_small.onnx`=`090f04ab...`、`PP-OCRv6_rec_small.onnx`=`6f327246...`、`ch_ppocr_mobile_v2.0_cls_mobile.onnx`=`e47acedf...`）
- **MLightCAD 固定候选**：对应 `mlightcad/mlightcad@955e5bd40caabdf892d1f5b7998778778114841d`
  - `@mlightcad/cad-simple-viewer@1.9.0`（MIT）
  - `@mlightcad/cad-pdf-plugin@1.9.0` / `@mlightcad/cad-pdf-core@1.9.0` / `@mlightcad/pdf-renderer@1.9.0`（MIT）
  - `@mlightcad/libredwg-converter@3.17.9`（GPL-3.0，仅浏览器端 Worker 离线解析 DWG）
  - `@mlightcad/data-model@1.17.7`、`@mlightcad/mtext-renderer@0.15.0`（MIT）
- **发票本机离线资源**：构建时由 `toolbox/web/scripts/sync-assets.mjs` 直接从 `frontend/public/invoice-print/` 同步至 `toolbox/web/public/invoice-print/` 并随 `dist/` 输出，不复制主站源码入库。

## 断网导入、独立启停与整套回退步骤

- **断网导入镜像**：
  ```powershell
  docker load -i shangheng-toolbox-images.tar
  docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml -f toolbox/deploy/compose.ocr.yml config --quiet
  ```
- **全量叠加冷启动（三引擎，禁止拉取/现场构建）**：
  ```powershell
  docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml -f toolbox/deploy/compose.ocr.yml up -d --pull never --no-build
  ```
- **仅停用或恢复单个引擎**：
  - `docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml -f toolbox/deploy/compose.ocr.yml stop office`（或 `stop ocr`）
  - 未受影响引擎、PDF+PNG 条件混合合并及本机 CAD/发票保持可用；恢复时执行对应 `start office` / `start ocr`，前端点击“重新检测服务”原地恢复不丢选件。
- **整套停用与回退**：
  1. 停止新申请、待在途任务完成或经授权取消；
  2. 执行 `docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml -f toolbox/deploy/compose.ocr.yml down -v` 清空四区 tmpfs 内存盘；
  3. 切回上一可用静态包目录 `toolbox/web/dist/` 与上一版固定镜像摘要重新 `up -d --pull never --no-build`；全程不触碰主站数据库、原件卷、网络或服务。

## 离线构建复现步骤

```powershell
# 1. 在获准联网的离线构建机安装依赖与拉取精简离线字库（约 19.4 MB）
npm --prefix toolbox/web ci --include=dev
node toolbox/web/scripts/fetch-cad-fonts.mjs

# 2. 同步本地 Worker / WASM / invoice-print 资源并生成静态包 toolbox/web/dist/
npm --prefix toolbox/web run build

# 3. 离线重建后端镜像（复用已验证 base-offline 层，零联网，见 TB2Q-08）
docker build --network=none --target runtime-offline -t shangheng-toolbox-api:dev -f toolbox/api/Dockerfile .
docker build --network=none --target runtime-offline -t shangheng-toolbox-pdf:0.46.2 -t shangheng-toolbox-pdf:dev toolbox/pdf
docker build --network=none --target runtime-offline -t shangheng-toolbox-office:dev -f toolbox/office/Dockerfile .
docker build --network=none --target runtime-offline -t shangheng-toolbox-recognition:dev -f toolbox/recognition/Dockerfile .
```

## 离线 CAD 字库清单与 SHA-256（`dist/cad-assets/fonts/`）

> **关于 `fonts.json` 摘要核明说明（TB2Q-07）**：`toolbox/web/public/cad-assets/fonts/fonts.json` 源于 `SI-01B`（提交 `80aa7189`）从 `mlightcad/cad-data` 仓库 `fonts.json` 精选的 14 项常用工程 SHX 与中文字体索引（MIT / 开源字体索引）。原清单 `c1093491697f...`（3,585 B）系在 Windows CRLF 行尾下误算，Git 仓库追踪及 `dist/` 实际拷贝产物均为 UTF-8 LF 行尾（3,445 B，140 行恰好差 140 字节 `\r`），经逐字节验证将 LF 转为 CRLF 后 SHA-256 严格等于 `c1093491697f3b48a6c3631b1fa8985e816f83e2e7486f224220127253c9d9ba`。下表已修正为仓库与 `dist/` 实物的 LF 摘要。

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `fonts.json` | 3.4 KB (3,445 B, LF) | `3b3ac2d7810c0e8e935d539d410c81a03b75ddb6e9e0490edf905fdd537fdd80` |
| `arial.woff` | 173.0 KB | `2de77c0bba01187df214f3f8c5ee229617706182c29f6a46a9a3d5d16c8f8226` |
| `gbcbig.shx` | 881.7 KB | `b6d7f2c5e3057840a63433ee78a49d59fbd030c999d706f7368a14d52b2a4150` |
| `gbeitc.shx` | 4.8 KB | `5bb2466b3370d4200358729531c7492dc859887aff2475f29d103cfc8893ec80` |
| `gbenor.shx` | 5.1 KB | `256a35002a3fc51dd233a2d680a8e812129f443936374cdb1b408c94c2345b2e` |
| `hztxt.shx` | 1144.2 KB | `95f9ec57eede9095a2dc738ef5034887dc42c3dece048724bc602ff7994144c7` |
| `isocp.shx` | 7.2 KB | `6708468108f41f9a5c8ce1c62184cf8955793a65bd1dc6c3df6bc3042f58a799` |
| `isoct.shx` | 7.1 KB | `b51c1237c4594b9c0b0557f95b083087fd9fca96b704696da9a817db1ba8659a` |
| `romans.shx` | 15.7 KB | `b22f4abadf72c9184c6c33dbf159b504cc09185a4c24102223afbe58b400f9bd` |
| `simfang.woff` | 5967.4 KB | `54d8d6511d97211d96cdab2072dd4129538ff028d883905abe27c71500dd25b2` |
| `simhei.woff` | 3765.6 KB | `350ec4884a980eb9ccbf0c5f6a270045734c1a04392b1ae03a33724fa72a322f` |
| `simkai.woff` | 1606.9 KB | `ecb0e451ef139de768bdd9cd9d901dc12390936fd8b6909943b4e505e7f424b8` |
| `simplex.shx` | 17.4 KB | `30dc50fa379935e4d7eb6e60041fa070a11fba6deac337a2fa9e34dcb5bfbcc1` |
| `simsun.woff` | 6281.2 KB | `7d5b337b4f5e4c9f79bce9f34d520c3586d7e0972c11d4e4f4ae3021e9741cea` |
| `txt.shx` | 8.3 KB | `2280abc0bc7b827c21ae43a651a8dfbc14873550ff61b123a72773a5dbce0d8f` |

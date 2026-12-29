# 匿名工具箱二期离线运行与打包清单（TB2-04 汇总）

- **静态产物目录**：`toolbox/web/dist/`（直接挂载至 `toolbox/deploy/compose.yml` 的 `/srv/toolbox-web:ro`）
- **独立工程与锁文件**：`toolbox/web/package.json`、`toolbox/web/package-lock.json`、`toolbox/web/.npmrc`（本轮零新增 npm 依赖）
- **候选前端构建核心摘要（`eafea05f`）**：
  - `dist/index.html`：SHA-256 `3019c04c655a...`
  - `dist/assets/index-C7Zjq3ZH.js`：SHA-256 `0d56fb3ae5ef...`
  - `dist/assets/index-8IYcfk67.css`：SHA-256 `8f69e6328299...`
- **三引擎离线运行镜像清单**：
  - `caddy:2.11.7`（`685ae3d7c34d`，93.1 MB）：匿名站 HTTPS 443 入口与静态包托管
  - `shangheng-toolbox-api:dev`（基于 `python:3.12.15-slim-trixie`，现存基线镜像 `b1361dcc25bb` 244 MB；**现场/TB2-Z 前须在联网构建机按最新 `toolbox/api/` 重建**）
  - `shangheng-toolbox-pdf:0.46.2`（`eec8d1b94dd0`，820 MB；内置 Stirling-PDF JAR `8062b24ae248...`，**现场/TB2-Z 前按最新 `toolbox/pdf/` 重建**）
  - `shangheng-toolbox-office:dev`（`6cc89e09d7d2`，1.0 GiB；LibreOffice `4:26.8.3.1-0+deb13u1` + Noto CJK / WQY / Liberation 字体）
  - `shangheng-toolbox-recognition:dev`（`32fc7d6982a7`，810 MB；6 个同源纯解析模块 + 锁定 RapidOCR `3.10.0` + `pypdfium2==5.14.0`）
- **MLightCAD 固定候选**：对应 `mlightcad/mlightcad@955e5bd40caabdf892d1f5b7998778778114841d`
  - `@mlightcad/cad-simple-viewer@1.9.0`
  - `@mlightcad/cad-pdf-plugin@1.9.0` / `@mlightcad/cad-pdf-core@1.9.0` / `@mlightcad/pdf-renderer@1.9.0`
  - `@mlightcad/libredwg-converter@3.17.9`（含 `libredwg-parser-worker.js` 与 `libredwg-web.wasm`）
  - `@mlightcad/data-model@1.17.7`、`@mlightcad/mtext-renderer@0.15.0`（含 `mtext-renderer-worker.js`）
- **发票本机离线资源**：构建时由 `toolbox/web/scripts/sync-assets.mjs` 直接从 `frontend/public/invoice-print/` 同步至 `toolbox/web/public/invoice-print/` 并随 `dist/` 输出，不复制源码入库。

## 独立启停与回退方式

- **全量叠加启动（三引擎）**：`docker compose -f toolbox/deploy/compose.yml -f toolbox/deploy/compose.office.yml -f toolbox/deploy/compose.ocr.yml up -d`
- **仅停用单个引擎**：`docker compose ... stop office` 或 `stop ocr`（未受影响引擎及本机 CAD/发票保持可用；API 自动在 `?api_version=2` 能力表中将受影响操作标为暂不可用）
- **整套停用与回退**：先停新申请、待在途完成或经授权取消，执行 `docker compose ... down -v` 清空 `toolbox_spool` 内存盘，切回上一可用静态包与镜像摘要重新拉起；全程不触碰主站数据与服务。

## 离线构建复现步骤

```powershell
# 1. 在获准联网的离线构建机安装依赖与拉取精简离线字库（约 19.4 MB）
npm --prefix toolbox/web ci --include=dev
node toolbox/web/scripts/fetch-cad-fonts.mjs

# 2. 同步本地 Worker / WASM / invoice-print 资源并生成静态包 toolbox/web/dist/
npm --prefix toolbox/web run build
```

## 离线 CAD 字库清单与 SHA-256（`dist/cad-assets/fonts/`）

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `fonts.json` | 3.5 KB | `c1093491697f3b48a6c3631b1fa8985e816f83e2e7486f224220127253c9d9ba` |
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

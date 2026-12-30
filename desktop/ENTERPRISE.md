# Windows 企业客户端出包与验收

## 主站发布 Windows 更新

**每次升级使用 `desktop/scripts/build-enterprise.ps1 -UpdateChannel`。** 该通道使用 `enterprise-defaults`，保留商衡原有后台检查、托盘入口、应用内提醒、用户确认及安装包验签。`enterprise-install` 仅供手动安装。旧手动版自身不会检查更新，须先手动安装一次经核准的更新通道版本。

在已审核且干净的仓库根目录用 PowerShell 7.4+、MSVC、离线 Rust 依赖、Tauri CLI 2.11.4、NSIS 和 7-Zip。客户机需已装 WebView2。同步更新 `desktop/src-tauri/` 下 `tauri.conf.json`、`Cargo.toml` 及 `Cargo.lock` 中的应用版本。先确认新版高于在用版，主站地址与信令地址为实际内网地址，企业公开根可验证两者。沿用原更新验签公钥，私钥不进入构建机。

1. 将锁定的 `shangheng-assist-agent.exe` 与 `crossdesk-server-linux-amd64` 放在本机构建目录 `desktop/assist/runtime/release/`，二者不进 Git。只把 Windows 组件装入客户端，信令文件只核摘要。三个原始检出默认位于仓库同级的 `<仓库名>-assist-sources`。换机可指定 `-AssistRuntimeDir`、`-AssistServerPath` 和 `-AssistSourceRoot`。实物与 [装配脚本](assist/upstream/stage-managed.ps1) 的版本、摘要须匹配，换件须重新审核。不要从历史安装包复制清单、配置或证书。
2. 在本机准备下列变量，`$officeCidrs` 是允许直连的实际办公网段数组，`$privateOut` 是仓库外尚不存在的短路径。`$publicRoot` 和 `$updaterPublicKey` 均为公开 PEM 文件路径。信令地址格式为 `wss://内网主机:8445/ws/signal`，端口与独立网关一致。

   ```powershell
   .\desktop\scripts\build-enterprise.ps1 -UpdateChannel `
     -ServerUrl $siteOrigin -SiteCaPath $publicRoot -UpdaterPublicKeyPath $updaterPublicKey `
     -AssistSignalingUrl $signalWss -AssistAllowedCidrs $officeCidrs `
     -TauriCli $cli -SevenZip $zip -OutDir $privateOut
   ```

3. 脚本在私有目录重新生成协助清单，解开 NSIS 核对资源与组件摘要，并执行包内 EXE 的 `--check-update-bundle`。检查默认地址、已有配置保留、版本、更新开关、验签公钥、企业根和协议 2 的双模式、屏幕与五项附加能力。组件探针不采集画面、不发起会话。协助默认仅查看主屏，额外功能仍按员工本次同意和设备能力启用。
4. 只接收成功退出且 `private-receipt.json` 中 `channel=update`、`updates_disabled=false`、`assist_component_status=ready` 的结果。现场确认首次登录、旧版升级及两端同意和撤销后，经授权仅把摘要一致的 `ShanghengSI-<版本>-x64-setup.exe` 放入 `/data/apps/aireview/desktop-staging/`，走「设置 → 系统运维 → 发布 Windows 更新」原有签名流程。禁止改名发布手动版、测试版、裸 Tauri 产物，禁止公开回执。构建本身不签发、不上传。

## 仅供手动安装

不带 `-UpdateChannel` 时保留原有手动安装方式，输出名带 `-MANUAL-`，不会匹配主站更新目录。

1. Windows x64 构建机使用干净的已审核提交、MSVC + Rust、Tauri CLI 2.11.4、7-Zip。用**公司已确认的 HTTPS 根地址**、与上一版相同的更新验签公开公钥文件、仓库外新建的私有暂存路径（短路径、预留完整 Rust 构建空间）。如现场需要出包附带企业 CA，再传 `-SiteCaPath` 指向公开证书，不可使用私钥。以下为**示例值**：

   ```powershell
   .\desktop\scripts\build-enterprise.ps1 -ServerUrl 'https://office.example.test' -UpdaterPublicKeyPath 'D:\release\updater-public.pem' -TauriCli 'D:\tools\node_modules\.bin\tauri.cmd' -OutDir 'D:\private\candidate-01'
   ```

2. 任一错误均停止发布。脚本以独立 target 构建、运行 Rust 库测试、从新生成的 NSIS 实包提取 EXE，以 SHA-256 匹配本轮编译文件，再以 `--check-enterprise-default` 对真实包内 EXE 检验。错误期望值须返回 42，正确值须返回 0。探针在临时目录检查默认来源和虚构覆写，不读取登录凭据或真实用户目录。通用包无此参数入口，不要用其做探针。
3. 验 `private-receipt.json` 对应本轮提交、版本、目标地址、安装包与应用 SHA-256、既有公钥文件 SHA-256。回执含内部地址，**不得**入库、随下载公开或放入更新通道。探针通过不是安装验收，`native_first_login` 仍是 `pending`。
4. 在授权、可访问企业站点且已建立企业信任链的**全新隔离 Windows 用户**安装这份回执对应的安装包，确保没有旧进程、旧配置和有效登录会话，默认启动不带任何参数。验第一次直接显示目标站点登录页；服务器设置显示正确 HTTPS 地址且为出包默认，无手动填址、无额外证书例外、无 TLS 告警。另用已保存其他有效地址的隔离测试用户执行升级，验证地址和证书覆写仍保留，不修改真实用户目录。单独记录提交、包摘要和两项现场结果，失败即停。
5. 只将验收后的 NSIS 和相应手动下载清单交给内部发布人；**不触碰**更新清单签名、自动更新信任链、Windows 证书信任或用户设置。此步骤不签 Authenticode，不代表能自动升级。保留私有回执与验收记录，按内规清理该次独立的 target 和 verify 暂存目录。
6. **离线企业包特性（SI-02C）**：
   - `enterprise-install` 特性默认停用应用内自动更新检查（隐藏托盘「检查更新」、停用后台定时巡检与 `DesktopUpdateNotice.vue` 提醒条，避免内网离线终端产生任何检查更新请求）。
   - 默认清单为 `pending_offline_build`，不传 `-RequireAssistBuilt` 时协助保持不可用。装配可用组件需提供 `-AssistRuntimeDir`、`-SiteCaPath`、`-AssistSignalingUrl` 和允许的内网网段。网关路径固定为 `/ws/signal`。真实企业参数与分发另行确认。

## RA2-10 隔离测试专用

下例验证手动版。追加 `-UpdateChannel` 可隔离验证更新版，使用上面的固定实物目录时可省去三项实物路径参数。两种方式都强制回环、测试标识和 `isolated-test-only`，均禁止发布。更新版额外验证更新验签、忙态延后及实包缺件拦截。

本机只对解出的文件做离线验证。禁止安装到真实用户环境，禁止签发、上传更新通道或分发。使用 PowerShell 7.4+、本机已有的 Tauri CLI 2.11.4、NSIS 3.11 和对应插件、Rust 锁定依赖、7-Zip、Python 标准库。Tauri 2.11.4 的 `offlineInstaller` 配置不接受本地 `path`，本测试路径固定 `skip`，需要预装 WebView2，不触发引导下载。未验常规企业包携带离线安装器。

在本树根目录执行。以下 `$cli`、`$zip` 分别指向本地 tauri.cmd 和 7z.exe。仅在隔离目录准备虚构 P-256 SPKI 公钥 `test-public.pem` 和虚构公开根 `test-ca.crt`，临时私钥不落盘。每次指定新输出子目录。保留前卡的原始文件，脚本按锁定提交和实物摘要校验。不得用 `build-offline.ps1 -UpdateManifest` 将测试状态写回默认清单。

```powershell
$base = (Resolve-Path desktop/assist/runtime/.ra2-02).Path
$e = Join-Path $base 'ra2-10'
pwsh -NoProfile -File "$PWD\desktop\scripts\build-enterprise.ps1" -IsolatedAssistTest -RequireAssistBuilt `
  -ServerUrl https://127.0.0.1:8444 -SiteCaPath "$e\test-ca.crt" -UpdaterPublicKeyPath "$e\test-public.pem" `
  -TauriCli $cli -SevenZip $zip -AssistRuntimeDir "$base\ra2-09\final" `
  -AssistSourceRoot 'E:\GitHub\商衡SI-assist-sources' -AssistServerPath "$base\server\final\crossdesk-server-linux-amd64" `
  -OutDir "$e\candidate"
```

确认 `private-receipt.json` 的 `channel=isolated-test-only`。测试包使用独立标识 `com.shangheng.si.ra2test`，信令地址为 `wss://127.0.0.1:8445/ws/signal`，仅允许回环网段。解包后核对 EXE 旁的 `resources/assist` 和 `tools`，包括配置同级的 `enterprise-ca.crt`。只运行企业默认来源自检、同候选壳库的缺件与过期请求验证、更新停用和独立桌面虚构窗口。不会启动真实登录或受管共享。窗口截图不证明托盘收件或真实接通。

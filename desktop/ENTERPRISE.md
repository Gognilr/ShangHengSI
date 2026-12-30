# Windows 企业手动安装包：出包与验收

适用于企业内部手动下载。常规开发及通用包不启用 `enterprise-install`，允许用户自行配置服务器。**企业发布只能使用下列入口**；不发布通用审阅包或仅根据文件名推断默认地址。

1. Windows x64 构建机使用干净的已审核提交、MSVC + Rust、Tauri CLI 2.11.4、7-Zip。用**公司已确认的 HTTPS 根地址**、与上一版相同的更新验签公开公钥文件、仓库外新建的私有暂存路径（短路径、预留完整 Rust 构建空间）。如现场需要出包附带企业 CA，再传 `-SiteCaPath` 指向公开证书，不可使用私钥。以下为**示例值**：

   ```powershell
   .\desktop\scripts\build-enterprise.ps1 -ServerUrl 'https://office.example.test' -UpdaterPublicKeyPath 'D:\release\updater-public.pem' -TauriCli 'D:\tools\node_modules\.bin\tauri.cmd' -OutDir 'D:\private\candidate-01'
   ```

2. 任一错误均停止发布。脚本以独立 target 构建、运行 Rust 库测试、从新生成的 NSIS 实包提取 EXE，以 SHA-256 匹配本轮编译文件，再以 `--check-enterprise-default` 对真实包内 EXE 检验：错误期望值须返回 42，正确值须返回 0。仅此参数走无网络探针，独立空临时目录走正式配置读取、合并和登录 URL 构造；再写入虚构覆写，验证不被默认值覆盖且文件字节未变。不会读取登录凭据或真实用户目录。通用包无此参数入口，不要用其做探针。
3. 验 `private-receipt.json` 对应本轮提交、版本、目标地址、安装包与应用 SHA-256、既有公钥文件 SHA-256。回执含内部地址，**不得**入库、随下载公开或放入更新通道。探针通过不是安装验收，`native_first_login` 仍是 `pending`。
4. 在授权、可访问企业站点且已建立企业信任链的**全新隔离 Windows 用户**安装这份回执对应的安装包，确保没有旧进程、旧配置和有效登录会话，默认启动不带任何参数。验第一次直接显示目标站点登录页；服务器设置显示正确 HTTPS 地址且为出包默认，无手动填址、无额外证书例外、无 TLS 告警。另用已保存其他有效地址的隔离测试用户执行升级，验证地址和证书覆写仍保留，不修改真实用户目录。单独记录提交、包摘要和两项现场结果，失败即停。
5. 只将验收后的 NSIS 和相应手动下载清单交给内部发布人；**不触碰**更新清单签名、自动更新信任链、Windows 证书信任或用户设置。此步骤不签 Authenticode，不代表能自动升级。保留私有回执与验收记录，按内规清理该次独立的 target 和 verify 暂存目录。
6. **离线企业包特性（SI-02C）**：
   - `enterprise-install` 特性默认停用应用内自动更新检查（隐藏托盘「检查更新」、停用后台定时巡检与 `DesktopUpdateNotice.vue` 提醒条，避免内网离线终端产生任何检查更新请求）。
   - 默认清单为 `pending_offline_build`，不传 `-RequireAssistBuilt` 时协助保持不可用。装配可用组件需提供 `-AssistRuntimeDir`、`-SiteCaPath`、`-AssistSignalingUrl` 和允许的内网网段。网关路径固定为 `/ws/signal`。真实企业参数与分发另行确认。

## RA2-10 隔离测试专用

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

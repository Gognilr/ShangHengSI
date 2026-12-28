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
   - 可选传入 `-AssistSignalingUrl 'wss://assist.example.test/ws/signal'`、`-AssistAllowedCidrs`、`-AssistRuntimeDir`、`-WebView2InstallerPath` 将 SI-02B 经 SHA-256 校验的离线协助组件与 WebView2 离线安装器随包打入 `resources/assist/`；组件尚未离线构建时（`build_status="pending_offline_build"`）可不传 `-RequireAssistBuilt`，产出的安装包仅停用远程协助，不影响主站其余功能。

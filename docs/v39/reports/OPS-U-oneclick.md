# OPS-U · 已批准的服务器包一键签发、受控升级

开发候选，基线为 GitHub main 的 `b1b22e5a`。不含其他机器上 3.9.2 的版本、目录或发布记录；不自动启用宿主服务，不发布正式包。

| 卡 | 实际入口和边界 |
|---|---|
| U1 发布 | 独立受控的发布工作站签发经过独立审批的归档摘要；核对固定公钥后通过内网 TLS、原登录与 CSRF 分块暂存。上传进程不接收私钥或其路径，没有执行/继续接口。签发产生的是服务器 Ed25519 `.sig`，不是 Windows Authenticode 或桌面自动更新签名。 |
| U2 预检 | 「设置 → 系统运维 → 管理离线更新包」只有一个已收全包时自动预检，有多个时须明确选择；页面上传收全后也自动预检。显示实际宿主版本 → 目标版本，以及签名包中的同版本纯文本公告。旧包无公告时如实说明。 |
| U3 确认 | 权限、签名、空间、基础镜像与备份实物按原逻辑检查；不能代替停机批准、可回退 PVE 快照和可恢复性确认。管理员明确确认四项并输入目标版本，最终只有“确认提交升级”会执行。断线仅查询原回执。Caddy 差异仍须主机人工核对，再明确同意继续原任务。 |
| U4 验收 | [同一业务候选隔离验收](https://github.com/Gognilr/ShangHengSI/actions/runs/48906000022)：回环 HTTPS 签发交接、构建后的 Chromium、Docker Python 3.12 / pgvector 和一次性宿主。最终代码与测试提交 `857ba160212f18b652510ecf1e7957af2a1db28d` 三个作业均成功。 |

**工作站一次性配置。** 将受审查的 `deploy/scripts/{publish_approved_release.cmd,publish_approved_release.py,sign_server_release.py,submit_server_release.py}` 安装在由保管人控制的目录。需 Python 3.11+（含 Tk）和可信的 OpenSSL。保管人自己在 `%LOCALAPPDATA%\ShangHengSI-Release\workstation.json` 填写五个字符串字段：`server`（企业私网 HTTPS IP 与可选端口）、`user`、`ca`（核实过的企业 TLS 根证书路径）、`verify_key`（独立核实的 Ed25519 发布公钥路径）、`key`（本机单独保管的发布私钥路径）。需按岗位限制配置和脚本的写权限；路径用绝对路径。密码不要写进配置或命令行。公钥必须分别由信任渠道安装在应用与宿主，页面不能建立信任。

**每次发布。** 双击 `publish_approved_release.cmd`，选择构建归档，核对显示的目标，输入独立审批记录中的完整 SHA-256。在控制台输入自己的运维密码，完成后只产生暂存回执。没有可靠摘要、签名不符、TLS 校验失败或暂存状态不明确时停止，不通过换公钥、跳过 TLS 或自动重试解决。发布与运维为不同账号时，沿原流程交接已签名材料，由运维员用自己的账号暂存；不共享账号、密码或跨账号读取暂存包。严格离线的密钥保管机仍可只运行签发工具，经允许的介质交接 `.tar.gz` 和 `.sig`，不连接内网。

**切换门槛。** 应用和宿主独立重验，不给应用 Docker socket、任意命令、PVE API 或私钥。宿主不可用、PVE/恢复记录缺失、运行中任务、配置差异或结果不明确均不得当成成功。真实 PVE 快照、对应备份恢复演练、企业证书/签名以及 Windows 实机操作都不是本分支的生产放行凭据。首次从旧管理页面安装此功能仍走既有流程，不可能先用尚未安装的新页面升级自身。

**最终验收回执。** [应用 6 过、0 跳过、1 警告](https://github.com/Gognilr/ShangHengSI/actions/runs/48906000022/job/150408960822)：真实一次性 Ed25519、实际 docker-save 样本；权限/账号边界、CSRF、版本错误、令牌过期、磁盘不足、备份内容变化、任务繁忙均阻止执行。[GUI 共用界面与发布入口](https://github.com/Gognilr/ShangHengSI/actions/runs/48906000022/job/150408960788)：临时证书回环 HTTPS/CSRF 分块暂存，重复交付不重传；Vue 类型检查/正式构建、Chromium 两条业务用例，各覆盖 Web 与模拟桌面。取消/错误版本不执行，丢回执只读查询。[一次性 Ubuntu VM](https://github.com/Gognilr/ShangHengSI/actions/runs/48906000022/job/150408960378)：签名内容改变与繁忙拒绝；Caddy 先停，独立复核后确认才继续；固定脚本实作 pg_dump/Compose 切换及健康回读，同一升级前样本在独立空库恢复并核对一行，守护进程重启不重复执行。未用企业私钥，未测试现场 Windows 11 办公机、真实 PVE、企业加密全库恢复、真实故障手工回退或生产启用。

**Windows 发布工作站。** [Windows Server 2022 托管原生验收](https://github.com/Gognilr/ShangHengSI/actions/runs/48906029303/job/150409063737)在独立 CI 分支另行检出并核对上述产品 SHA 与树 `c8db9ad0bccbb4c9b79dd169f60b229028006aeb`。正式 `.cmd` 唤起 Win32 原生文件框、选定虚构包后实际绘制 Tk 确认窗，取消未签发；[331×140 原窗截图](https://github.com/Gognilr/ShangHengSI/actions/runs/48906029303/artifacts/16585729784)保留到 2026-12-19 UTC。另在 Windows 私有控制台，以临时 Ed25519、回环 TLS、独立登录/CSRF 走完正向分块暂存，重复交付未重传；不是 Windows 11 办公机或企业现场网络验收。首次对旧代码测试发现英文 Windows 重定向管道可能在服务器收全后因中文回执编码错误而误报。修复仅改变回执输出：交互终端中文，管道使用 ASCII 和原包号；stdout 关闭时转 stderr，若两端均不可写也不重发或改变已确认结果。密码、私钥、Cookie 不写日志或配置。

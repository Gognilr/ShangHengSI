# V39-Z 专项 · Windows WebView2 与原生 HTTPS 信任实测

2026-12-09 · 仅隔离验收分支。测试源码 [eb391542](https://github.com/Gognilr/ShangHengSI/commit/eb391542c0757b1710dc25c0b3cead74802618e3)，[完整 CI](https://github.com/Gognilr/ShangHengSI/actions/runs/48226282493) 两个作业均成功：[Windows Server 2022 / 20348](https://github.com/Gognilr/ShangHengSI/actions/runs/48226282493/job/148038670997)、[Windows Server 2025 / 26100](https://github.com/Gognilr/ShangHengSI/actions/runs/48226282493/job/148038670679)。

实际启动未配置服务器的桌面 EXE，在两个系统都观察到该进程创建本地窗口。另用同一正式证书钩子、同一 WebView2 导航门禁和实际 Edge WebView2 运行时访问回环 HTTPS 服务。以真实证书错误事件、服务端页面请求及页面加载后请求的随机标记联合判断，不以编译成功、回调安装成功或端口连通代替验收。

| 虚构服务器证书 | WebView2（两平台均相同） | 原生 WinHTTP（无令牌，实际同源 GET） |
|---|---|---|
| Windows 已信任的另一条有效链 | 正常渲染；未触发证书错误回调 | 配置企业 CA 时拒绝；未配置企业 CA 时接受 |
| 有效、匹配主机，根为应用配置的企业 CA，不在 Windows 信任库 | 收到真实错误回调，严格复验后渲染 | 接受 |
| 有效、匹配主机，但由未配置的第三个根签发 | 收到回调，拒绝；没有页面请求/渲染标记 | 拒绝 |
| 配置企业 CA 正确，但主机名不匹配 | 收到回调，拒绝；没有页面请求/渲染标记 | 拒绝 |
| 配置企业 CA 正确，但叶证书已过期 | 收到回调，拒绝；没有页面请求/渲染标记 | 拒绝 |

两台虚机均按指纹核实：仅为 Windows 正常信任正例，管理员临时向该一次性虚机的机器根库导入随机生成的**非企业测试根**，最终无条件移除并复查；企业和第三方对照根始终未安装。未修改用户电脑、真实证书、生产配置或信任策略；没有上传密钥和配置文件。

**一次真实的测试修正：** 裸 Cargo example 没有正式 EXE 已内嵌的 Common Controls v6 激活清单，Windows 加载器在 Rust 入口前返回 `0xC0000139`。从正式 EXE 读取它的同一清单、只给 QA 例程重新链接后，两版宿主均能运行；正式 EXE 未为通过测试而修改。复跑步骤见[固定版本的专用工作流](https://github.com/Gognilr/ShangHengSI/blob/fb13b407bf742e7716f0512234aed133e20f00ad/.github/workflows/v39-webview-tls.yml)。此报告不代表 Windows 10/11 最低版本或低配办公机、正式企业 CA / 登录会话、真实安装包升级或 24 小时托盘现场验收。

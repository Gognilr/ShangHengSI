# 商衡 SI 远程协助原生组件契约与装配

本目录定义商衡 Windows 桌面端（SI-02C）与方案 C 受管 CrossDesk 原生组件之间的固定接口、离线配置边界、随包路径与构建装配流程。

> Windows 更新包使用 [企业出包入口](../ENTERPRISE.md) 的 `-UpdateChannel`。`upstream/stage-managed.ps1` 锁定组件与信令实物，在每个输出目录登记组件、配置和 CA 的实际摘要。源码清单保持未装配，不能替代包内清单。RA2-E 隔离安装包和测试证书禁止分发。商衡客户端负责验签更新，协助组件自身不检查或下载更新。

协议 2，组件 0.2.1-ra2，默认仅查看主屏、关闭全部附加项。管理员按双方能力申请屏幕、操作和附加项，员工逐次接受并可撤回。系统声音使用原版进程回环，要求 Windows 内部版本 20348 或更高。向员工电脑传送麦克风需要已有 VB-Audio Virtual Cable。组件不安装驱动。真实双机、首帧、设备和撤销待验。二期以 [CONTRACT](../../docs/proposals/si-assist-v2/CONTRACT.md) 为准。
>
> 复用 MiniRTC `src/signaling/signaling_client.cpp` 的正式交换回调。对照 CrossDesk `runtime/device_login.cpp` 和 `trusted_devices.cpp` 的设备挑战，仅保留进程内身份。原 GUI 持久身份和重连不适用。信令的 once 邀请只向本次受管查看器交接一次，撤销按请求和代次检查回执，再查询状态。管理员首帧成功绘制后才上报连接。

## 目录结构

- `manifest.json`：锁定上游版本（CrossDesk `545db6a8`、MiniRTC `6b7ea04c`、CrossDesk Server `eb23af9d`）、随包路径、产物 SHA-256 与功能禁用清单。
- `protocol.json`：商衡 Tauri 桌面壳与 `shangheng-assist-agent.exe` 之间的 `stdio` NDJSON 协议契约（一次邀请只在私有管道和双方设备心跳中交接，严禁进入命令行、环境变量、WebView、文件或日志）。
- `config.template.json`：离线运行时配置模板（固定内网 `wss://`、企业受信 CA、显式空 ICE 列表 `[]`、私有内网 CIDR 白名单、关闭全部外联与非授权功能）。
- `validator.py`：零外网、纯 Python 标准库校验器，用于核对清单、配置合规性及 `runtime/` 二进制 SHA-256。
- `upstream/PATCHES.md`：三个上游仓库的逐点裁剪说明。
- `upstream/build-offline.ps1`：离线编译产物装配与 SHA-256 回填脚本（脚本本身不联网）。
- `runtime/`：离线编译产物放置目录（二进制不进 Git）。

## RA2-10 离线测试包和对应源码

通过 [企业测试入口](../ENTERPRISE.md) 装配。只在解包目录对照 `resources/assist`，运行时 `enterprise-ca.crt` 与配置同级。管理标识 `ShangHeng-Assist-Managed/0.1` 沿用 Caddy 的请求头值，与 stdio 版本无关。空 ICE、加密内网直连、禁止公网和回退的限制不变。构建回执只证明离线装配，未经现场网络观测。

- RA2-09 实物沿用 RA2-03 静态 MiniRTC 与下列 32 个锁定库，用 [build-agent.ps1](upstream/build-agent.ps1) 的 MSVC 步骤重编受管源码和 [clipboard-build.ps1](upstream/clipboard-build.ps1) 所列原版对象。前者为 C++17，后者为 C++20，均为 /O2、/MT。保留原七条链接警告。重编不保证字节相同，摘要不符须另核，禁止将新件冒充本候选。
- CrossDesk 545db6a8 根许可为 GPL v3 文本。自 RA2-07 起链接原版 `libs/wire/src/file_transfer.cpp`、`clipboard_file_transfer.cpp` 和 `clipboard_file_promise.cpp`，使用原版 wire 头文件及商衡适配。未链接原版 GUI。功能关闭仍须核对实际链接与分发。MiniRTC 6b7ea04c 应用九文件补丁，信令为独立的 Linux 进程 eb23af9d，未放入 Windows 安装包。三者提交见随包清单，原版源码路径与补丁见上述合同和下节构建说明。
- 隔离包保留三份根许可、MiniRTC 通知、WebRTC 许可及专利提示、inih 许可、Windows 依赖来源和链接顺序。信令依赖及构建入口见 [deploy/assist](../../deploy/assist/README.md)。完整第三方许可与版权、对应源码和修改、配方、重链材料、静态分发及专利审查未完成。此清单不构成正式分发许可结论。

## 交给 SI-02C（桌面壳与企业包）的接入约定

1. **随包路径**：打包阶段将 `desktop/assist/runtime/` 内经校验的文件与由 `config.template.json` 实例化生成的 `assist-runtime-config.json` 收入 Tauri `resources/assist/` 目录。
2. **可用性上报**：桌面壳启动及定期向 SI-02A `POST /api/v1/assist/presence` 报到前，应检查 `resources/assist/shangheng-assist-agent.exe` 与 `manifest.json` 的可用状态并可执行 `--mode probe`（纯离线，不联网不采集）。当 `manifest.build_status != "ready"` 或二进制缺失/校验失败时，必须如实上报 `component_ready=false`（管理端将显示“组件不可用”），且不影响商衡主站登录、审查与发票打印功能。
3. **获准后建连**：
   - 待机期间不启动会话子进程、不连接官方信令、不采集、不监听。
   - 仅当员工在商衡原生确认窗接受管理员申请的屏幕及权限且 SI-02A 返回核准结果、员工端状态条已显示后，壳进程再以 `--mode session --config <assist-runtime-config.json>` 启动子进程，并经 `stdin` 写入 `start_session` 指令。
4. **续期、降权与停止**：
   - 每 5 秒将 SI-02A `POST /api/v1/assist/sessions/{id}/heartbeat` 结果经 `sync_lease` 同步给子进程；员工在状态条点击“收回控制”时立即发 `downgrade_mode`（`granted_mode="view_only"`），先本机生效再上报后端。
   - 任一停止条件触发（员工/管理员结束、锁屏/UAC/换屏、续期失联 15s、双方空闲超时、壳退出）时发送 `stop_session` 并关闭 `stdin`，子进程须立即停采集停输入清帧并退出。

## RA2-02 离线重建

从仓库根目录用 PowerShell 7.4 以上版本执行。三个锁定检出路径见 [CONTRACT §1](../../docs/proposals/si-assist-v2/CONTRACT.md)。[信令另行构建](../../deploy/assist/README.md)。找回的 `route-b/agent/src` 是商衡独立入口，原 `build-static.ps1` 和实际 `build/link.rsp` 以 MSVC 编译七个源文件、链接 MiniRTC。未编入 CrossDesk GUI、Slint 或登录模块。保留客户端提交校验及 gitlink 作为后续复用边界。

1. 本机工具链为 VS 2022 Build Tools 17.14.32（MSVC 14.44.35207、SDK 10.0.26100.0）、xmake 3.1.3。原包另用 clang-cl 23.1.7 和 NASM 3.02。本次复用 `%LOCALAPPDATA%\.xmake\packages`，迁机可用 `-Packages` 指向完整的同版离线目录。缺包或静态库 SHA 不符时停止。不要执行联网安装。
2. [build-agent.ps1](upstream/build-agent.ps1) 在 `runtime/.ra2-02/win-*` 创建独立副本，应用 [九文件补丁](upstream/minirtc-si02b.patch)。它合入原差异外单独留存的 `src/ice/managed_lan_policy.h`。只在副本中用原编译记录的 [34 个包含路径](upstream/windows-includes.txt) 和宏取代 xmake 包解析，保留 MiniRTC 构建目标。禁用自动依赖解析与编译缓存，重编 167 个对象，按 [32 个静态库的摘要与次序](upstream/windows-libs.lock) 链接。目标为 x64 Release、C++17、/O2、/MT、asInvoker。保留原 GUPnP、libsoup 静态链接警告，不能据链接关系断言有无网络行为。

```powershell
$sources = 'E:\GitHub\商衡SI-assist-sources'
pwsh -NoProfile -File desktop/assist/upstream/build-agent.ps1 -SourceRoot $sources
# $build 取上一步打印的本次独立构建目录，勿混用不同构建
pwsh -NoProfile -File desktop/assist/tests/agent-offline.ps1 -Agent "$build\shangheng-assist-agent.exe"
pwsh -NoProfile -File desktop/assist/tests/frame-offline.ps1 -Build $build
```

3. 探针只枚举显示器元数据。帧测试使用内存中的 320×192 黑白图，验证实际 MiniRTC OpenH264 关键帧、解码 NV12 和查看器 BGRA 转换，不采集或传输。两项都不能确认商衡会话接通。新旧组件不兼容，装配前强制核对实物探针。勿直接覆盖历史产物。新版摘要回填、装配与签发另行验收。

### 来源及许可交接

- [windows-sources.csv](upstream/windows-sources.csv) 对应本机 `.xmake/cache/packages/2612` 中 30 个归档与两个 Git 基线。xmake-repo 为 `91168dbc70d644308c06e9660c40babc594f7a69`，也使用 MiniRTC 自带的 `thirdparty` 配方。libyuv 目录有配方处理的 CMake 及 row_neon64 改动，不能仅按裸提交交付。libdatachannel 0.24.5 的配方改动已保存在补丁内，实际链接的是原缓存的 datachannel.lib。本轮没有从归档重编全套第三方包，也未对预编译库逐项作源码对应证明。
- 保留 MiniRTC 的 LGPL-3.0-only、`THIRD_PARTY_NOTICES.md`、WebRTC LICENSE/PATENTS、inih 等原文。依赖列为本机包元数据，libintl 另核到 gettext 1.0 的 `gettext-runtime/intl/COPYING.LIB`（LGPL 2.1 文本）。静态链接涉及 LGPL、MPL、CeCILL-C 等多种条款。关闭 CUDA，未编入 nvcodec 样例。交付前仍需核对上游提示的 NVIDIA 样例分发范围。

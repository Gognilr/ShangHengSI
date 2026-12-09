# 宿主运维执行器（Ubuntu，可选）

**未安装时业务照常运行，运维页只报告未接入。** 本目录随离线包提供，不属于常规安装、开机自启或业务升级步骤。以下用于已获授权的一次性测试 VM；不要仅为查看界面而连接生产 Docker 或启动执行器。生产启用另行确认 V39Q-12、停机窗口和回退责任人。

## 接口与权限边界

- 宿主固定项目名 `aireview`、固定目录 `/data/apps/aireview`、固定本机 Docker Unix socket；不读取项目 `.env`、业务密钥、备份或应用数据库文件。只识别对应 Compose 标签的现有服务，不创建容器、不拉镜像、不接受命令/路径/主机参数。数据库只读健康，维护前另做在途作业保护。
- 仅 `app` 以只读 bind 挂载本部署的 `./.ops-socket` 到 `/run/aireview-ops`；普通安装得到空目录，只有专用安装程序将其链接至宿主的同名运行时目录。其他部署、worker、web 及离线模型容器均不自动得到此通道。**任何容器都不挂宿主 Docker socket。** 只读并不禁止连接 Unix socket；写操作靠服务端 `sys.ops`、二次确认、双方对端身份和宿主白名单约束。
- 宿主服务运行身份 `aireview-ops` 无登录 shell，进程组 `aireview`（GID 10001）；运行目录 0750、socket 0660；执行器只接受应用 UID 10001。不能把该 UID 分配给可交互的宿主用户。暂不支持 rootless Docker 或 user namespace remapping：身份/权限不符时应停用执行器，**不要放宽到 0666，不要移除对端校验**。
- 代码和 unit 由 root 持有；维护回执在宿主 `/var/lib/aireview-ops`（0700），不随 app 重启丢失。普通运维界面不能读取原始容器日志、凭据或任意主机文件。
- 只有执行器 unit 的进程获临时 `docker` 补充组，应用与人员不加组。**rootful Docker socket 权限实质等同宿主 root**；systemd 的只读文件系统、仅 AF_UNIX、无 capabilities 等约束不能把 Docker 变成低权限 API。因此只从已验真的离线包安装，安装前复核固定动作与脚本摘要，不给普通人员修改代码、unit 或部署根目录的权限。若企业不接受该信任边界，保留 SSH 运维，跳过安装。

## 测试 VM 单独启用

1. 准备隔离、可回滚的 Ubuntu VM、虚构数据、空闲服务；确认同机无同项目生产栈。先用原流程准备固定项目和 GID 10001 的 `aireview` 组。将离线包的 `ops-agent/` 以 root:root 放在 `/data/apps/aireview/` 下，部署目录和上级目录不得对组/其他用户可写。按发布流程核验离线包签名/散列；安装器的 `--check` 只检查宿主前提，不替代包来源验证。
2. 宿主 root 命令（测试 VM）：

   ```bash
   cd /data/apps/aireview
   sudo bash ./ops-agent/install_ops_agent.sh --check
   sudo bash ./ops-agent/install_ops_agent.sh --install
   sudo systemd-analyze verify /etc/systemd/system/aireview-ops.service
   sudo systemctl start aireview-ops.service
   systemctl is-active aireview-ops.service
   stat -c '%U:%G %a' /run/aireview-ops /run/aireview-ops/agent.sock /var/lib/aireview-ops
   ```

   `--install` 只安装文件、准备目录并 daemon-reload，不启动/启用执行器，不修改 Docker 引擎、也不重启业务。只有另行批准开机启用后才执行 `systemctl enable aireview-ops.service`。
3. 若 app 已在安装前启动，它可能仍绑定旧的空目录。仅在批准的测试/维护窗口、确认无在途业务后，以原部署流程重新创建 app 容器；简单重启执行器不能把一个已经挂载的旧空目录替换到容器中。已正确绑定的目录在执行器再次重启时保持 inode，后续无需重新创建 app。
4. 用不含真实数据的账号验证：普通用户 403；显式运维授权用户能看宿主及服务状态、脱敏摘要；忙时拒绝或等待，空闲时二次确认后仅作用于允许目标。模拟页面短暂断线，重新登录后按原 job_id 查询独立回执。检查 app 挂载列表仅有受限接口、没有 Docker socket；worker、隔离转换/模型容器无运维 socket。收集结果只留状态、计数、错误码和脱敏回执，不贴原始日志。

## 暂停与回退

先确认维护回执已结束并取得批准，再在宿主执行 `sudo systemctl disable --now aireview-ops.service`；只停执行器，业务回到“未接入”。保留独立审计和回执，不删业务卷。非空目录、非预期链接、权限冲突或旧 unit 正在运行时，安装器拒绝替换；不要用递归删除或放宽权限绕过。升级已安装的执行器应另行审核新代码、约定维护窗口并单独重装，不会随普通应用升级自动切换宿主程序。

## 签名升级执行器（阶段二，独立授权）

这是另一个 systemd 服务，不是给原服务加 sudo。常规安装、升级、O-02 的安装器和应用都不会创建授权标志或启动它。**未授权仍为纯预检**。部署服务需要 root 和 Docker，在指定项目内执行已签名发布内容；能签发更新包的人事实上能部署新服务。不可在未确认私钥保管、宿主信任根、备份恢复和维护窗口时启用。不要给应用容器 Docker socket、宿主目录、升级 socket、写公钥权限或 sudo。

**先在一次性测试 VM 手工准备：**

1. 使用专用数据盘、可信的已有商衡部署，O-02 专用账号、应用 UID/GID 10001 与本地 rootful Docker。候选发布包从独立渠道校验，先将本版 `ops-agent/` 和本版经校验的 `scripts/upgrade.sh`、`scripts/lib.sh` 作为宿主工具安装源准备到固定目录；不要以待验上传件替换它们。宿主的 `/usr/bin/python3` 需要来自已批准 Ubuntu 源的 `python3-cryptography`，不现场 pip 拉依赖。由保管人独立核对本机 `/etc/aireview/release-trust/release-signing.pub`；测试签名与正式签名隔离。
2. 下列命令用于**获准的测试 VM**。安装并不等于授权启动，普通部署不执行：

   ```bash
   cd /data/apps/aireview
   sudo bash ./ops-agent/install_upgrade_agent.sh --check
   sudo bash ./ops-agent/install_upgrade_agent.sh --install
   sudo systemd-analyze verify /etc/systemd/system/aireview-upgrade.service
   # 仅在该 VM 已明确获准联动时：空的 root:root 0600 标志，另行启动；不默认开机启用。
   sudo install -o root -g root -m 0600 /dev/null /etc/aireview/upgrade-enabled
   sudo systemctl start aireview-upgrade.service
   ```

3. 接线：应用只连 O-02 socket；O-02 通过局部 Unix socket 请求 `/run/aireview-upgrade/agent.sock`，双方使用内核身份校验，后者仅认专用 `aireview-ops` UID、只返回固定状态码。宿主通过固定项目标签找到本地 `aireview_update_staging` 卷，只打开规定文件，流式复制至 root 独占的 `/data/aireview-updates/<作业号>/`。应用不能修改这份副本；宿主用独立固定公钥再验签、重算归档摘要与清单并验证镜像，再用受限解码器展开。不读取其他部署的包，不执行上传目录里的脚本。升级步骤调用宿主独立安装的 `/usr/lib/aireview-upgrade/upgrade.sh`；不会自动更新自身或信任密钥。
4. 在运维页完成预检并确认该包、版本、快照、窗口和恢复准备。每个任务有独立持久回执；应用断开期间仍由宿主运行，刷新、GET 或再次提交相同作业号不会再次部署。服务重启时把无法确认的执行状态记为中断，不盲目从一半继续。全局维护锁与服务重启共用；空闲核对、阻断新任务并停 app/worker、导入、部署、容器健康验证依次进行。备份默认强制执行；不支持网页传 `--yes`、`--skip-backup` 或 Shell 参数。
5. **Caddy 暂停与恢复**：先核实回执为 `manual_caddy`，在主机查看 `/data/aireview-updates/<作业号>/release/` 中候选 `Caddyfile` 与六个固定片段，和 `/data/apps/aireview/` 对比。不要直接覆盖企业证书配置；核实旧 `.new` 并在内部变更单记录取舍。按批准的方案处理遗留 `.new` 与缺失片段，确认当前配置正是要保留的版本。用下列两个本机 root 步骤登记审阅；**审阅不会启动或恢复**：

   ```bash
   # JOB 为运维页返回的 32 位作业号；FP 为第一步输出的 64 位核对指纹。
   sudo /usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py review "$JOB"
   sudo /usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py acknowledge "$JOB" "$FP"
   ```

   若明确取消尚未停机的本次审阅，可由 root 在同一固定程序执行 `cancel-review "$JOB"`；只记中断并丢弃本次隔离工件，不操作服务。要继续时，再到运维页明确确认恢复原任务。宿主重新验签、对比来源/目标、镜像及空间，并再次检查现场配置；摘要、作业或配置变化将使确认失效。无论如何都不从网页编辑 Caddy 或系统配置。
6. **失败与停止**：先查原任务、容器状态及 app 版本；成功只表示技术验证，不代替业务验收。失败或被打断时保留宿主副本，暂停后续部署。请勿用新的作业反复提交，更不能自动切回旧镜像或覆写数据库。由负责人批准人工快照/备份恢复，按运维说明第 10 节核实数据库和原件的一致性、HTTPS 及关键业务。仅在已完成或排除恢复处置后，由 root 使用 `.../upgrade_agent.py close-recovery "$JOB"`（`/usr/bin/python3 -I -B` 运行）关闭此次失败/中断处置；这只释放后续维护，不会恢复业务或删除回执。成功后清理隔离工件，不删除业务数据。需要撤销新部署授权时由 root 移除 **仅上述空的授权标志**；已有任务不要强停，先记录回执并按维护窗口停用此独立 unit。O-02 的现有运维动作不因此获得部署权限。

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

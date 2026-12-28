# PRD-A01 持续集成、升级与恢复（进行中）
起点 b9060820（整改分支 18/0 干净），产品候选 49aa0c78e99843074f468c7c6a8842c60797ed83。仅合成输入；未推送、发布、签发或部署。

| 原分项 | 改前 → 候选、证据与未验边界 |
|---|---|
| A01 §1 | 原工作流仅专项分支。4353128e、bf0b37c6 纳入 [CI 矩阵](../ci-matrix.md)，权限只读、main 的 PR/push；未触发不算绿。本地 YAML/4 个 shell 片段解析正常；对同一报告门禁，3 个执行通过 → 0，含跳过/缺项/失败 → 1。Node 24.24.0 的 npm ci 和 npm --prefix frontend run build → 0（仅大块提示）。显式权限原证据 [A02](PRD-A02.md) 1/1 → 0；不复跑。真实 PR/head/合并后 SHA、运行链接、阻断与保护依 Q02 待核，不是 CI 已绿。|
| A04 §1 | 原脚本无 --controlled；摘要+口令可启动、SSH 可跳备份。43e0c607、bf0b37c6：接回签名预检 UI/API/固定执行器、禁旧启动、保留拒绝审计和历史查询；核目标架构、增量基线；未签名包不执行。新脚本 bash deploy/scripts/upgrade.sh --skip-backup → 78（未触部署），bash -n、Python AST 正常。旧 API 用例的 202 成功预期已按明确退役改为 410、审计和零调用；保留口令、摘要、角色与历史断言。隔离后端同批 6/6，见 E01；真实宿主写入前阻断仍以 VM 为准。|
| A04 §2 | 原脚本直接改现场配置。d837bbb8、49aa0c78：七个受管文件核原模板、现场定制、候选与私有快照；未知差异暂停，已审定制不覆盖；切换前校验有效 Caddy 配置，失败不停止旧服务。未在 VM 实际验证原模板/定制/配置失败/权限恢复，不宣称站点可达性已通过。|
| A04 §3 | 原先只看端口/容器。49aa0c78 接入迁移头、401、升级前后合成密文、离线 RTF 转 DOCX、实际队列备份。复用 [A03](PRD-A03.md) 既有加密恢复与清理，不是本版恢复演练。待同版 VM 验全量/增量、应用异常、worker 不消费、转换失败、迁移中断、旧报告及新任务/再次备份，测耗时与丢失窗口；Q05 目标未定，无自动覆库。|

**E01 · 同一产品定向复验。** 2026-12-28 在独立无远端工作树、Python 3.12.15 / PostgreSQL 16.15 + pgvector 0.8.7、内部 Docker 网络、虚构数据与临时测试根执行 pytest -q -p no:cacheprovider --tb=short，精确节点为：
- tests/test_migrations.py::test_models_match_migration、tests/test_gateway.py::test_t07_blocked_not_sent_and_record_has_no_real_value。
- tests/test_server_upgrade.py::test_server_upgrade_staged_list_and_password_trigger；tests/test_release_package.py::test_release_verifies_all_members_and_image_provenance[False]、[True]；同文件 ::test_pin_digest_unsigned_and_expansion_fail_closed（普通小包、临时根、缩小配额）。
- 6 passed，0 skipped，1 条既有 Starlette 弃用预警，146.61 s，进程退出 0；测试容器已移除，工作树 clean。734 B 日志 SHA-256 58df54429079f28f50cf9775f71f7e3c177ee6061280a8547afd3eb001c7bf28。前端构建快照 SHA-256 0bfe62f86b428a6d9cdcfc637883c0bc83d36fdb301100d056014217fd7815cb；未能为同一制品取得完整浏览器与 VM 串联证据。

**环境停点**：云端无独立 VM、KVM、Docker；云 Chromium 缺二进制，已有 UI 用例未进页面（退出 1，启动器 127），锁定官方浏览器下载返回 403。不能以构建、CI 配置、Docker 或早期 VM 代签。现场信任、签发及人工快照另批；正式运维规范的旧策略未被本卡更改。

**最低补验条件**：提供可运行上述既有模拟界面用例的隔离 Chromium（不用个人登录）；提供允许受控 Docker/systemd、可重置/恢复、承载同版离线应用镜像、合成业务数据和临时根的专用 VM 与恢复目标。旧 hosted_upgrade_vm.py 的睡眠容器与模拟健康不能验业务。远端另由仓库所有者授权真实 PR/main 与保护核对。

**统一隔离交接：2026-12-28。** 冻结前端49aa0c78，真实独立 Edge 159、虚构 API、两类界面 2/2 / 0 跳过，exit 0；10张实图及原日志校验 SHA-256 e4fb2b0f2a680b33ab9dd6bcd4fc7398e83df655b2665ab3b4ceb7825707c2ec。模拟桌面适配器不是原生 WebView2，不替代真实 VM 恢复、远端 CI 或生产验收。

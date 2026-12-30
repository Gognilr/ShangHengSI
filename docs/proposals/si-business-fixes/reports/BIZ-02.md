# BIZ-02 · 升级暂停与单独恢复

2026-12-30 · Codex · `fix/si-business-4` · 实现和测试 `d1748310`，提交树 `be8dfba9` 与验证记录一致。

## 原因与修复

`backend/app/ops/upgrade.py` 把升级结果写入共用审计过滤的 `code`，重复确认读缺失键触发 500。改用 `result_code`，读写均按升级协议核验状态与业务码。按 BIZQ-04 兼容旧回执。未改审计过滤、动作权限、宿主、前端、执行锁和人工确认流程。

## 验证

- `b7814e73` 到开工 `d1ea057a` 的 BIZ-01 改动未触及升级调用的 `_idle` 或 `ops_user` 夹具。镜像 ID 一致。核对 `.pytest_cache/si-business-fixes/before/` 四项基线后，仅以补挂本地脚本的 `upgrade-command.json`、`upgrade.log`、`upgrade.exit` 为本卡改前证据。退出码读回 1，第 152 行重提返回 500，预期 202。
- 沿用后端和测试脚本只读挂载，Docker Python 3.12、pgvector 临时库、虚构包、临时夹具和模拟宿主。仅跑 `backend/tests/test_ops_upgrade.py` 两例，**2 通过，退出码读回 0**，一条既有 TestClient 弃用警告。命令、文件摘要和输出见 `.pytest_cache/si-business-fixes/BIZ-02/` 的 `command.json`、`upgrade.log`、`upgrade.exit`。
- 原 `test_caddy_pause_reconnect_and_separate_resume_no_replay` 输入与断言未改，重提返回 202，暂停、列表、重连、独立恢复和终态查询通过，提交和恢复各一次。新增 `test_upgrade_legacy_receipt_requires_matching_host_evidence` 验证缺码暂停、失联禁止准备恢复、旧终态拒绝滞后回执和同状态补证。

## 遗留与停点

缺码旧终态在宿主无法补证时保持待确认，可能阻止界面发起新升级。未执行其他测试、真实升级或外发。四卡完成后待 BIZ-R 独立复核与用户验收。

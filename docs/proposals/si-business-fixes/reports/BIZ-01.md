# BIZ-01 · 运维操作重复确认回执

2026-12-30 · Codex · `fix/si-business-4` · 实现与测试 `e1c03504`，提交树 `71ce671d` 与测试记录一致。

## 原因与改动

`backend/app/ops/service.py` 原先把结果码写入审计禁用的 `code`，回读缺键触发 `KeyError`。现在按宿主运维协议核验状态与结果码，使用 `result_code` 写入。重复确认和列表回读同一作业，终态直接返回。按 BIZQ-03，历史码仅在与状态匹配时沿用，缺码保留状态并返回 `null`。非终态查询暂时失联时保留上次状态。未改共用审计、权限、预检或执行锁。

## 验证

- `b7814e73` 至开工 `230166cb` 仅差计划和问题记录，后端及数据库镜像 ID 一致。沿用 `.pytest_cache/si-business-fixes/before/` 的 `command.json`、`four.log` 和 `four.exit`（读回 1）。原用例 `backend/tests/test_ops.py:259` 重复确认返回 500。
- 同环境 Docker Python 3.12、pgvector 临时库、虚构数据、模拟宿主与网关。仅跑 `backend/tests/test_ops.py` 两例，**2 通过，退出码读回 0**，一条既有 TestClient 弃用警告。原 `test_executor_preview_busy_lost_ack_and_read_only_recovery` 输入与断言未改。新增 `test_executor_reuses_receipt_with_and_without_result_code` 验证缺码排队记录的重复确认、离线查询、列表和恢复后 `failed / BUSY` 回读。两例各只发一次模拟重启。
- 证据在 `.pytest_cache/si-business-fixes/BIZ-01/` 的 `command.json`、`ops.log`、`ops.exit`。未执行其他测试、真实运维或升级。

## 交接

历史缺失的原因码无法从审计还原。BIZ-02 可沿用结果字段约定，须按升级自己的状态码与界面契约处理暂停和独立恢复。升级路径未改。四卡完成后待 BIZ-R 独立复核与用户验收。

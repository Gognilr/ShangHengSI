# BIZ-04 · 分组审核补充说明还原

2026-12-30 · Codex · `fix/si-business-4` · 实现与测试 `dd420683`，提交树 `ed6ace06` 与复验记录一致。

## 原因与修复

补充说明只发给商务组。保存结果时，各组调用的映射交集覆盖了确认时的轮次快照，结果页的 `user_note` 因此丢失说明独有的代号。原件到期又会清空调用映射，逐条要求和 Word 也会失去依据。

按 BIZQ-06，`backend/app/review/job.py` 从本轮确认快照筛出说明用到的代号和无歧义日期，隔离存入原有加密列。`backend/app/review/service.py` 只对该轮说明和来源、编号、内容均匹配的要求正文使用这份映射。Word 复用轮次详情。模型输出、增量继承、归属校验、外发和清理逻辑未改。

## 验证

- 旧证据 `.pytest_cache/si-business-fixes/before/four.log` 和 `four.exit` 读回 1。因 `a004c9a8` 改过送审预检，在干净的 `6cf40ac6` 单跑 `test_r4_note_result_report_and_retention`，同在第 159 行失败，退出码 1。
- `backend/tests/test_user_note_redaction.py` 原 273 行逐行一致，仅追加 `test_grouped_note_stays_local_to_its_input`。同镜像 Docker Python 3.12、pgvector 临时库、虚构合同、模拟网关。修后仅跑上述两例，**2 通过，退出码 0**，一条既有 TestClient 弃用警告。命令、摘要、日志与数字退出码见 `.pytest_cache/si-business-fixes/BIZ-04/` 的 `before-command.json`、`before.log`、`before.exit` 及对应的 `after` 文件，均已读回。
- 原件清理前后，结果说明、NOTE 要求正文与 Word 表格均还原。模拟改动当前映射后，其他组摘要猜中同一代号仍不还原，商务组模型备注只在调用证据有效时还原。旧轮缺说明快照且调用已清理时保留代号。

## 边界与停点

未回填旧轮。日期歧义与增量轮按代码核对，未单独扩测。未跑其余 34 项、其他模块或整仓，未真实外发、推送或部署。停在 BIZ-R 独立复核与用户验收前。

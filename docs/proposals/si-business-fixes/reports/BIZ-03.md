# BIZ-03 · 主体说明单点保留与出口复检

2026-12-30 · Codex · `fix/si-business-4` · 实现与测试 `a004c9a8`，提交树 `efb4d964` 与验证记录一致。

## 原因与修复

清单用 `OUT` 标记生成的主体说明，保留却按正文节点查找，提交预检也未传递请求来源。按 BIZQ-05，`backend/app/redaction/engine.py` 复用主体生成逻辑，`leaks.py` 在任务锁内核对当前命中，`recheck.py` 校验所有者、材料版本、整行指纹、加密片段、位置、类别、轮次和有效期。`backend/app/review/service.py` 提交预检传递与网关相同的来源区间。只放行实际主体说明的已选位置，未改全局保留值、网关、权限、存储结构或清理策略。

## 验证

- 从 `b7814e73` 到开工 `d6654564` 仅有运维、升级及专项文档差异，后端与数据库镜像 ID 相同。沿用 `.pytest_cache/si-business-fixes/before/` 的 `command.json`、`four.log`、`four.exit`（读回 1）。原例 `test_leaks_in_party_description_listed_and_keepable` 在第 985 行缺少 `items`。本卡只在 `backend/tests/test_runs_api.py` 末尾追加两例，原输入和断言未动。
- Docker Python 3.12、pgvector 临时库、虚构合同、HTTP 模拟模型。**4 通过，退出码读回 0**，一条既有 TestClient 弃用警告。命令、文件摘要、结果见 `.pytest_cache/si-business-fixes/BIZ-03/` 的 `command.json`、`party.log`、`party.exit`。
- 原例通过。两处同值只保留第一处时，第二处仍在清单且只检查返回 409。逐处确认后只检查通过且零发送，显式入队后 worker 经网关完成，授权绑定本轮。复制到公司说明的同一行仍拦，对照表与敏感词照常拦截。改行或改材料版本后旧授权失效，排队后过期则网关拦截、模拟发送为零。另跑原 PRD-B03 正文单点回归，覆盖跨位置、跨文件、同轮重试、换轮及旧记录。

## 边界与停点

主体说明含换行或与实际请求无法完整对齐时仍拦截。金额不可豁免、非本人 404 经代码核对，未单独扩测。未跑其他模块、整仓或真实外发。四卡完成后待 BIZ-R 独立复核和用户验收。

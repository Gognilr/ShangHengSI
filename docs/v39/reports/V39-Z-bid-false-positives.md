# V39-Z 标书初审五类误报补修

2026-12-10，Codex。验证使用虚构样本，修复最初在本地验收分支验证。

| 现象 | 修正位置与做法 |
|---|---|
| 大写金额跨行后只比较末尾 | `checks/amounts.py` 合并 PDF 同块换行或同页相邻正文块中的大写金额；真实差异仍有定位，涉及 OCR 时维持人工提示。 |
| 同一 CCC 发证机构电话被算作投标人电话 | `bid/checks.py` 按证书页和机构落款过滤电话号码、邮箱，保留投标人自己的联系字段。 |
| 行业词被当作另一投标人的简称 | `bid/checks.py` 混装比对排除仅有通用行业词的简称，保留真实公司名命中。 |
| 认证固定文字和通用模板触发相似线索 | `bid/similar.py` 排除认证正文、标准编号、授权附件模板，从比对文字里去掉通用陶瓷材料说明，保留企业自填内容。 |
| 历史荣誉被当作待查资质证书 | `bid/compliance.py` 排除带明确荣誉标记且无法识别为资质类型的有效期。 |

**修复前，证书过期标为否决的原因**。`bid/checks.py` 传入任务的 `opening_date`。`bid/compliance.py` 按证书类别收集有效期，对已识别类别且同类没有仍有效证书的过期项写 `general`。`bid/conclusion.py` 的 `_issue_level()` 将 `cert_expired` 的非 `hint` 项提升为 `severe`，汇总后显示「否决」。这条路径没有关联明确的招标否决条款。分级与日期口径待确认，见 [V39Q-21](../open_questions.md#v39q-21--证书过期提示与明确否决条款的关系)。

**验证**。Docker Python 3.12.15 与 `aireview-db:dev`（pgvector 0.8.7）。`test_checks_amounts.py`、`test_bid_checks.py`、`test_bid_conclusion.py`、`test_bid_invitees.py`、`test_checks_consistency.py` 共 110 项通过，退出码落盘并回读为 0。无真实样本、真实模型调用或服务器变更。

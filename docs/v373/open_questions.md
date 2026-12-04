# V3.7.3 问题与决定

## V373Q-01 · 审核拦截的刷新接口与处理位置

2026-12-04，V373-A-01。普通审核和会话审核的提交拦截返回 HTTP 409 `OUTBOUND_BLOCKED`，响应附 `outbound_block`。使用下列任一地址刷新任务最新记录：

- `GET /tasks/{id}/runs/outbound-block`
- `GET /assistant/sessions/{id}/runs/outbound-block`

记录包含 `recorded_at`、`material_version`、`stage`、`delivery` 和 `items`。可以核实原文范围时，处理项提供 `loc`、`char_start`、`char_end`、`action`、`replace_category` 和 `keepable`，原格同时提供文件及格位。范围无法核实时，使用 `section`、`edit_source` 和可用的锚点。原文预览只在本人刷新且材料版本对应时从本机原文生成。材料已改时刷新仍保留上次说明，并标记 `material_changed`。新输入通过预检且建轮入队成功后，任务的待处理记录清除。

最终网关拦截会写入该轮 `receipt.outbound_block`。其中 `delivery` 区分 `not_sent` 和 `partially_sent`，`sent_calls` 来自外发回执，`sent_requests` 记录已进入外发的分段或维度，处理项的 `request` 和 `llm_call_id` 关联实际送检消息。轮次历史可继续查看，过期轮次的回执只归档到该轮。前端可据 `recorded_at` 和发起请求的次序忽略已过期的返回。

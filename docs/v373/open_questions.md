# V3.7.3 问题与决定

## V373Q-01 · 审核拦截的刷新接口与处理位置

2026-12-04，V373-A-01。普通审核和会话审核的提交拦截返回 HTTP 409 `OUTBOUND_BLOCKED`，响应附 `outbound_block`。使用下列任一地址刷新任务最新记录：

- `GET /tasks/{id}/runs/outbound-block`
- `GET /assistant/sessions/{id}/runs/outbound-block`

记录包含 `recorded_at`、`material_version`、`stage`、`delivery` 和 `items`。可以核实原文范围时，处理项提供 `loc`、`char_start`、`char_end`、`action`、`replace_category` 和 `keepable`，原格同时提供文件及格位。范围无法核实时，使用 `section`、`edit_source` 和可用的锚点。原文预览只在本人刷新且材料版本对应时从本机原文生成。材料已改时刷新仍保留上次说明，并标记 `material_changed`。新输入通过预检且建轮入队成功后，任务的待处理记录清除。

最终网关拦截会写入该轮 `receipt.outbound_block`。其中 `delivery` 区分 `not_sent` 和 `partially_sent`，`sent_calls` 来自外发回执，`sent_requests` 记录已进入外发的分段或维度，处理项的 `request` 和 `llm_call_id` 关联实际送检消息。轮次历史可继续查看，过期轮次的回执只归档到该轮。前端可据 `recorded_at` 和发起请求的次序忽略已过期的返回。

## V373Q-02 · 单独复检与处理记录

2026-12-04，V373-A-02。两条 `runs/outbound-block` 路径新增 POST，使用各自创建轮次的请求字段，执行同一套提交前检查。通过返回 `{"passed":true}`，准备过程中的材料确认与重算写入回滚，待处理原因继续保留，直到明确确认发送并成功入队。材料或设置再变时须重新复检，最终请求仍由网关复检。会话本轮补充说明跟随本轮表单，失败后刷新只恢复拦截位置和原因，需要时可重新填写。

定位替换与允许保留的操作附带拦截时间，后端在任务锁内核对当前记录与原文区间。区间已随材料变动时重新复检。系统生成项按已知来源打开原文、签约方、补充说明、审核设置或发送预览，相关公司设置沿用原有权限。带未解决代号的模型条文直接存入讨论修改稿时返回待核对提示，人工整理稿仍可留作带标记的批注。

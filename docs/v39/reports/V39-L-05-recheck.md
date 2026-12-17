# V39-L-05 · R1～R4 本机整改复验

2026-12-17 · Codex · **四项通过，L-05 本机专项验收完成**。复验对象为 work/v3.9-acceptance 上的 `486fb0316054a6de158f4fc485cafbeba3f0165c`。开始与结束时工作区干净。见[独立审查单](V39-L-05-review.md)和[整改回执及完整测试选择](V39-L-05-remediation.md)。本轮仅用虚构材料与模拟模型响应。

| 项目 | 本轮核验及结论 |
|---|---|
| R1 通过 | 10,000元和全角写法只引到 10 均判不同、保留警告。小数、比例、金额和期限截断不判相符，完整值和普通句读对照通过。 |
| R2 通过 | 同段去重、跨段合并、增量沿用和重读后，已发索引对应条序 1、3、2、5，本地为 3、4，指纹逐项匹配。当前第三条相符，另一意见在“来自合并前的另一条意见，当前文字无法对应”下保留不一致警告，未重存错误引文。 |
| R3 通过 | 无引号多句、同句混入风险或建议均待核，不展示为可靠引文。明确引号外建议不干扰，括入引号的第二句错误仍能识别。 |
| R4 通过 | 冲突优先提示“引用来源待核对”。第三条为意见引用，第一、五条为已发参考候选。纯候选、混合及旧记录分别验证，未推断正式依据。 |

**执行记录**　以 git archive 提取该提交。docker inspect 确认本机 aireview-db:dev 仅连接 aireview-test，无宿主端口映射。pgvector 0.8.7 可用，夹具创建和删除独立临时库。工作区仅有模型清单，使用本机 aireview-backend-test 镜像内通过清单验证的 8 个文件。退出码如下。

- 首轮 12 过 1 败，退出 1。首报 `tests/test_law_refs.py:186 test_t44a_9_null_reference_snapshot_and_report`，FileNotFoundError，归档缺 /tmp/ver/frontend/src/components/FindingCard.vue。补齐同一提交 frontend/src，未改测试预期。按回执在容器中执行 `python -m pytest -q -s -p no:cacheprovider` 加原选择集，13 过、0 败、0 跳过，28.03 秒，退出 0。仅 Starlette TestClient 弃用提示。
- 归档副本 `npm --prefix frontend run build`、`node --test frontend/tests/law-evidence-browser.cjs`（Chrome 同源模拟 1/1）、同一接口记录回放 `node --test frontend/tests/probe.cjs` 均退出 0。回放脚本仅在本机证据副本中。
- 留存首轮已通过的 R2/R4 测试导出响应。Microsoft Word 16.0 COM 只读打开，退出 0。报告 3 表、批注版 2 条批注。逐项对照同一记录的网页文字，来源、分组、冲突与人工判断提示一致。未逐页检查排版。

**本机证据**　相对独立工作区 `backend/.pytest_cache/l05proof/`，含 commands.txt、pytest.log、retest.log、web.log、probe.log、shots/same.txt 与截图。仅本机缓存，清理缓存会丢失，未上传文档和日志。DOCX 的 SHA-256 如下。

- report.docx　`A337E96B3F5BE87640FE4038157E77669D6B3BECAA61BBA7BD540D148F009448`
- annotated.docx　`BE8125DB2ED130A948B3512BB45B4E7AF3B1D7C5F71605CCC8043BB88F47AF01`

未复跑旧 155 项、Chrome 4 项、迁移升降级或整仓。未验 WebView2、真实模型及生产数据。专项通过不含合并、发布或部署批准。

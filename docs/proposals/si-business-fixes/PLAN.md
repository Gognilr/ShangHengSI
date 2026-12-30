# 商衡 SI 既有业务缺陷专项

2026-12-30 用户授权。四个独立任务依次由不同的 Codex 开发会话处理，全部提交后由未参与开发的 Codex 复核。工程目录 `E:\GitHub\商衡SI-business-fixes`，分支 `fix/si-business-4`，从本地 `main@b7814e7325c1104966563227d8d18ebcb069302a` 创建。仅处理下列四个原始失败。远程协助、工具箱、其他 34 项和两棵在途工作树均不动。

| 任务 | 范围 | 状态 |
|---|---|---|
| BIZ-01 | 运维重复确认读取回执 | 已完成（2026-12-30，Codex，[reports/BIZ-01.md](reports/BIZ-01.md)） |
| BIZ-02 | 升级暂停后重复确认与单独恢复 | 已完成（2026-12-30，Codex，[reports/BIZ-02.md](reports/BIZ-02.md)） |
| BIZ-03 | 主体说明单点保留与出口复检 | 已完成（2026-12-30，Codex，[原回执](reports/BIZ-03.md)）。BIZQ-07 返修已完成（2026-12-30，Codex，[reports/BIZ-03-R1.md](reports/BIZ-03-R1.md)），待独立复验 |
| BIZ-04 | 补充说明在分组审核后的还原 | 已完成（2026-12-30，Codex，[reports/BIZ-04.md](reports/BIZ-04.md)） |
| BIZ-R | 四项独立专项复核 | 已完成（2026-12-30，独立 Codex，[reports/BIZ-R.md](reports/BIZ-R.md)）。三项通过，BIZ-03 待修，整批暂不验收 |

## 执行和验收

- 先读本树 AGENTS、ENGINEERING 和相关 SPEC。每卡只改本问题直接实现与必要的针对性测试、表内本行、[问题记录](open_questions.md)和一页内的 `reports/<任务号>.md`。原失败用例保持原输入和原断言。记录提交、证据、实际退出码、遗留问题。只按具体路径本地提交，提交说明以编号开头，英语或日语。禁止合并、回写其他分支、推送、部署和签发。
- 本机已有模型按清单核验后仅供隔离测试。仅 Docker Python 3.12、pgvector 临时库、虚构数据、模拟网关和模拟宿主。无任何真实运维、升级或外发。无联网下载。改前四个原输入见本树 `.pytest_cache/si-business-fixes/before/`。按卡核对差异，沿用未受影响的改前证据；如前卡改变本卡路径则只补本卡基线。修后同输入复验与最小直接相邻回归，不扩矩阵、不跑其余 34 项。此次为专项复核，不进入版本 Z 或发布。复核保留人工验收。
- 以下文件均相对 `backend/`。一、二卡保留审计统一敏感字段过滤、受控状态码和动作权限。不能根据重复提交再发执行指令，不能凭空把历史缺字段记为成功。三、四卡保留任务归属校验、出口复检、加密与保留期限。不得以放宽规则或绕开真实业务路径消除失败。

### BIZ-01　运维操作

`tests/test_ops.py::test_executor_preview_busy_lost_ack_and_read_only_recovery`。核 SPEC 15.7、17.7、20.6。检查 `app/ops/service.py` 运维结果写入、查询、已完成任务重复确认。保留原状态及非敏感业务结果码，旧记录缺码应能安全读取。验证宿主只接收一次请求。只改本路径，给下卡交代处理约定。

### BIZ-02　升级操作

`tests/test_ops_upgrade.py::test_caddy_pause_reconnect_and_separate_resume_no_replay`。核 SPEC 15.7、17.7、20.6 与 BIZ-01 回执。检查 `app/ops/upgrade.py`。保留暂停状态、回执查询、单独确认恢复和幂等语义，禁止重放、跳过人工确认或扩展执行权限。

### BIZ-03　主体说明

`tests/test_runs_api.py::test_leaks_in_party_description_listed_and_keepable`。核 SPEC 9.7、9.8、17.4 和 PRD-B03 单点授权约束。限主体说明来源在生成文本、清单、保留及实际复检中的直接路径。确认后仅该位置有效，包括下游使用同一材料时的复检。其他位置的同值、材料变化或授权失效不得继承。保持对照表、敏感词和金额等强规则，不用全局值白名单，不以隐藏操作解决。只验证原用例和证明上述边界所需的最小输入。

### BIZ-04　补充说明

`tests/test_user_note_redaction.py::test_r4_note_result_report_and_retention`。核 SPEC 9.9、16.4、17.3–4 及分组审核和轮次证据约束。限说明的结果、要求项及报告还原直接路径。使用正确的本轮来源，核对清理原件前后结果和报告。不扩大其他模型输出的还原权限，不取任务当前全量映射兜底，不改变原件清理规则。

### BIZ-R　独立复核

核定最终提交、四组源码差异、未改原断言、改前与修后证据、权限及数据边界，记录每项结论和待验项。复用有效证据，只补确有缺口或被后续改动影响的检查。不得自行修复或改绿。完成后停在用户确认前。

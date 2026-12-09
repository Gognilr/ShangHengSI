# V3.9 最终候选联合验证（草案，不触发发布）

本目录不会随推送自动运行。产品负责人确认检查范围、候选 **40 位提交**与可用输入后，在隔离 CI 分支把模板 `v39-z-hosted.yml.in` 中唯一的 `__CANDIDATE__` 换为该提交。每个任务独立检出并核对该提交；验证用工作流本身不进入 `main`。不用公司机器、生产数据库、OA、Docker socket 中转或发布密钥。

**后端大文件先决条件。** 优先取**已批准的离线构建物**。校验依据只取冻结候选中的 [NER 清单](../../backend/models/ner/MANIFEST.sha256)（六个文件）和 [embedding 清单](../../backend/models/embedding/MANIFEST.sha256)（两个文件），不信任输入目录附带的清单。输入使用只含这八个文件的 `ner/`、`embedding/`，不得包含公司配置、密钥、业务文件或备份；公有仓库 Actions 缓存不是私密存储。没有这样的输入就记 `NOT_RUN`，不能以抽取测试通过、缺件跳过、替代模型或调整清单冒充整仓通过。验证器不会下载或重新导出模型。

| 部件 | 官方源与制备过程 | 仓库所需成品（不是同名上游权重） |
|---|---|---|
| NER | [GLiNER 固定版本](https://huggingface.co/urchade/gliner_multi-v2.1/tree/443d26d654e0324125a96bebd8e796c14ff2efe6)、[mDeBERTa 分词文件](https://huggingface.co/microsoft/mdeberta-v3-base/tree/a0484667b22365f84929a935b5e50a51f71f159d)，按[原导出记录](../../docs/v2/reports/V2-B-ner-selection.md)转换 | FP32 ONNX 1,157,108,161 字节 + 五个分词/配置文件，六项摘要都须一致。 |
| 向量 | [BAAI/bge-m3 固定 ONNX](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181/onnx)，按[原量化记录](../../docs/v2/reports/V2-E-04a.md)和固定版本的 `quantize_dynamic` 从 FP32 量化 | 单文件 INT8 569,872,326 字节及 `tokenizer.json`。原报告曾复现相同 SHA，不是本轮已复现。 |

如需重新从互联网获取约 3.5 GB 源文件，需先按仓库纪律说明各来源、大小并取得批准；仅在构建环境引入重型导出工具，推理时离线，所有成品必须命中原摘要。临时合成 Ed25519 签名与业务正式签名严格不同。

**结果判读。** 后端先从 `git archive` 生成临时快照，逐项校验，构建仓库 `backend/Dockerfile --target test` 与带 pgvector 的数据库，通过内部专用网络执行完整 `pytest -q`。保存退出码、独立回读并检查确有采集，报告必须分别列出通过/失败/跳过。前端执行 `npm --prefix frontend run build`、浏览器合成回归；Windows 生成两个项目的 release 二进制。**二进制构建不等于离线安装包、签名或已安装**。独立发票离线 NSIS 尚需真实获准的 Microsoft WebView2 离线运行时，不可用占位程序代替。现场低配长时托盘、真实 OA、PVE 快照、签发与合并授权均不在这些 CI 作业内。

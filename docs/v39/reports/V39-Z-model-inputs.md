# V39-Z · 隔离模型输入复现凭据（不是整仓验收）

2026-12-09。经授权，仅取固定官方 Hugging Face 提交中的九个原始文件，合计 **3,444,830,149 字节**；未使用第三方镜像、真实企业数据或签名私钥。九个输入（含 BGE ONNX 所引的 65,552 字节外部常量）与产品基线的八个输出是不同集合。工作流模板与逐文件校验器在 [deploy/validation](../../../deploy/validation/)。

* [#17](https://github.com/Gognilr/ShangHengSI/actions/runs/48222840573) 遇到未列入白名单的官方 CDN 重定向，未接受未知地址。核对由官方固定地址实际返回的 `us.aws.cdn.hf.co` 后只补该域名。
* [#18](https://github.com/Gognilr/ShangHengSI/actions/runs/48222965448) 两组上游输入全部核对 SHA 并临时缓存。转换因 NER 输出目录权限与 BGE 的相邻 shape-inference 临时文件失败；未调整任何产品摘要。修复仅涉及隔离 runner 的 UID 和临时工作副本。
* [#19](https://github.com/Gognilr/ShangHengSI/actions/runs/48223231388) 重读上述已验原始输入，在无网络的 CPU 容器按仓库固定工具链独立导出；两组结果只允许原清单中通过 SHA-256 的文件进入暂存。**NER 6/6、embedding 2/2 全部字节级匹配**。另一个 Ubuntu 作业重新下载两组归档，核实只有八个普通文件、无链接，执行原 `MANIFEST.sha256` 八项核对并保存清单绑定的 CI 输入缓存，未提交大文件。

| 锁定源与方法 | 关键模型成品 SHA-256（其余同清单） |
|---|---|
| [GLiNER](https://huggingface.co/urchade/gliner_multi-v2.1/tree/443d26d654e0324125a96bebd8e796c14ff2efe6) + [mDeBERTa 分词](https://huggingface.co/microsoft/mdeberta-v3-base/tree/a0484667b22365f84929a935b5e50a51f71f159d)，仓库 FP32/opset 19 导出器 | `d3f51a308a876e09209321cc466dffcc4b1ca8f4877144d24b08ae3f7c8dabd0`（[六项清单](../../../backend/models/ner/MANIFEST.sha256)） |
| [BGE 原始 FP32 ONNX](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181/onnx)，仓库 INT8 量化脚本、onnxruntime 1.31.0 | `63e806d9763c82e8ffb55e32d577a64cacf2a57be1ac0d803f118cf770cb399d`（[两项清单](../../../backend/models/embedding/MANIFEST.sha256)） |

这是**构建输入就绪**，不是模型准确率重评、全量 pytest、双端安装验收或生产发布。最终冻结候选必须再次用其自身清单校验缓存并落盘本次测试退出码；缓存若被自动淘汰，按相同固定流程重建，不能降级为跳过。

# 主线产品检查（A01，非发布门禁）
主线依据：本轮固定基线与 P1-13 均为 main。对以 main 为基线的 pull_request 和 main 的 push 均执行全部两个作业，不设路径过滤，文档变更也不跳过。不是 pull_request_target；只有 contents: read，不持久化检出凭证。已有 oneclick-isolated 专项不变。

|建议必需检查名|范围|
|---|---|
|Product frontend|Node 24.24.0、锁文件安装、vue-tsc 和生产构建|
|Product synthetic backend|仓库 PostgreSQL 16.15/pgvector 0.8.7、Python 3.12.15 基础层与项目锁定依赖，内部网络与虚构临时库；ORM/迁移、管理员显式权限、隐私拒绝及日志。无模型文件，此作业仅运行不依赖模型的用例，不验证生产制品或模型完整性。|

命令以工作流为准，任一构建、数据库就绪、测试错误均须传递非零退出；不得将取消、跳过、未触发视为通过。推送至整改分支不会触发主线结果。PR 合并测试提交 SHA 通常不同于 PR head 与最终 main SHA，需分列记录并附各自运行链接；Q02 未授权，远端结果和保护均待核验。不得据此声称已阻止一次真实合并。

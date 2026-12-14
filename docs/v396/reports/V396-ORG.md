# V396-ORG · 账号的公司与部门归属

2026-12-14 · [独立规划](../ACCOUNT-ORG-PLAN.md) 先于代码（9c45ca43）；服务端 c703d18a，界面与合成用例 8092e84b，审计测试修正 98a655ff。代码基线 aace906e，不含独立发票打印卡。未操作生产、真实 OA 或真实人员；未改角色、客户端及发票规则。

* 管理员进入“设置 → 账号 → 公司与部门”维护两级名录。新建人员必选归属，既有或初始化账号可按“待分配”补录；编辑换公司后必须重选部门。员工在“个人 → 账号”只看本人。跨公司调动校验归属关系和原部门，审计只记 ID，见[取舍](../open_questions.md)。
* 服务端（backend 目录树 3131d736）：首次 91 通过、6 失败、1 错误。两项缺清单，四项缺 NER，另有审计测试直接调用另一测试漏传夹具。98a655ff 抽取共享辅助并增加公司、部门名称不得记入审计的断言。协调方在全新隔离 Docker 网络用临时库复测：Python 3.12、PostgreSQL 16.15、pgvector 0.8.7，仓库模型清单只读，既有本地镜像内六个 NER 文件逐一匹配固定摘要。98 项通过，0 跳过，退出 0，80.43 秒；一条 Starlette/httpx 弃用警告。迁移用例只在随机测试库写入旧账号、角色及任务，执行 0073 → 0074 → 0073 → head，再检查数据和模型。不允许对已有业务库降级。
* 共用前端（0be7ab27）：Node 24.24，离线安装缓存缺项，改用锁文件一致的云端依赖，npm ls 与构建通过，保留 Vite 体积提示。Chromium 138 加载正式构建和模拟 API，1366×768 / 1440×900 各明暗两组，4/4 通过。覆盖空目录起步、失败重试、待分配、同名部门跨公司调动、禁止带旧部门提交、创建、筛选、键盘与个人只读，无意外控制台错误或横向滚动。人工检查：编辑入口由“修改角色”改为行尾“编辑账号”，长副行可查看完整标题；提交前可见新旧归属。未下载外部界面审查工具。
* 合并预演：main@bdcb585f 与 8092e84b 只读合并树无冲突，frontend 子树 a47e0b86 再次完成构建和 4/4 组走查；98a655ff 预合并树 43111f84 仍无冲突，前端子树相同、后端子树为已复测的 3131d736。待负责人验收。未做 Windows 实机、生产上线或全量回归。前后端同步更新，旧页面新增人员前需刷新。建议收尾时更新 SPEC 1.7、15.1、18.3、19.2/19.7，明确仅支持组织登记，不提供部门共享。

## 复核命令（仓库根，PowerShell，已备独立测试镜像）

测试镜像为 backend/Dockerfile 的 test 阶段（Python 3.12）及 deploy/db 的 aireview-db:dev（PostgreSQL 16.15、pgvector 0.8.7）。测试检出须已备 deploy/models.yaml 及 backend/models/ner/MANIFEST.sha256 对应六项核验文件。下列命令只起临时内网库，测试源码和模型只读挂载，不开放端口。若数据库未就绪、退出非零或用例跳过，不能认定通过。

```powershell
$n = "org-" + [guid]::NewGuid().ToString("N").Substring(0,8)
$pw = [guid]::NewGuid().ToString("N")
docker network create --internal $n
docker run --rm -d --name $n --network $n -e "POSTGRES_PASSWORD=$pw" aireview-db:dev
# 等此命令显示 accepting connections 再跑下一行
docker exec $n pg_isready -h 127.0.0.1 -U postgres
docker run --rm --network $n -e "TEST_DATABASE_URL=postgresql://postgres:${pw}@${n}:5432/postgres" -v "${PWD}/backend:/srv/backend:ro" -v "${PWD}/deploy/models.yaml:/srv/deploy/models.yaml:ro" -w /srv/backend aireview-backend-test pytest -q -p no:cacheprovider -rs tests/test_migrations.py::test_0074_keeps_existing_account_and_task_on_upgrade_and_rollback tests/test_migrations.py::test_models_match_migration tests/test_admin_users.py tests/test_admin_roles.py tests/test_audit.py tests/test_auth.py tests/test_invoice_folder.py::test_cross_company_access_and_non_destructive_verification
if ($LASTEXITCODE -ne 0) { Write-Warning "后端专项未通过" }
docker stop $n
docker network rm $n
npm --prefix frontend run build
# 需外部 playwright-core，CHROME_BIN 指向本机可执行的 Chromium
node --test frontend/tests/account-organization-browser.cjs
```

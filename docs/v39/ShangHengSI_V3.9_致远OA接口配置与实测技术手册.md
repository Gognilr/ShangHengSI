# 商衡 SI V3.9 · 致远 OA 接口配置与实测技术手册

- 实测日期：2026-12-08；整理阶段：V3.9 / V39。
- 配套主规范：[商衡 SI V3.9 升级规范](ShangHengSI_V3.9_桌面客户端与OA发票查重及运维升级规范.md)。
- 建议归档：`docs/v39/design/`；供 V39-I-02、V39-I-03、V39-I-04 及阶段验收使用。
- 定位：现场连接配置、成功调用记录和复现手册；不是已开发的生产适配器，也不是对其他 OA 版本的兼容承诺。
- 只读边界：认证 POST 不写业务数据，其余仅 GET；禁止流程发起、OA 附件上传、修改审批、写数据库及拦截流程。

## 1. 证据范围与使用说明

以下为用户于 2026-12-08 在办公电脑 PowerShell 中实际执行、通过截图与用户确认得到的链路。五个接口均已在碳材料费用报销模板上验证，最后由用户确认原始发票 PDF 下载成功。另一个公司表单结构相同由负责人确认，未重复手工测试。商衡服务器出口尚未复验。下面命令在原成功调用基础上整理了错误处理、凭据输入和输出最小化；整理后的完整脚本尚未在现场重新执行。命令中的地址、账号、日期均运行时输入，不将实际内网地址、真实人员账号、密码、token、报销单号、银行账户或真实附件 ID 写入公开 GitHub 仓库。现场管理员可在本机输入既有配置。严禁把整个 `$detail`、`$result`、附件清单或含 token 的 URL 写入日志或公开报告。

## 2. OA 管理员端实际配置顺序

1. 用系统管理员登录致远 A8 V9.0SP1。进入「信息集成配置 → REST用户管理」，点击新建。
2. 填写显示名称、专用 REST 登录名、随机强密码；启用账号，勾选 IP 校验，将实际调用方 IP 输入后点击「添加」，再保存。首次测试绑定办公电脑实际来源 IP；部署到商衡服务端后，应改为/增补经确认的服务器实际出口 IP，验证后撤除不再需要的测试 IP。不要关闭 IP 校验。
3. 选中专用 REST 用户，点击「授权」，勾选「表单流程服务」；后续测试附件时增授「文档中心服务」。通过「查看资源」确认两项授权。未验证更细粒度的分组授权能力，不全选其他服务。
4. 本次无需配置「三方互信访问授权」，也不需要修改 OA 数据库、JAR 或重启 OA。只使用实测 `flow/data`，未使用 `form/getformdata`。
5. 进入 CAP4「应用定制平台」，打开对应费用报销审批单的流程模板设置，进入「流程信息设置 → 基础设置」，找到「模板编号」。现场原为空，填写 `BX_FY_CARBON` 后经用户确认保存生效；字段要求为 20 位以内字母、数字或下划线。确认编号唯一且只改这一项；此操作是 OA 管理配置变更，不属于商衡运行时的只读操作。实测新编号可以查询保存之前的已结束历史流程。
6. 第二公司仅模板、归属不同；实际编号由管理员设置或录入商衡，不把 `BX_FY_PETRO` 当成已验证的现存编号。所有连接、登录名、凭据、绑定人员、模板、字段映射及同步参数都由后台配置，不硬编码。
7. 准备一个确有权查看样本报销单与电子发票附件的 OA 人员登录名。它不是 REST 登录名；本次接口绑定只需传 `loginName`，未使用普通 OA 人员密码。人员权限和接口账号权限均需受控，不能借绑定人员扩大数据访问范围。

## 接口速查（五条真实成功路径）

基础地址包含 `/seeyon`，现场使用 HTTP 与 8088 端口；正式环境地址、端口、协议和账号由管理员在商衡服务器设置中录入。以下所有路径区分大小写。

| 顺序 | 方法 | 相对基础地址的接口 | 验证结果 |
|---|---|---|---|
| 1、5 | POST | `/rest/token` | 普通认证成功；附 `loginName` 绑定人员成功 |
| 2 | GET | `/rest/flow/FromFinish/{templateCode}/{start}/{end}?token=...` | 返回已结束历史流程 ID 数组 |
| 3 | GET | `/rest/flow/data/{flowId}?exportType=0&exportFormat=json&token=...` | 返回 CAP4 表单字段 |
| 4 | GET | `/rest/coll/attachments/{flowId}/0?token=...` | 两个路径参数，返回实际附件列表 |
| 6 | GET | `/rest/attachment/file/{fileId}?fileName=invoice.pdf&token=...` | 使用绑定人员 Token，用户确认下载成功 |

六个操作步骤中认证调用两次，所以是五条不同接口。`/rest/coll/attachments/{flowId}/0/0` 是曾失败的路径，禁止把它当作已验证接口。附件下载仅验证了 query token 形式，没有验证 Authorization 请求头替代方案。

## 3. PowerShell 分步复现（Windows PowerShell 5.1 兼容）

在同一个 PowerShell 窗口逐段运行。仅使用经管理员授权的样本数据；避免截图显示密码、token、人员会话及财务字段。正式使用 HTTPS；若现场只有 HTTP，先经负责人确认内网传输风险。以下所有业务接口都是 GET，POST 仅用于获取认证 token。

**第 1 步：输入配置、验证网络与普通 REST 认证。**

```powershell
$baseUrl = (Read-Host 'OA完整基础地址（含协议、端口和/seeyon）').TrimEnd('/')
$restUser = Read-Host 'REST接口登录名'
$cred = Get-Credential -UserName $restUser -Message '输入REST接口密码'
$u = [Uri]$baseUrl
Test-NetConnection -ComputerName $u.Host -Port $u.Port
$body = @{userName=$cred.UserName; password=$cred.GetNetworkCredential().Password} | ConvertTo-Json
$result = $null
$result = Invoke-RestMethod -Uri "$baseUrl/rest/token" -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 15 -ErrorAction Stop
if (!$result.id -or [string]$result.id -eq '-1' -or $result.success -eq $false) { throw 'REST认证失败' }
$token = [Uri]::EscapeDataString([string]$result.id)
'REST认证成功（不显示token）'
```

现场经历：默认 80 端口无法连接，改为真实 8088 端口后进入认证；401 的一个实际原因是测试命令登录名与管理员创建的 REST 登录名不一致。使用真实账号后认证成功，普通 token 的 `bindingUser` 为空，这是预期现象，不等于认证失败。

**第 2 步：读取已结束的历史报销流程 ID。**

```powershell
$template = [Uri]::EscapeDataString((Read-Host '报销模板编号'))
$start = Read-Host '开始日期（YYYY-MM-DD）'
$end = Read-Host '结束日期（YYYY-MM-DD）'
$flows = $null
$flows = Invoke-RestMethod -Uri "$baseUrl/rest/flow/FromFinish/$template/$start/${end}?token=$token" -Method Get -TimeoutSec 30 -ErrorAction Stop
if ($flows.success -eq $false) { throw '历史流程接口业务拒绝' }
if (@($flows).Count -eq 0 -or $null -eq $flows) { throw '没有样本流程，检查日期、模板及授权' }
$flowId = [string](@($flows)[0])
if ($flowId -notmatch '^-?[0-9]+$') { throw '历史流程返回结构与实测格式不同，先核对响应' }
'已获取历史流程样本'
```

实测使用 `BX_FY_CARBON`，日期 2026-11-01 至 2026-12-08，成功得到多个历史流程 ID（包括负数长整数）。接口名大小写 `FromFinish` 按实测保持。空列表本身不代表认证失败；应核对日期范围和访问权限。生产 Python 端保留长整数精度，发送给前端时序列化为字符串。

**第 3 步：读取 CAP4 表单正文。**

```powershell
$detail = $null
$detail = Invoke-RestMethod -Uri "$baseUrl/rest/flow/data/${flowId}?exportType=0&exportFormat=json&token=$token" -Method Get -TimeoutSec 30 -ErrorAction Stop
if ($detail.success -eq $false -or !$detail.formContent) { throw '表单正文读取失败或结构不符' }
$values = @($detail.formContent.values)
$values | Select-Object displayName | Format-Table -AutoSize
$refs = @($values | Where-Object { $_.displayName -eq '电子发票附件' })
if ($refs.Count -ne 1 -or !$refs[0].value) { throw '样本电子发票附件字段缺失、为空或不唯一' }
$attachmentRef = [string]$refs[0].value
'已读取表单字段及附件关联ID（不输出敏感值）'
```

现场确认：`formContent.values` 为字段集合，元素含 `displayName`、`value`、`displayValue`；主表名曾返回 `formmain_3720`。字段有申报编号、申报单位、经办人、申报日期、附单据数、报销费用合计、电子发票附件、支付情况、支付时间等。真实样本的 `支付情况.value` 为“已支付”，`支付时间.value` 有日期值；样本中 `displayValue` 可为 null，不得只读取该字段；不能把整单金额当成单张发票金额。实际返回还含银行信息，不保存、不输出。正文的公共 `attachmentList` 为空，但是电子发票附件控件有值，因此不能以公共附件数组为空为由认定无发票。样本结构之外的响应需适配，不猜测 ID。

**第 4 步：获取附件列表，并精确匹配电子发票控件。**

```powershell
$attachments = $null
$attachments = Invoke-RestMethod -Uri "$baseUrl/rest/coll/attachments/${flowId}/0?token=$token" -Method Get -TimeoutSec 30 -ErrorAction Stop
if ($attachments.success -eq $false) { throw '附件列表业务拒绝；检查资源授权及路径' }
$matches = @($attachments | Where-Object { [string]$_.subReference -eq $attachmentRef })
if ($matches.Count -eq 0) { throw '无匹配电子发票附件；不能判定为无发票' }
$sample = $matches | Where-Object { $_.extension -eq 'pdf' } | Select-Object -First 1
if (!$sample -or !$sample.fileUrl) { throw '请选择具有PDF附件的授权样本' }
$fileId = [string]$sample.fileUrl
'电子发票附件已匹配'
```

这里最重要的现场踩坑：曾按照官方路径说明调用 `/coll/attachments/{flowId}/0/0`，返回业务错误 `2248`，提示 REST 用户无权限访问该路径。增授文档中心后仍使用三参数路径，错误仍存在。重新获取 token，并改为 `/coll/attachments/{flowId}/0` 两个路径参数，成功返回附件列表。不能单凭这次现象断定究竟是路由还是授权匹配规则导致三参数失败；正式实现使用成功路径及已验证授权组合。返回附件的 `reference` 是流程关联，`subReference` 与表单电子发票附件 `value` 一致，`fileUrl` 才是实际下载 ID。字段 `filename`、`extension`、`size`、`category` 可用作辅助；现场类别为 66，但不得据此硬编码筛选。一个控件可能关联多文件，生产处理全部匹配项，而非仅第一张 PDF。

**第 5 步：获取绑定 OA 人员的 token。**

```powershell
$oaUser = Read-Host '有权查看该报销单的OA人员登录名'
$boundBody = @{userName=$cred.UserName; password=$cred.GetNetworkCredential().Password; loginName=$oaUser} | ConvertTo-Json
$result = $null
$result = Invoke-RestMethod -Uri "$baseUrl/rest/token" -Method Post -ContentType 'application/json' -Body $boundBody -TimeoutSec 15 -ErrorAction Stop
if (!$result.id -or [string]$result.id -eq '-1' -or !$result.bindingUser -or $result.success -eq $false) { throw 'OA人员绑定认证失败' }
$token = [Uri]::EscapeDataString([string]$result.id)
'OA人员身份绑定成功（不显示会话和token）'
```

实际成功返回 `bindingUser` 对象和人员会话信息。下载必须验证绑定身份的可见权限。生产服务端可以评估使用绑定 token 完成全部读取，但本次已确认绑定身份下载成功，不等同于已验证绑定 token 在所有端点上的行为；按服务端复验结果选用同一绑定会话或分别管理普通/绑定会话，不扩大授权。

**第 6 步：下载原始 PDF 发票并校验。**

```powershell
# 临时文件只用于授权测试，不使用真实票名作为本地测试文件名。
$fileName = [Uri]::EscapeDataString('invoice.pdf')
$outFile = Join-Path $env:TEMP ('OA_invoice_test_' + [Guid]::NewGuid().ToString('N') + '.pdf')
Invoke-WebRequest -Uri "$baseUrl/rest/attachment/file/${fileId}?fileName=$fileName&token=$token" -OutFile $outFile -UseBasicParsing -TimeoutSec 60 -ErrorAction Stop
$download = Get-Item -LiteralPath $outFile
if ($sample.size -and $download.Length -ne [long]$sample.size) { throw '下载长度与附件元数据不符' }
$stream = [IO.File]::OpenRead($outFile)
try { $head = New-Object byte[] 5; $read = $stream.Read($head,0,5) } finally { $stream.Dispose() }
if ($read -ne 5 -or [Text.Encoding]::ASCII.GetString($head) -ne '%PDF-') { throw '文件不是PDF，可能返回了错误页面' }
$download | Select-Object Name,Length
Start-Process -FilePath $outFile
# 人工核实确为所选报销单的电子发票；关闭阅读器后再删除临时文件：
# Remove-Item -LiteralPath $outFile
```

现场成功：使用绑定人员 token、URL query `fileName=invoice.pdf&token=...` 下载，用户确认发票下载成功。附件列表中记录的样本长度为 147594 字节；未另行记录现场下载长度比对或 SHA-256 回执，因此不能声称已完成这些校验。此长度仅为当次样本，不作产品常量。生产实现使用实际附件格式、元数据、大小限制及加密暂存；token 只在服务端使用，不能进入访问日志、客户端或审计详情。清理测试临时文件及会话；发生失败时也清理残留凭据与临时下载。

## 4. 实测链路的最小脱敏数据示意（不是原响应全文）

```json
{
  "formContent": {
    "values": [
      {"displayName": "申报编号", "value": "TEST-BX-001"},
      {"displayName": "电子发票附件", "value": "100000000000000001"},
      {"displayName": "支付情况", "value": "已支付", "displayValue": null},
      {"displayName": "支付时间", "value": "2026-11-19", "displayValue": null}
    ]
  },
  "attachmentList": []
}
```

```json
[
  {
    "reference": "-100000000000000002",
    "subReference": "100000000000000001",
    "fileUrl": "-100000000000000003",
    "filename": "虚构发票.pdf",
    "extension": "pdf",
    "size": 147594,
    "category": 66
  }
]
```

ID 全部为虚构示例且用字符串表达，真实接口可能以 JSON 数字返回；不得经 JavaScript Number 再转字符串。实际支付字段可能以 `value` 或 `displayValue` 表达，按样本配置验证。OA 登记已支付不是银行付款流水的独立验证。字段显示名仅为默认映射，用户允许管理员调整。

## 5. 现场故障与排查顺序

| 现象 | 本次观察或处理 |
|---|---|
| 无法连接远程服务器 | 真实端口为 8088，错误使用默认 80；先验证实际地址及 TCP 连接 |
| `/token` 返回 401 | 实际 REST 登录名与命令不一致，修正后成功；仍失败再核查密码、启用、来源 IP、OA 日志 |
| 认证成功但 `bindingUser` 为空 | 普通 token 预期；下载阶段另用经授权 OA 人员 `loginName` 绑定 |
| 模板编号找不到 | 表单由 CAP4 应用定制平台制作，在流程模板的基础设置中配置，而非传统表单应用绑定入口 |
| 新模板编号是否覆盖旧历史 | 本次查询成功，能够读取设置编号之前的历史流程 |
| 正文 `attachmentList` 为空 | 实际发票在表单电子发票附件控件中，读取 `value` 再与附件 `subReference` 匹配 |
| 附件列表返回 2248 | 核查两项授权，重新获取 token，使用已实测成功的两路径参数接口；不再盲目增加权限 |
| PowerShell 报错后仍显示旧变量 | 每次请求前设 `$null`，使用 `-ErrorAction Stop`，检查响应业务错误，不把历史输出当成成功 |
| 文件下载返回异常 | 检查绑定人员、文件 ID、token 是否有效、真实格式、响应长度及文件头 |

## 6. 服务端迁移复验与最小交付要求

- 商衡服务器管理员录入现场真实 OA 地址、专用 REST 账号、密码、授权绑定人员及两个模板实际编号；服务端加密存凭据，不下发给桌面端。部署人员确认路由、防火墙、实际出口 IP 与 OA IP 授权一致，禁止为调试全开权限。OA 只读适配器只允许主规范第五章及本手册已验证的五个接口，不实现发起流程、上传 OA 附件、审批、提交拦截或 OA 数据库写入。
- 在服务端使用授权的一张碳材料历史报销单，按认证→历史列表→正文→附件列表→绑定人员认证→PDF 下载顺序复验；记录各步骤成功、计数及错误类别，不记录真实财务字段。第二模板按负责人已确认的相同结构配置，不要求再重复人工接口测试；上线诊断须能检测错误模板或权限。
- 在样本中确认附件解析得到发票唯一身份并关联 OA 报销单号、支付状态、支付日期；按主规范第五章规则形成统一历史索引。验证一次已结束未支付记录的后续支付变化、历史同步失败与补扫。审批中流程读取没有实测，不承诺该覆盖范围。
- 实测脚本只是排查及复验参考，不作为生产同步引擎；生产实现复用既有任务队列、加密、安全审计及权限机制。接口业务返回的 HTTP 状态与 JSON 内 `code/success/message` 都要校验。

## 7. 开发交接：接口数据和未验证边界

### 7.1 读取链路的数据关系

```text
模板编号 + 日期范围
    → FromFinish 返回流程 ID（可为负的 64 位长整数）
    → flow/data 返回 formContent.values
    → 电子发票附件.value（附件控件关联 ID）
    → coll/attachments/{flowId}/0
    → 精确匹配 subReference，保留所有符合项
    → fileUrl（实际下载文件 ID）
    → attachment/file/{fileId}（绑定人员 Token）
    → 本地确定性发票识别 / OCR → 企业统一身份库
```

- `attachment.id` 是附件记录标识，不得与 `fileUrl` 混淆。`reference` 可用于核对流程归属；`subReference` 用于确定电子发票控件。样本中有不属于电子发票控件的 PNG，不能将整份附件列表全部视为发票。一个报销单可以有多个附件；一个 PDF 也可能有多张发票。
- 原表单字段对象的常见结构包括 `displayName`、`value`、`displayValue`、`typeName`、`version`。正文还可能有 `flowTitle`、`CreatePersonId`、`formContent.definitions`、`formContent.formId`、`formContent.formName`、`formContent.subordinateForms` 等；未实测子表内容，不依据这些字段猜测审批状态或附件归属。
- 所有 OA 标识保留原始十进制字符串，包括负号；Python 整数读取后再转字符串，JSON 输出不得让 JavaScript Number 损失精度。`formId`、模板内部 ID、附件类别、具体数据库字段不得硬编码。金额使用 Decimal；不把报销合计当成单张发票金额。
- 流程结束不代表支付成功或审批通过。“已支付”来自 OA 支付登记字段，未确认支付与未知状态分开；已结束流程的后续支付变更需要主动复查。两个公司共用查重域，公司是来源属性而非发票身份的一部分；证据展示受授权约束。

### 7.2 本次未验证的事项

| 事项 | 处理要求 |
|---|---|
| 第二公司模板 | 用户确认字段结构一致，不再重复人工接口验证；实际编号、公司及映射运行时配置 |
| 商衡服务器出口 | 办公电脑成功不代表服务器网络成功；配置实际出口 IP 后复验一个样本 |
| Token 过期时长及刷新规则 | 未实测固定时长；按接口真实返回区分过期和授权拒绝，有限重认证，禁止无限循环 |
| FromFinish 日期边界、分页及大批量限制 | 按实际响应核实；采用重叠分窗、幂等去重、失败不推进覆盖 |
| 支付变更与已结束流程更新 | 读取字段成功，但未验证后补支付数据的发现时效；上线前复验历史复查机制 |
| 审批中、撤回、删除等状态 | 无实测接口，不承诺覆盖；未知时提示覆盖不足 |
| HTTPS 与最小权限 | 现场实测为内网 HTTP、两组授权；HTTPS 信任链和更细粒度权限需现场验证 |
| 整理后的脚本 | 从已成功的单步调用整理，未再次在生产 OA 执行完整脚本；不要声称已复验 |

### 7.3 配置和保密交接

商衡后台须提供可配置的 OA 地址、协议、端口、REST 登录名、密码、绑定人员、模板编号、公司归属、表单字段映射、支付状态判定、同步日期范围、间隔、并发、超时及重试参数。密码加密保存，不向客户端回传。用户曾在调试过程中展示认证信息；如该凭据仍有效，正式部署前更换已暴露的 REST 密码，并按 OA 支持的机制撤销旧会话或确认过期。真实内网地址、登录名、密码、Token、票面信息、报销人及银行信息不得写入公开仓库；由管理员在实际环境输入。测试命令若抛出异常，不直接复制完整 URL/异常堆栈到公开报告；只记脱敏错误类别。

### 7.4 建议的现场回执

| 核查项 | 办公电脑历史结果 | 商衡服务器复验结果 |
|---|---|---|
| 网络与 REST 登录 | 成功（8088） | 待复验 |
| 历史流程列表及表单正文 | 成功 | 待复验 |
| 两参数附件列表及关联匹配 | 成功 | 待复验 |
| 绑定人员及 PDF 下载 | 成功（用户确认） | 待复验 |
| 解析后建立发票身份索引 | 尚未开发 | 待实施 |
| 同步覆盖、支付复查及风险预警 | 尚未开发 | 待实施 |

回执记录日期、适配器版本、测试步骤、成功/失败、计数和脱敏错误；不记录实际发票内容或登录凭据。正式 OA 对接以实测成功路径为依据，以服务端复验为上线停点，不再增加不必要的 OA 业务写权限。

<#
.SYNOPSIS
    商衡 SI 远程协助受管 CrossDesk 原生组件离线装配校验脚本（SI-02B）。
.DESCRIPTION
    本脚本不访问互联网、不自动克隆 GitHub 仓库。
    待用户授权联网并在隔离构建机完成 CrossDesk@545db6a8 与 MiniRTC@6b7ea04c 的受控裁剪编译后，
    通过本脚本将编译产物复制至 desktop/assist/runtime/，回填 SHA-256 并运行 validator.py 校验。
.EXAMPLE
    .\desktop\assist\upstream\build-offline.ps1 -ArtifactsDir D:\offline-build\crossdesk-out
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ArtifactsDir,

    [switch]$UpdateManifest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$AssistRoot = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $AssistRoot "runtime"
$ManifestPath = Join-Path $AssistRoot "manifest.json"
$ValidatorPath = Join-Path $AssistRoot "validator.py"

if (-not (Test-Path $ArtifactsDir)) {
    throw "离线编译产物目录不存在：$ArtifactsDir"
}

$RequiredFiles = @(
    "shangheng-assist-agent.exe"
)

foreach ($file in $RequiredFiles) {
    $src = Join-Path $ArtifactsDir $file
    if (-not (Test-Path $src)) {
        throw "缺少必需的离线编译产物：$src（请先按 desktop/assist/upstream/PATCHES.md 在隔离构建机完成编译）"
    }
}

# 先验证真实产物。旧程序即使同名也不能覆盖运行目录或写入二期清单。
& "$AssistRoot\tests\agent-offline.ps1" -Agent (Join-Path $ArtifactsDir 'shangheng-assist-agent.exe')

New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null

$Hashes = @{}
foreach ($file in $RequiredFiles) {
    $src = Join-Path $ArtifactsDir $file
    $dst = Join-Path $RuntimeDir $file
    Copy-Item -Path $src -Destination $dst -Force
    $Hashes[$file] = (Get-FileHash -Path $dst -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "[OK] 已装配 $file (SHA-256: $($Hashes[$file]))"
}

if ($UpdateManifest) {
    $manifest = Get-Content -Path $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $manifest.build_status = "ready"
    $manifest.build_status_reason = "已完成隔离构建机离线编译并回填 SHA-256"
    foreach ($artifact in $manifest.artifacts) {
        if ($Hashes.ContainsKey($artifact.path)) {
            $artifact.sha256 = $Hashes[$artifact.path]
            $artifact.status = "ready"
        }
    }
    $manifest | ConvertTo-Json -Depth 10 | Set-Content -Path $ManifestPath -Encoding UTF8
    Write-Host "[OK] 已更新 $ManifestPath"
}

Write-Host "正在执行离线配置与产物校验..."
python $ValidatorPath --manifest $ManifestPath --runtime-dir $RuntimeDir --require-built
if ($LASTEXITCODE -ne 0) {
    throw "validator.py 校验未通过（退出码 $LASTEXITCODE）"
}
Write-Host "[OK] 原生组件装配与校验全部通过。"

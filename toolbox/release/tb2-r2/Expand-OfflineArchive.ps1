#Requires -Version 7.4
# 只校验和解出离线静态与配置。导入和切换由独立复核在隔离项目执行。
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $PackageRoot,
    [Parameter(Mandatory)][ValidateSet('v1', 'v2')][string] $Version,
    [Parameter(Mandatory)][string] $Destination
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $PackageRoot).Path
if (Test-Path -LiteralPath $Destination) { throw "目标已存在，请另选空目录名 $Destination" }

function Assert-FileDigest($Row, $Path) {
    if ((Get-Item -LiteralPath $Path -Force).Length -ne [long]$Row.bytes -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Row.sha256) {
        throw "文件与清单不一致 $Path"
    }
}

$archives = @(Import-Csv "$PSScriptRoot/archives.tsv" -Delimiter ([char]9) |
    Where-Object { $_.path.StartsWith("$Version/") })
if ($archives.Count -ne 3) { throw '归档清单条目数不符' }
foreach ($name in 'static', 'config', 'images') {
    $row = $archives | Where-Object path -CEQ "$Version/$name.tar"
    if (!$row) { throw "缺归档记录 $name" }
    Assert-FileDigest $row "$source/$Version/$name.tar"
}

# 归档与受信的版本清单完全相符后才能展开，禁止写入已有目录。
$dest = (New-Item -ItemType Directory -Path $Destination).FullName
foreach ($name in 'static', 'config') {
    tar -xf "$source/$Version/$name.tar" -C $dest
    if ($LASTEXITCODE -ne 0) { throw "无法展开 $name" }
}
$entries = @(Import-Csv "$PSScriptRoot/$Version-files.tsv" -Delimiter ([char]9))
$files = @(Get-ChildItem -LiteralPath $dest -Recurse -File -Force)
if ($files.Count -ne $entries.Count) { throw '文件总数与清单不符' }
$remaining = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
foreach ($f in $files) {
    $relative = [IO.Path]::GetRelativePath($dest, $f.FullName).Replace('\', '/')
    if (!$remaining.Add($relative)) { throw "重复文件 $relative" }
}
foreach ($row in $entries) {
    if (!$remaining.Remove($row.path)) { throw "缺少文件或重复记录 $($row.path)" }
    Assert-FileDigest $row (Join-Path $dest $row.path)
}

$index = tar -xOf "$source/$Version/images.tar" index.json
if ($LASTEXITCODE -ne 0) { throw '无法读取镜像索引' }
$manifests = ($index | ConvertFrom-Json).manifests
$images = @(Import-Csv "$dest/deploy/images.tsv" -Delimiter ([char]9))
if ($manifests.Count -ne $images.Count) { throw '镜像数量不符' }
foreach ($image in $images) {
    $match = @($manifests | Where-Object {
        $_.annotations.'io.containerd.image.name' -ceq "docker.io/$($image.archiveTag)" -and
        $_.digest -ceq $image.digest
    })
    if ($match.Count -ne 1) { throw "镜像索引与固定版本不一致 $($image.service)" }
}
"$Version 验证通过，归档 3，文件 $($entries.Count)，镜像 $($images.Count)，已解出到 $dest"

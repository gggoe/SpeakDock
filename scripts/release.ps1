#Requires -Version 5.1
<#
.SYNOPSIS
  SpeakDock 一键发版：bump 版本 → 冒烟测试 → CHANGELOG → commit/tag/push → npm publish → 校验。

.EXAMPLE
  .\scripts\release.ps1 0.5.1
  .\scripts\release.ps1 0.5.1 -Message "fix: 语音打断偶发失灵"
  .\scripts\release.ps1 0.5.1 -DryRun          # 只跑到"该提交的前一刻"，不上传不发布
  .\scripts\release.ps1 0.5.1 -SkipPublish     # 只发 GitHub，npm 稍后自己发

.NOTES
  需要：git 在 PATH 或 D:\tools\git\cmd、pnpm 在 PATH、npm 已登录（$HOME\.npmrc 有 _authToken）
  走代理时先设 $env:HTTPS_PROXY。
#>
param(
  [Parameter(Mandatory = $true)][string]$Version,
  [string]$Message = '',
  [switch]$DryRun,
  [switch]$SkipPublish,
  [switch]$SkipTest
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$mcpDir = Join-Path $root 'packages\speakdock-mcp'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Step($n, $text) { Write-Host "`n[$n] $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "    OK  $text" -ForegroundColor Green }
function Warn($text) { Write-Host "    !!  $text" -ForegroundColor Yellow }
function Die($text) { Write-Host "    XX  $text" -ForegroundColor Red; exit 1 }

if ($Version -notmatch '^\d+\.\d+\.\d+$') { Die "版本号格式应为 x.y.z，例如 0.5.1" }

# ── 0. 预检 ────────────────────────────────────────────────────────────────
Step '0/6' '预检'
Push-Location $root
try {
  $git = if (Get-Command git -ErrorAction SilentlyContinue) { 'git' } elseif (Test-Path 'D:\tools\git\cmd\git.exe') { 'D:\tools\git\cmd\git.exe' } else { Die 'git 找不到' }
  $branch = (& $git rev-parse --abbrev-ref HEAD 2>&1).Trim()
  if ($branch -ne 'main') { Warn "当前分支是 $branch（预期 main）" }
  $dirty = & $git status --porcelain
  if ($dirty) { Die "工作区不干净，先提交或 stash：`n$dirty" }
  Ok "分支 $branch，工作区干净"

  $cur = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()
  if ($cur -eq $Version) { Die "VERSION 已经是 $Version，请给一个新版本号" }
  Ok "当前版本 $cur -> 目标 $Version"

  if (-not $SkipPublish -and -not $DryRun) {
    $npmrc = Join-Path $HOME '.npmrc'
    if (-not (Test-Path $npmrc) -or -not (Select-String -Path $npmrc -Pattern '_authToken' -Quiet)) {
      Warn '本机没有 npm 凭据（.npmrc 里没有 _authToken）—— 发布那一步会失败'
      Warn '要么先 pnpm login / 写 token，要么加 -SkipPublish'
    } else { Ok 'npm 凭据在' }
  }
}
finally { Pop-Location }

if ($DryRun) { Write-Host "`n-DryRun：到此为止，没有改动任何文件。" -ForegroundColor Yellow; exit 0 }

# ── 1. bump 版本 ───────────────────────────────────────────────────────────
Step '1/6' '同步版本号'
& (Join-Path $PSScriptRoot 'bump-version.ps1') $Version
if ($LASTEXITCODE -ne 0) { Die 'bump-version.ps1 失败' }
Ok 'VERSION / package.json / mcp package / plugin.json 已同步'

# ── 2. 冒烟测试：打包安装后能不能真跑 ──────────────────────────────────────
if (-not $SkipTest) {
  Step '2/6' '打包冒烟测试（pack -> 安装 -> MCP 握手）'
  $tmp = Join-Path $env:TEMP ("speakdock-release-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
  Push-Location $mcpDir
  try {
    $packOut = & pnpm pack 2>&1
    $tgz = $packOut | Where-Object { $_ -match '\.tgz$' } | Select-Object -Last 1
    if (-not $tgz) { Die "pnpm pack 没有产出 tarball`n$packOut" }
    $tgz = $tgz.Trim()
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    Copy-Item (Join-Path $mcpDir $tgz) $tmp -Force
    Push-Location $tmp
    '{"name":"t","version":"1.0.0","private":true}' | Set-Content 'package.json' -Encoding UTF8
    & pnpm add "./$tgz" 2>&1 | Out-Null
    $bin = Join-Path $tmp 'node_modules\speakdock-mcp\bin\speakdock-mcp.mjs'
    if (-not (Test-Path $bin)) { Die '安装后找不到 bin' }
    $req = @(
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'
      '{"jsonrpc":"2.0","method":"notifications/initialized"}'
      '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
    ) -join "`n"
    $out = $req | & node $bin 2>&1
    $init = $out | Where-Object { $_ -match '"id":1' } | Select-Object -First 1
    $tools = $out | Where-Object { $_ -match '"id":2' } | Select-Object -First 1
    if (-not $tools) { Die "MCP 握手失败：`n$($out | Select-Object -First 5)" }
    $info = ($init | ConvertFrom-Json).result.serverInfo
    $count = (($tools | ConvertFrom-Json).result.tools | Measure-Object).Count
    if ($info.version -ne $Version) { Die "serverInfo 版本是 $($info.version)，应为 $Version" }
    if ($count -lt 8) { Die "工具只有 $count 个，应为 8" }
    Ok "serverInfo $($info.name)@$($info.version)，工具 $count 个"
    Pop-Location
  }
  finally {
    if ((Get-Location).Path -eq $tmp) { Pop-Location }
    Pop-Location
    Remove-Item (Join-Path $mcpDir $tgz) -Force -ErrorAction SilentlyContinue
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
  }
}
else { Step '2/6' '冒烟测试已跳过（-SkipTest）' }

# ── 3. CHANGELOG ───────────────────────────────────────────────────────────
Step '3/6' '写 CHANGELOG'
$clPath = Join-Path $root 'CHANGELOG.md'
if (Test-Path $clPath) {
  $cl = [System.IO.File]::ReadAllText($clPath, [System.Text.Encoding]::UTF8)
  if ($cl -match "(?m)^##\s+\[?$([regex]::Escape($Version))\]?") {
    Warn "CHANGELOG 里已经有 $Version，不重复写"
  } else {
    $date = Get-Date -Format 'yyyy-MM-dd'
    $entry = "## $Version - $date`n`n" + $(if ($Message) { "- $Message`n`n" } else { "- （补充说明）`n`n" })
    $marker = '## '
    $idx = $cl.IndexOf($marker)
    if ($idx -ge 0) { $cl = $cl.Substring(0, $idx) + $entry + $cl.Substring($idx) }
    else { $cl = "# Changelog`n`n" + $entry + $cl }
    [System.IO.File]::WriteAllText($clPath, $cl, $utf8NoBom)
    Ok "已写入 $Version 条目（请检查措辞）"
  }
} else { Warn '没有 CHANGELOG.md，跳过' }

# ── 4. 提交 + 打 tag + 推送 ────────────────────────────────────────────────
Step '4/6' '提交并推送 GitHub'
Push-Location $root
try {
  & $git add -A
  $msg = if ($Message) { "release: v$Version — $Message" } else { "release: v$Version" }
  & $git commit -m $msg | Out-Null
  & $git tag -f "v$Version" | Out-Null
  & $git push origin main | Out-Null
  & $git push origin "v$Version" --force | Out-Null
  if ($LASTEXITCODE -ne 0) { Die '推送失败' }
  Ok "已推 main 与 tag v$Version"
}
finally { Pop-Location }

# ── 5. npm publish ─────────────────────────────────────────────────────────
if ($SkipPublish) { Step '5/6' 'npm publish 已跳过（-SkipPublish）' }
else {
  Step '5/6' 'npm publish'
  Push-Location $mcpDir
  try {
    $pub = & pnpm publish --access public --no-git-checks 2>&1
    $pub | ForEach-Object { "    $_" }
    if ($LASTEXITCODE -ne 0) { Die 'publish 失败（多半是没登录 / 版本已存在 / 网络）' }
    Ok "已发布 speakdock-mcp@$Version"
  }
  finally { Pop-Location }

  # ── 6. 校验 registry ─────────────────────────────────────────────────────
  Step '6/6' '校验 registry'
  Start-Sleep -Seconds 3
  try {
    $r = Invoke-WebRequest "https://registry.npmjs.org/speakdock-mcp" -UseBasicParsing -TimeoutSec 20
    $latest = ($r.Content | ConvertFrom-Json).'dist-tags'.latest
    if ($latest -eq $Version) { Ok "registry latest = $latest" }
    else { Warn "registry latest 还是 $latest（CDN 可能延迟，几分钟后再查）" }
  }
  catch { Warn "registry 查询失败：$($_.Exception.Message)" }
}

Write-Host "`n完成。用户侧更新方式：" -ForegroundColor Cyan
Write-Host "  DSH 插件用户：dsh plugin add github:gggoe/SpeakDock  然后重启网关"
Write-Host "  源码用户：     gateway\scripts\update.ps1"
Write-Host "  npm 包：       npx -y speakdock-mcp@latest 会自动取新版（patch 已带 @latest）"

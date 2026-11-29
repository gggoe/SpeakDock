<#
.SYNOPSIS
  One-click updater for SpeakDock (pulls latest code, updates Python deps, preserves user config.yml & data, restarts gateway).
#>
param(
  [string]$PipIndex = ""
)

$ErrorActionPreference = "Stop"
$gwDir = Split-Path -Parent $PSScriptRoot
$repoDir = Split-Path -Parent $gwDir

Write-Host "[1/4] Checking for SpeakDock updates..."
Set-Location $repoDir
& git pull --ff-only

$ver = if (Test-Path "$repoDir\VERSION") { (Get-Content "$repoDir\VERSION" -Raw).Trim() } else { "unknown" }
Write-Host "[2/4] Updating Python dependencies for v$ver..."
$venvPy = Join-Path $gwDir ".venv\Scripts\python.exe"
$py = if (Test-Path $venvPy) { $venvPy } elseif ($env:SENSE_PYTHON -and (Test-Path $env:SENSE_PYTHON)) { $env:SENSE_PYTHON } else { "python" }
$pipArgs = @("-m", "pip", "install", "-q", "-r", (Join-Path $gwDir "requirements.txt"))
if ($PipIndex) { $pipArgs += @("-i", $PipIndex) }
& $py @pipArgs

Write-Host "[3/4] Note: user config.yml, volc_voices.json, and chat.jsonl are preserved untouched."
Write-Host "[4/4] Restarting SpeakDock Gateway..."
& "$PSScriptRoot\restart-gateway.ps1"

Write-Host ""
Write-Host "SpeakDock updated to v$ver!"
Write-Host "  - If you use DSH plugin, also run: dsh plugin add github:gggoe/SpeakDock"

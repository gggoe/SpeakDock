<#
.SYNOPSIS
  One-click setup for live-voice-mcp on Windows (Python venv + dependencies + Desktop shortcuts).
#>
param(
  [string]$PythonExe = "python",
  [string]$PipIndex = ""
)

$ErrorActionPreference = "Stop"
$gwDir = Split-Path -Parent $PSScriptRoot
$venvDir = Join-Path $gwDir ".venv"

Write-Host "[1/3] Creating virtual environment at $venvDir ..."
& $PythonExe -m venv $venvDir
$venvPy = Join-Path $venvDir "Scripts\python.exe"

Write-Host "[2/3] Installing Python dependencies ..."
$pipArgs = @("-m", "pip", "install", "-r", (Join-Path $gwDir "requirements.txt"))
if ($PipIndex) { $pipArgs += @("-i", $PipIndex) }
& $venvPy @pipArgs

Write-Host "[3/3] Creating Desktop shortcuts ..."
$desktop = [Environment]::GetFolderPath("Desktop")
$ws = New-Object -ComObject WScript.Shell

$lnkOpen = $ws.CreateShortcut((Join-Path $desktop "打开陪看浮窗.lnk"))
$lnkOpen.TargetPath = "powershell.exe"
$lnkOpen.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSScriptRoot\open-window.ps1`""
$lnkOpen.WorkingDirectory = $gwDir
$lnkOpen.Save()

$lnkRestart = $ws.CreateShortcut((Join-Path $desktop "重启感官网关.lnk"))
$lnkRestart.TargetPath = "powershell.exe"
$lnkRestart.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSScriptRoot\restart-gateway.ps1`""
$lnkRestart.WorkingDirectory = $gwDir
$lnkRestart.Save()

Write-Host ""
Write-Host "Setup complete!"
Write-Host "  - Put sherpa-onnx Paraformer + Silero VAD models into: $gwDir\asr-models (or set SENSE_ASR_MODELS)"
Write-Host "  - Double-click Desktop shortcut '打开陪看浮窗' to start."

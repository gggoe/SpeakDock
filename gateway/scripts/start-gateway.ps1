param(
  [int]$Port = 8780,
  [switch]$Force
)

$ErrorActionPreference = "Stop"
$gwDir = Split-Path -Parent $PSScriptRoot
$python = if ($env:SENSE_PYTHON -and (Test-Path $env:SENSE_PYTHON)) {
  $env:SENSE_PYTHON
} elseif (Test-Path "$gwDir\.venv\Scripts\pythonw.exe") {
  "$gwDir\.venv\Scripts\pythonw.exe"
} else {
  "pythonw.exe"
}

function Stop-StaleGateways([int]$KeepPid = 0) {
  try {
    $procs = Get-CimInstance Win32_Process | Where-Object {
      $_.CommandLine -and $_.CommandLine -match 'gateway\.py' -and $_.ProcessId -ne $KeepPid
    }
    foreach ($p in $procs) {
      cmd /c "taskkill /PID $($p.ProcessId) /T /F >nul 2>&1"
    }
    if ($procs) { Start-Sleep -Milliseconds 300 }
  } catch {}
}

if (-not $Force) {
  try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
    if ($h.ok) {
      Stop-StaleGateways -KeepPid ([int]$h.pid)
      Write-Output "Live Voice Gateway already running on 127.0.0.1:$Port (pid=$($h.pid))"
      exit 0
    }
  } catch {}
}

# 启动前先清理所有旧的 gateway.py 进程，保证永远只有单实例运行
Stop-StaleGateways -KeepPid 0

$env:SENSE_GATEWAY_PORT = "$Port"
Start-Process -FilePath $python -ArgumentList "`"$gwDir\gateway.py`"" -WorkingDirectory $gwDir -WindowStyle Hidden

for ($i = 0; $i -lt 24; $i++) {
  Start-Sleep -Milliseconds 250
  try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
    if ($h.ok) {
      Write-Output "Live Voice Gateway started on 127.0.0.1:$Port (pid=$($h.pid))"
      exit 0
    }
  } catch {}
}

throw "Live Voice Gateway failed to start within 6s. Check $gwDir\gateway.log"

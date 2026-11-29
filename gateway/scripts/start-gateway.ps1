param(
  [int]$Port = 8780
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

try {
  $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
  if ($h.ok) {
    Write-Output "Live Voice Gateway already running on 127.0.0.1:$Port (pid=$($h.pid))"
    exit 0
  }
} catch {}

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

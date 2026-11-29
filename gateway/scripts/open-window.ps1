param(
  [int]$Port = 8780
)

try {
  $null = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2
} catch {
  & "$PSScriptRoot\start-gateway.ps1" -Port $Port | Out-Null
}

try {
  $null = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/window/open" -ContentType "application/json" -Body '{"width":400,"height":720,"topmost":true,"opacity":0.92}' -TimeoutSec 5
} catch {}

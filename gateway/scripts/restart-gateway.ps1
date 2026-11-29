param(
  [int]$Port = 8780
)

& "$PSScriptRoot\stop-gateway.ps1" -Port $Port
Start-Sleep -Milliseconds 300
& "$PSScriptRoot\start-gateway.ps1" -Port $Port

try {
  $null = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/mic/start" -ContentType "application/json" -Body '{}' -TimeoutSec 20
} catch {}

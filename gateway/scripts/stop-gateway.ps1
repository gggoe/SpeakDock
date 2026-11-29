param(
  [int]$Port = 8780
)

try {
  $null = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/shutdown" -ContentType "application/json" -Body '{}' -TimeoutSec 2
} catch {}

Start-Sleep -Milliseconds 400
$procs = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -like '*gateway.py*' }
foreach ($p in $procs) {
  & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null
}
Write-Output "Live Voice Gateway stopped."

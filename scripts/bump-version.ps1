<#
.SYNOPSIS
  Bump SpeakDock version consistently across all manifests and sync speakdock-mcp bin.
.EXAMPLE
  .\scripts\bump-version.ps1 0.5.1
#>
param(
  [Parameter(Mandatory = $true)]
  [ValidatePattern('^\d+\.\d+\.\d+(-[A-Za-z0-9.]+)?$')]
  [string]$Version
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)

# 1. VERSION file
[System.IO.File]::WriteAllText("$root\VERSION", "$Version`n", $utf8NoBom)

# 2. JSON manifests
$jsonFiles = @(
  "$root\package.json",
  "$root\packages\speakdock-mcp\package.json",
  "$root\plugins\antigravity\plugin.json",
  "$root\plugins\antigravity\server\package.json"
)
foreach ($f in $jsonFiles) {
  if (Test-Path $f) {
    $raw = [System.IO.File]::ReadAllText($f, [System.Text.Encoding]::UTF8)
    $updated = [regex]::Replace($raw, '"version"\s*:\s*"[^"]+"', "`"version`": `"$Version`"", 1)
    [System.IO.File]::WriteAllText($f, $updated, $utf8NoBom)
    Write-Host "Updated $f -> $Version"
  }
}

# 3. Sync plugins/dsh/mcp-sense.js -> packages/speakdock-mcp/bin/speakdock-mcp.mjs
$mcpSrc = [System.IO.File]::ReadAllText("$root\plugins\dsh\mcp-sense.js", [System.Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
if (-not $mcpSrc.StartsWith("#!/usr/bin/env node")) { $mcpSrc = "#!/usr/bin/env node`n" + $mcpSrc }
[System.IO.File]::WriteAllText("$root\packages\speakdock-mcp\bin\speakdock-mcp.mjs", $mcpSrc, $utf8NoBom)
Write-Host "Synced packages/speakdock-mcp/bin/speakdock-mcp.mjs"

Write-Host ""
Write-Host "Version bumped to v$Version! Next steps:"
Write-Host "  1. Update CHANGELOG.md"
Write-Host "  2. git add -A && git commit -m `"release: v$Version`" && git tag v$Version && git push origin main --tags"
Write-Host "  3. cd packages/speakdock-mcp && npm publish --access public"

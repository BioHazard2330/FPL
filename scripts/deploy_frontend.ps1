param([switch]$NoBuild)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$front = Join-Path $root 'frontend'
$dist = Join-Path $front 'dist'
$assets = Join-Path $root 'data\assets'

if (-not $NoBuild) {
    Push-Location $front
    try { npm run build; if ($LASTEXITCODE -ne 0) { throw "build failed" } } finally { Pop-Location }
}

New-Item -ItemType Directory -Force $assets | Out-Null
Copy-Item (Join-Path $dist 'assets\*') $assets -Force
Copy-Item (Join-Path $dist 'index.html') (Join-Path $root 'data\index.html') -Force

# Hashed bundles from older builds pile up (2,113 files, 99MB by 2026-12-02). Keep this build's files, and older ones
# for a day so a tab opened before the deploy can still load its lazy chunks.
$current = @{}
Get-ChildItem (Join-Path $dist 'assets') | ForEach-Object { $current[$_.Name] = $true }
$cutoff = (Get-Date).AddDays(-1)
$removed = 0
Get-ChildItem $assets -File | Where-Object { -not $current.ContainsKey($_.Name) -and $_.LastWriteTime -lt $cutoff } | ForEach-Object {
    Remove-Item $_.FullName -Force; $removed++
}
Write-Output "deployed $($current.Count) assets, removed $removed stale"

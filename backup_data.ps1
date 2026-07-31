# backup_data.ps1 - snapshot the LIVE, hard-to-recreate data to a timestamped folder.
# Backs up: data/ (error DB, feedback, prompts, Part-YA, mc lists, error Excel,
# breakdown SQLite, SQL mirror, .secret_key), config.json, and Documents/catalog.json.
# Does NOT back up db_local/ (ChromaDB - rebuildable) or Documents/**/*.pdf (large - back up
# those separately/less often). Keeps the newest $Keep snapshots, prunes the rest.
#
# Run manually:   powershell -ExecutionPolicy Bypass -File backup_data.ps1
# Schedule daily: point Task Scheduler at backup_data.bat (see DEPLOY.md).

param(
    [int]$Keep = 14,                       # how many snapshots to retain
    [string]$Dest = "$PSScriptRoot\backups"
)

$ErrorActionPreference = "Stop"
$root  = $PSScriptRoot
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$out   = Join-Path $Dest "data_$stamp"
New-Item -ItemType Directory -Force -Path $out | Out-Null

# 1) data/ - the small, hand-edited, hard-to-recreate state. EXCLUDE the large
#    regenerable caches: mirror/ (re-sync from SQL via sync_sources.py) and
#    breakdown* (derived from the mirror). Keeps a snapshot ~10 MB instead of ~400 MB.
if (Test-Path "$root\data") {
    New-Item -ItemType Directory -Force -Path "$out\data" | Out-Null
    Get-ChildItem "$root\data" -Force | Where-Object {
        $_.Name -ne 'mirror' -and $_.Name -notlike 'breakdown*' -and $_.Name -notlike '*.testcopy'
    } | ForEach-Object {
        Copy-Item $_.FullName -Destination "$out\data" -Recurse -Force
    }
}
# 2) root config + the Documents catalog (PDF list / metadata)
if (Test-Path "$root\config.json")            { Copy-Item "$root\config.json" $out -Force }
if (Test-Path "$root\Documents\catalog.json") {
    New-Item -ItemType Directory -Force -Path "$out\Documents" | Out-Null
    Copy-Item "$root\Documents\catalog.json" "$out\Documents\catalog.json" -Force
}

$size = [math]::Round((Get-ChildItem $out -Recurse | Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "[backup] $out  ($size MB)"

# 3) rotation - keep the newest $Keep, delete older
$all = Get-ChildItem $Dest -Directory -Filter "data_*" | Sort-Object Name -Descending
if ($all.Count -gt $Keep) {
    $all | Select-Object -Skip $Keep | ForEach-Object {
        Remove-Item $_.FullName -Recurse -Force
        Write-Host "[backup] pruned old snapshot: $($_.Name)"
    }
}
Write-Host "[backup] done. $($all.Count) snapshot(s) retained (keep=$Keep)"

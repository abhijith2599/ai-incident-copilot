<#
.SYNOPSIS
  Appends one row of per-container memory use (from docker stats) to docs/benchmarks/ram.md.
.EXAMPLE
  .\scripts\measure_ram.ps1 -Profile core -Label 16gb
#>
param(
    [Parameter(Mandatory = $true)][string]$Profile,
    [Parameter(Mandatory = $true)][string]$Label
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$out = Join-Path $repoRoot 'docs\benchmarks\ram.md'

$ids = @(& docker ps -q --filter 'label=com.docker.compose.project=copilot')
if ($LASTEXITCODE -ne 0) { throw 'docker ps failed. Is Docker Desktop running?' }
if ($ids.Count -eq 0) { throw 'No copilot containers are running. Start the compose profile first.' }
$lines = @(& docker stats --no-stream --format '{{.Name}}|{{.MemUsage}}' $ids)
if ($LASTEXITCODE -ne 0) { throw 'docker stats failed. Is Docker Desktop running?' }

function ConvertTo-MiB([string]$text) {
    if ($text -notmatch '^\s*([\d.]+)\s*([KMG]i?)B') { throw "Cannot parse memory value: $text" }
    $n = [double]::Parse($Matches[1], [Globalization.CultureInfo]::InvariantCulture)
    switch -Regex ($Matches[2]) {
        '^K' { return $n / 1024 }
        '^M' { return $n }
        '^G' { return $n * 1024 }
    }
}

$parts = @()
$total = 0.0
foreach ($line in $lines) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $name, $usage = $line -split '\|', 2
    $mib = ConvertTo-MiB (($usage -split '/')[0])
    $total += $mib
    $parts += ('{0} {1:N0}' -f $name, $mib)
}

if (-not (Test-Path $out)) {
    New-Item -ItemType Directory -Force -Path (Split-Path $out) | Out-Null
    $header = @(
        '# RAM baselines', '',
        '| Date | Profile | Label | Containers (MiB) | Total (MiB) | Notes |',
        '|------|---------|-------|------------------|-------------|-------|'
    )
    Set-Content -Path $out -Value $header -Encoding UTF8
}

$date = Get-Date -Format 'yyyy-MM-dd'
$row = '| {0} | {1} | {2} | {3} | {4:N0} |  |' -f $date, $Profile, $Label, ($parts -join ', '), $total
Add-Content -Path $out -Value $row -Encoding UTF8
Write-Host "Appended: $row"

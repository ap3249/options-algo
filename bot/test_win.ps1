$env:TICKS_DIR = Join-Path $env:RUNNER_TEMP 'out'
function global:gh {
    $global:LASTEXITCODE = 0
    $all = "$args"
    if ($all -match 'run download') {
        $dir = $args[-1]; New-Item -ItemType Directory -Force $dir | Out-Null
        if ($args[2] -eq '2') { $global:LASTEXITCODE = 1; return }
        "key,symbol,side,strike,expiry,lot`r`nNSE_FO|1,NIFTY,CE,24000,2026-12-29,65" | Set-Content "$dir\keys_2026-12-28_0950.csv"
        "09:50:01.2,NSE_FO|1,100.5,100.4,100.6,10" | Set-Content "$dir\ticks_2026-12-28_0950.csv"
        return
    }
    if ($all -match 'DELETE') { Write-Host "DELETE $all"; return }
    if ($all -match 'page=1$') { return '{"artifacts":[{"id":11,"name":"ticks-1","expired":false},{"id":12,"name":"ticks-2","expired":false},{"id":13,"name":"ticks-3","expired":false},{"id":14,"name":"logs-9","expired":false}]}' }
    return '{"artifacts":[]}'
}
& "$PSScriptRoot\sync_ticks.ps1"
& "$PSScriptRoot\sync_ticks.ps1"
Get-ChildItem $env:TICKS_DIR -Force | ForEach-Object { $_.Name }
python -c "import gzip,os;print(gzip.open(os.path.join(os.environ['TICKS_DIR'],'ticks_2026-12-28.csv.gz'),'rt').read())"
& "$PSScriptRoot\sync_ticks.ps1" -Install
Get-ScheduledTask -TaskName 'options-algo sync ticks' | Format-List TaskName, State

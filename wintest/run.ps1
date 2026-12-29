$global:fx = $PSScriptRoot
function gh {
    $global:LASTEXITCODE = 0
    $a = $args -join ' '
    if ($a -like '*DELETE*') { Write-Host "deleted $a"; return }
    if ($a -like 'api *&page=1') { return '{"artifacts":[{"id":1,"name":"ticks-9","expired":false},{"id":2,"name":"depth-9","expired":false}]}' }
    if ($a -like 'api *') { return '{"artifacts":[]}' }
    $to = $args[-1]; $kind = if ($a -like '*-n depth-*') { 'depth' } else { 'ticks' }
    New-Item -ItemType Directory -Force $to | Out-Null
    Copy-Item "$global:fx\${kind}_*.csv", "$global:fx\keys_*.csv" $to
}
$env:TICKS_DIR = Join-Path $env:RUNNER_TEMP 'out'
& "$PSScriptRoot\..\bot\sync_ticks.ps1"
foreach ($f in Get-ChildItem $env:TICKS_DIR -Filter '*.gz') {
    Write-Host "== $($f.Name)"
    $in = [IO.File]::OpenRead($f.FullName)
    $gz = New-Object IO.Compression.GZipStream($in, [IO.Compression.CompressionMode]::Decompress)
    (New-Object IO.StreamReader($gz)).ReadToEnd()
}

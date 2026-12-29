# Download recorded tick files from GitHub to this Windows PC, then delete them from GitHub.
# Result in %USERPROFILE%\ticks, per day: ticks_<day>.csv.gz (one tick per line) and
# depth_<day>.csv.gz (the 5 level order book at each option tick).
#   powershell -ExecutionPolicy Bypass -File sync_ticks.ps1            sync now
#   powershell -ExecutionPolicy Bypass -File sync_ticks.ps1 -Install   also sync every 30 minutes
param([switch]$Install)
$ErrorActionPreference = 'Stop'
$repo = 'ap3249/options-algo'
$dest = if ($env:TICKS_DIR) { $env:TICKS_DIR } else { Join-Path $env:USERPROFILE 'ticks' }
New-Item -ItemType Directory -Force $dest | Out-Null

function Log($text) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $text"
    Write-Host $line
    Add-Content (Join-Path $dest 'sync.log') $line
}

if ($Install) {
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 30)
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    Register-ScheduledTask -TaskName 'options-algo sync ticks' -Action $action -Trigger $trigger `
        -Settings $settings -Force | Out-Null
    Log "Installed. Files and log: $dest"
    exit
}

# compiled, because a day file can have millions of lines
Add-Type -TypeDefinition @'
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
public static class DayFile {
    public static void Append(string input, string keys, string day, string output, string header, int fields) {
        var info = new Dictionary<string, string>();
        if (File.Exists(keys))
            foreach (var line in File.ReadAllLines(keys)) {
                var k = line.Split(',');
                if (k.Length >= 5) info[k[0]] = k[1] + "," + k[2] + "," + k[3] + "," + k[4];
            }
        var tmp = output + ".tmp";                       // a failure never leaves a half written day file
        bool isNew = !File.Exists(output);
        if (isNew) File.Delete(tmp); else File.Copy(output, tmp, true);
        using (var file = new FileStream(tmp, FileMode.Append))
        using (var gzip = new GZipStream(file, CompressionMode.Compress))
        using (var w = new StreamWriter(gzip)) {
            w.NewLine = "\n";
            if (isNew) w.WriteLine(header);
            foreach (var line in File.ReadLines(input)) {
                var f = line.Split(',');
                if (f.Length < fields) continue;
                string meta;
                if (!info.TryGetValue(f[1], out meta)) meta = f[1] + ",,,";
                w.WriteLine(day + "," + f[0] + "," + meta + "," + string.Join(",", f, 2, fields - 2) + "," + f[1]);
            }
        }
        if (isNew) File.Move(tmp, output); else File.Replace(tmp, output, null);
    }
}
'@

$headers = @{
    ticks = 'date,time,symbol,side,strike,expiry,ltp,bid,ask,volume,key'
    depth = 'date,time,symbol,side,strike,expiry,bid1,bid_qty1,ask1,ask_qty1,bid2,bid_qty2,ask2,ask_qty2,bid3,bid_qty3,ask3,ask_qty3,bid4,bid_qty4,ask4,ask_qty4,bid5,bid_qty5,ask5,ask_qty5,key'
}
$fieldCount = @{ ticks = 6; depth = 22 }

$artifacts = @()
for ($page = 1; $page -le 10; $page++) {
    $json = gh api "repos/$repo/actions/artifacts?per_page=100&page=$page"
    if ($LASTEXITCODE -ne 0) { Log 'could not reach GitHub'; exit 1 }
    $found = @(($json | ConvertFrom-Json).artifacts)
    if ($found.Count -eq 0) { break }
    $artifacts += $found | Where-Object { -not $_.expired -and $_.name -match '^(ticks|depth)-' }
}

$doneList = Join-Path $dest '.imported'    # artifacts already added, so a retry never adds them twice
if (-not (Test-Path $doneList)) { New-Item -ItemType File $doneList | Out-Null }
foreach ($a in $artifacts) {
    $tmp = Join-Path $dest ".tmp-$($a.id)"
    try {
        if (-not (Select-String -Path $doneList -Pattern "^$($a.id)$" -Quiet)) {
            Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
            gh run download ($a.name -replace '^(ticks|depth)-', '') -R $repo -n $a.name -D $tmp
            if ($LASTEXITCODE -ne 0) { throw 'download failed' }
            foreach ($f in Get-ChildItem $tmp -Filter '*.csv' | Where-Object { $_.Name -match '^(ticks|depth)_' }) {
                $kind, $stamp = $f.BaseName.Split('_', 2)
                $day = $stamp.Split('_')[0]
                [DayFile]::Append($f.FullName, (Join-Path $tmp "keys_$stamp.csv"), $day, (Join-Path $dest "${kind}_$day.csv.gz"),
                                  $headers[$kind], $fieldCount[$kind])
            }
            Add-Content $doneList "$($a.id)"
        }
        # delete from GitHub only after the data is safely in the day file
        gh api -X DELETE "repos/$repo/actions/artifacts/$($a.id)"
        if ($LASTEXITCODE -ne 0) { throw 'delete failed' }
        Log "saved and removed artifact $($a.id)"
    } catch {
        Log "failed, kept on GitHub: artifact $($a.id) ($_)"
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

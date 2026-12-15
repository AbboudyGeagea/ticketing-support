# Checkmk local check "RMAN backup" for Windows servers running Oracle.
#
# Install: copy to C:\ProgramData\checkmk\agent\local\ . The same file works on every
# server; it prints nothing where there is no Oracle instance.
# Test by hand (as administrator): powershell -ExecutionPolicy Bypass -File rman_backup.ps1 -Diagnose
#
# It never connects to the database and only reads files. The backup drive does not
# have to be configured: the folders are found from
#   1. the Windows scheduled tasks that start RMAN, and the paths in their scripts;
#   2. backup-like folder names on every fixed drive.
# The verdict comes from RMAN's own log, per database:
#   CRIT     the last run reported an RMAN-/ORA- error, or the last good one is too old
#   WARN     getting old, still running, or no log found (only file dates: not proof)
#   UNKNOWN  nothing found
#
# Only if a server needs it: C:\ProgramData\checkmk\agent\config\rman_backup.cfg
#   path=X:\folder     look only here (may be repeated)
#   warn_hours=26      default
#   crit_hours=48      default; e.g. 192 for a weekly backup
param([switch]$Diagnose)

$ErrorActionPreference = 'SilentlyContinue'
$inv = [Globalization.CultureInfo]::InvariantCulture
$CacheMinutes = 30
$BudgetSeconds = 20      # the agent waits for us, so never search longer than this
$clock = [Diagnostics.Stopwatch]::StartNew()
function Test-Time { $clock.Elapsed.TotalSeconds -lt $BudgetSeconds }

$configDir = if ($env:MK_CONFDIR) { $env:MK_CONFDIR } else { 'C:\ProgramData\checkmk\agent\config' }
$stateDir = if ($env:MK_STATEDIR) { $env:MK_STATEDIR } else { 'C:\ProgramData\checkmk\agent\state' }

$sids = @(Get-Service -Name 'OracleService*' | ForEach-Object { $_.Name.Substring(13).ToUpper() })
if (-not $sids -and -not $Diagnose) { exit 0 }

$cache = Join-Path $stateDir 'rman_backup.cache'
if (-not $Diagnose -and (Test-Path -LiteralPath $cache) -and
    (Get-Item -LiteralPath $cache).LastWriteTime -gt (Get-Date).AddMinutes(-$CacheMinutes)) {
    Get-Content -LiteralPath $cache
    exit 0
}

$paths = @(); $warn = 26.0; $crit = 48.0
$configFile = Join-Path $configDir 'rman_backup.cfg'
if (Test-Path -LiteralPath $configFile) {
    foreach ($line in Get-Content -LiteralPath $configFile) {
        if ($line -match '^\s*path\s*=\s*(.+?)\s*$') { $paths += $Matches[1] }
        elseif ($line -match '^\s*warn_hours\s*=\s*([\d.]+)') { $warn = [double]::Parse($Matches[1], $inv) }
        elseif ($line -match '^\s*crit_hours\s*=\s*([\d.]+)') { $crit = [double]::Parse($Matches[1], $inv) }
    }
}

# --- Where to look: ordered {folder = levels below it to search} ---------------------------
$roots = [ordered]@{}
$seenScripts = @{}
function Add-Root([string]$dir, [int]$depth) {
    if (-not $dir -or -not [IO.Directory]::Exists($dir)) { return }
    $full = [IO.Path]::GetFullPath($dir).TrimEnd('\')
    if ($full.Length -le 2) { $full += '\'; $depth = 0 }        # drive root: its own files only
    if ($full -like "$env:SystemRoot*") { return }
    if (-not $roots.Contains($full) -or $roots[$full] -lt $depth) { $roots[$full] = $depth }
}

# Follows a scheduled task's script to the scripts and folders it mentions.
function Add-Script([string]$file, [int]$level) {
    if ($level -gt 3 -or $seenScripts[$file] -or -not [IO.File]::Exists($file)) { return $false }
    $seenScripts[$file] = $true
    if ((Get-Item -LiteralPath $file).Length -gt 1MB) { return $false }
    $text = [IO.File]::ReadAllText($file)
    $isRman = $text -match '(?i)\brman\b|backup\s+(as\s+\w+\s+)?(full|incremental|database)'
    $dirs = @([IO.Path]::GetDirectoryName($file))
    foreach ($m in [regex]::Matches($text, '(?i)[a-z]:\\[^\s"''<>|,;%*?()]*')) {
        $path = $m.Value.TrimEnd('\', '.')
        if ($path -match '(?i)\.(bat|cmd|ps1|rcv|rman|rmn|sql|txt)$' -and [IO.File]::Exists($path)) {
            if (Add-Script $path ($level + 1)) { $isRman = $true }
        }
        if ([IO.Directory]::Exists($path)) { $dirs += $path }
        elseif ($path.Length -gt 3) { $dirs += [IO.Path]::GetDirectoryName($path) }
    }
    if ($isRman) { foreach ($dir in $dirs) { Add-Root $dir 2 } }
    return $isRman
}

$nameHint = '(?i)rman|recovery_area|^fra$|back_?up|bkp|^orabck'
$skip = '(?i)^(windows|program files.*|programdata|users|perflogs|\$.*|system volume information|recovery)$'

function Get-Folders([string]$dir, [int]$max) {
    $list = New-Object Collections.Generic.List[string]
    try {
        foreach ($d in [IO.Directory]::EnumerateDirectories($dir)) {
            if ([IO.Path]::GetFileName($d) -notmatch $skip) { $list.Add($d) }
            if ($list.Count -ge $max) { break }
        }
    } catch { }
    return $list
}

if ($paths) {
    foreach ($p in $paths) { Add-Root $p 6 }
} else {
    foreach ($task in Get-ScheduledTask) {
        if ($task.TaskPath -like '\Microsoft\*') { continue }
        foreach ($action in $task.Actions) {
            $command = [Environment]::ExpandEnvironmentVariables("$($action.Execute) $($action.Arguments)")
            foreach ($m in [regex]::Matches($command, '(?i)[a-z]:\\[^"]+?\.(bat|cmd|ps1|rcv|rman|rmn)\b')) {
                [void](Add-Script $m.Value 1)
            }
        }
    }
    $found = @()
    foreach ($drive in [IO.DriveInfo]::GetDrives()) {
        if ($drive.DriveType -ne 'Fixed' -or -not $drive.IsReady) { continue }
        Add-Root $drive.Name 0
        foreach ($one in Get-Folders $drive.Name 300) {
            if ([IO.Path]::GetFileName($one) -match $nameHint) { $found += $one; continue }
            if (-not (Test-Time)) { break }
            foreach ($two in Get-Folders $one 300) {
                if ([IO.Path]::GetFileName($two) -match $nameHint) { $found += $two }
            }
        }
    }
    # RMAN-specific names first, in case a huge image backup uses up the time.
    foreach ($dir in $found | Sort-Object { [IO.Path]::GetFileName($_) -notmatch '(?i)rman|recovery|^fra$|ora' }) {
        Add-Root $dir 6
    }
}

# --- Collect the newest backup file and the logs ------------------------------------------
$logs = New-Object Collections.Generic.List[IO.FileInfo]
$newest = $null
$incomplete = $false
$visited = @{}
function Search-Folder([IO.DirectoryInfo]$dir, [int]$depth) {
    if ($visited.ContainsKey($dir.FullName) -and $visited[$dir.FullName] -ge $depth) { return }
    $visited[$dir.FullName] = $depth
    $count = 0
    try {
        foreach ($file in $dir.EnumerateFiles()) {
            if (++$count -gt 5000 -or -not (Test-Time)) { $script:incomplete = $true; break }
            if ($file.Extension -match '(?i)^\.(log|txt|out|lst)$') {
                if ($file.Length -gt 100) { $logs.Add($file) }
            } elseif ($file.Extension -match '(?i)^\.(bkp|bck|bkup|rman|bks)$' -or
                      $file.Name -match '(?i)^c-\d+-\d{8}-[0-9a-f]{2}$|_\d+_\d+$') {
                if (-not $script:newest -or $file.LastWriteTime -gt $script:newest.LastWriteTime) { $script:newest = $file }
            }
        }
    } catch { }
    if ($depth -le 0) { return }
    foreach ($sub in Get-Folders $dir.FullName 1000) {
        if (-not (Test-Time)) { $script:incomplete = $true; return }
        Search-Folder (New-Object IO.DirectoryInfo $sub) ($depth - 1)
    }
}
foreach ($root in @($roots.Keys)) { Search-Folder (New-Object IO.DirectoryInfo $root) $roots[$root] }

function Read-Tail([IO.FileInfo]$file) {
    try {
        $stream = New-Object IO.FileStream($file.FullName, 'Open', 'Read', 'ReadWrite, Delete')
        try {
            $size = [int][Math]::Min($stream.Length, 2MB)
            [void]$stream.Seek(-$size, 'End')
            $bytes = New-Object byte[] $size
            $size = $stream.Read($bytes, 0, $size)
        } finally { $stream.Dispose() }
        # PowerShell redirection writes UTF-16, RMAN itself writes plain text.
        $encoding = if ($size -gt 3 -and ($bytes[1] -eq 0 -or $bytes[3] -eq 0)) { [Text.Encoding]::Unicode } else { [Text.Encoding]::Default }
        return $encoding.GetString($bytes, 0, $size)
    } catch { return '' }
}

# One entry per RMAN run. A log may hold many runs: the earlier ones are dated by their
# banner, the last one by the file itself.
$banner = 'Recovery Manager: Release'
$runs = @()
foreach ($file in $logs | Sort-Object FullName -Unique | Sort-Object LastWriteTime -Descending | Select-Object -First 60) {
    if (-not (Test-Time)) { $incomplete = $true; break }
    $text = Read-Tail $file
    if ($text -notmatch 'Recovery Manager|RMAN-\d{5}|RMAN>') { continue }
    $parts = @([regex]::Split($text, "(?=$banner)") | Where-Object { $_.Trim() })
    if ($parts.Count -gt 1 -and -not $parts[0].StartsWith($banner)) { $parts = $parts[1..($parts.Count - 1)] }
    for ($i = 0; $i -lt $parts.Count; $i++) {
        $part = $parts[$i]
        $time = $file.LastWriteTime
        if ($i -lt $parts.Count - 1) {
            if ($part -notmatch ' on \w{3} (\w{3}) +(\d+) (\d\d:\d\d:\d\d) (\d{4})') { continue }
            $stamp = "$($Matches[2]) $($Matches[1]) $($Matches[4]) $($Matches[3])"
            $time = [datetime]::MinValue
            if (-not [datetime]::TryParseExact($stamp, 'd MMM yyyy HH:mm:ss', $inv, 'None', [ref]$time)) { continue }
        }
        $errors = @([regex]::Matches($part, '(?m)\b(RMAN|ORA)-\d{5}:[^\r\n]*') | ForEach-Object { $_.Value } |
            Where-Object { $_ -notmatch '(?i)warning|RMAN-00571|RMAN-00569' })
        $runs += [pscustomobject]@{
            File     = $file
            Time     = $time
            Database = if ($part -match '(?i)connected to target database:\s*"?([\w$#]+)') { $Matches[1].ToUpper() } else { '' }
            Data     = $part -match '(?i)datafile (backup ?set|copy)|input datafile'
            Complete = $part -match 'Recovery Manager complete|Finished backup at'
            Error    = if ($errors) { $errors[-1].Trim() } else { '' }
        }
    }
}
$runs = @($runs | Sort-Object Time -Descending)

# --- Verdict -------------------------------------------------------------------------------
$now = Get-Date
$results = @()     # @(state, text, age in hours or $null)
function Get-Age([datetime]$time) { [Math]::Max(0, ($now - $time).TotalHours) }
function Format-Hours([double]$hours) { if ($hours -ge 72) { '{0:0} days' -f ($hours / 24) } else { '{0:0} h' -f $hours } }

$databases = @($runs | Where-Object Database | Select-Object -ExpandProperty Database -Unique)
$current = @($databases | Where-Object { $sids -contains $_ })
if ($current) { $databases = $current }       # leave out databases that no longer exist here
if (-not $databases -and $runs) { $databases = @('') }
foreach ($db in $databases) {
    $label = if ($db) { "$db`: " } else { '' }
    $mine = @($runs | Where-Object { $_.Database -eq $db -or -not $_.Database })
    $last = $mine[0]
    $good = $mine | Where-Object { $_.Data -and $_.Complete -and -not $_.Error } | Select-Object -First 1
    $age = if ($good) { Get-Age $good.Time } else { $null }
    $goodText = if ($good) { "last good backup $(Format-Hours $age) ago ($($good.Time.ToString('yyyy-MM-dd HH:mm')))" } else { 'no good backup found in the logs' }
    if ($last.Error) {
        $results += , @(2, "${label}last RMAN run failed: $($last.Error); $goodText", $age)
    } elseif ($good -and $age -ge $crit) {
        $results += , @(2, "$label$goodText", $age)
    } elseif (-not $last.Complete -and (Get-Age $last.Time) -lt 12) {
        $results += , @(1, "${label}RMAN is running now; $goodText", $age)
    } elseif (-not $good) {
        $results += , @(2, "$label$goodText", $age)
    } elseif ($age -ge $warn) {
        $results += , @(1, "$label$goodText", $age)
    } else {
        $results += , @(0, "$label$goodText", $age)
    }
}
if (-not $results) {
    if ($newest) {
        $age = Get-Age $newest.LastWriteTime
        $state = if ($age -ge $crit) { 2 } else { 1 }
        $results += , @($state, "no RMAN log found, so success is not verified; newest backup file is $(Format-Hours $age) old ($($newest.FullName))", $age)
    } else {
        $results += , @(3, 'no RMAN backup or log found; set path= in rman_backup.cfg', $null)
    }
}
$state = 0
foreach ($rank in 1, 3, 2) { if ($results | Where-Object { $_[0] -eq $rank }) { $state = $rank } }
$ages = @($results | ForEach-Object { $_[2] } | Where-Object { $null -ne $_ })
$perf = '-'
if ($ages) {
    $oldest = ($ages | Measure-Object -Maximum).Maximum
    $perf = 'backup_age_hours=' + $oldest.ToString('0.0', $inv) + ';' + $warn.ToString($inv) + ';' + $crit.ToString($inv)
}
$text = ($results | ForEach-Object { $_[1] }) -join ' / '
if ($incomplete -and $state -eq 2 -and -not ($runs | Where-Object Error)) { $state = 3 }   # maybe just not seen
if ($incomplete -and $state -ne 0) { $text += ' (search stopped early: set path= in rman_backup.cfg)' }
$output = "$state ""RMAN backup"" $perf $($text -replace '[\r\n|]+', ' ')"

if ($Diagnose) {
    "Oracle instances : $($sids -join ', ')"
    "Search time      : $([Math]::Round($clock.Elapsed.TotalSeconds, 1)) s$(if ($incomplete) { ' (STOPPED EARLY)' })"
    'Scripts read     :'; $seenScripts.Keys | ForEach-Object { "  $_" }
    'Folders searched :'; $roots.Keys | ForEach-Object { "  $_  (depth $($roots[$_]))" }
    "Newest file      : $(if ($newest) { "$($newest.FullName)  $($newest.LastWriteTime.ToString('yyyy-MM-dd HH:mm'))  $([Math]::Round($newest.Length / 1MB)) MB" })"
    'RMAN logs (newest first):'
    $runs | Select-Object -First 10 | ForEach-Object {
        "  $($_.Time.ToString('yyyy-MM-dd HH:mm'))  db=$($_.Database) datafiles=$($_.Data) complete=$($_.Complete) error=$($_.Error)  $($_.File.FullName)"
    }
    'Result           :'
    "  $output"
} else {
    $output
    if ([IO.Directory]::Exists($stateDir)) { Set-Content -LiteralPath $cache -Value $output -Encoding UTF8 }
}

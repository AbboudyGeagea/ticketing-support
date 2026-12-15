# Sends this server's Checkmk agent data to the monitoring server over HTTPS, every minute.
# The server only connects out (443); nothing has to reach it from outside.
#
#   checkmk_push.ps1 -Install -Key KEY   installs the Checkmk agent if it is missing, the
#                                        RMAN check and the scheduled task, then sends once
#   checkmk_push.ps1                     sends once (what the scheduled task runs)
#   checkmk_push.ps1 -Uninstall          removes the task, the key and this script
#
# The result of the last run is in C:\Program Files\checkmk-push\last_result.txt
param(
    [switch]$Install, [switch]$Uninstall, [string]$Key,
    [string]$Server = 'https://monitoring.intermedic.com/monitoring',
    [string]$Folder = "$env:ProgramFiles\checkmk-push",
    [string]$Agent = "${env:ProgramFiles(x86)}\checkmk\service\cmk-agent-ctl.exe",
    [string]$AgentArguments = 'dump'
)
$ErrorActionPreference = 'Stop'
$TaskName = 'Checkmk push'
[Net.ServicePointManager]::SecurityProtocol = 3072    # TLS 1.2, off by default on older Windows
$keyFile = Join-Path $Folder 'push.key'

function Get-AgentData {
    $info = New-Object Diagnostics.ProcessStartInfo $Agent, $AgentArguments
    $info.UseShellExecute = $false; $info.CreateNoWindow = $true; $info.RedirectStandardOutput = $true
    $process = [Diagnostics.Process]::Start($info)
    $buffer = New-Object IO.MemoryStream
    # Raw bytes: PowerShell would change the text encoding.
    if (-not $process.StandardOutput.BaseStream.CopyToAsync($buffer).Wait(45000)) {
        $process.Kill()
        throw 'The Checkmk agent did not answer within 45 seconds'
    }
    $process.WaitForExit()
    if ($buffer.Length -eq 0) { throw "The Checkmk agent returned no data (exit code $($process.ExitCode)). Is CheckmkService running?" }
    return , $buffer.ToArray()
}

function Send-AgentData {
    $data = Get-AgentData
    $zipped = New-Object IO.MemoryStream
    $gzip = New-Object IO.Compression.GZipStream($zipped, [IO.Compression.CompressionMode]::Compress, $true)
    $gzip.Write($data, 0, $data.Length); $gzip.Close()
    $request = [Net.HttpWebRequest]::Create("$Server/push/send")
    $request.Method = 'POST'; $request.Timeout = 30000; $request.ContentLength = $zipped.Length
    $request.Headers['Authorization'] = 'Bearer ' + [IO.File]::ReadAllText($keyFile).Trim()
    try {
        $stream = $request.GetRequestStream(); $zipped.Position = 0; $zipped.CopyTo($stream); $stream.Close()
        $response = $request.GetResponse()
    } catch {
        $answer = $_.Exception.GetBaseException()
        if ($answer -is [Net.WebException] -and $answer.Response) {
            $text = (New-Object IO.StreamReader $answer.Response.GetResponseStream()).ReadToEnd().Trim()
            throw "The monitoring server refused the data: $([int]$answer.Response.StatusCode) $text"
        }
        throw "Could not reach ${Server}: $($answer.Message)"
    }
    $text = (New-Object IO.StreamReader $response.GetResponseStream()).ReadToEnd().Trim(); $response.Close()
    return "$text ($([Math]::Round($zipped.Length / 1KB)) KB)"
}

if ($Install -or $Uninstall) {
    $me = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run this in PowerShell as administrator.' }
}

if ($Uninstall) {
    $ErrorActionPreference = 'Continue'
    schtasks.exe /Delete /TN $TaskName /F
    Remove-Item -LiteralPath $Folder -Recurse -Force
    exit 0
}

if ($Install) {
    if ($Key -notmatch '^[0-9a-f]{48}$') { throw 'Give the key of this server: -Install -Key KEY' }
    $web = New-Object Net.WebClient
    if (-not (Test-Path -LiteralPath $Agent)) {
        Write-Host 'Installing the Checkmk agent...'
        $msi = Join-Path $env:TEMP 'check_mk_agent.msi'
        $web.DownloadFile("$Server/check_mk/agents/windows/check_mk_agent.msi", $msi)
        $setup = Start-Process msiexec.exe -ArgumentList "/i `"$msi`" /qn /norestart" -Wait -PassThru
        if ($setup.ExitCode -notin 0, 3010) { throw "The agent installation failed (msiexec $($setup.ExitCode))" }
    }
    $local = "$env:ProgramData\checkmk\agent\local"
    if (-not (Test-Path -LiteralPath $local)) { [void](New-Item -ItemType Directory -Path $local) }
    $web.DownloadFile("$Server/push/files/rman_backup.ps1", "$local\rman_backup.ps1")

    if (-not (Test-Path -LiteralPath $Folder)) { [void](New-Item -ItemType Directory -Path $Folder) }
    $script = Join-Path $Folder 'checkmk_push.ps1'
    if ($PSCommandPath -ne $script) { Copy-Item -LiteralPath $PSCommandPath -Destination $script -Force }
    [IO.File]::WriteAllText($keyFile, $Key)
    icacls.exe $keyFile /inheritance:r /grant '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null   # SYSTEM, Administrators

    Write-Host 'Sending the first data...'
    for ($try = 1; ; $try++) {     # a freshly installed agent needs a moment
        try { Write-Host "OK: $(Send-AgentData)" -ForegroundColor Green; break }
        catch { if ($try -ge 6) { throw }; Start-Sleep -Seconds 10 }
    }
    $run = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \`"$script\`""
    schtasks.exe /Create /F /TN $TaskName /RU SYSTEM /SC MINUTE /MO 1 /TR $run
    if ($LASTEXITCODE) { throw 'Could not create the scheduled task' }
    Write-Host "Done. This server now reports every minute." -ForegroundColor Green
    exit 0
}

$exit = 0
try { $result = "OK: $(Send-AgentData)" } catch { $result = "FAILED: $($_.Exception.Message)"; $exit = 1 }
"$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $result" | Set-Content -LiteralPath (Join-Path $Folder 'last_result.txt')
exit $exit

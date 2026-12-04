[CmdletBinding(DefaultParameterSetName = 'Monitor')]
param(
    [Parameter(ParameterSetName = 'Recover', Mandatory)]
    [switch]$Recover,

    [Parameter(ParameterSetName = 'InspectRecoveryTask', Mandatory)]
    [switch]$InspectRecoveryTask,

    [Parameter(ParameterSetName = 'PlanOnly', Mandatory)]
    [switch]$PlanOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$projectRoot = Split-Path -Parent $PSScriptRoot
$windowsPowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

function Write-WatchdogResult {
    param([string]$Status, [string]$Reason, [string]$Notification)
    $result = @{ status = $Status }
    if ($Reason) { $result.reason = $Reason }
    if ($Notification) { $result.notification = $Notification }
    $result | ConvertTo-Json -Compress
}

function Save-WatchdogNotificationOutcome {
    param(
        [string]$RuntimeDirectory,
        $Notice,
        [string]$Status,
        [DateTimeOffset]$Timestamp
    )
    if ($null -eq $Notice -or $Status -cnotin @('submitted', 'unavailable', 'failed')) { return }

    $temporary = $null
    try {
        $code = [string]$Notice.code
        $kind = [string]$Notice.kind
        if ($code -cnotmatch '\A[a-z][a-z0-9_-]{0,63}\z' -or $kind -cnotin @('incident', 'recovered', 'action_required')) { return }
        $destination = Join-Path $RuntimeDirectory 'service-watchdog-notification.json'
        $temporary = '{0}.{1}.tmp' -f $destination, [Guid]::NewGuid().ToString('N')
        $audit = [ordered]@{
            code = $code
            kind = $kind
            timestamp = $Timestamp.ToUniversalTime().ToString('O')
            status = $Status
        }
        [IO.File]::WriteAllText($temporary, ($audit | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
        if ([IO.File]::Exists($destination)) {
            [IO.File]::Replace($temporary, $destination, [NullString]::Value)
        }
        else {
            [IO.File]::Move($temporary, $destination)
        }
    }
    catch {
        # Notification evidence is best effort. Failure to save it must not
        # interrupt a completed watchdog check or change its outcome.
    }
    finally {
        if ($temporary) {
            try { [IO.File]::Delete($temporary) }
            catch { }
        }
    }
}

function Test-MySqlReady {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $service = Get-Service -Name 'QuantVisionMySQL' -ErrorAction Stop
        if ($service.Status -ne [System.ServiceProcess.ServiceControllerStatus]::Running) {
            return $false
        }
        $connection = $client.ConnectAsync('127.0.0.1', 3306)
        return $connection.Wait(1000) -and $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

if ($Recover -or $InspectRecoveryTask) {
    try {
        $task = Get-ScheduledTask -TaskName 'QuantVision Local Recovery' -TaskPath '\'
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        $account = [System.Security.Principal.NTAccount]::new([string]$task.Principal.UserId)
        $taskSid = $account.Translate([System.Security.Principal.SecurityIdentifier])
    }
    catch {
        Write-WatchdogResult -Status 'blocked' -Reason 'recovery_task_unavailable'
        exit 2
    }
    $autostart = Join-Path $PSScriptRoot 'run-windows-autostart.ps1'
    $expectedArguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $autostart
    # Only the exact existing project task can be triggered. Treat all command
    # metadata as data. Never execute its arguments or start a privileged task.
    if ($taskSid -ne $identity.User -or
        [string]$task.Principal.LogonType -ne 'Interactive' -or
        [string]$task.Principal.RunLevel -ne 'Limited' -or
        [string]$task.Settings.MultipleInstances -ne 'IgnoreNew' -or
        @($task.Actions).Count -ne 1 -or
        $task.Actions[0].Execute -ne $windowsPowerShell -or
        $task.Actions[0].Arguments -ne $expectedArguments -or
        $task.Actions[0].WorkingDirectory -ne $projectRoot -or
        -not (Test-Path -LiteralPath $autostart -PathType Leaf)) {
        Write-WatchdogResult -Status 'blocked' -Reason 'recovery_task_unrecognized'
        exit 2
    }
    if (-not $task.Settings.Enabled -or -not $task.Settings.AllowDemandStart) {
        Write-WatchdogResult -Status 'blocked' -Reason 'recovery_task_disabled'
        exit 2
    }
    if ([string]$task.State -ne 'Ready') {
        Write-WatchdogResult -Status 'blocked' -Reason 'recovery_task_not_idle'
        exit 2
    }
    if (-not (Test-MySqlReady)) {
        Write-WatchdogResult -Status 'blocked' -Reason 'mysql_not_ready'
        exit 2
    }
    if ($InspectRecoveryTask) {
        Write-WatchdogResult -Status 'recovery_task_ready'
        exit 0
    }
    try {
        Start-ScheduledTask -InputObject $task | Out-Null
        Write-WatchdogResult -Status 'requested'
        exit 0
    }
    catch {
        Write-WatchdogResult -Status 'blocked' -Reason 'recovery_task_start_failed'
        exit 2
    }
}

function Send-LocalWatchdogNotice {
    param($Notice)
    if ($null -eq $Notice) { return 'none' }
    if (-not [Environment]::UserInteractive) { return 'unavailable' }
    switch -Exact ([string]$Notice.kind) {
        'incident' {
            $title = 'QuantVision 偵測到異常'
            $body = '系統已記錄異常，將依復原規則檢查。請查看系統與資料品質。'
            $severity = 'Warning'
        }
        'recovered' {
            $title = 'QuantVision 系統已恢復'
            $body = '健康檢查已恢復。復原紀錄可在系統與資料品質查看。'
            $severity = 'Info'
        }
        'action_required' {
            $title = 'QuantVision 需要人工處理'
            $body = '請查看系統與資料品質。若無法開啟系統，請執行 monitor.bat 或檢查監管紀錄。'
            $severity = 'Error'
        }
        default { return 'unavailable' }
    }
    if ($Notice.code -eq 'application_incidents') {
        $body = '發現新的資料或排程異常。請到「設定 → 系統 → 故障偵測與復原」查看。'
    }
    elseif ($Notice.code -eq 'application_recovered') {
        $title = 'QuantVision 資料或排程已恢復'
        $body = '先前通報的資料與排程異常已確認恢復。'
    }
    $tray = $null
    $outcome = 'failed'
    try {
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $tray = [System.Windows.Forms.NotifyIcon]::new()
        $tray.Icon = [System.Drawing.SystemIcons]::Information
        $tray.Visible = $true
        $tray.ShowBalloonTip(6000, $title, $body, [System.Windows.Forms.ToolTipIcon]$severity)
        # Windows notification settings can suppress the requested balloon.
        $outcome = 'submitted'
        Start-Sleep -Seconds 6
    }
    catch {
        # Keep a submission result if only the display wait fails.
    }
    finally {
        if ($null -ne $tray) {
            try { $tray.Dispose() }
            catch { }
        }
    }
    return $outcome
}

try {
    $python = Join-Path $projectRoot 'venv\Scripts\python.exe'
    $watchdog = Join-Path $projectRoot 'backend\service_watchdog.py'
    $mode = if ($PlanOnly) { '--plan-only' } else { '--check' }
    $raw = & $python -X utf8 $watchdog $mode
    if ($LASTEXITCODE -ne 0) { throw 'Watchdog check failed.' }
    $state = ($raw -join "`n") | ConvertFrom-Json
    $status = [string]$state.status
    if ($status -notmatch '^[a-z][a-z0-9_\-]{0,63}$') { throw 'Unexpected watchdog status.' }
    $notification = 'disabled'
    if (-not $PlanOnly) {
        $timestamp = [DateTimeOffset]::UtcNow
        $outcome = Send-LocalWatchdogNotice $state.notice
        Save-WatchdogNotificationOutcome -RuntimeDirectory (Join-Path $projectRoot '.runtime') -Notice $state.notice -Status $outcome -Timestamp $timestamp
        # Keep the original task's stdout vocabulary for existing callers.
        $notification = switch ($outcome) {
            'submitted' { 'requested' }
            'failed' { 'unavailable' }
            default { $outcome }
        }
    }
    Write-WatchdogResult -Status $status -Notification $notification
    exit 0
}
catch {
    Write-WatchdogResult -Status 'error' -Reason 'watchdog_check_failed' -Notification 'none'
    exit 1
}

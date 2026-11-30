[CmdletBinding()]
param([switch]$ValidateOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$taskName = 'QuantVision Proactive Monitor'
$taskPath = '\'
$projectRoot = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'run-windows-watchdog.ps1'
$windowsPowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
    throw 'The QuantVision watchdog runner is missing.'
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$taskArguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $runner
$taskAction = New-ScheduledTaskAction -Execute $windowsPowerShell -Argument $taskArguments -WorkingDirectory $projectRoot
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$logon = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
# Omit RepetitionDuration so a sleeping or powered-off computer does not end the schedule.
$recurring = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 1)
$recurring.Repetition.StopAtDurationEnd = $false
$settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Seconds 50)
$task = New-ScheduledTask -Action $taskAction -Principal $taskPrincipal -Trigger @($logon, $recurring) -Settings $settings `
    -Description 'Monitors QuantVision locally and requests only recognized same-user recovery.'

if ($ValidateOnly) {
    @{
        status = 'validated'
        task = $taskName
        trigger_count = @($task.Triggers).Count
        repetition = $recurring.Repetition.Interval
        interactive = [string]$task.Principal.LogonType
        run_level = [string]$task.Principal.RunLevel
        concurrency = [string]$task.Settings.MultipleInstances
        hidden = $task.Settings.Hidden
        execution_limit = [string]$task.Settings.ExecutionTimeLimit
    } | ConvertTo-Json -Compress
    exit 0
}

$python = Join-Path $projectRoot 'venv\Scripts\python.exe'
$watchdog = Join-Path $projectRoot 'backend\service_watchdog.py'
if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or -not (Test-Path -LiteralPath $watchdog -PathType Leaf)) {
    throw 'The QuantVision watchdog module or its Python environment is missing.'
}

# Own only this named monitor. Never modify the recovery task or an unrelated
# task registered under the same name.
$existing = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath -ErrorAction SilentlyContinue
if ($null -ne $existing) {
    $account = [System.Security.Principal.NTAccount]::new([string]$existing.Principal.UserId)
    if ($account.Translate([System.Security.Principal.SecurityIdentifier]) -ne $identity.User -or
        [string]$existing.Principal.LogonType -ne 'Interactive' -or
        [string]$existing.Principal.RunLevel -ne 'Limited' -or
        @($existing.Actions).Count -ne 1 -or
        $existing.Actions[0].Execute -ne $windowsPowerShell -or
        $existing.Actions[0].Arguments -ne $taskArguments -or
        $existing.Actions[0].WorkingDirectory -ne $projectRoot) {
        throw 'The monitor task name is already in use by an unrecognized task.'
    }
}

$registered = Register-ScheduledTask -TaskName $taskName -TaskPath $taskPath -InputObject $task -Force
@{ status = 'registered'; task = $registered.TaskName } | ConvertTo-Json -Compress

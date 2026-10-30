# Read-only, bounded Windows evidence. Event text can include machine/user names;
# keep this local and use only timestamps/event IDs in shared diagnostics.
param([int]$Hours = 24)
$ErrorActionPreference = 'Stop'
if ($Hours -lt 1 -or $Hours -gt 168) { throw 'Hours must be between 1 and 168.' }
$since = (Get-Date).AddHours(-$Hours)
try {
    Get-WinEvent -FilterHashtable @{ LogName='System'; Id=41,6005,6006,6008; StartTime=$since } -MaxEvents 100 |
        Select-Object TimeCreated, Id, ProviderName | ConvertTo-Json
} catch {
    Write-Output '{"status":"unavailable_or_no_events","notice":"No cause inferred; inspect Windows Event Viewer locally."}'
}

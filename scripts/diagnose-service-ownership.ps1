$ErrorActionPreference = 'Stop'
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$PythonPath = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
$LogPath = Join-Path $ProjectRoot 'log\service-ownership-diagnostic.json'
$Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$Principal = [Security.Principal.WindowsPrincipal]::new($Identity)
$Elevated = $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# Read-only diagnosis: established connections are candidates for inspection,
# never authority to stop a process. Do not record raw command lines or owners.
$Connections = @(Get-NetTCPConnection -LocalPort 8001 -ErrorAction SilentlyContinue)
$Candidates = @($Connections | Where-Object { $_.OwningProcess -gt 0 } |
    Select-Object -ExpandProperty OwningProcess -Unique)
$Rows = @()
foreach ($CandidateId in $Candidates) {
    $ProcessInfo = Get-CimInstance Win32_Process -Filter "ProcessId=$CandidateId" -ErrorAction SilentlyContinue
    $CommandText = [string]$ProcessInfo.CommandLine
    $Rows += [pscustomobject]@{
        pid = [int]$CandidateId
        parent_pid = $ProcessInfo.ParentProcessId
        command_readable = -not [string]::IsNullOrWhiteSpace($CommandText)
        project_python_matches = $CommandText.IndexOf($PythonPath, [StringComparison]::OrdinalIgnoreCase) -ge 0
        uvicorn_matches = $CommandText -match '(?i)\buvicorn\b.*\bmain:app\b.*--port\s+8001\b'
        listener = @($Connections | Where-Object { $_.OwningProcess -eq $CandidateId -and $_.State -eq 'Listen' }).Count -gt 0
    }
}
$Report = [ordered]@{
    checked_at = [DateTimeOffset]::Now.ToString('o')
    elevated = $Elevated
    listener_count = @($Connections | Where-Object State -eq 'Listen').Count
    hidden_listener_count = @($Connections | Where-Object { $_.State -eq 'Listen' -and $_.OwningProcess -eq 0 }).Count
    candidates = $Rows
}
New-Item -ItemType Directory -Path (Split-Path $LogPath) -Force | Out-Null
$Report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $LogPath -Encoding UTF8
Write-Output "Read-only diagnostic saved: $LogPath"
Write-Output "Administrator token: $Elevated"

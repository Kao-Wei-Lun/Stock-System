import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


POWERSHELL = shutil.which("powershell.exe") if sys.platform == "win32" else None
RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "run-windows-watchdog.ps1"


@pytest.mark.skipif(POWERSHELL is None, reason="Windows PowerShell is required")
def test_watchdog_persists_only_the_latest_notification_outcome(tmp_path):
    script = tmp_path / "check-audit-writer.ps1"
    script.write_text(
        r"""
param([string]$Runner, [string]$Runtime)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Runner, [ref]$tokens, [ref]$errors)
if ($errors) { throw ($errors[0].Message) }
$writer = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Save-WatchdogNotificationOutcome'
}, $true)
if ($null -eq $writer) { throw 'Audit function missing' }
# Test only the file writer. Never run the monitor, recovery or balloon code.
. ([ScriptBlock]::Create($writer.Extent.Text))
$firstAt = [DateTimeOffset]::Parse('2026-12-04T07:10:15+00:00')
$notice = [pscustomobject]@{
    kind = 'incident'
    code = 'starting'
    message = 'This text must not be saved'
}
$path = Join-Path $Runtime 'service-watchdog-notification.json'
Save-WatchdogNotificationOutcome -RuntimeDirectory $Runtime -Notice $notice -Status 'submitted' -Timestamp $firstAt
$first = Get-Content -LiteralPath $path -Raw
Save-WatchdogNotificationOutcome -RuntimeDirectory $Runtime -Notice $null -Status 'none' -Timestamp $firstAt
if ((Get-Content -LiteralPath $path -Raw) -cne $first) { throw 'No-notice tick overwrote the record' }
$secondAt = $firstAt.AddMinutes(1)
Save-WatchdogNotificationOutcome -RuntimeDirectory $Runtime -Notice $notice -Status 'unavailable' -Timestamp $secondAt
if ((Get-Content -LiteralPath $path -Raw | ConvertFrom-Json).status -cne 'unavailable') { throw 'Replacement failed' }
Save-WatchdogNotificationOutcome -RuntimeDirectory (Join-Path $Runtime 'missing-directory') -Notice $notice -Status 'failed' -Timestamp $secondAt
$notice.kind = 'action_required'
$notice.code = 'recovery_failed'
Save-WatchdogNotificationOutcome -RuntimeDirectory $Runtime -Notice $notice -Status 'failed' -Timestamp $secondAt
[pscustomobject]@{ first = ($first | ConvertFrom-Json); latest = (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) } |
    ConvertTo-Json -Depth 3 -Compress
""",
        encoding="ascii",
    )
    result = subprocess.run(
        [
            POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(script), str(RUNNER), str(tmp_path),
        ],
        capture_output=True, text=True, timeout=15, check=True,
    )
    audit = json.loads(result.stdout)
    assert audit == {
        "first": {
            "kind": "incident", "code": "starting", "status": "submitted",
            "timestamp": "2026-12-04T07:10:15.0000000+00:00",
        },
        "latest": {
            "kind": "action_required", "code": "recovery_failed", "status": "failed",
            "timestamp": "2026-12-04T07:11:15.0000000+00:00",
        },
    }
    assert sorted(item.name for item in tmp_path.iterdir()) == [script.name, "service-watchdog-notification.json"]

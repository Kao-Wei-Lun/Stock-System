"""Local operational evidence, separate from process readiness and data acceptance."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from service_watchdog import watchdog_status

ROOT = Path(__file__).resolve().parents[1]
STARTED_AT = datetime.now(timezone.utc).isoformat()

def _startup_revision(root):
    """Capture HEAD once, including service accounts without access to git.exe."""
    def valid(value):
        return bool(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', value))

    try:
        revision = subprocess.check_output(
            ['git', 'rev-parse', '--verify', 'HEAD'], cwd=root, text=True,
            stderr=subprocess.DEVNULL, timeout=3,
        ).strip()
        if valid(revision):
            return revision
    except (OSError, subprocess.SubprocessError):
        pass

    # Never change Git trust settings or expose arbitrary paths in diagnostics.
    # A standard checkout can report its base commit using local metadata only.
    try:
        directory = root / '.git'
        head = (directory / 'HEAD').read_text(encoding='utf-8').strip()
        if valid(head):
            return head
        match = re.fullmatch(r'ref: (refs/heads/[\w./-]+)', head)
        if not match or any(part in ('', '.', '..') for part in match[1].split('/')):
            return 'unknown'
        ref = directory / match[1]
        if not ref.resolve().is_relative_to(directory.resolve()):
            return 'unknown'
        if ref.is_file():
            value = ref.read_text(encoding='ascii').strip()
            return value if valid(value) else 'unknown'
        with (directory / 'packed-refs').open(encoding='utf-8') as packed:
            for line in packed:
                value, _, name = line.strip().partition(' ')
                if name == match[1] and valid(value):
                    return value
    except (OSError, ValueError, RuntimeError):
        pass
    return 'unknown'


CODE_REVISION = _startup_revision(ROOT)


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def snapshot(root=ROOT):
    runtime = root / '.runtime'
    state = read_json(runtime / 'backend-service.json')
    events = read_json(runtime / 'backend-service-events.json').get('events', [])
    from operational_incidents import read_incidents

    return {'process_started_at': STARTED_AT, 'code_revision': CODE_REVISION,
            'last_market_sample_at': read_json(root/'log'/'market_coverage'/'latest.json').get('as_of'),
            'supervisor': {k: state.get(k) for k in ('started_at', 'restart_count', 'health')},
            'events': events[-20:], 'breaker': read_json(runtime / 'backend-service-breaker.json'),
            'watchdog': watchdog_status(runtime),
            'incidents': read_incidents(runtime / 'operational-incidents.json'),
            'notice': '就緒不代表採樣完整；未留下退出事件時原因保持未知，需核對Windows事件。'}

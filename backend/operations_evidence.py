"""Local operational evidence, separate from process readiness and data acceptance."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from service_watchdog import watchdog_status

ROOT = Path(__file__).resolve().parents[1]
STARTED_AT = datetime.now(timezone.utc).isoformat()
try:
    CODE_REVISION = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True, timeout=3).strip()
except (OSError, subprocess.SubprocessError):
    CODE_REVISION = 'unknown'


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

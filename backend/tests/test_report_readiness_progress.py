import asyncio
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from scripts import send_daily_tw_report_email as report


def sample(ready=False):
    return report.DataReadiness(ready, False, '2026-11-10', '', True, 0, 0, None,
        '2026-11-10', '2026-11-10', 100 if ready else 0.94, 18, 2030,
        [] if ready else ['daily K coverage below 99%'])


def test_wait_persists_failed_check_before_sleep(monkeypatch, tmp_path, capsys):
    path = tmp_path / 'readiness.json'
    monkeypatch.setattr(report, 'check_data_readiness', lambda **kw: sample())
    def sleep(seconds):
        data = json.loads(path.read_text(encoding='utf-8'))
        assert not data['ready'] and data['stock_kline_ready_pct'] == 0.94
        assert 'Waiting' in capsys.readouterr().out
        raise RuntimeError('end test after first persisted check')
    monkeypatch.setattr(report.time, 'sleep', sleep)
    with pytest.raises(RuntimeError, match='end test'):
        report.wait_for_data_ready(base_url='http://test', report_date='2026-11-10',
            timeout_minutes=180, check_interval_seconds=300, min_stock_kline_ready_pct=99,
            progress_path=path)


@pytest.mark.parametrize('ready', [False, True])
def test_check_only_never_builds_or_delivers(monkeypatch, tmp_path, ready):
    monkeypatch.setattr(report, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(report, '_load_dotenv', lambda *a: None)
    monkeypatch.setattr(report, 'skip_closed_report', lambda d: False)
    monkeypatch.setattr(report.sys, 'argv', ['report', '--date', '2026-11-10', '--check-data-only', '--skip-data-ready-wait'])
    monkeypatch.setattr(report, 'check_data_readiness', lambda **kw: sample(ready))
    monkeypatch.setattr(report, 'build_report', lambda **kw: pytest.fail('Must not build/send'))
    assert report.main() == (0 if ready else 2)
    assert json.loads((tmp_path/'log/report_readiness_2026-11-10.json').read_text())['ready'] is ready
    assert len(list((tmp_path/'log').iterdir())) == 1


def test_direct_fallback_timeout_closes_pool(monkeypatch):
    import database
    closed = []
    class StalledDatabase:
        async def connect(self): await asyncio.Event().wait()
        async def close(self): closed.append(True)
    monkeypatch.setattr(database, 'Database', StalledDatabase)
    original = asyncio.timeout
    monkeypatch.setattr(report.asyncio, 'timeout', lambda seconds: original(0.01))
    errors = []
    assert report._fetch_analysis_coverage_direct('1d', errors, '2026-11-10') is None
    assert closed == [True] and 'TimeoutError' in errors[0]

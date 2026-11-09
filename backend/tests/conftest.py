from contextlib import asynccontextmanager
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient


BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import main  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_paper_checkpoints(monkeypatch, tmp_path):
    monkeypatch.setenv('PAPER_BOT_GAP_POLICY','pause')
    from market_news_service import market_news_service
    monkeypatch.setattr(market_news_service.store, 'path', tmp_path/'market-news.sqlite3')
    monkeypatch.setattr(market_news_service, 'collectors', {})
    monkeypatch.setattr(market_news_service, '_task', None)
    monkeypatch.setattr(market_news_service, 'enricher', None)
    import paper_trading.checkpoint as checkpoint
    monkeypatch.setattr(checkpoint, 'DEFAULT_DIR', tmp_path / 'paper-checkpoints')
    import calendar_monitor,asset_benchmark,strategy_ledger
    monkeypatch.setattr(calendar_monitor,'DIRECTORY',tmp_path/'calendar-maintenance')
    monkeypatch.setattr(asset_benchmark,'ROOT',tmp_path/'benchmarks')
    monkeypatch.setattr(strategy_ledger,'LEDGER_PATH',tmp_path/'ledger.sqlite3')
    import stock_research_settings
    monkeypatch.setattr(stock_research_settings,'PATH',tmp_path/'research-settings.json')


@asynccontextmanager
async def _noop_lifespan(_app):
    yield


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main.app.router, "lifespan_context", _noop_lifespan)
    with TestClient(main.app) as test_client:
        yield test_client

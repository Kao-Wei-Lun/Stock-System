from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from routers import paper_trading as api


@pytest.mark.anyio
async def test_runtime_error_is_persisted_and_list_detail_state_agree(monkeypatch):
    record = {'id': 4, 'status': 'running', 'bar_count': 0, 'error_message': None}
    state = {'bot_id': 4, 'status': 'error', 'bar_count': 1409,
             'checkpoint': {'error': '離線期間持倉／委託存在缺棒，需核對後續接'}}
    async def update(bot_id, patch, **kwargs):
        record.update(patch)
    db = SimpleNamespace(list_paper_trading_bots=AsyncMock(return_value=[record]),
                         get_paper_trading_bot=AsyncMock(return_value=record),
                         update_paper_trading_bot=AsyncMock(side_effect=update))
    monkeypatch.setattr(api, 'db', db)
    monkeypatch.setattr(api, '_active_bots', {4: SimpleNamespace(get_state=lambda: state)})
    assert (await api.list_paper_trading_bots(account_id=None))['items'][0]['status'] == 'error'
    assert (await api.get_paper_trading_bot(4))['error_message'] == state['checkpoint']['error']
    assert (await api.get_paper_trading_bot_state(4))['status'] == 'error'
    assert db.update_paper_trading_bot.await_count == 1  # No repeated writes for unchanged polls.
    assert record['bar_count'] == 1409


@pytest.mark.anyio
async def test_recovered_instance_clears_old_error_but_does_not_reset_strategy(monkeypatch):
    record = {'id': 4, 'status': 'error', 'error_message': 'old', 'strategy_config': {'strategy_type': 'v2'}}
    update = AsyncMock()
    monkeypatch.setattr(api, 'db', SimpleNamespace(update_paper_trading_bot=update))
    monkeypatch.setattr(api, '_active_bots', {})
    result = await api._sync_bot_runtime(record, {'status': 'running', 'bar_count': 2})
    assert result['error_message'] is None and result['strategy_config'] == record['strategy_config']
    assert set(update.call_args.args[1]) == {'status', 'bar_count', 'error_message'}


@pytest.mark.anyio
async def test_no_instance_does_not_invent_status_or_modify_history(monkeypatch):
    monkeypatch.setattr(api, '_active_bots', {})
    record = {'id': 4, 'status': 'stopped', 'bar_count': 100}
    assert await api._sync_bot_runtime(record) == record

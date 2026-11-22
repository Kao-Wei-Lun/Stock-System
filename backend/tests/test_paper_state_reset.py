from contextlib import asynccontextmanager
from unittest.mock import Mock
import pytest
from scripts.reset_paper_bot_state import reset_selected, normalize_ids, checkpoint_files, TABLES


def test_reset_includes_only_selected_bots_abandoned_unique_temps(tmp_path):
    selected = tmp_path / '.7.deadwriter.tmp'
    other = tmp_path / '.8.activewriter.tmp'
    selected.write_text('partial checkpoint')
    other.write_text('another bot')
    assert checkpoint_files(tmp_path, [7]) == [selected]
    assert other.exists()


class Db:
    def __init__(self, fail=False):
        self.commands = []
        self.fail = fail
        self.committed = self.rolled_back = False

    async def _fetchall(self, sql, params):
        if 'COUNT(*)' in sql:
            return [{'n': 3}]
        return [{'id': 4, 'mode': 'realtime', 'name': 'keep', 'strategy_config_json': '{"strategy_type":"v1"}'}]

    async def _execute(self, sql, params):
        self.commands.append((sql, params))
        if self.fail:
            raise RuntimeError('db failed')

    @asynccontextmanager
    async def transaction(self):
        try:
            yield
            self.committed = True
        except Exception:
            self.rolled_back = True
            raise


@pytest.mark.anyio
async def test_preview_then_targeted_reset_keeps_configuration_and_other_bots(tmp_path):
    for name in ('4.json', '4.tmp', '4.rollover-abc.json', '5.json', '14.json', 'unrelated.json'):
        (tmp_path / name).write_text('old')
    recovery = tmp_path / 'recovery'
    recovery.mkdir()
    for name in ('4.json', '5.json'):
        (recovery / name).write_text('prior experiment')
    db, guard = Db(), Mock()
    preview = await reset_selected(db, [4], tmp_path, guard=guard, recovery_folder=recovery)
    assert not db.commands and (tmp_path / '4.json').exists()
    assert preview['recovery_files'] == ['4.json'] and (recovery / '4.json').exists()
    result = await reset_selected(db, [4], tmp_path, apply=True, guard=guard, recovery_folder=recovery)
    assert result['verified'] and result['config_sha256'] == preview['config_sha256']
    assert db.committed and not db.rolled_back
    assert sorted(p.name for p in tmp_path.iterdir()) == ['14.json', '5.json', 'recovery', 'unrelated.json']
    assert sorted(p.name for p in recovery.iterdir()) == ['5.json']
    assert len(db.commands) == len(TABLES) + 1
    for sql, params in db.commands:
        assert 'owner_id' in sql and params[-2:] == (1, 4)
        assert 'strategy_config_json' not in sql and 'paper_trading_accounts' not in sql


@pytest.mark.anyio
async def test_db_failure_preserves_files_and_service_guard_blocks_reset(tmp_path):
    path = tmp_path / '4.json'
    path.write_text('old')
    db = Db(fail=True)
    with pytest.raises(RuntimeError, match='db failed'):
        await reset_selected(db, [4], tmp_path, apply=True, guard=lambda: None)
    assert db.rolled_back and path.read_text() == 'old'
    db = Db()
    with pytest.raises(RuntimeError, match='running'):
        await reset_selected(db, [4], tmp_path, apply=True, guard=Mock(side_effect=RuntimeError('running')))
    assert not db.commands and path.exists()


@pytest.mark.anyio
async def test_missing_bot_does_not_modify_files_or_database(tmp_path):
    db = Db()
    with pytest.raises(ValueError, match='找不到'):
        await reset_selected(db, [4, 5], tmp_path, apply=True, guard=lambda: None)
    assert not db.commands


def test_invalid_ids_and_directory_in_place_of_checkpoint_fail(tmp_path):
    for ids in ([], [0], [-4]):
        with pytest.raises(ValueError):
            normalize_ids(ids)
    (tmp_path / '4.json').mkdir()
    with pytest.raises(ValueError):
        checkpoint_files(tmp_path, [4])


def test_real_guard_requires_supervisor_shutdown_not_just_free_port(monkeypatch):
    from scripts.reset_paper_bot_state import assert_service_stopped
    import service_supervisor
    state = {'status': 'free', 'state': {}}
    monkeypatch.setattr(service_supervisor.LocalServiceSupervisor, 'status', lambda self: state)
    assert_service_stopped()
    state['state'] = {'status': 'running'}
    with pytest.raises(RuntimeError, match='尚未完全結束'):
        assert_service_stopped()
    state.update(status='collision', state={})
    with pytest.raises(RuntimeError, match='歸屬未確認'):
        assert_service_stopped()

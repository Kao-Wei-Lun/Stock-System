import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest

from paper_trading import checkpoint
from paper_trading.bot_runner import PaperTradingBot, BotStatus


def make_bot(folder, bot_id=71):
    bot = PaperTradingBot(bot_id=bot_id, tx_symbol='TXK6', tmf_symbol='TMFK6')
    checkpoint.enable(bot, folder)
    return bot


def read_checked(path):
    envelope = json.loads(path.read_bytes())
    assert envelope['sha256'] == hashlib.sha256(checkpoint.canonical(envelope['data'])).hexdigest()
    return checkpoint.decode(envelope['data']['state'])


def test_simultaneous_writers_cannot_share_a_renamed_temporary_file(tmp_path, monkeypatch):
    # Deliberately use different instances/locks to test the filesystem guarantee
    # independently of the normal single-owner runtime protection.
    first, second = make_bot(tmp_path), make_bot(tmp_path)
    first._bar_count, second._bar_count = 17, 29
    first.strategy.test_payload, second.strategy.test_payload = 'A' * 150_000, 'B' * 10
    gate = Barrier(2)
    replace = Path.replace
    names = []

    def overlap(path, target):
        first_attempt = path.name not in names
        names.append(path.name)
        # Synchronize initial writers only. A legitimate Windows sharing retry
        # happens after its peer finished and cannot rendezvous a second time.
        if first_attempt:
            gate.wait(timeout=5)
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', overlap)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(checkpoint.save, bot) for bot in (first, second)]
        for future in futures:
            future.result(timeout=10)
    state = read_checked(tmp_path / '71.json')
    assert state['_bar_count'] in (17, 29)
    assert state['strategy'].test_payload == ('A' * 150_000 if state['_bar_count'] == 17 else 'B' * 10)
    assert len(set(names)) == 2
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('failure', ['fsync', 'replace'])
def test_failed_publication_preserves_last_good_file_and_cleans_own_temp(tmp_path, monkeypatch, failure):
    bot = make_bot(tmp_path)
    checkpoint.save(bot)
    original = (tmp_path / '71.json').read_bytes()
    unrelated = tmp_path / '71.tmp'
    unrelated.write_bytes(b'not-owned-by-this-save')
    bot._bar_count = 99

    def fail(*args):
        raise OSError('simulated storage failure')

    monkeypatch.setattr(checkpoint.os if failure == 'fsync' else Path,
                        'fsync' if failure == 'fsync' else 'replace', fail)
    with pytest.raises(OSError):
        checkpoint.save(bot)
    assert (tmp_path / '71.json').read_bytes() == original
    assert read_checked(tmp_path / '71.json')['_bar_count'] == 0
    assert list(tmp_path.glob('*.tmp')) == [unrelated]


@pytest.mark.parametrize('failures', [2, 10])
def test_windows_sharing_errors_are_bounded_and_never_truncate(tmp_path, monkeypatch, failures):
    bot = make_bot(tmp_path)
    checkpoint.save(bot)
    original = (tmp_path / '71.json').read_bytes()
    replace = Path.replace
    attempts = []

    def intermittent(path, target):
        attempts.append(path)
        if len(attempts) <= failures:
            raise PermissionError('sharing violation')
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', intermittent)
    monkeypatch.setattr(checkpoint.time, 'sleep', lambda _: None)
    bot._bar_count = 88
    if failures > 3:
        with pytest.raises(PermissionError):
            bot.save_checkpoint()
        assert bot.status == BotStatus.ERROR
        assert (tmp_path / '71.json').read_bytes() == original
        assert len(attempts) == 4
    else:
        bot.save_checkpoint()
        assert read_checked(tmp_path / '71.json')['_bar_count'] == 88
        assert len(attempts) == 3
    assert not list(tmp_path.glob('*.tmp'))


def test_snapshot_cannot_race_with_candle_mutation(tmp_path, monkeypatch):
    bot = make_bot(tmp_path)
    bot.start()
    old_cash = bot.account.cash
    encoding, release, attempted, mutated = Event(), Event(), Event(), Event()
    encode = checkpoint.encode
    first = True

    def paused_encode(value, memo=None):
        nonlocal first
        if first:
            first = False
            encoding.set()
            assert release.wait(5)
        return encode(value, memo)

    def mutate(*args, **kwargs):
        bot.account.cash = 42
        mutated.set()

    def candle():
        attempted.set()
        bot.process_candle('TXK6', {'date': '2026-11-09T09:00:00+08:00',
            'open': 20000, 'high': 20001, 'low': 19999, 'close': 20000, 'volume': 1}, is_partial=True)

    monkeypatch.setattr(checkpoint, 'encode', paused_encode)
    monkeypatch.setattr(bot, '_process_tx_candle', mutate)
    with ThreadPoolExecutor(2) as pool:
        saved = pool.submit(checkpoint.save, bot)
        assert encoding.wait(5)
        changed = pool.submit(candle)
        try:
            assert attempted.wait(5)
            assert not mutated.wait(0.1)
        finally:
            release.set()
        saved.result(timeout=5)
        changed.result(timeout=5)
    assert bot.account.cash == 42
    assert read_checked(tmp_path / '71.json')['account'].cash == old_cash


def test_stopped_or_failed_bot_ignores_late_websocket_callbacks():
    for status in (BotStatus.STOPPED, BotStatus.ERROR):
        bot = PaperTradingBot(bot_id=71)
        bot.status = status
        bot._on_ws_message({'event': 'data', 'channel': 'trades',
            'data': {'symbol': 'TMF', 'price': 20000, 'volume': 1, 'time': 1794186000000000}})
        assert bot._tick_aggregator == {}

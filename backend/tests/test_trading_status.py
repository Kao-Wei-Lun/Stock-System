import pytest
from trading_status import classify_exclusions
from database.trading_status_schema import TABLES, plan
from database.migrations import SchemaState


def event(kind, start, end=None, **extra):
    return dict(ticker='2330.TW',kind=kind,effective_from=start,effective_to=end,
                verified=True,source='official',source_url='https://www.twse.com.tw',**extra)


@pytest.mark.parametrize('rows,day,reason', [
    ([event('delisted','2026-10-15')], '2026-10-14', None),
    ([event('delisted','2026-10-15')], '2026-10-15', 'delisted'),
    ([event('listed','2026-10-15')], '2026-10-14', 'not_yet_listed'),
    ([event('listed','2026-10-15')], '2026-10-15', None),
    ([event('suspended','2026-10-14T08:00:00','2026-10-16T08:00:00')], '2026-10-15', 'suspended'),
    ([event('suspended','2026-10-14T08:00:00','2026-10-16T08:00:00')], '2026-10-16', None),
    ([event('suspended','2026-10-15T10:00:00','2026-10-16T08:00:00')], '2026-10-15', None),
    ([event('suspended','2026-10-15T08:00:00','2026-10-15T12:00:00')], '2026-10-15', None),
    ([event('delisted','2025-10-15'),event('listed','2026-10-15')], '2026-10-16', None),
    ([], '2026-10-15', None),
])
def test_lifecycle_uses_report_date_and_full_session(rows, day, reason):
    excluded, conflicts = classify_exclusions(['2330.TW'], rows, day)
    assert not conflicts
    assert excluded.get('2330.TW', {}).get('reason') == reason


def test_valid_bar_conflict_never_disappears_and_reasons_are_disjoint():
    rows=[event('delisted','2026-10-14'),event('suspended','2026-10-14')]
    excluded, conflicts=classify_exclusions(['2330.TW'], rows, '2026-10-15', ['2330.TW'])
    assert not excluded and conflicts[0]['reason']=='delisted'
    excluded,_=classify_exclusions(['2330.TW'],rows,'2026-10-15')
    assert len(excluded)==1 and excluded['2330.TW']['reason']=='delisted'


def test_unverified_evidence_cannot_remove_security():
    row=event('delisted','2026-10-14');row['verified']=False
    assert classify_exclusions(['2330.TW'],[row],'2026-10-15')==({},[])


def test_migration_adds_only_two_tables_and_is_idempotent():
    assert len(plan(SchemaState(set(),{},{})))==2
    assert plan(SchemaState(set(TABLES),{},{}))==[]
    assert all('DROP ' not in sql and 'DELETE ' not in sql for sql in TABLES.values())

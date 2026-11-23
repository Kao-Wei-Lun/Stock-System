import json
import pytest
from minute_archive import MinuteArchive
from minute_eligibility import evidence
from stock_research_settings import settings
from test_minute_evidence import evidence as bar, published
from stock_minute_dataset import select_observations


def test_archive_immutable_pagination_and_integrity(tmp_path):
    archive=MinuteArchive(tmp_path)
    a=published(bar());b={**a,'observation_id':'b','bar_start':'2026-10-27T09:01:00+08:00'}
    assert archive.save([a,b])==2
    assert archive.save([{**a,'close':999}])==0
    args=('2330.TW','2026-10-27T09:00:00+08:00','2026-10-27T13:25:00+08:00')
    assert archive.read(*args,limit=1)==[a]
    assert archive.read(*args,limit=1,after=(a['bar_start'],a['observation_id']))==[b]
    blob=next(tmp_path.rglob('*.gz'));blob.write_bytes(b'broken')
    with pytest.raises((ValueError,OSError)):archive.read(*args)


def test_archive_does_not_publish_pending(tmp_path):
    archive=MinuteArchive(tmp_path)
    assert archive.save([bar()])==0


def test_contract_verification_is_not_a_price_revision_or_backdated():
    known=published(bar());unknown={**known,'observation_id':'old','timestamp_verified':False,'volume_unit':'unknown','volume_shares':None,'available_at':'2026-10-27T09:02:00+08:00'}
    assert select_observations([unknown,known],cutoff='2026-10-27T09:02:30+08:00',mode='as_observed')[0]['quality']=='unknown'
    assert select_observations([unknown,known],cutoff='2026-10-27T09:04:00+08:00',mode='as_observed')[0]['quality']=='valid_bar'
    unknown['close']=99
    assert select_observations([unknown,known],cutoff='2026-10-27T09:04:00+08:00',mode='as_observed')[0]['quality']=='conflict'


def test_eligibility_conflict_and_dated_evidence():
    row={'ticker':'2330.TW','source':'twse','source_url':'https://www.twse.com.tw','event_key':'fixture','reason':'suspended'}
    manifest={'available_at':'2026-10-27T17:00:00+08:00','dated_eligibility':{'exclusions':[row]}}
    excluded,_,_=evidence(manifest,'2330.TW','2026-10-27')
    assert excluded[0]['verified']
    assert evidence(manifest,'2330.TW','2026-10-27',[{'quality':'valid_bar'}])== ((),(),['eligibility_conflicts_with_trades'])
    assert evidence(manifest,'0050.TW','2026-10-27')==((),(),[])
    manifest['dated_eligibility']['exclusions']=[{**row,'source':'fubon_close_snapshot','reason':'no_trade'}]
    assert evidence(manifest,'2330.TW','2026-10-27')[1][0]['volume_end']==0


def test_invalid_settings_fail_closed_without_deleting_evidence(tmp_path):
    path=tmp_path/'settings.json';path.write_text('{')
    assert settings(path)['minute_capture'] is False
    path.write_text(json.dumps({'minute_budget_bytes':0,'execution_research':'yes','minute_collection':False}))
    result=settings(path)
    assert result['minute_budget_bytes']>0 and result['execution_research'] is False
    assert result['minute_collection'] is False


def test_independent_aggregation_verifies_label_and_rejects_ambiguous():
    from stock_minute_capability import verify_labels
    from datetime import datetime,timedelta
    start=datetime.fromisoformat('2026-10-20T09:00:00+08:00')
    one={'data':[{'date':(start+timedelta(minutes=i)).isoformat(),'open':100+i,'high':101+i,'low':99+i,'close':100+i,'volume':i+1} for i in range(20)]}
    five={'data':[{'date':one['data'][i]['date'],'open':100+i,'high':105+i,'low':99+i,'close':104+i,'volume':sum(range(i+1,i+6))} for i in range(0,20,5)]}
    assert verify_labels(one,five)['timestamp_label']=='start'
    five['data'][0]['volume']=0
    assert verify_labels(one,five)['timestamp_label']=='unknown'


def test_research_backup_restore_and_corruption(tmp_path):
    from research_backup import create,verify,drill
    source=tmp_path/'source';archive=MinuteArchive(source/'minute_evidence');archive.save([published(bar())])
    backup=tmp_path/'backup';result=create(source,backup)
    assert len(result['files'])==2 and verify(backup)['status']=='passed'
    assert drill(backup)['production_writes'] is False
    next(backup.rglob('*.gz')).write_bytes(b'corrupt')
    with pytest.raises(ValueError):verify(backup)
    fresh=tmp_path/'fresh'
    create(source,fresh,previous=backup)
    assert verify(fresh)['status']=='passed'
    assert next(fresh.rglob('*.gz')).read_bytes()==next(source.rglob('*.gz')).read_bytes()


def test_closed_day_backup_receipt_and_runtime_database(tmp_path):
    import sqlite3
    from contextlib import closing
    from evidence_backup_schedule import EvidenceBackupSchedule

    runtime=tmp_path/'.runtime'
    runtime.mkdir()
    with closing(sqlite3.connect(runtime/'market-intelligence.sqlite3')) as conn:
        conn.execute('CREATE TABLE records(name TEXT)')
        conn.execute("INSERT INTO records VALUES ('verified evidence')")
        conn.commit()
    log=tmp_path/'log'
    log.mkdir()
    (log/'signals_2026-11-20.json').write_text('[]',encoding='utf-8')
    (log/'signals_2026-11-23.json').write_text('[]',encoding='utf-8')
    (log/'opportunities').mkdir()
    (log/'opportunities/opportunities_2026-11-20.json').write_text('{}',encoding='utf-8')
    schedule=EvidenceBackupSchedule(tmp_path,tmp_path/'mysql',None)
    schedule._publish('2026-11-20')
    root=schedule.folder/'2026-11-20'
    assert not (root/'signals_2026-11-23.json').exists()
    with closing(sqlite3.connect(root/'runtime/market-intelligence.sqlite3')) as conn:
        assert conn.execute('SELECT name FROM records').fetchone() == ('verified evidence',)
    health=schedule.health()['research_evidence']
    assert (root/'opportunities/opportunities_2026-11-20.json').is_file()
    assert health['file_count']==3 and health['restore_drill']['restored_to_isolated_directory']

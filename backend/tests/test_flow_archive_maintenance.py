import gzip
import json
from datetime import date
from pathlib import Path
import pytest

from flow_archive_io import read_json, files, stat
from flow_archive_maintenance import maintain, maintenance_lock
from flow_storage import storage_status, check_storage
from flow_review import FlowReview, archive_frame
from afterhours_review import frames


def fixture(root,day='2026-10-20'):
    path=root/'capital_flow'/day/'0915.json';path.parent.mkdir(parents=True,exist_ok=True)
    value={'as_of':day+'T09:15:00+08:00','available_at':day+'T09:16:00+08:00',
        'availability_status':'known','source_cutoffs':{'TSE':day+'T09:15:00+08:00'},'windows':{},'text':'證據'*1000}
    path.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')
    index=root/'flow_review_index'/(day+'.json');index.parent.mkdir(exist_ok=True)
    index.write_text(json.dumps({'points':{'0915.json':{'cutoff':value['available_at'],'as_of':value['as_of']}}}),encoding='utf-8')
    return path,value


def test_lossless_migration_preserves_cutoff_timeline_and_no_rewrite(tmp_path):
    path,value=fixture(tmp_path);raw=path.read_bytes();service=FlowReview(tmp_path)
    before=service.timeline('2026-10-20');preview=maintain(tmp_path)
    assert preview['remaining_files']==1 and path.read_bytes()==raw
    result=maintain(tmp_path,apply=True)
    assert result['processed']==1 and result['compressed_bytes']<result['raw_bytes']
    assert not path.exists() and gzip.decompress(path.with_name(path.name+'.gz').read_bytes())==raw
    assert read_json(path)==value and files(path.parent)==[path] and stat(path).st_size>0
    assert service.timeline('2026-10-20')==before
    assert service.calendar(date(2026,10,20),date(2026,10,20))['items'][0]['archive_exists']
    assert service.snapshot('2026-10-20','2026-10-20T09:17:00+08:00','as_observed')['review_valid']
    assert not service.snapshot('2026-10-20','2026-10-20T09:15:00+08:00','as_observed')['review_valid']
    assert frames(tmp_path,'capital_flow','2026-10-20','2026-10-20T09:17:00+08:00','as_observed')==[value]
    archive_frame(tmp_path,'2026-10-20','0915.json',{'wrong':True})
    assert read_json(path)==value and not path.exists()
    assert maintain(tmp_path,apply=True)['processed']==0


def test_skip_current_mutable_and_bounded_batch(tmp_path):
    fixture(tmp_path);current,_=fixture(tmp_path,'2026-10-21')
    latest=tmp_path/'capital_flow'/'latest.json';latest.write_text('{}')
    result=maintain(tmp_path,apply=True,today=date(2026,10,21),max_files=1)
    assert result['processed']==1 and current.exists() and latest.exists()


def test_conflicting_or_corrupt_gzip_keeps_source(tmp_path):
    path,_=fixture(tmp_path);raw=path.read_bytes()
    path.with_name(path.name+'.gz').write_bytes(gzip.compress(b'wrong'))
    result=maintain(tmp_path,apply=True)
    assert result['status']=='error' and path.read_bytes()==raw


def test_restart_with_verified_duplicate_and_exclusive_lock(tmp_path):
    path,_=fixture(tmp_path)
    path.with_name(path.name+'.gz').write_bytes(gzip.compress(path.read_bytes()))
    assert files(path.parent)==[path]
    with maintenance_lock(tmp_path/'flow_storage') as acquired:
        assert acquired
        assert maintain(tmp_path,apply=True)['status']=='busy'
        assert path.exists()
    assert maintain(tmp_path,apply=True)['processed']==1


def test_budget_cache_reconfiguration_disk_guard_and_independent_telemetry(tmp_path,monkeypatch):
    path,_=fixture(tmp_path)
    telemetry=tmp_path/'history_quota';telemetry.mkdir();(telemetry/'state.json').write_text('{}')
    assert check_storage(tmp_path,budget_bytes=100000)['allowed']
    with pytest.raises(OSError):check_storage(tmp_path,budget_bytes=1)
    assert check_storage(tmp_path,scope='telemetry',budget_bytes=100)['used_bytes']==2
    used=storage_status(tmp_path)['used_bytes']
    assert storage_status(tmp_path,budget_bytes=int(used/.85))['warning_level']=='warning'
    assert storage_status(tmp_path,budget_bytes=int(used/.95))['warning_level']=='critical'
    from types import SimpleNamespace
    monkeypatch.setattr('flow_storage.shutil.disk_usage',lambda _:SimpleNamespace(free=1))
    assert storage_status(tmp_path)['reason']=='disk_free_low'
    result=maintain(tmp_path,apply=True)
    assert result['status']=='error' and path.exists()


def test_failed_publish_keeps_original(tmp_path,monkeypatch):
    path,_=fixture(tmp_path)
    from flow_archive_maintenance import compress_one
    def fail(*a):raise OSError('disk failure')
    monkeypatch.setattr('flow_archive_maintenance.os.replace',fail)
    with pytest.raises(OSError):compress_one(path,tmp_path)
    assert path.exists() and not list(path.parent.glob('*.packing'))


def test_storage_api_and_env_budget(client,monkeypatch,tmp_path):
    from routers import alerts
    monkeypatch.setattr(alerts.capital_flow_service,'folder',tmp_path)
    fixture(tmp_path)
    monkeypatch.setenv('FLOW_ARCHIVE_BUDGET_BYTES','1')
    response=client.get('/api/capital-flow/storage')
    assert response.status_code==200
    assert response.json()['reason']=='archive_budget_reached'
    assert response.json()['telemetry']['allowed']
    monkeypatch.setenv('FLOW_ARCHIVE_BUDGET_BYTES',str(64*1024**3))
    assert client.get('/api/capital-flow/storage').json()['status']=='healthy'


def test_conflict_isolated_from_other_days(tmp_path):
    path,_=fixture(tmp_path)
    other,_=fixture(tmp_path,'2026-10-21')
    path.with_name(path.name+'.gz').write_bytes(b'corrupt')
    result=maintain(tmp_path,apply=True)
    assert result['status']=='error' and result['processed']==1 and result['attempted']==2
    assert path.exists() and not other.exists() and len(result['failures'])==1


def test_listing_cannot_lose_frame_when_compression_finishes_between_scans(tmp_path,monkeypatch):
    path,_=fixture(tmp_path);original_glob=Path.glob;seen_gzip=False
    def racing_glob(folder,pattern):
        nonlocal seen_gzip
        if pattern.endswith('.gz'):
            seen_gzip=True
            return iter(list(original_glob(folder,pattern)))
        raw=list(original_glob(folder,pattern))
        path.with_name(path.name+'.gz').write_bytes(gzip.compress(path.read_bytes()))
        path.unlink()
        # If gzip was scanned first, the subsequent raw scan sees removal.
        return iter([] if seen_gzip else raw)
    monkeypatch.setattr(Path,'glob',racing_glob)
    assert files(path.parent)==[path]

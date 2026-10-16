import io
import json
from urllib.error import HTTPError, URLError
import pytest
import service_monitor as monitor


def ready():
    return {'ready':True,'components':{'database':{'connected':True},'frontend':{'available':True},
                                      'provider_warmup':{'state':'ready'}}}


def scheduler():
    return {'running':True,'active_count':18,'task_count':18,'failed_count':0,'unexpected_stopped_count':0}


def test_stale_process_record_cannot_hide_outage_and_next_sample_recovers(tmp_path):
    (tmp_path/'backend-service.json').write_text(json.dumps({'process_pid':123,'health':{'status':'healthy'}}))
    down = monitor.collect_snapshot(tmp_path,lambda path: {})
    assert down['status']=='error' and down['recorded_backend_pid']==123
    calls=[]
    def fetch(path):
        calls.append(path)
        return ready() if path=='/api/ready' else scheduler()
    up = monitor.collect_snapshot(tmp_path,fetch)
    assert up['status']=='healthy'
    assert calls==['/api/ready','/api/scheduler/health']


@pytest.mark.parametrize('patch',[{'active_count':17},{'failed_count':1},{'unexpected_stopped_count':1},
                                   {'business_failed_count':1},{'running':False},{'active_count':0,'task_count':0}])
def test_incomplete_or_failed_scheduler_is_visible(patch):
    snapshot=monitor.summarize(ready(),{**scheduler(),**patch})
    assert snapshot['status']=='warning' and not snapshot['scheduler_ok']


def test_warming_providers_are_not_reported_as_fully_healthy():
    data=ready();data['components']['provider_warmup']['state']='running'
    assert monitor.summarize(data,scheduler())['status']=='warning'


def test_http_503_diagnostics_and_connection_failure(monkeypatch):
    data={'ready':False,'components':{'database':{'connected':False}}}
    def unavailable(*args,**kwargs):
        raise HTTPError('http://127.0.0.1:8001/api/ready',503,'Unavailable',{},io.BytesIO(json.dumps(data).encode()))
    monkeypatch.setattr(monitor,'urlopen',unavailable)
    assert monitor.read_api('/api/ready')==data
    def disconnected(*args,**kwargs): raise URLError('refused')
    monkeypatch.setattr(monitor,'urlopen',disconnected)
    assert monitor.read_api('/api/ready')=={}


def test_once_returns_failure_without_exposing_unneeded_provider_fields(monkeypatch,capsys):
    data=ready();data['components']['database']['connected']=False
    data['components']['provider_warmup']['secret']='never-print-me'
    snapshot=monitor.summarize(data,scheduler())
    monkeypatch.setattr(monitor,'collect_snapshot',lambda:snapshot)
    assert monitor.main(['--once','--json'])==1
    output=capsys.readouterr().out
    assert 'never-print-me' not in output and json.loads(output)['status']=='error'

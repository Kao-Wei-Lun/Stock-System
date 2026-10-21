import importlib.util
from pathlib import Path
import json
from io import BytesIO
from urllib.error import HTTPError
import pytest

spec=importlib.util.spec_from_file_location('coverage_runtime_script',Path(__file__).resolve().parents[2]/'scripts'/'audit_market_coverage.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


@pytest.mark.parametrize('degraded,missing,expected',[(False,False,'deployed'),(True,False,'deployment_pending'),(False,True,'deployment_pending')])
def test_runtime_check_requires_new_api_and_completed_warmup(monkeypatch,degraded,missing,expected):
    def open_url(url,timeout):
        if url.endswith('/api/ready'):value={'ready':True,'degraded':degraded,'status':'ready_degraded' if degraded else 'ready'}
        elif url.endswith('/api/scheduler/health'):value={'running':True,'active_count':24,'status':'running','failed_count':0,'business_failed_count':0}
        elif missing:raise HTTPError(url,404,'Not Found',{},None)
        else:value={'runtime_version':'market-coverage-v1','status':'waiting','as_of':None}
        return BytesIO(json.dumps(value).encode())
    monkeypatch.setattr(module.urllib.request,'urlopen',open_url)
    assert module.check_runtime('http://127.0.0.1:8001')['status']==expected

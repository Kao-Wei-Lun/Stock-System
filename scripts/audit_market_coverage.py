"""Check live deployment or audit a dated collection without modifying market data."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from coverage_audit import audit_coverage
from market_coverage import VERSION


def check_runtime(base_url):
    checks={}
    for name,path in [('ready','/api/ready'),('scheduler','/api/scheduler/health'),('coverage','/api/market-coverage')]:
        try:
            with urllib.request.urlopen(base_url.rstrip('/')+path,timeout=10) as response:value=json.load(response)
            if name=='ready':checks[name]={'ok':value.get('ready') is True and value.get('status')=='ready' and not value.get('degraded'),
                                           'status':value.get('status'),'provider_state':value.get('components',{}).get('provider_warmup',{}).get('state')}
            elif name=='scheduler':checks[name]={'ok':value.get('running') is True and value.get('active_count',0)>0 and not value.get('failed_count') and not value.get('business_failed_count'),'status':value.get('status'),'active_count':value.get('active_count')}
            else:checks[name]={'ok':value.get('runtime_version')==VERSION,'runtime_version':value.get('runtime_version'),'sample_at':value.get('as_of'),'status':value.get('status')}
        except Exception as exc:checks[name]={'ok':False,'error':str(exc)}
    return {'status':'deployed' if all(c['ok'] for c in checks.values()) else 'deployment_pending','checks':checks,
            'notice':'啟用驗收不等於盤中資料完整；另以指定日期的封存進行連續性驗收。'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',type=date.fromisoformat,default=date.today())
    parser.add_argument('--log-dir',type=Path,default=ROOT/'log')
    parser.add_argument('--window',choices=['1','5','15'],default='5')
    parser.add_argument('--check-runtime',action='store_true')
    parser.add_argument('--base-url',default='http://127.0.0.1:8001')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    result=check_runtime(args.base_url) if args.check_runtime else audit_coverage(args.log_dir,args.date,window=args.window)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(text+'\n',encoding='utf-8')
    print(text)
    return 0 if result['status'] in ('passed','deployed','not_applicable') else 2


if __name__=='__main__':raise SystemExit(main())

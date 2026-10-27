"""Read-only deployment/day acceptance; never starts services or downloads quotes."""
import argparse
from datetime import date,datetime
import json
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from stock_bar_time import TZ
from tw_trading_calendar import calendar

KINDS=('stock','etf','etn','fund','reit')


def grade(rows,session,now,day):
    applicable=[r for r in rows if r.get('status')!='not_applicable']
    complete=sum(r.get('status')=='complete' for r in applicable)
    minutes=sum(r.get('applicable_minutes',265) for r in applicable)
    resolved=sum(r.get('resolved_minutes',0) for r in applicable)
    complete_pct=100*complete/len(applicable) if applicable else None
    coverage=100*resolved/minutes if minutes else None
    finished=day<str(now.date()) or (day==str(now.date()) and now.hour>=17)
    passed=bool(rows) and session=='open' and finished and complete_pct is not None and complete_pct>=95 and coverage is not None and coverage>=99
    return {'status':'passed' if passed else 'pending' if not finished else 'partial',
            'session':session,'universe_count':len(rows),'not_applicable':len(rows)-len(applicable),
            'complete_instrument_pct':complete_pct,'coverage_including_unassessed_pct':coverage,
            'unknown_count':sum(r.get('status')=='unknown' for r in applicable),
            'notice':'09:00–13:25，包含開盤所需分鐘、排除收盤集合競價；未知標的保留265分鐘，不以已稽核部分冒充全母體完整。來源事後取得不代表盤中當時已知。'}


def audit(day,get):
    now=datetime.now(TZ);date.fromisoformat(day)
    if day>str(now.date()):raise ValueError('future_date')
    ready=get('/api/ready');health=get('/api/scheduler/health');minute=get('/api/market-data/minutes/health')
    results=[]
    for market in ('TSE','OTC'):
        for kind in KINDS:
            rows=[];page=1
            while True:
                value=get('/api/market-data/minutes/coverage?'+urlencode({'date':day,'market':market,'type':kind,'page':page,'page_size':200}))
                rows+=value['items']
                if len(rows)>=value['total'] or not value['items']:break
                page+=1
                if page>50:raise ValueError('coverage_page_limit')
            results.append({'market':market,'instrument_type':kind,**grade(rows,calendar.session(day)['status'],now,day)})
    runtime_ok=(ready.get('ready') is True and not ready.get('degraded') and bool(ready.get('research_capabilities')) and
                health.get('status')=='running' and health.get('task_count',0)>0 and health.get('active_count')==health.get('task_count') and
                all(health.get(k,0)==0 for k in ('failed_count','unexpected_stopped_count','business_failed_count')))
    populated=[r for r in results if r['universe_count']]
    return {'schema_version':'minute-rollout-audit-v1','checked_at':now.isoformat(),'date':day,
            'runtime_ready':runtime_ok,'minute_runtime':minute.get('runtime'),'jobs':minute.get('jobs'),'quota':minute.get('quota'),
            'production_data_status':'passed' if runtime_ok and populated and all(r['status']=='passed' for r in populated) else 'partial',
            'groups':results,'natural_intraday_observation':'not_proven_by_afterhours_minute_archive',
            'strategy_evidence':'insufficient_evidence','mutations':False}


def main():
    p=argparse.ArgumentParser();p.add_argument('--date',required=True);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    def get(path):
        with urlopen('http://127.0.0.1:8001'+path,timeout=20) as r:return json.load(r)
    try:value=audit(args.date,get)
    except Exception as exc:value={'date':args.date,'production_data_status':'failed','error_type':type(exc).__name__,'mutations':False}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(value,ensure_ascii=False))
    return 0 if value['production_data_status']=='passed' else 2


if __name__=='__main__':raise SystemExit(main())

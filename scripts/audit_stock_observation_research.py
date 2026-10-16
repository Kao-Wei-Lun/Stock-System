"""Audit timestamped evidence before attempting strategy-return comparisons."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from opportunity_research import RULES, VERSION


def audit(folder, as_of):
    folder=Path(folder);records=[];days=set();events=set();historical=[]
    for path in sorted((folder/'opportunity_queue').glob('candidates_*.json')):
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('date','')>=as_of:continue  # Only completed days.
        days.add(value['date'])
        records.append({'file':str(path.relative_to(folder)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'count':len(value.get('items',[]))})
    for path in sorted((folder/'opportunities').glob('opportunities_*.json')):
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('date','')>=as_of:continue
        for row in value.get('items',[]):
            result=row.get('opening_retest') or {}
            if row.get('created_at') and result.get('status')=='confirmed_observation':events.add((row['ticker'],value['date'],result.get('bar_time')))
    for path in sorted((folder/'market_discovery').glob('signals_*.json')):
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('date','')>=as_of:continue
        historical.append({'date':value['date'],'count':len(value.get('items',[])),'as_of':value.get('as_of'),
                           'usable_for_first_seen_backtest':False,'reason':'舊收盤候選缺乏首次入選時刻，不假設盤中已知'})
    return {'version':VERSION,'as_of':as_of,'rules':RULES,'completed_forward_days':len(days),'observed_retest_events':len(events),
            'gate':{'minimum_forward_days':20,'minimum_completed_independent_events':50,'passed':False},
            'conclusion':'研究資料尚不足以驗證成本後效果，維持僅觀察；未調參或宣稱勝率提升。',
            'net_expectancy':None,'drawdown':None,'slippage_sensitivity':None,'evidence':records,'legacy_discovery':historical,
            'notice':'觀察觸發不是成交。達到最低樣本門檻仍須完整分段與集中度驗證，不能自動啟用策略。'}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--log-dir',default='log');p.add_argument('--as-of',required=True);p.add_argument('--output',required=True)
    args=p.parse_args();result=audit(args.log_dir,args.as_of)
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('completed_forward_days','observed_retest_events','conclusion')},ensure_ascii=False))

"""Read-only continuity audit; a partial day can never pass a full-day check."""
from collections import Counter
from datetime import date, datetime, time
from pathlib import Path
import json

from market_coverage import VERSION, LEGACY_VERSION, fresh
from stock_bar_time import TZ, instant
from tw_trading_calendar import calendar


def audit_coverage(folder, day, now=None, window='5'):
    day=date.fromisoformat(str(day));now=instant(now or datetime.now(TZ))
    if str(window) not in ('1','5','15'):raise ValueError('window must be 1, 5 or 15')
    # At exactly 13:25 the closing auction starts on both cash markets.
    start=datetime.combine(day,time(9,15),TZ);end=datetime.combine(day,time(13,25),TZ)
    full_day=now>=end
    session=calendar.session(day)['status']
    report={'version':'market-coverage-audit-v3','date':str(day),'checked_at':now.isoformat(),
            'metric_notice':'v1 沿用近期有效報價；v2 檢查新鮮快照的可觀測報價，另保留近期報價合格數。不同口徑不可直接視為改善幅度。',
            'start':start.isoformat(),'end':end.isoformat(),'window_minutes':str(window),
            'full_day':full_day,'session':session,'thresholds':{'sample_pct':95,'valid_sample_pct':95,'each_market_pct':90,'max_gap_seconds':95},
            'scope':'09:15 起至 13:25 前的連續交易時段：上市與上櫃有效普通股名冊、快照區間。排除開盤暖機與收盤集合競價；不代表所有交易時段、官方全商品或全市場逐筆完整性。'}
    if session!='open':return {**report,'status':'not_applicable','reason':'非已確認交易日，不能宣稱通過盤中驗收。'}
    slots=int((end-start).total_seconds()//60)
    minutes=max(0,min(slots,int((now-start).total_seconds()//60)+1))
    if minutes==0:return {**report,'status':'not_started','expected_samples':0,'reason':'尚未到達驗收時段。'}
    limit=min(end,now);samples={};corrupt=0
    first_slot,closing_slot=start.strftime('%H%M'),end.strftime('%H%M')
    for path in sorted((Path(folder)/'market_coverage'/str(day)).glob('*.json')):
        if len(path.stem) == 4 and path.stem.isascii() and path.stem.isdigit():
            if not first_slot <= path.stem < closing_slot:
                continue
        try:
            value=json.loads(path.read_text(encoding='utf-8'));stamp=instant(value['as_of'])
            if stamp.date()!=day or stamp>now or stamp<start or stamp>=end:continue
            if value.get('version') not in (VERSION,LEGACY_VERSION):continue
            samples[stamp.replace(second=0,microsecond=0)]=value
        except (OSError,ValueError,KeyError,TypeError):corrupt+=1
    seen=set();unique=[];good=0;legacy_good=0;versions=Counter();reasons=Counter();examples=[]
    for bucket,value in sorted(samples.items()):
        stamp=instant(value['as_of']);markets={m['market']:m for m in value.get('markets',[])}
        pair=tuple(markets.get(m,{}).get('source_at') for m in ('TSE','OTC'))
        failures=[]
        versions[value['version']]+=1
        legacy_quotes_ok=True
        if value['version']==VERSION and (value.get('source_errors') or value.get('flow_source_errors')):
            failures.append('採樣來源或名冊檢查失敗')
        if None in pair:failures.append('來源時間缺漏')
        elif pair in seen:failures.append('來源快照重複')
        else:seen.add(pair);unique.append(stamp)
        for code in ('TSE','OTC'):
            m=markets.get(code,{});w=m.get('windows',{}).get(str(window),{})
            if not all(fresh(m.get(k),stamp) for k in ('source_at','quote_source_at','breadth_as_of')):
                failures.append(code+' 來源過期或缺漏')
            legacy_quotes_ok = legacy_quotes_ok and bool(m.get('expected_stocks')) and (m.get('quote_coverage_pct') or 0)>=90
            metric = 'observation_coverage_pct' if value['version']==VERSION else 'quote_coverage_pct'
            if not m.get('expected_stocks') or (m.get(metric) or 0)<90:
                failures.append(code+(' 可觀測報價不足九成' if value['version']==VERSION else ' 名冊報價不足九成'))
            if (not w.get('diagnostics_available') or not w.get('expected_stocks')
                    or (w.get('coverage_pct') or 0)<90 or not fresh(w.get('end'),stamp)):
                failures.append(code+' 區間樣本不足九成或過期')
        if not failures:
            good+=1
            if legacy_quotes_ok:legacy_good+=1
        else:
            reasons.update(failures)
            if len(examples)<30:examples.append({'as_of':value['as_of'],'reasons':failures})
    # Include the leading/trailing unobserved intervals, not only internal gaps.
    points=[start]+unique+[limit]
    gaps = [(a, b, (b-a).total_seconds()) for a,b in zip(points,points[1:])]
    max_gap=max((max(0, seconds) for _, _, seconds in gaps),default=0)
    sample_pct=round(len(unique)/minutes*100,2);good_pct=round(good/minutes*100,2)
    # A mixed methodology day cannot stand in for a full deployment acceptance.
    passed=sample_pct>=95 and good_pct>=95 and max_gap<=95 and corrupt==0 and len(versions)==1
    return {**report,'status':'passed' if full_day and passed else 'failed' if full_day else 'collecting',
            'expected_samples':minutes,'collected_samples':len(samples),'distinct_source_samples':len(unique),
            'valid_samples':good,'sample_pct':sample_pct,'valid_sample_pct':good_pct,
            'recent_quote_qualified_samples':legacy_good,'sample_versions':dict(versions),
            'mixed_versions':len(versions)>1,
            'max_gap_seconds':round(max_gap,2),'corrupt_files':corrupt,
            'continuity_gaps':[
                {'after': a.isoformat(), 'before': b.isoformat(), 'seconds': round(seconds, 2)}
                for a, b, seconds in gaps if seconds > report['thresholds']['max_gap_seconds']
            ],
            'failure_sample_counts':dict(reasons),'examples':examples,
            'reason':'交易時段尚未結束，不宣稱全天通過。' if not full_day else '依封存的來源時刻及有效樣本驗收；非策略績效驗證。'}

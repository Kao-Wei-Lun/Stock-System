"""Reproducible prospective price-observation audit, not an execution backtest."""
from collections import Counter,defaultdict
from pathlib import Path
from statistics import mean,median
import hashlib
import json
from capital_flow import finite
from flow_research import VERSION,RULES,PRESSURE_RULES,PRESSURE_VERSION
from stock_bar_time import instant
from tw_trading_calendar import calendar

HORIZONS=(1,3,5,10)


def distribution(values, costs):
    return {'count':len(values),'mean_pct':mean(values) if values else None,
            'median_pct':median(values) if values else None,'minimum_pct':min(values) if values else None,
            'maximum_pct':max(values) if values else None,
            'positive_price_proportion':sum(v>0 for v in values)/len(values) if values else None,
            'cost_scenarios':[{'round_trip_bps':cost,'mean_price_change_less_assumed_cost_pct':mean(values)-cost/100 if values else None,
                              'positive_proportion':sum(v>cost/100 for v in values)/len(values) if values else None} for cost in costs]}


def audit(folder, cutoff, price_payload=None, costs=(10,30,50), holdout_from=None, experiment='flow_research'):
    cutoff=instant(cutoff);folder=Path(folder);rows=[];evidence=[]
    if experiment not in ('flow_research','flow_activity','pressure_confirmation'):raise ValueError('未知研究群組')
    pressure_experiment = experiment=='pressure_confirmation'
    if pressure_experiment and holdout_from is None:
        holdout_from=PRESSURE_RULES['holdout_from']
    version,rules=VERSION,RULES
    if experiment=='flow_activity':
        from flow_activity import VERSION as activity_version, RULES as activity_rules
        version,rules=activity_version,activity_rules
        for path in sorted((folder/'flow_activity').glob('signals_????-??-??.json')):
            value=json.loads(path.read_text(encoding='utf-8'))
            accepted=[]
            for r in value.get('signals',[]):
                if r.get('version')!=version or instant(r['confirmed_at'])>cutoff or not r.get('source_end') or instant(r['source_end'])>instant(r['confirmed_at']):continue
                accepted.append({**r,'setup_id':r['event_id'],'observed_at':r['confirmed_at'],
                    'quality':'current','result':{'combined':True,'heat_available':True}})
            rows.extend(accepted)
            evidence.append({'path':str(path.relative_to(folder)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'count':len(accepted)})
    if any(not finite(v) for v in costs):raise ValueError('成本情境須為非負有限基點')
    for path in sorted((folder/'flow_research').glob('????-??-??/*.json')):
        if experiment=='flow_activity':break
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('version')!=VERSION or instant(value['as_of'])>cutoff:continue
        accepted=[r for r in value.get('items',[]) if instant(r['observed_at'])<=cutoff and
                  all(instant(t)<=instant(r['observed_at']) for t in r.get('source_cutoffs',{}).values())]
        if pressure_experiment:
            accepted=[r for r in accepted if r.get('pressure_comparison',{}).get('version')==PRESSURE_VERSION]
            if not accepted:
                continue
        rows.extend(accepted);evidence.append({'path':str(path.relative_to(folder)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'count':len(accepted)})
    rows.sort(key=lambda r:r['observed_at'])
    prices={};price_errors=Counter();price_payload=price_payload or {}
    # No inference from a provider name: both adjusted and unadjusted bars
    # exist in the legacy DB. An explicit dated reconciliation is mandatory.
    for row in price_payload.get('rows',[]):
        try:
            if row.get('price_basis')!='unadjusted' or not row.get('source') or not row.get('evidence_ref') or not row.get('corporate_actions_checked'):
                price_errors['unverified_basis_or_corporate_actions']+=1;continue
            if instant(row['available_at'])>cutoff or row['date']>str(cutoff.date()):continue
            if not finite(row.get('close'),.000001):raise ValueError('price')
            key=(row['ticker'],row['date'])
            if key in prices:prices[key]=None;price_errors['duplicate_price']+=1
            else:prices[key]=row
        except (KeyError,TypeError,ValueError):price_errors['invalid_price_record']+=1
    cohort_fields=[('baseline','baseline'),('heat_retest','combined'),('buying_divergence','divergence')] if experiment=='flow_research' else [('abnormal_activity','combined')]
    target='heat_retest' if experiment=='flow_research' else 'abnormal_activity'
    if pressure_experiment:
        version,rules=PRESSURE_VERSION,{**RULES,**PRESSURE_RULES}
        cohort_fields=[('turnover_only',None),('turnover_with_buy_pressure',None)]
        target='turnover_with_buy_pressure'
    cohorts={name:{} for name,_ in cohort_fields};last={};by_minute=defaultdict(list)
    pressure_batches=defaultdict(list)
    for row in rows:
        key=(row['ticker'],str(row['setup_id']));last[key]=row
        by_minute[row['observed_at'][:16]].append(row)
        for name,field in cohort_fields:
            if field and row['result'].get(field):cohorts[name].setdefault(key,row)
        if pressure_experiment:
            side=row['pressure_comparison']
            at=instant(row['observed_at'])
            if (side.get('eligible') and side.get('method') in ('provider_cumulative_volume','quote_rule_estimate')
                    and instant(side['end'])<=at and instant(side['market_end'])<=at):
                pressure_batches[(at.replace(second=0,microsecond=0),side['method'])].append((key,row))
    matched_minutes=Counter()
    if pressure_experiment:
        used=set()
        for (_,method),batch in sorted(pressure_batches.items()):
            available={}
            for key,row in batch:
                if key not in used:
                    available.setdefault(key,row)
            groups=defaultdict(dict)
            for key,row in available.items():
                name=target if row['pressure_comparison']['persistent_buy'] else 'turnover_only'
                groups[name][key]=row
            if len(groups)==2:
                matched_minutes[method]+=1
                for name,group in groups.items():
                    cohorts[name].update(group)
                    used.update(group)
    completed_days={r['observed_at'][:10] for r in rows if r['observed_at'][:10]<str(cutoff.date())}
    def outcomes(row):
        start=instant(row['observed_at']);sessions=calendar.sessions_after(str(start.date()),str(cutoff.date()))
        output={}
        for n in HORIZONS:
            if len(sessions)<n:output[str(n)]={'status':'immature'};continue
            target=sessions[n-1];price=prices.get((row['ticker'],target))
            if not price:output[str(n)]={'status':'missing_verified_price','date':target};continue
            # The supplied check must cover the entire observation-to-target interval,
            # so a later split cannot pass a one-day-only provenance assertion.
            if str(price.get('corporate_actions_checked_from','9999'))>str(start.date()) or not price.get('no_corporate_actions_in_interval'):
                output[str(n)]={'status':'corporate_action_unresolved','date':target};continue
            if not finite(row.get('price'),.000001):output[str(n)]={'status':'missing_entry_observation'};continue
            output[str(n)]={'status':'available','date':target,'price_change_pct':(float(price['close'])/float(row['price'])-1)*100}
        return output
    def summarize(selected):
        selected=list(selected);validated=[{**r,'outcomes':outcomes(r)} for r in selected]
        invalid=sum(last[(r['ticker'],str(r['setup_id']))].get('execution_status')=='invalidated' for r in selected)
        observed_status=sum(last[(r['ticker'],str(r['setup_id']))].get('quality')=='current' for r in selected)
        return {'independent_events':len(selected),'latest_quality_current':observed_status,
                'invalidated_count':invalid,'invalidation_proportion_all_observations':invalid/len(selected) if selected else None,
                'terminal_state_notice':'非失效不代表成功；資料阻擋與仍觀察中另計。',
                'sectors':dict(Counter(r.get('sector') or '未分類' for r in selected)),
                'horizons':{str(n):{**distribution([r['outcomes'][str(n)]['price_change_pct'] for r in validated if r['outcomes'][str(n)]['status']=='available'],costs),
                    'statuses':dict(Counter(r['outcomes'][str(n)]['status'] for r in validated))} for n in HORIZONS},
                'events':[{k:r[k] for k in ('ticker','setup_id','observed_at','price','outcomes')} for r in validated]}
    summary={name:summarize(group.values()) for name,group in cohorts.items()}
    # Same-clock candidates are saved regardless of whether heat passes. Never
    # substitute another day's winners as the comparison universe.
    matched={}
    for event in cohorts.get('heat_retest',{}).values():
        for row in by_minute[event['observed_at'][:16]]:
            if row['result'].get('baseline'):
                matched.setdefault((row['ticker'],str(row['setup_id'])),row)
    lead=[(instant(cohorts['baseline'][key]['observed_at'])-instant(row['observed_at'])).total_seconds()/60
          for key,row in cohorts.get('heat_retest',{}).items() if key in cohorts['baseline']]
    holdout={name:summarize(r for r in group.values() if holdout_from and r['observed_at'][:10]>=holdout_from) for name,group in cohorts.items()}
    mature=summary[target]['horizons']['10']['count']
    gate={'minimum_forward_days':20,'completed_forward_days':len(completed_days),'minimum_mature_events':50,'mature_heat_events_10d':mature,
          'holdout_from':holdout_from,'holdout_events_10d':holdout[target]['horizons']['10']['count'],'target_cohort':target,
          'sample_ready':len(completed_days)>=20 and mature>=50,'strategy_promoted':False}
    methods={}
    if pressure_experiment:
        for method in ('provider_cumulative_volume','quote_rule_estimate'):
            groups={name:[r for r in rows.values() if r['pressure_comparison']['method']==method] for name,rows in cohorts.items()}
            methods[method]={'matched_minutes':matched_minutes[method],
                'cohorts':{name:summarize(rows) for name,rows in groups.items()},
                'holdout':{name:summarize(r for r in rows if holdout_from and r['observed_at'][:10]>=holdout_from) for name,rows in groups.items()}}
        # Never promote using pooled sample sizes across different measurement methods.
        gate['sample_ready']=len(completed_days)>=20 and any(
            group['cohorts'][target]['horizons']['10']['count']>=50
            and all(side['horizons']['10']['count']>0 for side in group['holdout'].values())
            for group in methods.values())
    return {'version':version,'experiment':experiment,'cutoff':cutoff.isoformat(),'rules':rules,'cohorts':summary,'same_clock_baseline':summarize(matched.values()),
            'holdout':holdout,'method_comparisons':methods,'lead_minutes_vs_baseline_median':median(lead) if lead else None,'gate':gate,
            'coverage':{'observations':len(rows),'quality_counts':dict(Counter(r.get('quality') for r in rows)),
                        'heat_baseline_available':sum(bool(r['result'].get('heat_available')) for r in rows)},
            'price_errors':dict(price_errors),'evidence':evidence,
            'price_evidence_sha256':hashlib.sha256(json.dumps(price_payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            'notice':'只比較已封存的同母體觀察；後續價格變化與假設成本敏感度不是成交損益或策略勝率。正提前分鐘表示新條件較早；同時點對照可能含新條件樣本，非因果實驗。股務事件未處理者不計報酬。',
            'conclusion':'未完成獨立留出期、股務事件與執行模型驗證，不晉升策略；樣本不足或缺價格不補零。'}


def pressure_research_summary(result):
    methods={}
    for method, group in result['method_comparisons'].items():
        def compact(values):
            return {name: {'independent_events':row['independent_events'],'horizons':row['horizons']}
                    for name,row in values.items()}
        methods[method]={'matched_minutes':group['matched_minutes'],'cohorts':compact(group['cohorts']),
                         'holdout':compact(group['holdout'])}
    return {'status':'available','cutoff':result['cutoff'],'gate':result['gate'],
            'coverage':result['coverage'],'methods':methods,'notice':result['notice']}

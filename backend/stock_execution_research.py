"""Deterministic long-only research. No broker, bot, or paper ledger dependency."""
from collections import Counter,defaultdict
from datetime import timedelta,time,date
from decimal import Decimal,ROUND_CEILING,ROUND_FLOOR
from statistics import mean
import math
import random
from stock_minute_dataset import aware,digest
from stock_strategy_registry import COMMON

VERSION='stock-execution-research-v1'


def checked_cost(cost,day):
    required=('commission_rate','minimum_commission','buy_tax_rate','sell_tax_rate','slippage_bps','spread_bps','lot_shares')
    if not cost or cost.get('verified') is not True or not cost.get('evidence_refs') or cost.get('instrument_type')!='stock':raise ValueError('cost_unverified')
    if not cost.get('effective_from') or not cost.get('effective_through') or not cost['effective_from']<=day<=cost['effective_through']:raise ValueError('cost_outside_effective_dates')
    if any(not isinstance(cost.get(k),(int,float)) or isinstance(cost[k],bool) or not math.isfinite(cost[k]) or cost[k]<0 for k in required):raise ValueError('invalid_cost')
    if cost['lot_shares']<1 or int(cost['lot_shares'])!=cost['lot_shares']:raise ValueError('invalid_lot')
    bands=cost.get('tick_bands',[])
    if not bands or any(b.get('below',0)<=0 or b.get('tick',0)<=0 for b in bands):raise ValueError('tick_rules_unverified')
    if [b['below'] for b in bands]!=sorted(set(b['below'] for b in bands)):raise ValueError('invalid_tick_bands')
    return cost


def rounded(price,cost,buy):
    tick=next((b['tick'] for b in cost['tick_bands'] if price<b['below']),None)
    if tick is None:raise ValueError('tick_band_unavailable')
    value=Decimal(str(price))/Decimal(str(tick))
    return float(value.to_integral_value(rounding=ROUND_CEILING if buy else ROUND_FLOOR)*Decimal(str(tick)))


def execute(signal,rows,cost,*,friction=1):
    """Next eligible open; unknown gaps/limits prevent a fictitious fill."""
    base={'ticker':signal['ticker'],'strategy_id':signal['strategy_id'],'signal_id':signal['event_id'],
          'signal_available_at':signal['available_at'],'date':str(aware(signal['available_at']).date()),
          'status':'unavailable','reason':'not_evaluated','friction_multiplier':friction,'version':VERSION,'market_regime':signal.get('market_regime','unknown')}
    try:checked_cost(cost,base['date'])
    except ValueError as exc:return {**base,'reason':str(exc)}
    start=aware(signal['available_at']);expected=start.replace(second=0,microsecond=0)+(timedelta(minutes=1) if start.second or start.microsecond else timedelta())
    by_time={aware(r['bar_start']):r for r in rows if r['bar_start'][:10]==base['date']}
    if len(by_time)!=len([r for r in rows if r['bar_start'][:10]==base['date']]):return {**base,'reason':'duplicate_minutes'}
    if expected.time().replace(tzinfo=None)>time(13,20):return {**base,'status':'skipped','reason':'entry_window_ended'}
    row=by_time.get(expected)
    if not row or row.get('quality') not in ('valid_bar','verified_no_trade'):return {**base,'status':'inconclusive','reason':'entry_minute_missing'}
    # Verified no-trade periods can be advanced, but missing periods cannot.
    while row.get('quality')=='verified_no_trade':
        expected+=timedelta(minutes=1);row=by_time.get(expected)
        if not row or row.get('quality') not in ('valid_bar','verified_no_trade'):return {**base,'status':'inconclusive','reason':'entry_minute_missing'}
    if expected.time().replace(tzinfo=None)>time(13,20):return {**base,'status':'skipped','reason':'entry_window_ended'}
    if not row.get('volume_shares') or row.get('tradability')!='verified':return {**base,'reason':'tradability_unknown'}
    if not row.get('limit_up') or not row.get('limit_down'):return {**base,'reason':'price_limits_unknown'}
    if row['high']==row['low'] and row['close'] in (row['limit_up'],row['limit_down']):return {**base,'status':'skipped','reason':'locked_limit'}
    slip=(cost['slippage_bps']+cost['spread_bps']/2)/10000*friction
    entry=rounded(row['open']*(1+slip),cost,True);stop=signal['stop_price'];risk=entry-stop
    if row['open']<=stop or entry>signal['max_entry_price'] or entry>row['limit_up'] or risk<=0 or risk>2*signal['atr14']:return {**base,'status':'skipped','reason':'gap_or_risk_limit'}
    lot=int(cost['lot_shares']);qty=int(COMMON['notional_twd']/entry/lot)*lot
    if qty<lot or qty>row['volume_shares']*COMMON['max_participation']:return {**base,'status':'skipped','reason':'lot_or_participation_limit'}
    target=entry+2*risk;stamp=expected;ambiguous=0;exit_price=None;exit_reason=None;marks=[]
    while stamp.time().replace(tzinfo=None)<=time(13,24):
        bar=by_time.get(stamp)
        if not bar or bar.get('quality') not in ('valid_bar','verified_no_trade'):return {**base,'status':'unresolved','reason':'holding_minute_missing','entry_at':expected.isoformat()}
        if bar.get('quality')=='verified_no_trade':
            stamp+=timedelta(minutes=1);continue
        if bar.get('tradability')!='verified' or not bar.get('limit_up') or not bar.get('limit_down'):return {**base,'status':'unresolved','reason':'exit_tradability_unknown'}
        hit_stop=bar['low']<=stop;hit_target=bar['high']>=target
        ambiguous+=int(hit_stop and hit_target)
        if bar['high']==bar['low'] and bar['close'] in (bar['limit_up'],bar['limit_down']):
            if hit_stop or hit_target or stamp.time().replace(tzinfo=None)==time(13,24):return {**base,'status':'unresolved','reason':'exit_locked_limit','ambiguous_bar_count':ambiguous}
        raw=min(stop,bar['open']) if hit_stop else target if hit_target else bar['close'] if stamp.time().replace(tzinfo=None)==time(13,24) else None
        marks.append({'at':(stamp+timedelta(minutes=1)).isoformat(),'price':bar['close']})
        if raw is not None:
            if qty>bar['volume_shares']*COMMON['max_participation']:return {**base,'status':'unresolved','reason':'exit_participation_limit'}
            exit_price=rounded(raw*(1-slip),cost,False)
            if exit_price<bar['limit_down']:return {**base,'status':'unresolved','reason':'exit_below_price_limit'}
            exit_reason='stop_first' if hit_stop else 'target' if hit_target else 'session_exit'
            break
        stamp+=timedelta(minutes=1)
    if exit_price is None:return {**base,'status':'unresolved','reason':'session_exit_missing'}
    commission=(max(cost['minimum_commission'],entry*qty*cost['commission_rate'])+max(cost['minimum_commission'],exit_price*qty*cost['commission_rate']))*friction
    taxes=entry*qty*cost['buy_tax_rate']+exit_price*qty*cost['sell_tax_rate']
    gross=(exit_price-entry)*qty;net=gross-commission-taxes
    return {**base,'status':'closed','reason':exit_reason,'entry_at':expected.isoformat(),'exit_at':(stamp+timedelta(minutes=1)).isoformat(),
            'entry_price':entry,'exit_price':exit_price,'qty':qty,'gross_pnl':gross,'commission':commission,'taxes':taxes,'net_pnl':net,
            'net_return':net/(entry*qty),'entry_cash':entry*qty+max(cost['minimum_commission'],entry*qty*cost['commission_rate'])*friction+entry*qty*cost['buy_tax_rate'],
            'ambiguous_bar_count':ambiguous,'marks':marks,'cost_version':cost['version'],'cost_hash':digest(cost),
            'frozen_score':signal.get('frozen_score'),'plan_created_at':signal.get('plan_created_at',signal['available_at'])}


def chronological_splits(dates):
    """Fixed 120/20/20 raw blocks; purge the last 10 before each boundary."""
    dates=sorted(set(dates));folds=[]
    for offset in range(0,len(dates)-159,20):
        block=dates[offset:offset+160]
        folds.append({'train':block[:110],'purged_train':block[110:120],'validation':block[120:130],
                      'purged_validation':block[130:140],'test':block[140:160]})
    return {'status':'available' if folds else 'insufficient_history','folds':folds,'required_sessions':160,'provided_sessions':len(dates),'purge_sessions':10}


def wilson(wins,n):
    if not n:return None
    z=1.959963984540054;p=wins/n;den=1+z*z/n
    center=(p+z*z/(2*n))/den;half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return [center-half,center+half]


def metrics(outcomes,session_dates=None):
    closed=sorted([r for r in outcomes if r['status']=='closed'],key=lambda r:(r['exit_at'],r['ticker'],r['signal_id']))
    wins=[r['net_pnl'] for r in closed if r['net_pnl']>0];losses=[r['net_pnl'] for r in closed if r['net_pnl']<0]
    n=len(closed);dates={r['date'] for r in closed};months=defaultdict(list);run=longest=0
    for r in closed:
        run=run+1 if r['net_pnl']<0 else 0;longest=max(longest,run);months[r['date'][:7]].append(r['net_pnl'])
    weeks={date.fromisoformat(d).isocalendar()[:2] for d in session_dates} if session_dates else {aware(r['entry_at']).isocalendar()[:2] for r in closed}
    return {'status':'eligible_for_comparison' if n>=100 and len(dates)>=60 else 'insufficient_evidence',
            'outcome_counts':dict(Counter(r['status'] for r in outcomes)),'reason_counts':dict(Counter(r['reason'] for r in outcomes if r['status']!='closed')),
            'closed_trades':n,'distinct_dates':len(dates),'distinct_tickers':len({r['ticker'] for r in closed}),
            'net_win_rate':len(wins)/n if n else None,'breakeven_count':n-len(wins)-len(losses),'win_rate_95_wilson':wilson(len(wins),n),
            'mean_net_pnl':mean(r['net_pnl'] for r in closed) if n else None,
            'payoff_ratio':mean(wins)/abs(mean(losses)) if wins and losses else None,
            'profit_factor':sum(wins)/abs(sum(losses)) if losses else None,'profit_factor_status':'available' if losses else 'no_losses' if n else 'no_trades',
            'longest_losing_streak':longest,'opportunities_per_observed_week':n/len(weeks) if weeks else None,
            'triggered_opportunities_per_week':sum(bool(r.get('signal_id')) for r in outcomes)/len(weeks) if weeks else None,
            'weekly_denominator':'dataset_sessions' if session_dates else 'closed_trade_weeks_only',
            'monthly':{k:{'trades':len(v),'net_pnl':sum(v)} for k,v in sorted(months.items())},
            'market_regime_status':'available' if closed and all(r.get('market_regime','unknown')!='unknown' for r in closed) else 'partial_or_unknown',
            'market_regimes':{k:{'trades':sum(r.get('market_regime','unknown')==k for r in closed),'net_pnl':sum(r['net_pnl'] for r in closed if r.get('market_regime','unknown')==k)} for k in ('strong','weak','mixed','unknown')},
            'ambiguous_bar_count':sum(r.get('ambiguous_bar_count',0) for r in outcomes)}


def portfolio(outcomes):
    """One position per stock; deterministic ranking; mark equity every minute."""
    closed=sorted([r for r in outcomes if r['status']=='closed'],key=lambda r:(r['entry_at'],r.get('frozen_score') is None,-(r.get('frozen_score') or 0),r['plan_created_at'],r['ticker'],r['signal_id']))
    cash=COMMON['capital_twd'];open_positions=[];accepted=[];skipped=[]
    for trade in closed:
        ending=[r for r in open_positions if r['exit_at']<=trade['entry_at']]
        for r in ending:cash+=r['entry_cash']+r['net_pnl'];open_positions.remove(r)
        reason='same_stock_overlap' if any(r['ticker']==trade['ticker'] for r in open_positions) else 'position_limit' if len(open_positions)>=5 else 'capital_limit' if trade['entry_cash']>cash else None
        if reason:skipped.append({'signal_id':trade['signal_id'],'reason':reason});continue
        cash-=trade['entry_cash'];open_positions.append(trade);accepted.append(trade)
    marks=sorted({r['entry_at'] for r in accepted}|{m['at'] for r in accepted for m in r['marks']}|{r['exit_at'] for r in accepted})
    curve=[];peak=COMMON['capital_twd'];drawdown=0
    for stamp in marks:
        equity=COMMON['capital_twd']
        for r in accepted:
            if r['exit_at']<=stamp:equity+=r['net_pnl']
            elif r['entry_at']<=stamp:
                values=[m['price'] for m in r['marks'] if m['at']<=stamp];price=values[-1] if values else r['entry_price']
                equity+=(price-r['entry_price'])*r['qty']-(r['entry_cash']-r['entry_price']*r['qty'])
        peak=max(peak,equity);drawdown=max(drawdown,(peak-equity)/peak);curve.append({'at':stamp,'equity':equity})
    return {'initial_capital':COMMON['capital_twd'],'max_positions':5,'accepted':len(accepted),'skipped':skipped,'max_drawdown':drawdown,'curve':curve,
            'scope':'closed_trades_only' if any(r['status']=='unresolved' for r in outcomes) else 'resolved_assumptions','unresolved_outcomes':sum(r['status']=='unresolved' for r in outcomes)}


def compare(candidate,baseline,*,same_cohort=False,candidate_dd=None,baseline_dd=None,stress_mean=None):
    a=metrics(candidate);b=metrics(baseline)
    out={'status':'not_comparable','candidate':a,'baseline':b,'expectancy_difference_95':None,'notice':'未證實兼顧回撤與機會；探索性比較，試驗次數必須一併閱讀。'}
    if not same_cohort or a['status']!='eligible_for_comparison' or b['status']!='eligible_for_comparison':return out
    grouped=[]
    ca=defaultdict(list);cb=defaultdict(list)
    for r in candidate:
        if r['status']=='closed':ca[r['date']].append(r['net_pnl'])
    for r in baseline:
        if r['status']=='closed':cb[r['date']].append(r['net_pnl'])
    # Paired date bootstrap retains all trades from a sampled day.
    dates=sorted(set(ca)|set(cb));rng=random.Random(COMMON['seed'])
    for _ in range(1000):
        sample=rng.choices(dates,k=len(dates));aa=[v for d in sample for v in ca[d]];bb=[v for d in sample for v in cb[d]]
        if aa and bb:grouped.append(mean(aa)-mean(bb))
    if not grouped:return out
    grouped.sort();interval=[grouped[int(.025*(len(grouped)-1))],grouped[int(.975*(len(grouped)-1))]]
    passed=all((a['mean_net_pnl']>0,interval[0]>0,candidate_dd is not None and baseline_dd is not None and candidate_dd<=baseline_dd,
                a['closed_trades']>=.8*b['closed_trades'],stress_mean is not None and stress_mean>0))
    return {**out,'status':'criteria_met_exploratory' if passed else 'not_demonstrated','expectancy_difference_95':interval}

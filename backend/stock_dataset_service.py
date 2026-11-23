"""Freeze one completed local session without fetching or repairing source data."""
from stock_minute_dataset import select_observations, dataset_manifest, digest, aware
from stock_minute_coverage import VERSION
from minute_eligibility import assess_session, universe_as_of
from tw_trading_calendar import calendar


async def freeze_day(db, ticker, day, cutoff):
    if calendar.session(day)['status']!='open' or aware(cutoff)<aware(day+'T13:25:00+08:00'):
        raise ValueError('completed_session_required')
    universe=await universe_as_of(db,day,cutoff)
    if not universe:raise ValueError('universe_missing')
    uid=digest(universe)
    if not universe.get('available_at') or aware(universe['available_at'])>aware(cutoff):raise ValueError('universe_not_available_at_cutoff')
    if not any(r['ticker']==ticker and r.get('instrument_type')=='stock' for r in universe['members']):raise ValueError('stock_only_plan')
    low,high=day+'T09:00:00+08:00',day+'T13:25:00+08:00'
    raw=await db.read_minute_observations(ticker,low,high,limit=10000)
    if len(raw)>=10000:raise ValueError('revision_limit')
    rows=select_observations(raw,cutoff=cutoff,mode='as_observed')
    if not rows:raise ValueError('minute_evidence_missing')
    q=assess_session(ticker,day,rows,cutoff=cutoff,session_status='open',universe=universe)
    value=dataset_manifest(raw,cutoff=cutoff,mode='as_observed',universe_id=uid,quality_version=VERSION)
    value.update(range={'start':low,'end':high},quality=[q])
    value['dataset_id']=digest({k:v for k,v in value.items() if k not in ('created_at','dataset_id')})
    await db.save_minute_manifest('minute_dataset_manifests',value,day=day,version=value['schema_version'])
    return value

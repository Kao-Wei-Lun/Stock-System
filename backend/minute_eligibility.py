"""Dated lifecycle/no-trade evidence is independent from a failed price fetch."""
from stock_minute_dataset import aware


def evidence(manifest,ticker,day,selected=()):
    if not manifest or manifest.get('date',day)!=day:return (),(),[]
    at=manifest.get('available_at')
    if not at:return (),(),['eligibility_availability_unknown']
    rows=[r for r in manifest.get('dated_eligibility',{}).get('exclusions',[]) if r['ticker']==ticker]
    if not rows:return (),(),[]
    if any(r.get('quality')=='valid_bar' for r in selected):return (),(),['eligibility_conflicts_with_trades']
    start=day+'T09:00:00+08:00';end=day+'T13:25:00+08:00';exclusions=[];no_trade=[]
    for row in rows:
        if row.get('reason')=='no_trade' and row.get('source')=='fubon_close_snapshot':
            no_trade.append({'start':start,'end':end,'observed_at':at,'status':'verified_no_trade','continuous':True,
                             'source':row['source'],'volume_start':0,'volume_end':0})
        elif row.get('event_key') and row.get('source') and row.get('source_url'):
            # classify_exclusions has already selected evidence applicable to
            # the full regular session. Keep its source and availability.
            exclusions.append({'start':start,'end':end,'available_at':at,'verified':True,'source':row['source'],
                               'reason':row['reason'],'event_key':row['event_key']})
    return exclusions,no_trade,[]

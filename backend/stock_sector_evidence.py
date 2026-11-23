"""Require matching clocks and entire stock cohorts for cross-day sector claims."""
from datetime import date as calendar_date, datetime, time
from stock_minute_dataset import aware,digest
from flow_daily_review import session_summary
from afterhours_review import frames


def sector_features(days,sector):
    if len(days)!=3 or not sector:return {},['matched_sector_evidence_unavailable']
    clocks=[];cohorts=set();summaries=[];latest=None
    for day,cutoff,values in days:
        usable=[f for f in values if '09:15'<=f['as_of'][11:16]<='13:25']
        clock={f['as_of'][11:16] for f in usable}
        if len(clock)<2 or len(clock)!=len(usable):return {},['sector_sampling_incomplete']
        clocks.append(clock)
        for frame in usable:
            window=frame.get('windows',{}).get('5',{})
            key=window.get('stock_cohort_hash')
            if not key or window.get('status')!='available' or not window.get('cross_market_aligned'):return {},['sector_cohort_unverified']
            cohorts.add(key)
        summary=session_summary(usable,day,cutoff)
        row=next((r for r in summary['sectors'] if r['sector']==sector),None)
        if not row:return {},['sector_summary_missing']
        summaries.append(row)
        latest=next((r for r in usable[-1]['windows']['5']['sectors'] if r['sector']==sector),None)
    if clocks[0]!=clocks[1] or clocks[1]!=clocks[2] or len(cohorts)!=1:return {},['sector_members_or_clocks_changed']
    if not latest or latest.get('members',0)<5:return {},['sector_sample_small']
    return {'matched_sector_cohort':True,'sector_shares':[r['weighted_share_pct'] for r in summaries],
            'sector_top1':[r['maximum_top1_pct'] for r in summaries],'sector_count':latest['members'],
            'sector_up_pct':100*latest['rising_members']/latest['members'],
            'sector_evidence_hash':digest([summaries,sorted(cohorts),sorted(clocks[0])])},[]


def load_sector_features(folder,dates,cutoff,sector):
    known_at=aware(cutoff)
    values=[]
    for day in dates[-3:]:
        # Archived frames may publish just after the close. Use each session's
        # actual publication clock; sector_features still caps event times.
        at=min(known_at,datetime.combine(calendar_date.fromisoformat(day),time.max,known_at.tzinfo))
        values.append((day,at,frames(folder,'flow_daily',day,at,'as_observed')))
    return sector_features(values,sector)

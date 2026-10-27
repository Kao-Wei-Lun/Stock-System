"""Review time and source availability are separate from the wall clock."""
from datetime import datetime, time, timedelta
from stock_bar_time import TZ
from stock_minute_dataset import aware
from tw_trading_calendar import calendar


def default_review(now=None):
    now=now or datetime.now(TZ)
    session=calendar.session(now.date())
    live=session['status']=='open' and time(9)<=now.time().replace(tzinfo=None)<time(13,35)
    if session['status'] not in ('open','closed'):
        return {'mode':'review','date':None,'reason':'calendar_unavailable'}
    day=now.date() if live or (session['status']=='open' and now.time().replace(tzinfo=None)>=time(13,35)) else now.date()-timedelta(days=1)
    return {'mode':'live' if live else 'review','date':str(calendar.previous_or_same(day))}


def review_eligible(frame,cutoff,basis):
    if basis not in ('as_observed','research_reconstructed'):raise ValueError('invalid_basis')
    at=aware(cutoff)
    if not frame.get('as_of') or aware(frame['as_of'])>at:return False
    if any(aware(v)>at for v in frame.get('source_cutoffs',{}).values()):return False
    if basis=='as_observed':
        return frame.get('availability_status')=='known' and bool(frame.get('available_at')) and aware(frame['available_at'])<=at
    return True

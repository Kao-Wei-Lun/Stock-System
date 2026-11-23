"""Apply the same boundary and side-evidence checks to live and archived data."""
from datetime import timedelta

from capital_flow import finite
from flow_activity import side_pressure
from stock_bar_time import instant


def pressure_window(history, cutoff, minutes, *, aggregates, unit=None, gap=False):
    def unavailable(status, code, reason, **details):
        window = {'status':status, 'reason_code':code, 'reason':reason, **details}
        return {**window, 'pressure':side_pressure(window,cutoff)}

    if gap:
        return unavailable('gap','stream_gap','串流或封存遺失，等待重新建立完整區間')
    if not history:
        return unavailable('warming_up','awaiting_trade','等待有效成交或內外盤觀察')
    target = cutoff - timedelta(minutes=minutes)
    end = history[-1]
    if not 0 <= (cutoff-instant(end['event_time'])).total_seconds() <= 10:
        return unavailable('unavailable','stale','最新觀察已超過時效或時間不一致')
    index = next((i for i in range(len(history)-1,-1,-1) if instant(history[i]['event_time']) <= target),None)
    if index is None:
        return unavailable('warming_up','warming_up','尚未累積完整觀察區間')
    base = history[index]
    if (target-instant(base['event_time'])).total_seconds() > 5:
        return unavailable('unavailable','missing_boundary','區間起點附近缺少來源紀錄')
    volume = float(end['volume']) - float(base['volume'])
    if volume < 0:
        return unavailable('inconsistent','inconsistent','累計成交量倒退')

    unit = unit or {}
    result = {'status':'available', 'start':base['event_time'], 'end':end['event_time'], 'volume':volume,
              'volume_unit':unit.get('volume_unit','source_unit_unverified')}
    if aggregates:
        if not all(finite(row.get(key)) for row in (base,end) for key in ('at_bid','at_ask')):
            return unavailable('unavailable','missing_side','來源未提供完整內外盤量')
        bid = float(end['at_bid']) - float(base['at_bid'])
        ask = float(end['at_ask']) - float(base['at_ask'])
        unknown = volume - bid - ask
        if min(bid,ask,unknown) < 0:
            return unavailable('inconsistent','inconsistent','內外盤與總量不一致')
        result.update(method='provider_cumulative_volume',at_bid=bid,at_ask=ask,unclassified_volume=unknown,
                      at_ask_pct=ask/volume*100 if volume else None,classified_pct=(ask+bid)/volume*100 if volume else None,
                      amount=float(end['amount'])-float(base['amount']))
    else:
        # The boundary is a specific archived execution, even at duplicate timestamps.
        batch = history[index+1:]
        observed = sum(float(row['size']) for row in batch)
        if abs(observed-volume) > 1e-6:
            return unavailable('gap','volume_gap','逐筆單量與累計量未對上',observed_volume=observed,expected_volume=volume)
        factor = unit.get('factor')
        labels = ('buy_estimate','sell_estimate','unknown')
        amounts = {label:sum(float(row['price'])*float(row['size'])*factor for row in batch if row['side']==label)
                   if factor else None for label in labels}
        result.update(method='quote_rule_estimate',amounts=amounts,unit_verified=bool(factor),
                      estimated_net_amount=amounts['buy_estimate']-amounts['sell_estimate'] if factor else None,
                      classified_pct=sum(float(row['size']) for row in batch if row['side']!='unknown')/observed*100 if observed else None)
        if not factor:
            result.update(reason_code='unit_unverified',reason='成交單位尚未對帳')
    return {**result,'pressure':side_pressure(result,cutoff)}

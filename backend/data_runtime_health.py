"""Report last collection failures separately from a task's liveness."""
from datetime import datetime, time

from stock_bar_time import TZ, instant


def feed_checks(summary, now=None):
    """Use new, dated evidence for recovery. Closed sessions have no new verdict."""
    jobs = summary.get('jobs', {})
    market = jobs.get('opportunity-market', {}).get('details') or {}
    stream = jobs.get('stock-flow-maintenance', {}).get('details') or {}
    at = instant(now or datetime.now(TZ))
    if not time(9) <= at.time() < time(13, 25):
        return {}
    from tw_trading_calendar import calendar
    if calendar.session(at.date())['status'] != 'open':
        return {}

    checks = {}

    def record(key, stamp, issue, normal, **details):
        checks[key] = {'status': 'warning' if issue else 'healthy', 'label': issue or normal,
                       'as_of': stamp.isoformat(), **details}

    snapshot = market.get('snapshot_validation') or {}
    if snapshot.get('as_of'):
        stamp = instant(snapshot['as_of'])
        if stamp.date() == at.date() and 0 <= (at-stamp).total_seconds() <= 180:
            rejected = snapshot.get('rejections') or {}
            future = [r['source_minus_local_seconds'] for r in rejected.values()
                      if r.get('reason') == 'future_snapshot' and r.get('source_minus_local_seconds') is not None]
            issue = None
            if future:
                issue = f'快照時間比主機快 {max(future):.2f} 秒，請核對 Windows 自動校時與行情來源時間。'
            elif rejected or set(snapshot.get('accepted', [])) != {'TSE', 'OTC'}:
                issue = '市場快照驗證失敗，請在市場資料涵蓋率查看各市場拒收原因。'
            record('market_snapshot', stamp, issue, '兩市快照通過時間與格式檢查', rejections=rejected)

    if at.time() < time(9, 15):
        return checks
    # Age is a new observation of silence. Re-reading a rejected frame is not.
    for key, details, title in (('market_snapshot', snapshot, '市場快照'),
                                ('market_intervals', market.get('flow_analysis') or {}, '成交額區間分析'),
                                ('buy_sell_pressure', stream.get('pressure') or {}, '買賣力道')):
        if not details.get('as_of'):
            continue
        stamp = instant(details['as_of'])
        age = (at - stamp).total_seconds()
        if age < 0:
            continue
        if age > 180:
            record(key, at, f'{title}已超過 3 分鐘沒有新的採樣結果。', '', last_sample_at=stamp.isoformat())
            continue
        if key == 'market_intervals' and details.get('status') == 'available':
            counts = details.get('valid_by_window')
            if counts:
                missing = [w for w in ('1', '5', '15') if not counts.get(w)]
                issue = f'成交額缺少可用的 {"、".join(missing)} 分鐘區間。' if missing else None
                record(key, stamp, issue, '成交額各區間有可用資料', valid_by_window=counts)
        if key == 'buy_sell_pressure' and details.get('desired'):
            available = details.get('available', {})
            empty = details.get('empty_since', {})
            # Allow a new subscription to build its entire window, plus two minutes.
            missing = [w for w in ('1', '5') if empty.get(w) and
                       (stamp - instant(empty[w])).total_seconds() >= (int(w) + 2) * 60]
            future_at = (stream.get('last_future_event') or {}).get('received_at')
            issue = None
            if future_at and 0 <= (stamp-instant(future_at)).total_seconds() < 60:
                issue = '買賣力道收到超前主機時間的訊息，請核對行情時間與自動校時。'
            elif stream.get('archive_error') or stream.get('pressure_archive_error'):
                issue = '買賣力道封存失敗，請檢查儲存空間和檔案存取權限。'
            elif missing:
                issue = f'已追蹤 {details["desired"]} 檔，{"、".join(missing)} 分鐘買賣力道持續沒有合格樣本。'
            if issue or all(available.get(w) for w in ('1', '5')):
                record(key, stamp, issue, '買賣力道有合格區間', available=available,
                       dropped=details.get('dropped'), archive_lost=details.get('archive_lost'))
    return checks


def scheduler_data_health(summary):
    warnings = [];notes=[]
    for name, job in summary.get('jobs', {}).items():
        details = job.get('details') or {}
        if job.get('last_error'):
            warnings.append(f"資料工作 {name} 最近失敗：{job['last_error']}")
        if name == 'opportunity-market':
            market=details.get('market') or {}
            if market.get('source_errors'):
                warnings.append('最近行情來源或名冊收集失敗，請查看市場涵蓋率明細')
            elif market.get('status')=='partial':
                notes.append('部分報價未通過時效或品質檢查；部分可用不等於行情來源連線失敗。')
            if (details.get('flow_analysis') or {}).get('status')=='failed':
                warnings.append('原始快照已保存，但區間分析失敗；請檢查工作與儲存狀態')
        if name == 'opportunity-minutes' and (details.get('minutes') or {}).get('failures'):
            warnings.append('最近分鐘資料收集有失敗或逾時')
        if name == 'stock-flow-maintenance':
            subscriptions = details.get('subscriptions') or {}
            if subscriptions.get('desired_tickers') and not subscriptions.get('ready'):
                warnings.append(f"即時行情訂閱尚未完整恢復：{len(subscriptions.get('healthy_tickers',[]))}／{len(subscriptions['desired_tickers'])} 檔健康")
    feeds = feed_checks(summary)
    warnings.extend(item['label'] for item in feeds.values() if item['status'] == 'warning')
    return {'status': 'partial' if warnings else 'no_reported_failure', 'warnings': warnings,'notes':notes,
            'feeds': feeds,
            'notice': '依最近採樣結果；排程存活不等於行情完整。'}

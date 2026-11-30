"""Stock breadth from dated provider snapshots, never an execution signal."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
import math
import re
from zoneinfo import ZoneInfo

from tw_trading_calendar import calendar

TZ = ZoneInfo('Asia/Taipei')
MARKETS = ('TSE', 'OTC')
REASONS = {
    'source_unavailable': '行情來源不可用', 'snapshot_date': '行情快照非當日',
    'snapshot_market': '行情市場不符', 'universe_unavailable': '尚無股票名冊',
    'universe_stale': '名冊行情日期過期或未驗證', 'universe_conflict': '名冊紀錄衝突',
    'missing_quote': '缺少報價', 'duplicate_conflict': '重複報價衝突',
    'invalid_quote': '價格、成交量或漲跌幅無效', 'invalid_timestamp': '報價時間缺漏或格式錯誤',
    'quote_session': '報價不在當日交易時段', 'future_quote': '報價時間在未來',
    'stale_quote': '報價超過三分鐘', 'market_closed': '非已確認交易日或尚未開盤',
}
NOTICE = ('依資料庫有效股票名冊及普通股篩選規則統計，非官方全市場完整率；'
          'ETF、基金、REIT、存託憑證、指數等不納入；產業沿用名冊標記，相近名稱未合併。上漲占比分母為有效報價樣本；'
          '缺資料不算平盤。單日廣度僅供觀察，不能證明勝率或保證獲利。')


def stock_candidate(row, market, *, universe=False):
    """EQUITY also contains funds. Conservatively exclude identifiable non-stocks."""
    symbol = str(row.get('symbol') or str(row.get('ticker', '')).split('.')[0])
    kind = str(row.get('security_type') if universe else row.get('type')).upper()
    description = f"{row.get('name', '')} {row.get('sector', '')}".upper()
    return (market in MARKETS and row.get('market') == market
            and row.get('ticker') == symbol + ('.TW' if market == 'TSE' else '.TWO')
            and bool(re.fullmatch(r'[0-9]{4}', symbol)) and not symbol.startswith('00')
            and kind == 'EQUITY' and row.get('is_etf') not in (True, 1, '1')
            and (not universe or row.get('is_active') in (True, 1, '1'))
            and not any(word in description for word in ('ETF', 'ETN', 'REIT', 'FUND', '特別股', '受益', '基金', '存託憑證')))


def _finite(value):
    try:
        return value is not None and not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _quote_reason(row, now, *, observation_only=False):
    # The default remains the strict trading-context rule. Observation coverage
    # may include quiet stocks, but never supplies new signals or a fresh price.
    if (not all(_finite(row.get(k)) for k in ('price', 'volume', 'change_pct'))
            or float(row['price']) <= 0 or float(row['volume']) < 0
            or (not observation_only and float(row['volume']) == 0)):
        return 'invalid_quote'
    return _quote_time_reason(row, now, observation_only=observation_only)


def _quote_time_reason(row, now, *, observation_only=False):
    try:
        stamp = datetime.fromisoformat(str(row.get('quote_timestamp')).replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return 'invalid_timestamp'
        stamp = stamp.astimezone(TZ)
    except (TypeError, ValueError):
        return 'invalid_timestamp'
    if stamp.date() != now.date() or not time(9) <= stamp.time().replace(tzinfo=None) <= time(13, 30):
        return 'quote_session'
    if stamp > now:
        return 'future_quote'
    cutoff = min(now, datetime.combine(now.date(), time(13, 30), TZ))
    return 'stale_quote' if not observation_only and (cutoff - stamp).total_seconds() > 180 else None


def _zero_trade_without_price(row, now):
    price = row.get('price')
    return (
        (price is None or _finite(price) and float(price) == 0)
        and all(_finite(row.get(key)) and float(row[key]) == 0 for key in ('volume', 'trade_value'))
        and _quote_time_reason(row, now, observation_only=True) is None
    )


def _stats(entries):
    valid = [change for _, change, reason in entries if reason is None]
    total, count = len(entries), len(valid)
    up, down = sum(v > 0 for v in valid), sum(v < 0 for v in valid)
    reasons = Counter(reason for _, _, reason in entries if reason)
    return {'universe_count': total, 'valid_count': count, 'unavailable': total - count,
            'up': up, 'down': down, 'unchanged': count - up - down,
            'coverage_pct': round(count / total * 100, 2) if total else None,
            'observed_up_pct': round(up / count * 100, 2) if count else None,
            'exclusions': [{'code': k, 'reason': REASONS[k], 'count': v} for k, v in sorted(reasons.items())]}


def quote_diagnostic(ticker, member, rows, reason, strict_reason):
    """Explain failed evidence without redefining eligibility or inventing trades."""
    row = rows[0] if rows else {}
    fields = [k for k in ('price', 'volume', 'change_pct') if not _finite(row.get(k))]
    if _finite(row.get('price')) and float(row['price']) <= 0: fields.append('price')
    if _finite(row.get('volume')) and float(row['volume']) < 0: fields.append('volume')
    return {'ticker': ticker, 'name': member.get('name') or ticker,
            'reason': reason, 'strict_reason': strict_reason, 'invalid_fields': fields,
            'received': bool(rows), 'quote_timestamp': row.get('quote_timestamp'),
            'zero_volume_reported': _finite(row.get('volume')) and float(row['volume']) == 0,
            'is_trial': bool(row.get('is_trial')), 'denominator_excluded': False,
            'notice': '零成交量僅為來源回報，不等同已驗證無成交或停牌。'}


def build_market_breadth(universe, snapshots, now):
    """One vote per dated stock; missing markets and conflicting data stay visible.

    Coverage is against our database, NOT independently verified exchange totals.
    Even available data is context only and must not upgrade plan eligibility.
    """
    now = now.replace(tzinfo=TZ) if now.tzinfo is None else now.astimezone(TZ)
    day = now.date().isoformat()
    session = calendar.session(day)
    open_session = session['status'] == 'open' and now.time().replace(tzinfo=None) >= time(9)
    reference_dates = {day}
    try:
        reference_dates.add(str(calendar.previous_or_same(now.date() - timedelta(days=1))))
    except (ValueError, RuntimeError):
        pass  # Unknown prior calendar cannot validate an older universe date.
    markets, all_entries, all_sectors = [], [], defaultdict(list)
    for market in MARKETS:
        members = defaultdict(list)
        for row in universe or []:
            if stock_candidate(row, market, universe=True):
                members[row['ticker']].append(row)
        payload = snapshots.get(market)
        payload = payload if isinstance(payload, dict) else {}
        quotes = defaultdict(list)
        raw_rows = payload.get('data') if isinstance(payload.get('data'), list) else []
        for row in raw_rows:
            if isinstance(row, dict) and row.get('ticker'):
                quotes[row['ticker']].append(row)
        unknown = {r['ticker'] for r in raw_rows if isinstance(r, dict)
                   and stock_candidate(r, market) and r['ticker'] not in members}
        base_reason = ('market_closed' if not open_session else
                       'universe_unavailable' if not members else
                       'source_unavailable' if not payload else
                       'snapshot_market' if payload.get('market') != market else
                       'snapshot_date' if str(payload.get('date')) != day else None)
        entries, sectors, dates = [], defaultdict(list), set()
        observation_counts = Counter()
        observation_reasons = Counter()
        diagnostics = []
        try:
            from capital_flow import frame_time
            source_stamp = frame_time(payload)
            source_fresh = (source_stamp.date() == now.date()
                            and time(9) <= source_stamp.time().replace(tzinfo=None) <= time(13, 35)
                            and 0 <= (now-source_stamp).total_seconds() <= 180)
        except (ValueError, TypeError, KeyError):
            source_fresh = False
        for ticker, rows in sorted(members.items()):
            signatures = {(str(r.get('latest_snapshot_date')), str(r.get('sector') or '未分類')) for r in rows}
            dates.update(d for d, _ in signatures)
            sector = str(rows[0].get('sector') or '未分類') if len(signatures) == 1 else '未分類'
            reason = base_reason
            quote_rows = quotes.get(ticker, [])
            identity_valid = False
            if not reason:
                if len(signatures) != 1:
                    reason = 'universe_conflict'
                elif str(rows[0].get('latest_snapshot_date')) not in reference_dates:
                    reason = 'universe_stale'
                elif not quote_rows:
                    reason = 'missing_quote'
                elif any(r != quote_rows[0] for r in quote_rows[1:]):
                    reason = 'duplicate_conflict'
                elif not stock_candidate(quote_rows[0], market):
                    reason = 'invalid_quote'
                else:
                    identity_valid = True
                    reason = _quote_reason(quote_rows[0], now)
            observation_reason = reason
            if identity_valid:
                row = quote_rows[0]
                observation_reason = ('snapshot_stale' if not source_fresh else
                                      'trial' if row.get('is_trial') else
                                      _quote_reason(row, now, observation_only=True))
                # Record a reported zero separately. A missing traded price
                # still fails the observable-price metric and stays in scope.
                if observation_reason == 'invalid_quote' and _zero_trade_without_price(row, now):
                    observation_reason = 'zero_trade_reported'
                if observation_reason is None:
                    category = ('zero_volume' if float(row['volume']) == 0 else
                                'older_quote' if reason == 'stale_quote' else 'recent_quote')
                    observation_counts[category] += 1
            if observation_reason:
                observation_reasons[observation_reason] += 1
            if observation_reason or reason:
                diagnostics.append(quote_diagnostic(ticker, rows[0], quote_rows, observation_reason, reason))
            entry = (ticker, float(quote_rows[0]['change_pct']) if not reason else None, reason)
            entries.append(entry)
            sectors[sector].append(entry)
            all_sectors[sector].append(entry)
        stats = _stats(entries)
        status = ('unavailable' if not stats['valid_count'] else
                  'partial' if stats['unavailable'] or unknown else 'available')
        markets.append({'market': market, 'status': status, 'reason': REASONS.get(base_reason, ''),
                        'received_count':sum(bool(quotes.get(ticker)) for ticker in members),
                        'observation_count':sum(observation_counts.values()),
                        'observation_counts':dict(observation_counts),
                        'observation_exclusions':dict(observation_reasons),
                        'diagnostics':diagnostics[:200], 'diagnostic_count':len(diagnostics),
                        'snapshot_fresh':source_fresh,
                        'snapshot_date': payload.get('date'), 'snapshot_time': payload.get('time'),
                        'universe_dates': sorted(dates), 'unregistered_stock_count': len(unknown),
                        **stats, 'sectors': [{'sector': s, **_stats(v)} for s, v in sorted(sectors.items())]})
        all_entries.extend(entries)
    stats = _stats(all_entries)
    # A missing market has an unknown denominator; never report 100% combined coverage.
    if any(m['universe_count'] == 0 for m in markets):
        stats['coverage_pct'] = None
    return {'version': 'stock-market-breadth-v1', 'scope': 'database_stock_universe',
            'source': 'fubon_neo', 'as_of': now.isoformat(), 'date': day,
            'data_cutoff': min(now, datetime.combine(now.date(), time(13, 30), TZ)).isoformat(),
            'status': ('available' if all(m['status'] == 'available' for m in markets) else
                       'partial' if stats['valid_count'] else 'unavailable'),
            **stats, 'markets': markets,
            'sectors': [{'sector': s, **_stats(v)} for s, v in sorted(all_sectors.items())],
            'notice': NOTICE}

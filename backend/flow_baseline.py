from flow_archive_io import read_json as archive_read, files as archive_files, exists as archive_exists, stat as archive_stat
"""Comparable source-time turnover baselines; never infer cash inflows."""
from collections import Counter, OrderedDict, defaultdict
from datetime import timedelta
from statistics import median
import json

from stock_bar_time import instant

MIN_DAYS = 5
MIN_COVERAGE = .9


class SourceTimeBaselines:
    def __init__(self, folder):
        self.folder = folder
        self.cache = OrderedDict()

    def read(self, path):
        # Cache only compact historical fields, bounded independently of uptime.
        key = (str(path), archive_stat(path).st_mtime_ns)
        if key not in self.cache:
            value = archive_read(path)
            self.cache[key] = {
                'date': value['date'], 'as_of': value['as_of'],
                'windows': {w: {
                    'market_windows': part.get('market_windows', {}),
                    'items': {r['ticker']: {k: r.get(k) for k in
                        ('market', 'sector', 'instrument_type', 'amount')}
                        for r in part.get('items', [])},
                } for w, part in value.get('windows', {}).items()}}
        self.cache.move_to_end(key)
        while len(self.cache) > 64:
            self.cache.popitem(last=False)
        return self.cache[key]

    def enrich(self, result):
        from capital_flow import finite
        days = sorted(p for p in (self.folder/'capital_flow').glob('????-??-??')
                      if p.is_dir() and p.name < result['date'])[-20:]
        # A busy minute can span 100 archives, beyond the persistent LRU.
        # Finish all six market/window comparisons for one day together so
        # the same gzip file is decoded only once, without inflating the LRU.
        observations = {}
        for window, data in result['windows'].items():
            current = {r['ticker']: r for r in data['items']}
            observations[window] = (current, defaultdict(list), defaultdict(list), defaultdict(Counter))
        for day in days:
            for window, data in result['windows'].items():
                current, samples, shares, reasons = observations[window]
                for market, new in data.get('market_windows', {}).items():
                    targets = {t: r for t, r in current.items() if r.get('market') == market}
                    if not targets or not new.get('end') or not new.get('actual_seconds'):
                        continue
                    end = instant(new['end'])
                    candidates, rejected = [], Counter()
                    # Ingestion may lag a source timestamp by up to 180 seconds.
                    # Search neighbouring file names, but select by actual source
                    # end and duration, never by whichever file has the best ratio.
                    paths = {day/f'{end + timedelta(minutes=m):%H%M}.json' for m in range(-1, 4)}
                    for path in sorted(paths):
                        if not archive_exists(path):
                            continue
                        try:
                            old = self.read(path)
                            part = old['windows'].get(window, {})
                            span = part.get('market_windows', {}).get(market, {})
                            if old['date'] != day.name or str(instant(old['as_of']).date()) != day.name:
                                rejected['invalid_date'] += 1; continue
                            if span.get('status') not in ('available', 'partial') or not span.get('end'):
                                rejected['gap_or_unavailable'] += 1; continue
                            old_end = instant(span['end'])
                            offset = abs((old_end - end.replace(year=old_end.year, month=old_end.month, day=old_end.day)).total_seconds())
                            if str(old_end.date()) != day.name or offset > 30:
                                rejected['source_time_mismatch'] += 1; continue
                            if not span.get('actual_seconds') or abs(span['actual_seconds']-new['actual_seconds']) > 5:
                                rejected['duration_mismatch'] += 1; continue
                            candidates.append((offset, str(path), part['items']))
                        except (ValueError, KeyError, TypeError, OSError):
                            rejected['invalid_archive'] += 1
                    if not candidates:
                        reason = next((r for r in ('duration_mismatch', 'source_time_mismatch',
                            'invalid_archive', 'invalid_date', 'gap_or_unavailable') if rejected[r]), 'missing_archive')
                        for ticker in targets:
                            reasons[ticker][reason] += 1
                        continue
                    # At most one observation per date, market and window.
                    prior = min(candidates, key=lambda x: x[:2])[2]
                    accepted = {}
                    for ticker, row in targets.items():
                        prev = prior.get(ticker)
                        reason = ('missing_ticker' if not prev else
                                  'classification_changed' if any(row.get(k) != prev.get(k) for k in ('market', 'sector', 'instrument_type')) else
                                  'invalid_amount' if not finite(prev.get('amount')) else None)
                        if reason:
                            reasons[ticker][reason] += 1
                        else:
                            samples[ticker].append(prev['amount'])
                            accepted[ticker] = prev
                    # Market-relative ratios use the same type and matched
                    # constituents in each pair, with count AND amount coverage.
                    for kind in {r['instrument_type'] for r in targets.values()}:
                        today = {t:r for t,r in targets.items() if r['instrument_type']==kind}
                        before = {t:r for t,r in prior.items() if r['instrument_type']==kind and r['market']==market and finite(r['amount'])}
                        matched = set(today) & set(accepted)
                        cur_total = sum(today[t]['amount'] for t in matched)
                        old_total = sum(before[t]['amount'] for t in matched)
                        all_cur = sum(r['amount'] for r in today.values())
                        all_old = sum(r['amount'] for r in before.values())
                        coverage = min(len(matched)/max(len(today),1), len(matched)/max(len(before),1),
                                       cur_total/all_cur if all_cur else 0, old_total/all_old if all_old else 0)
                        if coverage < MIN_COVERAGE or min(cur_total, old_total) <= 0:
                            continue
                        for ticker in matched:
                            old_share = before[ticker]['amount']/old_total
                            if old_share > 0:
                                shares[ticker].append((today[ticker]['amount']/cur_total/old_share, coverage))
        for current, samples, shares, reasons in observations.values():
            for ticker, row in current.items():
                values = samples[ticker]
                base = median(values) if len(values) >= MIN_DAYS else None
                relative = shares[ticker]
                row['same_time_history'] = {
                    'version': 'source-time-v2', 'sample_count': len(values), 'eligible_days': len(days),
                    'minimum_days': MIN_DAYS, 'excluded_days': dict(reasons[ticker]),
                    'median_amount': base,
                    'ratio': row['amount']/base if base and base > 0 else None,
                    'excess_amount': row['amount']-base if base is not None else None,
                    'percentile': sum(v<=row['amount'] for v in values)/len(values)*100 if base is not None else None,
                    'status': 'available' if base and base>0 else 'zero_baseline' if base==0 else 'insufficient_evidence',
                    'relative_market_ratio': median(v[0] for v in relative) if len(relative)>=MIN_DAYS else None,
                    'relative_sample_count': len(relative),
                    'relative_coverage_min_pct': min(v[1] for v in relative)*100 if relative else None,
                    'relative_scope': '同市場同商品可比交集，家數與成交額涵蓋皆至少90%',
                }

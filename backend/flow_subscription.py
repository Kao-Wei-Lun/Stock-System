"""Small, passive Normal-mode qualification for individually identified securities."""

from datetime import timedelta
import json

from capital_flow import finite

EXTRA_TYPES = ('etf', 'etn', 'fund', 'reit')
VERSION = 'flow-side-source-contract-v1'


class FlowSourceContracts:
    def __init__(self, path):
        self.path = path
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        self.verified = {
            ticker: proof for ticker, proof in saved.items()
            if isinstance(proof, dict) and proof.get('version') == VERSION
            and proof.get('mode') == 'Normal' and proof.get('instrument_type') in EXTRA_TYPES
            and proof.get('ticker') == ticker and finite(proof.get('seconds'),60)
            and finite(proof.get('observations'),2)
            and isinstance(proof.get('windows'),list) and len(proof['windows'])==2
            and proof.get('verified_at')
        } if isinstance(saved, dict) else {}
        self.samples = {}
        self.dirty = False

    def supports(self, ticker, instrument_type):
        return instrument_type == 'stock' or self.verified.get(ticker, {}).get('instrument_type') == instrument_type

    def observe(self, ticker, instrument_type, segment, stamp, received, raw, unit):
        """Require two sequential, non-overlapping reconciled source windows."""
        total = raw.get('total') or {}
        keys = ('tradeVolume', 'tradeVolumeAtBid', 'tradeVolumeAtAsk', 'tradeValue')
        if not unit or not all(finite(total.get(key)) for key in keys):
            self.samples.pop(ticker, None)
            return
        if received - stamp > timedelta(seconds=10):
            self.samples.pop(ticker, None)
            return
        values = tuple(float(total[key]) for key in keys)
        base = self.samples.get(ticker)
        current = (segment, stamp, values, unit['factor'], ())
        if not base or base[0] != segment or base[3] != unit['factor']:
            self.samples[ticker] = current
            return
        if stamp <= base[1]:
            return
        elapsed = (stamp - base[1]).total_seconds()
        if elapsed < 60:
            return
        delta, bid, ask, amount = (end - start for end, start in zip(values, base[2]))
        valid = elapsed <= 65 and delta > 0 and amount > 0 and min(bid, ask) >= 0 and .8 <= (bid + ask) / delta <= 1
        proven = ()
        if valid:
            window={'start':base[1].isoformat(),'end':stamp.isoformat(),'volume':delta,
                    'at_bid':bid,'at_ask':ask,'amount':amount,'unit_relative_error':unit['relative_error']}
            proven = (*base[4],window)
        self.samples[ticker] = (*current[:4], proven)
        if len(proven) < 2:
            return
        self.verified[ticker] = {'version':VERSION, 'mode':'Normal', 'ticker':ticker,
            'instrument_type':instrument_type, 'unit':unit['volume_unit'], 'seconds':elapsed,
            'observations':len(proven), 'verified_at':received.isoformat(), 'windows':list(proven)}
        self.samples.pop(ticker, None)
        self.dirty = True

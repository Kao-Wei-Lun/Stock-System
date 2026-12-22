"""Fixed comparison runner; does not optimize or activate bots."""
import argparse
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from paper_trading.cost_model import CostModel, TMF_SPEC
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig
from paper_trading.research import evaluate_chronological


def validate_data(data):
    for key in ('tx_bars', 'product_bars'):
        rows = data[key]
        if not rows:
            raise ValueError('Empty market data')
        for row in rows:
            if any(not math.isfinite(row[k]) for k in ('open','high','low','close','volume')):
                raise ValueError('Nonfinite bar')
            if row['low'] <= 0 or row['volume'] < 0 or not row['low'] <= min(row['open'], row['close']) <= max(row['open'], row['close']) <= row['high']:
                raise ValueError(f"Invalid OHLC at {row['time']}")
    tx_times = {r['time'] for r in data['tx_bars']}
    missing = sum(r['time'] not in tx_times for r in data['product_bars'])
    return {'tx_bar_count': len(data['tx_bars']), 'product_bar_count': len(data['product_bars']),
            'missing_direction_minutes': missing, 'continuous_alias_warning': data.get('warning')}


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--strategy', required=True, choices=['v2','tmf_pullback_breakout','tmf_regime_pullback_v1','tmf_opening_range_retest_v1','tmf_range_rejection_v1','tmf_shared_regime_pool_v1','tmf_opening_drift_v1'])
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError('Output already exists; preserve previous research')
    raw = args.input.read_bytes()
    data = json.loads(raw)
    quality = validate_data(data)
    print(json.dumps({'strategy': args.strategy, 'quality': quality}), flush=True)
    # Same fixed research risk budget for all variants; not personal allocation advice.
    risk = RiskConfig(starting_equity=250000, max_contracts_hard=1, max_margin_usage_pct=.3,
                      risk_per_trade_pct=.005, daily_loss_limit_pct=.02, max_drawdown_pct=.08)
    config = StrategyConfig.from_dict({'strategy_type': args.strategy})
    result = evaluate_chronological(data['tx_bars'], data['product_bars'], risk_config=risk,
        strategy_config=config, cost_model=CostModel(), product=TMF_SPEC)
    result.update(data_quality=quality, dataset_sha256=hashlib.sha256(raw).hexdigest())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({'strategy': args.strategy, 'result': str(args.out)}), flush=True)


if __name__ == '__main__':
    main()

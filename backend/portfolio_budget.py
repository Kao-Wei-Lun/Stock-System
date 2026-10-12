"""One explicit TWD stock pool, with sequential hypothetical reservations only."""
from datetime import date, datetime
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

TZ = ZoneInfo('Asia/Taipei')
NOTICE = ('這是單一新臺幣股票資金池的條件預算試算，不是委託、成交或保證停損。'
          '持倉與價格由使用者確認，未與券商同步；跳空、費用及滑價可能超過假設。'
          '各模擬 Bot 資金不納入個人資產。')


class StockPosition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ticker: str = Field(pattern=r'^[1-9][0-9]{3}\.TW(O)?$')
    sector: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=100000000)
    market_price: FiniteFloat = Field(gt=0, le=1000000)
    stop_price: FiniteFloat | None = Field(default=None, gt=0, le=1000000)


class StockRiskProfile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    as_of: date
    holdings_complete: Literal[True]
    cash: FiniteFloat = Field(ge=0, le=1e12)
    total_risk_pct: FiniteFloat = Field(gt=0, le=100)
    trade_risk_pct: FiniteFloat = Field(gt=0, le=100)
    ticker_limit_pct: FiniteFloat = Field(gt=0, le=100)
    sector_limit_pct: FiniteFloat = Field(gt=0, le=100)
    buy_cost_pct: FiniteFloat = Field(ge=0, le=10)
    sell_cost_pct: FiniteFloat = Field(ge=0, le=10)
    lot_size: Literal[1, 1000] = 1000
    positions: list[StockPosition] = Field(default_factory=list, max_length=500)


def profile_path(log_dir):
    return Path(log_dir).parent / '.runtime' / 'stock-risk-profile.json'


def read_profile(log_dir):
    path = profile_path(log_dir)
    if not path.exists(): return None
    try:
        return StockRiskProfile.model_validate_json(path.read_text(encoding='utf-8')).model_dump(mode='json')
    except (ValueError, OSError):
        return None


def save_profile(log_dir, profile):
    path = profile_path(log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(profile.model_dump(mode='json'), ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    temporary.replace(path)


def allocate_stock_budget(profile, items, now):
    now = now.astimezone(TZ) if now.tzinfo else now.replace(tzinfo=TZ)
    result = dict(version='stock-pool-v1', status='unavailable', as_of=now.isoformat(),
                  allocations=[], notice=NOTICE, reason='尚未提供完整且當日確認的資金與持倉資料')
    if not profile: return result
    try:
        p = StockRiskProfile.model_validate(profile)
    except ValueError:
        result['reason'] = '資金資料格式未通過驗證'
        return result
    result['profile_as_of'] = p.as_of.isoformat()
    result['profile_hash'] = hashlib.sha256(json.dumps(p.model_dump(mode='json'), sort_keys=True).encode()).hexdigest()
    if p.as_of != now.date(): return result
    exposures, sectors, risk = {}, {}, 0.0
    buy, sell = p.buy_cost_pct / 100, p.sell_cost_pct / 100
    for pos in p.positions:
        if pos.ticker in exposures:
            result['reason'] = '同股持倉重複，請先合併確認'
            return result
        if pos.stop_price is None or pos.stop_price >= pos.market_price:
            result['reason'] = f'{pos.ticker} 缺少有效失效價或已跌破，停止新預算'
            return result
        value = pos.quantity * pos.market_price
        exposures[pos.ticker] = value
        sectors[pos.sector] = sectors.get(pos.sector, 0) + value
        risk += pos.quantity * (pos.market_price - pos.stop_price + pos.market_price * sell)
    equity = p.cash + sum(exposures.values())
    if equity <= 0:
        result['reason'] = '資金池淨值為零，無可配置預算'
        return result
    cash, remaining = p.cash, max(0, equity * p.total_risk_pct / 100 - risk)
    result.update(status='available', reason='', equity=equity, initial_cash=cash,
                  existing_stop_risk=risk, risk_limit=equity * p.total_risk_pct / 100,
                  input=p.model_dump(mode='json'))
    seen = set()
    # Deterministic ordering is a budgeting convention, not a performance rank.
    for item in sorted(items, key=lambda i: (i.get('signal_date', ''), i.get('plan_id', ''))):
        ticker = item.get('ticker')
        row = dict(plan_id=item.get('plan_id'), ticker=ticker, quantity=0, status='blocked',
                   reserved_cash=0, reserved_risk=0)
        result['allocations'].append(row)
        if ticker in seen or ticker in exposures:
            row['reason'] = '同股已有持倉或預算，避免重複曝險'
            continue
        # Only fresh, internally valid frozen stock plans are admitted.
        if item.get('quality') != 'current' or item.get('execution_status') not in ('triggered', 'pending_trigger'):
            row['reason'] = '計畫未通過目前資料或執行狀態檢查'
            continue
        try:
            stamp = datetime.fromisoformat(item['last_bar_time'])
            if stamp.tzinfo is None or not re.fullmatch(r'[1-9][0-9]{3}\.TW(O)?', str(ticker)):
                raise ValueError('unverified identity/timezone')
            stamp = stamp.astimezone(TZ)
            cutoff = min(now, now.replace(hour=13, minute=31, second=0, microsecond=0))
            if stamp.date() != now.date() or not 0 <= (cutoff - stamp).total_seconds() <= 240:
                raise ValueError('stale')
            price, stop = float(item['max_entry_price']), float(item['stop_price'])
            if not all(math.isfinite(v) for v in (price, stop)) or not 0 < stop < price:
                raise ValueError('invalid prices')
            sector = item['sector']
            if not sector or sector == '未分類': raise ValueError('unknown sector')
        except (KeyError, TypeError, ValueError):
            row['reason'] = '行情時間、產業或價格未驗證'
            continue
        seen.add(ticker)
        per_share_cash = price * (1 + buy)
        # Worst allowed entry plus round-trip cost buffer. Never claim this is a
        # maximum loss: a gap or stale user price can exceed the modelled loss.
        per_share_risk = price - stop + price * (buy + sell)
        capacity = min(cash / per_share_cash, remaining / per_share_risk,
                       equity * p.trade_risk_pct / 100 / per_share_risk,
                       max(0, equity * p.ticker_limit_pct / 100 - exposures.get(ticker, 0)) / price,
                       max(0, equity * p.sector_limit_pct / 100 - sectors.get(sector, 0)) / price)
        qty = max(0, math.floor(capacity / p.lot_size) * p.lot_size)
        reserved_cash, reserved_risk = qty * per_share_cash, qty * per_share_risk
        cash -= reserved_cash; remaining -= reserved_risk
        sectors[sector] = sectors.get(sector, 0) + qty * price
        row.update(quantity=qty, status='conditional_budget' if qty else 'blocked',
                   reason='依原計畫追價上限試算，仍需人工確認' if qty else '現金、風險或集中度餘額不足最小單位',
                   reserved_cash=round(reserved_cash, 2), reserved_risk=round(reserved_risk, 2),
                   remaining_cash=round(cash, 2), remaining_risk=round(remaining, 2), sector=sector)
    result.update(remaining_cash=round(cash, 2), remaining_risk=round(remaining, 2),
                  sector_exposure={key: round(value, 2) for key, value in sectors.items()})
    return result

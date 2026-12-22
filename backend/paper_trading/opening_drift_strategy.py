"""微台日盤雙契約同向研究。僅歷史回放，不啟動即時交易。"""
from collections import Counter, defaultdict
import re
from types import SimpleNamespace

from paper_trading.cost_model import OrderSide, SessionType
from paper_trading.strategy_engine import Signal, SignalAction, SignalDirection


STRATEGY_TYPE = "tmf_opening_drift_v1"
STOP_POINTS = 100
OPEN_MINUTE = 8 * 60 + 45
EXIT_MINUTE = 9 * 60 + 30


def research_days(tx_rows, tmf_rows, parse_bar, *, end_minute=EXIT_MINUTE):
    """在回放前稽核樣本，不以缺棒日事後平倉，也不以後續價格決定方向。"""
    groups = defaultdict(lambda: [[], []])
    for index, rows in enumerate((tx_rows, tmf_rows)):
        for row in rows:
            bar = parse_bar(row)
            minute = bar.time.hour * 60 + bar.time.minute
            if OPEN_MINUTE <= minute < 13 * 60 + 45:
                day = bar.time.date().isoformat()
                group = groups[day]
                if minute <= end_minute:
                    group[index].append((minute, bar, row))

    accepted, excluded = {}, {}
    for day, pair in sorted(groups.items()):
        reason = window_issue(day, pair, OPEN_MINUTE, end_minute)
        if reason:
            excluded[day] = reason
        else:
            accepted[day] = tuple([row for _, _, row in rows] for rows in pair)
    return accepted, excluded


def window_issue(day, pair, start, end):
    """日夜盤共用的完整性稽核，pair 依序為 TXF 與 TMF。"""
    expected = list(range(start, end + 1))
    if any(str(row.get("expiry_date", ""))[:10] == day for rows in pair for _, _, row in rows):
        return "expiry"
    if any([m for m, _, _ in rows] != expected for rows in pair):
        return "incomplete"
    if any(bar.volume <= 0 or bar.time.second or bar.time.microsecond or
           row.get("contract_metadata_status") != "verified"
           for rows in pair for _, bar, row in rows):
        return "unverified"
    # 每分鐘都必須是同一到期月的 TXF、TMF，不能混用轉倉前後的價格。
    tmf_symbol = pair[1][0][1].symbol
    expiry = str(pair[1][0][2].get("expiry_date") or "")[:10]
    symbols = ("TXF" + tmf_symbol[3:], tmf_symbol)
    if (expiry <= day or not re.fullmatch(r"TMF[A-L]\d", tmf_symbol)
            or any(bar.symbol != symbol or str(row.get("expiry_date") or "")[:10] != expiry
                   for symbol, rows in zip(symbols, pair) for _, bar, row in rows)):
        return "contract_mismatch"
    return None


class OpeningDriftStrategyEngine:
    session = SessionType.DAY
    start_minute = OPEN_MINUTE
    stop_points = STOP_POINTS
    name = STRATEGY_TYPE

    def __init__(self, *, wait_minute=True):
        self.wait_minute = wait_minute
        self.filter_counts = Counter()
        self.reset_session()

    def reset_session(self):
        self.tx = None
        self.opening = []
        self.attempted = False
        self.clear_position_info()

    def update_tx_bar(self, bar):
        self.tx = bar

    def update_tmf_bar(self, bar, session, *, has_position=False, position_side=None,
                       position_entry_price=None, position_qty=0):
        if session != self.session:
            return None
        elapsed = bar.time.hour * 60 + bar.time.minute - self.start_minute
        if has_position:
            long = position_side == OrderSide.BUY
            # 觸及停損後由回放引擎於下一根開盤成交，實際虧損可能超過預設距離。
            if self.stop is None:
                self.set_position_info(position_entry_price, position_side)
            hit = bar.low <= self.stop if long else bar.high >= self.stop
            if hit or elapsed >= EXIT_MINUTE - OPEN_MINUTE - 1:
                return Signal(bar.time, SignalDirection.LONG if long else SignalDirection.SHORT,
                              SignalAction.CLOSE_LONG if long else SignalAction.CLOSE_SHORT,
                              entry_price=bar.close, session=session,
                              reason=self.name + ("_stop" if hit else "_time"))
            return None

        trigger = 15 if self.wait_minute else 14
        if self.attempted or not 0 <= elapsed <= trigger:
            return None
        if (elapsed != len(self.opening) or not self.tx or self.tx.time != bar.time
                or min(bar.volume, self.tx.volume) <= 0):
            self.attempted = True
            self.filter_counts["incomplete_opening"] += 1
            return None
        self.opening.append((bar, self.tx))
        if elapsed != trigger:
            return None
        self.attempted = True
        return self.entry_signal(bar)

    def entry_signal(self, bar):
        # 09:00 只等待一根，方向完全由 08:45 開盤至 08:59 收盤決定。
        move, tx_move = (last.close - first.open for first, last in
                         zip(self.opening[0], self.opening[14]))
        if move * tx_move <= 0:
            self.filter_counts["flat_or_disagree"] += 1
            return None
        long = move > 0
        return Signal(bar.time, SignalDirection.LONG if long else SignalDirection.SHORT,
                      SignalAction.BUY if long else SignalAction.SELL, entry_price=bar.close,
                      qty=1, session=self.session,
                      reason=self.name + ("_delayed" if self.wait_minute else "_immediate"))

    def get_effective_stop_distances(self, bar, session, profile):
        return SimpleNamespace(initial_stop=self.stop_points)

    def set_position_info(self, entry_price, side):
        self.stop = entry_price - self.stop_points if side == OrderSide.BUY else entry_price + self.stop_points

    def clear_position_info(self):
        """平倉後保留當日已嘗試標記。"""
        self.stop = None

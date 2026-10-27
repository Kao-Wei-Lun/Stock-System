"""Atomic per-day dispatch reservation; keep the prior migration checksum frozen."""
import hashlib
SQL='''CREATE TABLE IF NOT EXISTS minute_dispatch_budget (
    trade_date DATE PRIMARY KEY, reserved_requests INT NOT NULL DEFAULT 0,
    updated_at DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4'''
CHECKSUM=hashlib.sha256(SQL.encode()).hexdigest()


def plan(state):return [] if 'minute_dispatch_budget' in state.tables else [SQL]

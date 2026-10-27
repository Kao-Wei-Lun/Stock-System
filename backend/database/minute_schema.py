"""Additive research storage. Never alter the frozen OHLCV baseline."""
import hashlib
import json

TABLES = {
    'minute_bar_observations': '''CREATE TABLE IF NOT EXISTS minute_bar_observations (
        observation_id CHAR(64) PRIMARY KEY, ticker VARCHAR(32) NOT NULL,
        bar_start DATETIME(6) NOT NULL, received_at DATETIME(6) NOT NULL,
        available_at DATETIME(6) NULL, revision_hash CHAR(64) NOT NULL,
        source VARCHAR(64) NOT NULL, payload_json JSON NOT NULL,
        UNIQUE KEY uq_minute_revision (source,ticker,bar_start,revision_hash),
        KEY idx_minute_point_in_time (ticker,bar_start,available_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
    'minute_ingestion_jobs': '''CREATE TABLE IF NOT EXISTS minute_ingestion_jobs (
        job_key CHAR(64) PRIMARY KEY, ticker VARCHAR(32) NOT NULL,
        state VARCHAR(24) NOT NULL, priority INT NOT NULL,
        attempts INT NOT NULL DEFAULT 0, next_retry_at DATETIME(6) NULL,
        lease_owner VARCHAR(128) NULL, lease_expires_at DATETIME(6) NULL,
        payload_json JSON NOT NULL, created_at DATETIME(6) NOT NULL,
        updated_at DATETIME(6) NOT NULL,
        KEY idx_minute_dispatch (state,next_retry_at,priority),
        KEY idx_minute_job_ticker (ticker,created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
}
for name in ('minute_universe_manifests', 'minute_quality_daily', 'minute_dataset_manifests'):
    TABLES[name] = f'''CREATE TABLE IF NOT EXISTS {name} (
        record_id CHAR(64) PRIMARY KEY, trade_date DATE NOT NULL,
        ticker VARCHAR(32) NOT NULL DEFAULT '', version VARCHAR(64) NOT NULL,
        available_at DATETIME(6) NOT NULL, payload_json JSON NOT NULL,
        KEY idx_{name}_date (trade_date,ticker,available_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4'''
CHECKSUM = hashlib.sha256(json.dumps(TABLES, sort_keys=True).encode()).hexdigest()


def plan(state):
    return [sql for name, sql in TABLES.items() if name not in state.tables]

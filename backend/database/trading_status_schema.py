"""Additive migration; do not change the existing baseline schema checksum."""
import hashlib
import json

TABLES = {
    'tw_security_events': '''CREATE TABLE IF NOT EXISTS tw_security_events (
        event_key CHAR(64) NOT NULL PRIMARY KEY,
        ticker VARCHAR(32) NOT NULL,
        kind VARCHAR(24) NOT NULL,
        effective_from DATETIME NOT NULL,
        effective_to DATETIME NULL,
        source VARCHAR(64) NOT NULL,
        source_url VARCHAR(512) NOT NULL,
        verified BOOLEAN NOT NULL DEFAULT FALSE,
        evidence_json JSON NOT NULL,
        checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY idx_security_event_ticker (ticker,effective_from),
        KEY idx_security_event_kind (kind,effective_from,effective_to)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
    'tw_security_status_runs': '''CREATE TABLE IF NOT EXISTS tw_security_status_runs (
        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        source VARCHAR(64) NOT NULL,
        source_url VARCHAR(512) NOT NULL,
        status VARCHAR(16) NOT NULL,
        event_count INT NOT NULL DEFAULT 0,
        error VARCHAR(512) NULL,
        payload_json JSON NOT NULL,
        checked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY idx_security_status_source (source,id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
}
CHECKSUM = hashlib.sha256(json.dumps(TABLES,sort_keys=True).encode()).hexdigest()


def plan(state):
    return [sql for table,sql in TABLES.items() if table not in state.tables]

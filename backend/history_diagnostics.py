"""Allowlisted history telemetry. Never persist provider exception text."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import math
import re
import time

CALLERS = frozenset({'unspecified', 'daily_gap_sync', 'history_backfill', 'intraday_observation', 'capacity_probe'})
CATEGORIES = frozenset({'none', 'not_found', 'authentication', 'rate_limited', 'timeout', 'network',
                        'permission', 'invalid_request', 'server_error', 'configuration',
                        'unavailable', 'caller_cancelled', 'caller_timeout', 'unknown'})
OPERATIONS = frozenset({'stock candles', 'stock historical candles', 'stock intraday candles'})
CONTEXT = ContextVar('history_diagnostic_context', default={})
BYPASS_EMPTY_CACHE = ContextVar('history_bypass_empty_cache', default=False)
DAILY_TARGET = ContextVar('history_daily_target', default=None)


@contextmanager
def history_context(*, caller=None, symbol=None, parameters=None, force=False, timeout_seconds=None, daily_target=None):
    value = dict(CONTEXT.get())
    if caller is not None:
        value['caller'] = caller if caller in CALLERS else 'unspecified'
    if symbol is not None:
        # Connect recovery attempts without storing watchlists or arbitrary fields.
        raw = json.dumps([symbol, parameters or {}], sort_keys=True, default=str).encode()
        value['request_id'] = hashlib.sha256(raw).hexdigest()[:16]
    if timeout_seconds is not None:
        value['deadline'] = time.monotonic() + max(0, timeout_seconds)
    token = CONTEXT.set(value)
    bypass = BYPASS_EMPTY_CACHE.set(force or BYPASS_EMPTY_CACHE.get())
    daily = DAILY_TARGET.set(daily_target) if daily_target is not None else None
    try:
        yield
    finally:
        CONTEXT.reset(token)
        BYPASS_EMPTY_CACHE.reset(bypass)
        if daily is not None:
            DAILY_TARGET.reset(daily)


def failure_details(error):
    status = None
    for obj in (error, getattr(error, 'response', None)):
        for name in ('status_code', 'status'):
            raw = getattr(obj, name, None)
            if str(raw).isdigit() and 400 <= int(raw) <= 599:
                status = int(raw)
                break
        if status is not None:
            break
    text = str(error).lower()
    if status is None:
        match = re.search(r'(?:status(?:_?code)?[\s"\x27:=]+|http\s+)([45]\d{2})\b', text)
        if match:
            status = int(match[1])
    if status == 429 or 'rate limit' in text or 'ratelimit' in text:
        category = 'rate_limited'
    elif status == 401 or any(s in text for s in ('unauthorized', 'token expired', 'invalid authentication credentials')):
        category = 'authentication'
    elif status == 404 or 'resource not found' in text:
        category = 'not_found'
    elif status == 403:
        category = 'permission'
    elif status in (400, 405, 409, 422):
        category = 'invalid_request'
    elif status is not None and status >= 500:
        category = 'server_error'
    elif isinstance(error, TimeoutError) or 'timeout' in text or 'timed out' in text:
        category = 'timeout'
    elif isinstance(error, ConnectionError) or any(s in text for s in ('connection', 'disconnect', 'dns', 'name resolution')):
        category = 'network'
    elif any(s in text for s in ('certificate', 'invalid api key', 'login failed', '憑證', '密碼錯誤')):
        category = 'configuration'
    else:
        category = 'unknown'
    return {'error_category': category, 'http_status': status}


def safe_context():
    value = CONTEXT.get()
    request_id = value.get('request_id')
    return {'caller': value.get('caller') if value.get('caller') in CALLERS else 'unspecified',
            'request_id': request_id if isinstance(request_id, str) and re.fullmatch('[a-f0-9]{16}', request_id) else None}


def cancellation_category():
    deadline = CONTEXT.get().get('deadline')
    return 'caller_timeout' if deadline is not None and time.monotonic() >= deadline else 'caller_cancelled'


def sanitize_event(event):
    """Defense in depth: new SDK fields cannot leak through dictionary expansion."""
    def number(key, default=0):
        value = event.get(key)
        return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else default
    request_id = event.get('request_id')
    status = event.get('http_status')
    account = event.get('account_id')
    return {
        'account_id': account if type(account) is int else None,
        'operation': event.get('operation') if event.get('operation') in OPERATIONS else 'stock candles',
        'started': number('started'), 'elapsed_seconds': number('elapsed_seconds'),
        'outcome': event.get('outcome') if event.get('outcome') in {'success','error','unavailable','cancelled','rate_limited'} else 'error',
        'factor': event.get('factor') if event.get('factor') in (1,2) else 1,
        'phase': event.get('phase') if event.get('phase') in ('baseline','accelerated') else None,
        'event_kind': event.get('event_kind') if event.get('event_kind') in {'request_completed','caller_cancelled','queue_cancelled'} else 'request_completed',
        'caller': event.get('caller') if event.get('caller') in CALLERS else 'unspecified',
        'error_category': event.get('error_category') if event.get('error_category') in CATEGORIES else ('none' if event.get('outcome')=='success' else 'unknown'),
        'http_status': status if type(status) is int and 400 <= status <= 599 else None,
        'request_id': request_id if isinstance(request_id,str) and re.fullmatch('[a-f0-9]{16}',request_id) else None,
    }

"""Local at-most-once delivery guard. Unknown outcomes need reconciliation."""
import hashlib
import json
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from runtime_lock import runtime_lock


def content_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class ReportBusy(RuntimeError):
    """Another process owns the preview, snapshot or final report paths."""


@contextmanager
def report_run_guard(directory: Path, report_date: str):
    # The kernel releases the lock on exit, including a terminated CLI. A
    # delivery claim below has a different lifetime and must never time out.
    day = date.fromisoformat(report_date).isoformat()
    # A preview/dry run must not create the delivery ledger.
    lock_root = (directory.parent.parent / '.runtime' / 'report-writers'
                 if directory.parent.name == 'log' else directory.with_name(directory.name + '_locks'))
    with runtime_lock(lock_root / f'{day}.lock') as acquired:
        if not acquired:
            raise ReportBusy('同日日報已有程序執行中')
        yield


def _scope(recipients):
    values = sorted({recipient.strip().lower() for recipient in recipients if recipient.strip()})
    if not values:
        raise ValueError('寄送範圍至少須有一位收件者。')
    return values


def _key(report_date, recipient_scope):
    return content_hash(json.dumps(['daily_tw', report_date, recipient_scope], ensure_ascii=False))


def delivery_record(directory: Path, report_date: str, recipients: list[str]) -> dict:
    """Scheduled senders must not resend on scope drift, partial writes or legacy claims."""
    expected = _key(report_date, _scope(recipients))
    claimed = directory / f'{expected}.json'
    try:
        item = json.loads(claimed.read_text(encoding='utf-8'))
    except FileNotFoundError:
        pass
    except (ValueError, OSError):
        return {'status': 'unknown'}
    else:
        if isinstance(item, dict) and item.get('key') == expected and item.get('report_date') == report_date:
            if item.get('status') == 'sent':
                return item
            if item.get('status') == 'pending_or_unknown' and _valid_claim_id(item.get('claim_id')):
                return {'status': 'unknown', 'pending_id': item.get('claim_id')}
        return {'status': 'unknown'}

    # A manual or legacy channel may have used a different recipient list.
    for folder in (directory, directory / 'backend', directory / 'cli'):
        for path in folder.glob('*.json'):
            if path == claimed:
                return {'status': 'unknown'}
            try:
                item = json.loads(path.read_text(encoding='utf-8'))
            except (ValueError, FileNotFoundError):
                continue
            if isinstance(item, dict) and item.get('report_date') == report_date:
                return {'status': 'unknown'}
    return {'status': 'absent'}


def delivery_status(directory: Path, report_date: str, recipients: list[str]) -> str:
    return delivery_record(directory, report_date, recipients)['status']


def archive_before_handoff_failure(path: Path):
    """Called only when SMTP provably failed before any send_message call."""
    record = json.loads(path.read_text(encoding='utf-8'))
    if record.get('key') != path.stem or record.get('status') != 'pending_or_unknown':
        raise RuntimeError('寄送紀錄狀態已改變，停止自動重試。')
    claim_id = record['claim_id']
    if not _valid_claim_id(claim_id):
        raise ValueError('無效的寄送識別碼。')
    folder = path.parent / 'not_sent'
    folder.mkdir(exist_ok=True)
    path.replace(folder / f'{path.stem}-{claim_id}.json')


def _valid_claim_id(value):
    return isinstance(value, str) and len(value) == 32 and all(c in '0123456789abcdef' for c in value)


def confirmed_not_sent(directory: Path, report_date: str, recipients: list[str], pending_id) -> bool:
    """An old failure for the same day must never unlock a different attempt."""
    if not _valid_claim_id(pending_id):
        return False
    key = _key(report_date, _scope(recipients))
    path = directory / 'not_sent' / f'{key}-{pending_id}.json'
    try:
        item = json.loads(path.read_text(encoding='utf8'))
    except (ValueError, OSError):
        return False
    return (isinstance(item, dict) and item.get('key') == key and item.get('report_date') == report_date
            and item.get('claim_id') == pending_id and item.get('status') == 'pending_or_unknown')


def _check_legacy_deliveries(directory: Path, report_date: str, content_key: str) -> None:
    for channel in ('backend', 'cli'):
        legacy = directory / channel
        if (legacy / f'{content_key}.json').exists():
            raise RuntimeError('既有寄送紀錄涵蓋此版本；請查核寄送狀態。')
        for path in legacy.glob('*.json'):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (ValueError, FileNotFoundError):
                continue
            # Legacy records left recipient scope inside a content-dependent hash.
            # If the content changed, we cannot safely infer a different scope.
            if isinstance(data, dict) and data.get('report_date') == report_date:
                raise RuntimeError('此日已有舊版寄送紀錄，原收件範圍需人工核對。')


def claim_delivery(directory: Path, *, report_date, recipients, markdown, html):
    recipient_scope = _scope(recipients)
    markdown_hash, html_hash = content_hash(markdown), content_hash(html)
    legacy_key = content_hash(json.dumps([report_date, recipient_scope, markdown_hash, html_hash], ensure_ascii=False))
    _check_legacy_deliveries(directory, report_date, legacy_key)
    key = _key(report_date, recipient_scope)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{key}.json'
    # Exclusive creation protects concurrent reruns. A pending/unknown claim is
    # deliberately not expired: SMTP may have accepted mail before a timeout.
    try:
        with path.open('x', encoding='utf-8') as stream:
            json.dump({'status': 'pending_or_unknown', 'report_date': report_date, 'key': key, 'claim_id': uuid4().hex,
                       'markdown_sha256': markdown_hash, 'html_sha256': html_hash}, stream)
    except FileExistsError as exc:
        raise RuntimeError('此交易日與收件範圍已有寄送紀錄；請查核完成、進行中或未明狀態。') from exc
    return path


def mark_sent(path: Path):
    data = json.loads(path.read_text(encoding='utf-8'))
    data['status'] = 'sent'
    temporary = None
    try:
        with NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8') as stream:
            temporary = Path(stream.name)
            json.dump(data, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

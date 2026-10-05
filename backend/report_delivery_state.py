"""Local at-most-once delivery guard. Unknown outcomes need reconciliation."""
import hashlib
import json
from pathlib import Path


def content_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def claim_delivery(directory: Path, *, report_date, recipients, markdown, html):
    key = content_hash(json.dumps([report_date, sorted(set(r.strip().lower() for r in recipients)),
                                 content_hash(markdown), content_hash(html)], ensure_ascii=False))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{key}.json'
    # Exclusive creation protects concurrent reruns. A pending/unknown claim is
    # deliberately not expired: SMTP may have accepted mail before a timeout.
    try:
        with path.open('x', encoding='utf-8') as stream:
            json.dump({'status': 'pending_or_unknown', 'report_date': report_date, 'key': key}, stream)
    except FileExistsError as exc:
        raise RuntimeError('此版本寄送已完成、進行中或結果未明；請先查核寄送紀錄，禁止自動重寄。') from exc
    return path


def mark_sent(path: Path):
    data = json.loads(path.read_text(encoding='utf-8'))
    data['status'] = 'sent'
    path.write_text(json.dumps(data), encoding='utf-8')

"""Lossless archive access. Public identities stay *.json after compression."""
import gzip
import json
from pathlib import Path

COMPRESSIBLE = ('capital_flow', 'flow_snapshots', 'flow_daily')


def resolve(path):
    path = Path(path)
    if path.exists() or path.suffix == '.gz':
        return path
    return path.with_name(path.name + '.gz')


def exists(path):
    return resolve(path).exists()


def stat(path):
    try:
        return resolve(path).stat()
    except FileNotFoundError:
        return resolve(path).stat()  # A compressor may have just published gzip.


def read_json(path):
    for attempt in range(2):
        actual = resolve(path)
        try:
            if actual.suffix == '.gz':
                with gzip.open(actual, 'rt', encoding='utf-8') as stream:
                    return json.load(stream)
            return json.loads(actual.read_text(encoding='utf-8'))
        except FileNotFoundError:
            if attempt:
                raise


def files(folder, pattern='*.json'):
    """Return logical names once, including a publication/removal race."""
    folder = Path(folder)
    # Gzip first: publication precedes raw removal, so a concurrent migration
    # cannot make an existing record disappear between these directory scans.
    packed = {p.with_suffix('') for p in folder.glob(pattern + '.gz')}
    return sorted(packed | set(folder.glob(pattern)))

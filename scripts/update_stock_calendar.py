"""Fetch and validate a published TWSE annual schedule; never guesses next year."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from tw_trading_calendar import DATA_DIR, parse_annual


def save_calendar(raw, year, folder, source):
    parse_annual(json.loads(raw), year)  # Validate BEFORE touching any existing files.
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    meta = {'source': source, 'sha256': hashlib.sha256(raw).hexdigest(),
            'retrieved_at': datetime.now(timezone.utc).isoformat()}
    for name, data in [(f'twse_{year}.json', raw), (f'twse_{year}.meta.json', json.dumps(meta, indent=2).encode())]:
        path = folder / name
        temp = path.with_suffix(path.suffix + '.tmp')
        temp.write_bytes(data)
        temp.replace(path)  # A concurrent reader sees a checksum mismatch and stops safely.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--year', type=int, required=True)
    parser.add_argument('--out-dir', type=Path, default=DATA_DIR)
    args = parser.parse_args()
    source = f'https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=json&queryYear={args.year}'
    response = requests.get(source, timeout=20)
    response.raise_for_status()
    save_calendar(response.content, args.year, args.out_dir, source)
    print(f'Validated calendar saved: {args.year}')


if __name__ == '__main__':
    main()

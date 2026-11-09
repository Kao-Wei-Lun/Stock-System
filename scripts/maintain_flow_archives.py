"""Local-only maintenance, dry-run by default. No provider calls or orders."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from flow_archive_maintenance import maintain
from flow_storage import health


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--max-files',type=int,default=200)
    parser.add_argument('--max-seconds',type=float,default=15)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]/'log'
    result={'maintenance':maintain(root,apply=args.apply,max_files=args.max_files,max_seconds=args.max_seconds),'storage':health(root)}
    output=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(output,encoding='utf-8')
    print(output)
    return 1 if result['maintenance']['status']=='error' else 0


if __name__=='__main__':raise SystemExit(main())

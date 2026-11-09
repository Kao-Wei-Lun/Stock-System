"""Reassess local archived evidence without fetching providers or backdating.

Default: preview only. --apply appends revisions; optimistic guards skip records
changed by a live collector since the preview snapshot. No historical deletion.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'backend'))
from market_importance import with_assessment, revenue_evidence, VERSION
from market_intelligence_store import MarketIntelligenceStore


def matching_evidence(folder, wanted, cutoff):
    found = {}
    for path in sorted(Path(folder).glob('snapshot_*.json'),reverse=True):
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        if datetime.fromisoformat(snapshot['checked_at']) > cutoff:
            continue
        for item in snapshot.get('items',[]):
            key=item.get('evidence_id')
            if key in wanted and key not in found and datetime.fromisoformat(item['available_at']) <= cutoff:
                found[key]=item
        if wanted.issubset(found):
            break
    return found


def run(store, evidence_folder, *, apply=False):
    cutoff=datetime.now(timezone.utc)
    rows=store.records(cutoff=cutoff)
    wanted={r['evidence_id'] for r in rows if r['kind']=='release' and r.get('evidence_id')}
    evidence=matching_evidence(evidence_folder,wanted,cutoff) if wanted else {}
    grouped=defaultdict(list);expected={};distribution=defaultdict(Counter)
    for row in rows:
        expected[row['item_id']]=row['revision']
        candidate=dict(row)
        match=evidence.get(row.get('evidence_id'))
        # Exact content hash AND issuer/period must match; a newer month must not
        # be substituted for missing evidence of this historical observation.
        if row['kind']=='release' and match and match.get('data_period')==row.get('data_period') and any(e.get('ticker')==match.get('ticker') for e in row.get('entities',[])):
            candidate['revenue_evidence']=revenue_evidence(match['raw'])
        candidate=with_assessment(candidate)
        grouped[row['source']].append(candidate)
        a=candidate['assessment'];distribution[row['kind']][f"{a['status']}:{a['level']}"]+=1
    writes={}
    if apply:
        for source,items in grouped.items():
            writes[source]=store.ingest(source,items,expected_revisions=expected)
    return dict(version=VERSION,apply=apply,checked_at=cutoff.isoformat(),items=len(rows),
                matching_revenue_evidence=len(evidence),distribution={k:dict(v) for k,v in distribution.items()},writes=writes)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    result=run(MarketIntelligenceStore(ROOT/'.runtime/market-intelligence.sqlite3'),ROOT/'log/company_evidence',apply=args.apply)
    value=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(value,encoding='utf-8')
    print(value)

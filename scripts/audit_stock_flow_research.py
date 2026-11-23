"""Audit immutable stock flow cohorts; no trading, email or database writes."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from flow_validation import audit

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log-dir',default='log');p.add_argument('--cutoff',required=True)
    p.add_argument('--prices-json',help='具未還原口徑、股務事件對帳及來源憑證的日收盤 JSON')
    p.add_argument('--experiment',choices=['flow_research','flow_activity','pressure_confirmation'],default='flow_research')
    p.add_argument('--cost-bps',default='10,30,50',help='純研究往返成本情境，非實際費率')
    p.add_argument('--holdout-from',help='事前固定留出期首日 YYYY-MM-DD');p.add_argument('--output',required=True)
    a=p.parse_args();prices=json.loads(Path(a.prices_json).read_text(encoding='utf-8')) if a.prices_json else None
    result=audit(a.log_dir,a.cutoff,prices,[float(c) for c in a.cost_bps.split(',')],a.holdout_from,a.experiment)
    path=Path(a.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps({'gate':result['gate'],'coverage':result['coverage'],'conclusion':result['conclusion']},ensure_ascii=False))

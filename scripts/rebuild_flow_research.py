"""Rebuild one research cutoff from local raw snapshots; no provider calls."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from flow_reconstruction import reconstruct

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date',required=True)
    parser.add_argument('--at',required=True,help='Taipei HH:MM')
    parser.add_argument('--save',action='store_true',help='Save separate research artifact; never overwrite observed data')
    args=parser.parse_args()
    result=reconstruct(Path(__file__).resolve().parents[1]/'log',args.date,f'{args.date}T{args.at}:00+08:00',save=args.save)
    print(json.dumps({'date':args.date,'review_valid':result['review_valid'],'provenance':result['provenance'],
        'windows':{w:{'status':v['status'],'valid':v['valid']} for w,v in result['windows'].items()}},ensure_ascii=False))

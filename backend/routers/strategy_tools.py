"""Research and manual-account utilities; no execution connectivity."""
from fastapi import APIRouter, HTTPException
import strategy_ledger as ledger

router=APIRouter(prefix='/api/strategy-tools',tags=['strategy-tools'])

@router.get('/pools')
def pools():return {'items':ledger.list_pools()}

@router.post('/pools')
def new_pool(payload:ledger.PoolInput):return {'id':ledger.create_pool(payload)}

@router.get('/pools/{pool_id}')
def pool(pool_id:int):
    try:return ledger.read_pool(pool_id)
    except ValueError as exc:raise HTTPException(404,str(exc)) from exc

@router.post('/pools/{pool_id}/events')
def event(pool_id:int,payload:ledger.LedgerEvent):
    try:return ledger.append_event(pool_id,payload)
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc

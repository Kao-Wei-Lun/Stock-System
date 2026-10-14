"""Research and manual-account utilities; no execution connectivity."""
from fastapi import APIRouter, HTTPException
import strategy_ledger as ledger
import asset_benchmark as benchmark
from datetime import date
from pydantic import BaseModel

router=APIRouter(prefix='/api/strategy-tools',tags=['strategy-tools'])

@router.get('/calendar')
def calendar_status():
    from calendar_monitor import status
    return status()

@router.post('/calendar/refresh')
def calendar_refresh():
    from calendar_monitor import refresh
    return refresh()

class BenchmarkSelection(BaseModel):
    id:str|None=None

@router.get('/benchmark')
def benchmark_settings():return benchmark.settings()

@router.put('/benchmark')
def benchmark_select(payload:BenchmarkSelection):
    try:benchmark.select(payload.id);return benchmark.settings()
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc

@router.post('/benchmark/month/{month}')
def benchmark_month(month:date):
    try:return benchmark.refresh_month(month)
    except Exception as exc:raise HTTPException(422,'含息基準更新失敗，保留原資料：'+type(exc).__name__) from exc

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

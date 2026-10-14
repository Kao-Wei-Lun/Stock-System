"""Research and manual-account utilities; no execution connectivity."""
from fastapi import APIRouter, HTTPException
import strategy_ledger as ledger
import asset_benchmark as benchmark
from datetime import date
from pydantic import BaseModel,Field

class MinuteBackfillRequest(BaseModel):
    ticker:str=Field(pattern=r'^[0-9]{4,6}[A-Z]?\.TW(?:O)?$')
    start:date
    end:date

class NoticeConfirmation(BaseModel):
    notice_id:str
    day:date
    decision:str

router=APIRouter(prefix='/api/strategy-tools',tags=['strategy-tools'])

@router.post('/minute-backfill')
async def minute_backfill(payload:MinuteBackfillRequest):
    import asyncio
    from providers import fetcher,opportunity_service
    import json
    from datetime import datetime
    from stock_minute_history import TZ
    try:
        result=await asyncio.wait_for(fetcher.backfill_stock_minutes(payload.ticker,payload.start,payload.end),30)
        folder=opportunity_service.log_dir/'minute_backfill'/str(datetime.now(TZ).date())
        folder.mkdir(parents=True,exist_ok=True)
        (folder/f'{payload.ticker}-{datetime.now(TZ):%H%M%S%f}.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
        return result
    except Exception as exc:raise HTTPException(422,'分鐘回補未完成，既有資料保留：'+type(exc).__name__) from exc

@router.get('/calendar')
def calendar_status():
    from calendar_monitor import status
    return status()

@router.post('/calendar/confirm')
def calendar_confirm(payload:NoticeConfirmation):
    from calendar_monitor import confirm_notice
    try:return confirm_notice(payload.notice_id,payload.day,payload.decision)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc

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

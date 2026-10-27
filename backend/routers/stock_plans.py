"""Observation-only plans with server-derived evidence and revision guards."""
import asyncio
from datetime import date, datetime
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from providers import stock_plan_service as service
from stock_bar_time import TZ

router=APIRouter(prefix='/api/opportunities/plans',tags=['stock-observation-plans'])


class Draft(BaseModel):
    model_config=ConfigDict(extra='forbid')
    ticker:str=Field(pattern=r'^[0-9]{4,6}[A-Z]?\.TW(?:O)?$')
    strategy_id:Literal['baseline_opening_retest','heat_breakout_retest','trend_pullback_recovery','sector_broadening']
    report_date:date
    target_session:date
    dataset_ids:list[str]=Field(min_length=1,max_length=10)


class Revision(Draft):
    expected_revision:int=Field(ge=1)


class Freeze(BaseModel):
    expected_revision:int=Field(ge=1)


def fail(exc):
    code=str(exc)
    return HTTPException(409 if code in ('revision_conflict','incomplete_evidence','expired_target_session') else 422,code)


@router.get('')
async def plans(report_date:date|None=None,target_session:date|None=None,type:Literal['stock']='stock',cursor:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=200)):
    values=await asyncio.to_thread(service.store.list,report_date=str(report_date) if report_date else None,target_session=str(target_session) if target_session else None,offset=cursor,limit=limit)
    return {'schema_version':'stock-observation-plan-v2','items':values,'next_cursor':cursor+limit if len(values)==limit else None,
            'notice':'觀察計畫不是交易指示；新規則尚在研究，不提供預測勝率。'}


@router.post('',status_code=201)
async def create(payload:Draft):
    try:return await service.draft(payload.ticker,payload.strategy_id,payload.report_date,payload.target_session,payload.dataset_ids)
    except ValueError as exc:raise fail(exc) from exc


@router.get('/{identity}/history')
async def history(identity:str):
    result=await asyncio.to_thread(service.store.history,identity)
    if not result['revisions']:raise HTTPException(404,'plan_not_found')
    return result


@router.post('/{identity}/revisions',status_code=201)
async def revise(identity:str,payload:Revision):
    try:return await service.draft(payload.ticker,payload.strategy_id,payload.report_date,payload.target_session,payload.dataset_ids,plan_id=identity,expected_revision=payload.expected_revision)
    except ValueError as exc:raise fail(exc) from exc


@router.post('/{identity}/freeze')
async def freeze(identity:str,payload:Freeze):
    try:
        from stock_research_settings import enabled
        if not enabled('observation_plans'):raise ValueError('feature_disabled')
        result=await asyncio.to_thread(service.store.freeze,identity,payload.expected_revision)
        await asyncio.to_thread(service.store.export_signals,service.folder,str(datetime.now(TZ).date()))
        return result
    except ValueError as exc:raise fail(exc) from exc


@router.post('/{identity}/cancel')
async def cancel(identity:str):
    try:
        result=await asyncio.to_thread(service.store.cancel,identity)
        await asyncio.to_thread(service.store.export_signals,service.folder,str(datetime.now(TZ).date()))
        return result
    except ValueError as exc:raise fail(exc) from exc

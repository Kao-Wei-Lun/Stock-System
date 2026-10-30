import asyncio
from typing import Literal
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from providers import stock_research_service as service
from stock_strategy_registry import registry,VERSION
from stock_research_runs import public

router=APIRouter(prefix='/api/research',tags=['stock-execution-research'])


@router.get('/capabilities')
async def capabilities():
    from stock_research_settings import settings
    return {'version':'stock-minute-afterhours-v1','features':settings(),'strategy_version':VERSION}


@router.get('/pipeline')
async def pipeline_status():
    from providers import stock_research_pipeline
    return await asyncio.to_thread(stock_research_pipeline.status)


class PlanRef(BaseModel):
    plan_id:str=Field(pattern=r'^[a-f0-9]{32}$')
    revision:int=Field(ge=1)


class Run(BaseModel):
    model_config=ConfigDict(extra='forbid')
    strategy_version:str=VERSION
    strategy_ids:list[str]=Field(min_length=1,max_length=4)
    dataset_ids:list[str]=Field(min_length=1,max_length=1000)
    plan_refs:list[PlanRef]=Field(min_length=1,max_length=1000)
    cost_version:str=Field(min_length=1,max_length=80)
    split_version:Literal['120-20-20-purge10-v1']='120-20-20-purge10-v1'
    idempotency_key:str=Field(min_length=8,max_length=120)


@router.get('/strategies')
async def strategies():
    return {'items':registry(),'cost_versions':[k for k,v in service.costs().items() if v.get('verified')],
            'cost_models':[{k:v.get(k) for k in ('version','effective_from','effective_through','assumptions')} for v in service.costs().values() if v.get('verified')],
            'notice':'成本版本需有商品、生效日、稅費與交易單位證據；不沿用期貨費率。'}


@router.get('/runs')
async def runs():return {'items':[public(r) for r in await asyncio.to_thread(service.store.list)]}


@router.post('/runs',status_code=202)
async def submit(payload:Run):
    try:return await service.submit(payload.model_dump(exclude={'idempotency_key'}),payload.idempotency_key)
    except ValueError as exc:raise HTTPException(409 if str(exc)=='idempotency_conflict' else 422,str(exc)) from exc


@router.get('/runs/{identity}')
async def status(identity:str):
    run=await asyncio.to_thread(service.store.get,identity)
    if not run:raise HTTPException(404,'run_not_found')
    return public(run)


@router.get('/runs/{identity}/results')
async def results(identity:str):
    run=await asyncio.to_thread(service.store.get,identity)
    if not run:raise HTTPException(404,'run_not_found')
    return {'run_id':identity,'state':run['state'],'outcomes':run['outcomes'],'result':run.get('result'),
            'manifest':{k:v for k,v in run['material'].items() if k not in ('plans','datasets')},'result_hash':run.get('result_hash')}


@router.post('/runs/{identity}/cancel')
async def cancel(identity:str):
    try:return public(await asyncio.to_thread(service.store.cancel,identity))
    except ValueError as exc:raise HTTPException(404,str(exc)) from exc

import json
import pytest
from market_importance import assess, revenue_evidence, VERSION
from market_intelligence_store import MarketIntelligenceStore


def row(**extra):
    return dict(kind='news',title='台積電營收公布',url='https://example.com/a',markets=['TW'],**extra)


def revenue(current=130,previous_month=100,previous_year=100):
    return dict(kind='release',title='月營收',url='https://example.com/revenue',source_class='official',
                entities=[{'ticker':'2330.TW'}],data_period='11509',
                revenue_evidence=dict(current=current,previous_month=previous_month,previous_year=previous_year))


@pytest.mark.parametrize('current,month,year,level',[(130,100,100,'high'),(70,100,100,'high'),(115,115,100,'medium'),(114,114,100,'low'),(400,100,100,'high'),(401,100,100,'medium'),(130,150,100,'medium')])
def test_revenue_thresholds_and_direction(current,month,year,level):
    r=assess(revenue(current,month,year))
    assert r['level']==level and r['status']=='assessed'
    assert r['version']==VERSION and r['price_confirmation']=='not_evaluated'
    assert r['reasons']


@pytest.mark.parametrize('value',[None,'-',float('inf'),float('nan'),-1,True])
def test_invalid_numbers_never_become_a_rating(value):
    r=assess(revenue(value))
    assert r['level']=='unrated' and r['status']=='insufficient_evidence'
    assert r['missing']


def test_zero_base_and_untrusted_revenue():
    assert assess(revenue(previous_year=0))['status']=='insufficient_evidence'
    r=revenue();r['source_class']='media'
    assert assess(r)['status']=='insufficient_evidence'
    assert revenue_evidence({'營業收入-當月營收':'1,234'})['current']==1234


@pytest.mark.parametrize('title',['公司否認破產傳聞','若公司違約將如何處理？','Fed是否降息？','傳Anthropic斥資採購設備'])
def test_denial_and_speculation_cannot_confirm_a_high_impact_event(title):
    r=assess({**row(), 'title':title,'source_class':'official'})
    assert r['status']=='preliminary' and r['confidence']=='low' and r['level']!='high'


def test_title_only_has_topic_not_verified_impact():
    r=assess({**row(),'title':'公司暫停交易','source_class':'official'})
    assert r['level']=='medium' and r['status']=='preliminary' and r['missing']
    assert assess({**row(),'title':'未提供事件內容'})['status']=='insufficient_evidence'


@pytest.mark.parametrize('title,category,level',[
    ('ETF將進行分割作業','corporate_action','medium'),
    ('公司上市股票得為融資融券交易','exchange_rules','medium'),
    ('上週外資賣超統計','market_data','medium'),
    ('太空產業博覽會台南登場','industry_context','low'),
    ('國銀金檢缺失','regulatory','medium'),
    ('公司取消擴廠','operations','medium'),
])
def test_source_topics_are_classified_without_claiming_verified_impact(title,category,level):
    r=assess({**row(),'title':title})
    assert (r['category'],r['level'],r['status'])==(category,level,'preliminary')


def test_structured_event_requires_source_date_and_entity():
    event=dict(kind='event',title='契約到期',url='https://example.com',source='taifex_expiry',
               event_type='expiry',event_date='2026-11-18',entities=[{'ticker':'TMFK6'}])
    assert assess(event)['level']=='high'
    for patch in [dict(event_date='not-date'),dict(entities=[]),dict(source='unknown')]:
        assert assess({**event,**patch})['status']=='insufficient_evidence'
    macro={**event,'source_class':'official','event_type':'macro','title':'Regional data release'}
    assert assess(macro)['level']=='medium'


def test_archive_assessment_idempotent_and_historical_cutoff(tmp_path):
    store=MarketIntelligenceStore(tmp_path/'archive.sqlite')
    original=revenue()
    assert store.ingest('official',[original],now='2026-11-09T00:00:00+00:00')['new']==1
    assert store.ingest('official',[original],now='2026-11-09T01:00:00+00:00')['unchanged']==1
    assert store.ingest('official',[revenue(105)],now='2026-11-09T02:00:00+00:00')['updated']==1
    prior=store.query(cutoff='2026-11-09T01:30:00+00:00',assessment_status='assessed',importance='high')
    assert prior['total']==1 and prior['items'][0]['assessment']['assessed_at']=='2026-11-09T00:00:00+00:00'
    assert store.query(cutoff='2026-11-09T03:00:00+00:00',importance='high')['total']==0
    assert store.query(cutoff='2026-11-09T03:00:00+00:00')['assessment_counts']=={'assessed':1}


def test_old_archive_without_assessment_is_not_retroactively_rated(tmp_path):
    store=MarketIntelligenceStore(tmp_path/'archive.sqlite')
    with store.connect() as conn:
        conn.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)',('old','old','2026-11-08T00:00:00+00:00','news','old',json.dumps(row())))
    result=store.query(cutoff='2026-11-09T01:00:00+00:00',assessment_status='not_assessed')
    assert result['total']==1 and 'assessment' not in result['items'][0]


def test_maintenance_does_not_overwrite_a_newer_collector_revision(tmp_path):
    store=MarketIntelligenceStore(tmp_path/'archive.sqlite')
    store.ingest('feed',[row()],now='2026-11-09T00:00:00+00:00')
    old=store.records(cutoff='2026-11-09T01:00:00+00:00')[0]
    store.ingest('feed',[{**row(),'title':'newer'}],now='2026-11-09T02:00:00+00:00')
    result=store.ingest('feed',[old],now='2026-11-09T03:00:00+00:00',expected_revisions={old['item_id']:old['revision']})
    assert result['conflicts']==1 and result['updated']==0
    assert store.records(cutoff='2026-11-09T04:00:00+00:00')[0]['title']=='newer'


def test_local_reassessment_is_dry_by_default_and_idempotent(tmp_path):
    from scripts.assess_market_intelligence import run
    store=MarketIntelligenceStore(tmp_path/'archive.sqlite')
    item={**revenue(),'evidence_id':'matching'};item.pop('revenue_evidence')
    store.ingest('official',[item])
    folder=tmp_path/'evidence';folder.mkdir()
    record={'checked_at':'2026-01-01T00:00:00+00:00','items':[{'evidence_id':'matching','ticker':'2330.TW','data_period':'11509','available_at':'2026-01-01T00:00:00+00:00','raw':{'營業收入-當月營收':'130','營業收入-上月營收':'100','營業收入-去年當月營收':'100'}}]}
    (folder/'snapshot_1.json').write_text(json.dumps(record),encoding='utf-8')
    assert run(store,folder)['writes']=={}
    assert store.records()[0]['assessment']['status']=='insufficient_evidence'
    assert run(store,folder,apply=True)['writes']['official']['updated']==1
    assert run(store,folder,apply=True)['writes']['official']['unchanged']==1


@pytest.mark.anyio
async def test_normal_company_collector_supplies_numeric_evidence_for_new_records(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from market_news_service import MarketNewsService
    from market_news_sources import register_market_sources
    evidence=SimpleNamespace(refresh=AsyncMock(),read=Mock(return_value={
        'status':'available','sources':[{'source':'twse_revenue','status':'available'}],
        'items':[{'source':'twse_revenue','ticker':'2330.TW','kind':'revenue','data_period':'11509',
                  'title':'月營收資料','source_url':'https://example.com/official','published_at':None,
                  'publication_note':'發布時間未提供','available_at':'2026-01-01T00:00:00+00:00','evidence_id':'hash',
                  'raw':{'公司名稱':'台積電','營業收入-當月營收':'130','營業收入-上月營收':'100','營業收入-去年當月營收':'100'}}]}))
    service=MarketNewsService(tmp_path/'new.sqlite')
    register_market_sources(service,evidence,Mock())
    items=await service.collectors['twse_revenue']['collect']()
    service.store.ingest('twse_revenue',items)
    result=service.store.records()[0]
    assert result['importance']=='high' and result['assessment']['metrics']['yoy_pct']==30
    assert result['published_at'] is None

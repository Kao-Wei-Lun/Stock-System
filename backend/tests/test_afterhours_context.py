import json
from afterhours_context import build_context,ContextStore,public_plan
from scripts.daily_report.afterhours import context_lines,validated_memo
from scripts.daily_report.scope import public_report_context


def context():
    return build_context('2026-10-27','2026-10-27T19:00:00+08:00',{},[],{'counts':{'unknown':3},'universe_count':3},[],[
        {'ticker':'2330.TW','signal_date':'2026-10-26','return_1d':1,'return_3d':None,'net_pnl':10000},
        {'ticker':'TXF','signal_date':'2026-10-26','return_1d':100}])


def test_context_has_distinct_quality_and_whitelisted_price_observations():
    c=context();assert len(c['signal_validation'])==1 and 'net_pnl' not in json.dumps(c)
    assert c['signal_validation'][0]['horizons']['3']=='pending_or_missing'
    assert set(c['market_sector_review'])=={'stock','etf','etn','fund','reit'}
    lines='\n'.join(context_lines(c));assert '日報可產生不等於分鐘研究完整' in lines and '未成熟／缺資料' in lines
    assert '期貨' not in lines and '模擬' not in lines and '淨勝率' not in lines
    assert c['observation_progress']['price_horizons']['1']['mature']==1
    assert c['observation_progress']['price_horizons']['3']['pending_or_missing']==1
    assert '成熟 1 筆' in lines and c['observation_progress']['frozen']==0


def test_unknown_ai_number_ticker_and_revision_fall_back_to_fixed_facts():
    c=context();good=validated_memo(json.dumps({'evidence_ids':[c['facts'][0]['evidence_id']]}),c)
    assert '未通過' not in good and c['facts'][0]['text'] in good
    for text in ('2330.TW 明日必漲99%，買入999元','{"evidence_ids":["fake-id"]}',json.dumps({'evidence_ids':[c['facts'][0]['evidence_id']],'revision':999})):
        result=validated_memo(text,c);assert '固定事實摘要' in result and '999' not in result and '必漲' not in result


def test_context_store_is_immutable_and_get_does_not_create(tmp_path):
    store=ContextStore(tmp_path/'contexts.db');assert store.get('2026-10-27') is None and not store.path.exists()
    c=context();store.save(c)
    store.save({**c,'risk_notice':'attempted_overwrite'})
    assert store.get('2026-10-27',c['data_revision'])==c


def test_future_or_non_stock_plan_is_not_in_report():
    p={'ticker':'2330.TW','instrument_type':'stock','available_at':'2026-10-27T20:00:00+08:00'}
    assert public_plan(p,'2026-10-27T19:00:00+08:00') is None
    p.update(ticker='TXF',instrument_type='future');assert public_plan(p,'2026-10-27T21:00:00+08:00') is None
    assert public_report_context({'a':{'net_pnl':50,'return_1d':1},'research_runs':[]})=={'a':{'return_1d':1}}


def test_final_sender_uses_same_validation_as_preview(tmp_path,monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]/'scripts'))
    from scripts import send_daily_tw_report_email as sender
    monkeypatch.setattr(sender,'PROJECT_ROOT',tmp_path);log=tmp_path/'log';log.mkdir()
    day='2026-10-27';c=context()
    (log/f'codex_report_context_{day}.json').write_text(json.dumps({'afterhours_research_context':c}),encoding='utf-8')
    (log/f'ai_daily_tw_report_{day}.context-preview.md').write_text('## 1A) AI\nold\n## 1B) fixed\nkeep',encoding='utf-8')
    (log/f'codex_ai_analysis_{day}.md').write_text('2330.TW 必漲99%',encoding='utf-8')
    report,_=sender._report_from_context_preview(day)
    assert '必漲' not in report and '固定事實摘要' in report and 'keep' in report


def test_context_api_get_is_read_only(client,monkeypatch,tmp_path):
    import providers
    from types import SimpleNamespace
    store=ContextStore(tmp_path/'contexts.db');monkeypatch.setattr(providers,'afterhours_context_service',SimpleNamespace(store=store))
    assert client.get('/api/reports/afterhours-context?report_date=2026-10-27').status_code==404
    assert not store.path.exists()
    c=context();store.save(c)
    assert client.get('/api/reports/afterhours-context?report_date=2026-10-27&revision='+c['data_revision']).json()==c


def test_frozen_plan_next_session_event_preview_and_maturity(tmp_path):
    from datetime import datetime,timedelta
    from stock_bar_time import TZ
    from stock_observation_plans import PlanStore,evaluate_plan
    from afterhours_context import plan_at_cutoff
    from test_stock_observation_plans import payload,rows,now
    store=PlanStore(tmp_path/'plans.sqlite3')
    start=datetime(2026,10,26,17,tzinfo=TZ)
    p=store.write_plan({**payload(),'instrument_type':'stock','features':{**payload()['features'],'atr14':3}},now=start)
    store.freeze(p['plan_id'],1,now=start+timedelta(seconds=1))
    # A new unadmitted draft must not hide the version actually followed.
    store.write_plan(payload(),plan_id=p['plan_id'],expected_revision=1,now=start+timedelta(minutes=1))
    frozen=store.list(active=True)[0]
    result=evaluate_plan(frozen,rows([(105,102,104.5)]),now(9,16))
    assert result['lifecycle_status']=='triggered'
    event=store.event(frozen,result,now=now(9,16))
    selected=plan_at_cutoff(store.history(p['plan_id']),now(16))
    assert selected['revision']==1 and selected['latest_event']['event_id']==event['event_id']
    assert selected['latest_event']['signal_status']=='new_breakout'
    values=[]
    for mature in (False,True):
        validation={'ticker':'2330.TW','signal_date':'2026-10-26',**{f'return_{h}d':float(h) if mature else None for h in (1,3,5,10)}}
        c=build_context('2026-10-27',now(16),{},[selected],{},[],[validation])
        values.append(c)
        preview='\n'.join(context_lines(c))
        assert '2330.TW' in preview and '模擬' not in preview and '期貨' not in preview
        assert '新突破' in preview and '生命週期' in preview
        assert set(c['signal_validation'][0]['horizons'].values())==({'mature'} if mature else {'pending_or_missing'})
        ContextStore(tmp_path/'contexts.sqlite3').save(c)
    assert values[0]['data_revision']!=values[1]['data_revision']
    assert ContextStore(tmp_path/'contexts.sqlite3').get('2026-10-27',values[0]['data_revision'])==values[0]
    # These injected validation values only exercise rendering, not real returns.

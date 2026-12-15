import json
from afterhours_context import build_context,ContextStore,public_plan
from scripts.daily_report.afterhours import context_lines,report_memo,validated_memo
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


def test_draft_appendix_preserves_strategy_and_memo_highlights_daily_plan():
    day, cutoff = '2026-12-14', '2026-12-14T19:30:00+08:00'
    draft = {'ticker': '2330.TW', 'instrument_type': 'stock', 'report_date': day, 'revision': 1,
             'available_at': cutoff, 'target_session': '2026-12-15', 'evidence_status': 'unavailable',
             'conditions': {'status': 'unavailable'}}
    plans = [{**draft, 'plan_id': 'a', 'strategy_id': 'trend_pullback_recovery'},
             {**draft, 'plan_id': 'b', 'strategy_id': 'sector_broadening'}]
    research = build_context(day, cutoff, {}, plans, {}, [], [])
    display = '\n'.join(context_lines(research)).split('#### 次日計畫附表', 1)[1]
    assert '| 股票 | 策略 |' in display and '| 趨勢拉回恢復 |' in display and '| 族群廣度擴散 |' in display
    daily_plan = {'plan_id': 'daily', 'ticker': '4105.TWO', 'name': '東洋', 'signal_date': day,
                  'execution_status': 'pending_trigger', 'entry_trigger': 88, 'max_entry_price': 89.32, 'stop_price': 80.9}
    selected = [f['evidence_id'] for f in research['facts'] if f['references'][0] in ('a', 'b')]
    sections = report_memo(json.dumps({'evidence_ids': selected}), {
        'afterhours_research_context': research, 'report_date': day,
        'observation_plans': [daily_plan], 'data_quality': {'degraded': False},
    })
    assert sections.status == 'validated' and len(sections.lines) == 1
    assert '東洋（4105.TWO）' in sections.render()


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


def test_report_context_hides_conflicting_plan_thresholds_and_labels_draft():
    day, cutoff = '2026-10-27', '2026-10-27T19:00:00+08:00'
    plan = {'ticker': '2330.TW', 'instrument_type': 'stock', 'report_date': day,
            'available_at': cutoff, 'plan_id': 'plan-id', 'revision': 1,
            'target_session': '2026-10-28', 'evidence_status': 'verified',
            'strategy_id': 'trend_pullback_recovery',
            'conditions': {'status': 'watch_only', 'reference_price': 60.5,
                           'invalidation_price': 60.52, 'max_entry_price': 60.6}}
    saved = build_context(day, cutoff, {}, [plan], {}, [], [])
    public = saved['watch_plans'][0]['conditions']
    assert public['reference_price'] is None and public['invalidation_price'] is None
    display = '\n'.join(context_lines(saved))
    assert '待核對' in display and '趨勢拉回恢復' in display and '草稿' in display
    assert '60.50' not in display and '60.52' not in display
    assert plan['conditions']['invalidation_price'] == 60.52


def test_final_sender_uses_same_validation_as_preview(tmp_path,monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]/'scripts'))
    from scripts import send_daily_tw_report_email as sender
    monkeypatch.setattr(sender,'PROJECT_ROOT',tmp_path);log=tmp_path/'log';log.mkdir()
    day='2026-10-27';c=context()
    (log/f'codex_report_context_{day}.json').write_text(json.dumps({'afterhours_research_context':c}),encoding='utf-8')
    (log/f'ai_daily_tw_report_{day}.context-preview.md').write_text('## 1A) AI\nold\n## 1B) fixed\nkeep',encoding='utf-8')
    (log/f'codex_ai_analysis_{day}.md').write_text('2330.TW 必漲99%',encoding='utf-8')
    report, _, verified_context = sender._report_from_context_preview(day)
    assert verified_context is None
    assert '必漲' not in report and '固定事實摘要' in report and 'keep' in report


def test_versioned_codex_memo_from_frozen_context_to_final_report(tmp_path, monkeypatch):
    from scripts import send_daily_tw_report_email as sender
    from scripts.daily_report.afterhours import evidence_memo_contract, report_memo
    from scripts.daily_report.decision import snapshot_id

    monkeypatch.setattr(sender, 'PROJECT_ROOT', tmp_path)
    log = tmp_path / 'log'
    log.mkdir()
    research = context()
    day = research['report_date']
    saved = {'report_date': day, 'ai_output_contract': evidence_memo_contract(),
             'afterhours_research_context': research}
    saved['snapshot_id'] = snapshot_id(saved)
    (log / f'codex_report_context_{day}.json').write_text(json.dumps(saved), encoding='utf-8')
    sender._freeze_snapshot(day, f"# {saved['snapshot_id']}\n## 1A) 舊段落\n舊內容\n## 1B) 保留")

    selected = research['facts'][1]
    response = {'schema_version': saved['ai_output_contract']['schema_version'],
                'evidence_ids': [selected['evidence_id']]}
    analysis = f"<!-- snapshot_id: {saved['snapshot_id']} -->\n{json.dumps(response)}"
    sender._codex_analysis_path(day).write_text(analysis, encoding='utf-8')
    report, note, verified_context = sender._report_from_context_preview(day, require_snapshot=True)
    assert verified_context == saved
    assert 'AI status=validated, facts=1' in note
    assert 'AI 證據選讀已驗證' in report and '## 1B) 保留' in report
    assert selected['text'] in report and research['facts'][0]['text'] not in report
    assert '舊內容' not in report

    for invalid in ({'evidence_ids': response['evidence_ids']},
                    {**response, 'evidence_ids': response['evidence_ids'] * 2},
                    {**response, 'evidence_ids': []}):
        result = report_memo(json.dumps(invalid), saved)
        assert result.status == 'fixed_facts'
        assert research['facts'][0]['text'] in result.render()
    without_evidence = {**saved, 'afterhours_research_context': {'status': 'unavailable'}}
    assert report_memo(json.dumps({**response, 'evidence_ids': []}), without_evidence).status == 'unavailable'


def test_context_api_get_is_read_only(client,monkeypatch,tmp_path):
    import providers
    from types import SimpleNamespace
    store=ContextStore(tmp_path/'contexts.db');monkeypatch.setattr(providers,'afterhours_context_service',SimpleNamespace(store=store))
    assert client.get('/api/reports/afterhours-context?report_date=2026-10-27').status_code==404
    assert not store.path.exists()
    c=context();store.save(c)
    assert client.get('/api/reports/afterhours-context?report_date=2026-10-27&revision='+c['data_revision']).json()==c


def test_report_context_polls_until_slow_build_finishes(monkeypatch):
    from scripts.daily_report import afterhours

    saved=context()
    replies=iter([{'status':'queued','job_id':'one'}, *([{'status':'running'}]*9),
                  {'status':'ready','context':saved}])
    called=[]
    monkeypatch.setattr(afterhours.time,'sleep',lambda _:None)
    def http(url,**options):
        called.append(options.get('method','GET'))
        return next(replies)
    assert afterhours.fetch_report_context(http,'http://local',{'report_date':saved['report_date'],'cutoff':saved['cutoff']})==saved
    assert called.count('POST')==1 and called.count('GET')==10


def test_prepared_market_research_can_be_reused_with_report_cutoff(tmp_path,monkeypatch):
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import afterhours_context as module

    async def scenario():
        day='2026-10-27'
        db=SimpleNamespace(list_minute_manifests=AsyncMock(return_value=[]),minute_quality_summary=AsyncMock(return_value=[]))
        plans=SimpleNamespace(store=SimpleNamespace(identities_at=lambda *_,**__:[]))
        service=module.AfterhoursContextService(db,plans,tmp_path)
        warm=datetime.fromisoformat(day+'T18:45:00+08:00')
        analysis=datetime.fromisoformat(day+'T19:30:00+08:00')
        builds=[]
        monkeypatch.setattr(module,'daily_review',lambda *args,**kwargs: builds.append(args[2]) or {})
        await service.create(day,warm,prepared=True)
        queued=service.submit(day,analysis,[],[{'ticker':'2330.TW','signal_date':day,'return_1d':0}])
        assert service.job(queued['job_id'])['status']=='running'
        await service._jobs[queued['job_id']]
        value=service.job(queued['job_id'])['context']
        assert set(builds)=={warm} and len(builds)==len(module.KINDS)
        assert value['market_review_cutoff']==warm.isoformat() and value['cutoff']==analysis.isoformat()
        assert value['observation_progress']['price_horizons']['1']['mature']==1
        assert service.store.get(day,cutoff=analysis)['data_revision']==value['data_revision']
        assert db.minute_quality_summary.await_args.kwargs['cutoff']==analysis
    asyncio.run(scenario())


def test_sector_history_uses_completed_days_and_never_future_current_evidence(monkeypatch):
    import stock_sector_evidence as sector
    seen=[]
    monkeypatch.setattr(sector,'frames',lambda folder,category,day,at,basis: seen.append((day,at)) or [])
    sector.load_sector_features(None,['2026-11-19','2026-11-20','2026-11-23'],'2026-11-23T07:44:25+08:00','電子')
    assert [at.hour for _,at in seen]==[23,23,7]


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
    newer=store.write_plan(payload(),now=now(16)+timedelta(minutes=1))
    assert store.identities_at(now(16),limit=1)==[p['plan_id']]
    assert newer['plan_id'] in store.identities_at(now(16)+timedelta(minutes=2))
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

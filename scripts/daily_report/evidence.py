"""Explicit report time contract and per-source completeness, shared by AI/fallback."""
from contextvars import ContextVar
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from collections import Counter
import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import urlencode, urlsplit
try:
    from .security_names import security_label
except ImportError:  # Standalone diagnostic loaders.
    from scripts.daily_report.security_names import security_label

RUN = ContextVar('daily_report_evidence', default=None)
TZ = ZoneInfo('Asia/Taipei')
PLAN_BLOCKER_LABELS = {
    'daily_price_basis_unverified': '日 K 價格基準待核對',
    'daily_source_unverified': '日 K 來源待核對',
    'daily_source_contract_unverified': '日 K 單位或來源契約待核對',
    'daily_history_incomplete': '日 K 歷史不足',
    'minute_dataset_incomplete': '分鐘資料不齊',
    'sector_cohort_unverified': '產業樣本待核對',
    'benchmark_missing': '比較指數不足',
    'baseline_features_unavailable': '策略對照證據不足',
    'corporate_action_basis_unverified': '除權息／分割基準待核對',
    'source_session_dataset_missing': '缺少訊號日資料集',
    'reconstructed_dataset': '只有事後重建資料',
    'universe_missing': '缺少當日名冊資料',
}


def parse_aware(value):
    try:
        result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return result if result.tzinfo is not None and result.utcoffset() is not None else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def index_reference_summary(context):
    market = context.get('market_context') or {}
    references = market.get('index_references')
    if not isinstance(references, dict):
        return None
    parts = []
    for code, label in (('TWII', '加權指數'), ('SOX', '費城半導體指數')):
        row = references.get(code) or {}
        current = row.get('source_date')
        previous = row.get('previous_source_date')
        change = row.get('change_pct')
        try:
            latest, prior, report = (date.fromisoformat(day) for day in (current, previous, context.get('report_date')))
            valid_dates = prior < latest <= report and (code == 'SOX' or latest == report)
        except (TypeError, ValueError):
            valid_dates = False
        if row.get('status') == 'available' and valid_dates and type(change) in (int, float) and math.isfinite(change):
            source_label = {'yahoo_finance': 'Yahoo Finance', 'twse': '證交所'}.get(row.get('source'))
            note = f'，來源 {source_label}' if source_label else ''
            percent = f'{change:+.2f}%'.replace('-', '−')
            parts.append(f'{label} {current} 收盤較 {previous} 為 {percent}{note}。')
        else:
            parts.append(f'{label}收盤漲跌待核對。')
    labels = {'VIX': 'VIX', 'US10Y': '美債殖利率', 'DXY': '美元指數', 'SOX': '費半', 'TWII': '加權指數'}
    missing = [labels[code] for code in market.get('missing_risk_inputs') or [] if code in labels]
    if missing:
        parts.append(f'整體風險待核對，缺少可驗證的因子為{"、".join(missing)}。')
    return ' '.join(parts)


def _closing_breadth(row):
    if not isinstance(row, dict) or row.get('status') not in ('available', 'partial') or not row.get('source'):
        return None
    cutoff = parse_aware(row.get('data_cutoff'))
    if not cutoff:
        return None
    local = cutoff.astimezone(TZ)
    n, total = (_count(row.get(key)) for key in ('valid_count', 'universe_count'))
    share = row.get('observed_up_pct')
    if (local.date().isoformat() != row.get('date') or local.time() < time(13, 30)
            or not n or not total or n > total or type(share) not in (int, float) or not 0 <= share <= 100):
        return None
    return local


def comparable_closing_breadth(context):
    """Use only closing samples with matching source and local cutoff time."""
    feedback = context.get('decision_feedback') or {}
    today = (feedback.get('intraday') or {}).get('market_breadth') or {}
    cutoff = _closing_breadth(today)
    if not cutoff or today['date'] != context.get('report_date'):
        return []
    report_cutoff = parse_aware((context.get('evidence_contract') or {}).get('analysis_cutoff'))
    if report_cutoff and cutoff > report_cutoff:
        return []
    samples = {}
    for row in feedback.get('breadth_history') or []:
        observed = _closing_breadth(row)
        if (observed and observed.date() < cutoff.date() and observed.time() == cutoff.time()
                and row['source'] == today['source']):
            samples[row['date']] = row
    return [samples[day] for day in sorted(samples)[-5:]] + [today]


def breadth_summary(context):
    samples = comparable_closing_breadth(context)
    if not samples:
        return None
    today = samples[-1]
    n = today['valid_count']
    summary = f"普通股收盤有效報價 {n:,} 檔，上漲占比 {today['observed_up_pct']:.2f}%。"
    up, down, flat = (_count(today.get(key)) for key in ('up', 'down', 'unchanged'))
    if None not in (up, down, flat) and up + down + flat == n:
        summary = f"普通股收盤樣本 {n:,} 檔，漲 {up:,}、跌 {down:,}、平 {flat:,}，上漲占比 {today['observed_up_pct']:.2f}%。"
    if len(samples) > 1:
        previous = samples[-2]
        summary += (f"上次同來源、同時段的封存（{previous['date'][5:].replace('-', '/')}）"
                    f"上漲占比 {previous['observed_up_pct']:.2f}%（{previous['valid_count']:,} 檔樣本）。")
    return summary


def minute_scope_summary(context):
    research = context.get('afterhours_research_context') or {}
    if research.get('report_date') not in (None, context.get('report_date')):
        research = {}
    quality = research.get('quality_summary') or {}
    counts = quality.get('counts') or {}
    total, complete, partial, unknown = (_count(n) for n in (
        quality.get('universe_count'), counts.get('complete'), counts.get('partial'), counts.get('unknown'),
    ))
    parts = []
    if total and complete is not None and complete <= total:
        parts.append(f'分鐘研究名冊 {total:,} 檔，完整 {complete:,} 檔。')
        not_applicable = _count(counts.get('not_applicable'))
        limits = [f'{label} {count:,} 檔' for label, count in (
            ('部分可用', partial), ('未知', unknown), ('不適用', not_applicable)) if count]
        if limits:
            parts.append('、'.join(limits) + '。')
    elif partial or unknown:
        parts.append('分鐘研究資料仍有缺口，完整檔數與名冊待核對。')
    tracked = next((s for s in context.get('source_completeness') or [] if s.get('name') == '分鐘確認'
                    and s.get('target_date') == context.get('report_date')), {})
    valid, expected = (_count(tracked.get(key)) for key in ('valid', 'expected'))
    if expected and valid is not None and valid <= expected:
        parts.append(f'本次盤中追蹤通過分鐘品質檢查 {valid:,}／{expected:,} 檔。')
    return ' '.join(parts) or None


def research_progress_summary(context):
    research = context.get('afterhours_research_context') or {}
    if research.get('report_date') not in (None, context.get('report_date')):
        return None
    progress = research.get('observation_progress') or {}
    drafts, frozen = (_count(progress.get(key)) for key in ('drafts', 'frozen'))
    if drafts is None or frozen is None:
        return None
    plans = research.get('watch_plans') or []
    tickers = [p.get('ticker') for p in plans if p.get('report_date') == context.get('report_date')
               and re.fullmatch(r'(?!00)\d{4}[A-Z]?\.TW(?:O)?', str(p.get('ticker') or ''))]
    cohort = f'涵蓋 {len(set(tickers)):,} 檔普通股，' if tickers and len(tickers) == drafts + frozen else ''
    return f'多策略盤後研究{cohort}共 {drafts:,} 份草稿，{frozen:,} 份已凍結。'


def begin(folder, day, *, readiness_checked_at=None, frozen_cutoff=None):
    now = datetime.now(TZ)
    scheduled = datetime.fromisoformat(day+'T19:30:00+08:00')
    cutoff = min(now, scheduled)
    basis = 'scheduled_limit'
    readiness = parse_aware(readiness_checked_at)
    if frozen_cutoff:
        frozen = parse_aware(frozen_cutoff)
        if not frozen or frozen > now or str(frozen.astimezone(TZ).date()) != day:
            raise ValueError('已凍結的分析截止時間與報告日期不符')
        cutoff, basis = frozen, 'prior_frozen_context'
    elif (readiness and readiness <= now and str(now.date()) == day
          and readiness.astimezone(TZ).date() == now.date()):
        # Same-day reports may wait for K-line and chip data after the scheduled start.
        cutoff, basis = now, 'actual_ready_context'
    return {'report_date':day,'analysis_cutoff':cutoff.isoformat(),'fetched_at':now.isoformat(),
            'scheduled_cutoff':scheduled.isoformat(), 'cutoff_basis':basis,
            'readiness_checked_at':readiness.isoformat() if readiness else None,
            'mode':'historical_reconstruction' if str(now.date())>day else 'daily_observation',
            'run_id':now.strftime('%Y%m%dT%H%M%S%f'), 'folder':str(folder),'sources':[]}


def report_query(run, **params):
    return urlencode({'report_date': run['report_date'], 'cutoff': run['analysis_cutoff'], **params})


def is_frozen_response(payload, run):
    expected = parse_aware(run['analysis_cutoff'])
    return (isinstance(payload, dict) and payload.get('report_date') == run['report_date']
            and expected is not None and parse_aware(payload.get('cutoff')) == expected)


def record(url, value=None, error=None):
    run=RUN.get()
    if not run:return
    endpoint=urlsplit(url).path
    run['sources'].append({'endpoint':endpoint,'status':'failed' if error else 'fetched',
                           'error_type':type(error).__name__ if error else None,'fetched_at':datetime.now(TZ).isoformat()})
    if value is not None:
        content=json.dumps(value,ensure_ascii=False,sort_keys=True,default=str)
        key=hashlib.sha256((url+content).encode()).hexdigest()
        path=Path(run['folder'])/'report_sources'/run['report_date']/run['run_id']/f'{key}.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(content,encoding='utf-8')
        run['sources'][-1]['evidence_hash']=key


def chip_evidence(payload, day):
    rows=sorted((r for r in payload.get('series',[]) if str(r.get('snapshot_date',''))<=day),key=lambda r:str(r.get('snapshot_date')))
    unique={str(r['snapshot_date']):r for r in rows};rows=list(unique.values())
    fields={'institutional_5d_sum':('institutional_net_buy_sell',5),'foreign_5d_sum':('foreign_net_buy_sell',5),
            'investment_trust_10d_sum':('investment_trust_net_buy_sell',10),'dealer_5d_sum':('dealer_net_buy_sell',5)}
    result={'latest_date':rows[-1]['snapshot_date'] if rows else None,'source':sorted({r.get('source') or '未提供' for r in rows}),
            'unit':'股','sample_counts':{},'sample_dates':[r['snapshot_date'] for r in rows],
            'status':'available' if rows and str(rows[-1]['snapshot_date'])==day else 'stale' if rows else 'unavailable',
            'available_at':None,'availability_note':'原始公告時刻未提供；歷史重建不宣稱當時已知'}
    for output,(field,n) in fields.items():
        values=[r.get(field) for r in rows[-n:] if isinstance(r.get(field),(int,float))]
        result['sample_counts'][output]=len(values)
        result[output]=sum(values) if len(values)==n else None
    return result


def _turnover_limit(activity):
    """Separate missing evidence from a measured zero turnover."""
    if _count(activity.get('expected')):
        return None
    samples = _count(activity.get('sample_count'))
    aligned = _count((activity.get('session_summary') or {}).get('valid_samples'))
    if not samples:
        return '截止前未取得可核對的成交額封存。'
    if aligned == 0:
        return f'已封存 {samples:,} 次，兩市時間對齊且有產業資料的 5 分鐘樣本為 0，請核對來源時刻與區間缺口。'
    return f'已封存 {samples:,} 次，最近區間缺少可核對的商品分母。'


def attach(context):
    day=context['report_date'];run=RUN.get() or begin('.',day)
    fields = ('report_date', 'analysis_cutoff', 'scheduled_cutoff', 'cutoff_basis',
              'readiness_checked_at', 'fetched_at', 'mode', 'run_id')
    context['evidence_contract'] = {key: run.get(key) for key in fields}
    context['evidence_contract']['notice']='歷史重建按資料日期截取，無當時封存證據者不宣稱可重現當時決策；修訂另存版本。'
    cs=context.get('candidates',[]);intraday=(context.get('decision_feedback') or {}).get('intraday') or {}
    coverage=(context.get('coverage') or {}).get('report_date_coverage') or {}
    sources=[]
    def add(name,valid,total,status,reason,cutoff=None):
        sources.append({'name':name,'target_date':day,'valid':valid,'expected':total,'status':status,'reason':reason,'cutoff':cutoff})
    observed_sync = coverage.get('observed_basis') == 'generation_time_sync_status'
    day_k_note = '生成時讀回的同步狀態；價格版本另外依分析截止查核。' if observed_sync else '具證據排除非應交易標的'
    add('日K',coverage.get('latest_covered_count'),coverage.get('required_traded_count'),'available' if coverage.get('report_ready_coverage_pct')==100 else 'partial',day_k_note, coverage.get('observed_at') if observed_sync else day)
    items=intraday.get('items',[])
    add('分鐘確認',sum(i.get('quality')=='current' for i in items),len(items),'partial' if any(i.get('quality')!='current' for i in items) else 'available' if items else 'unavailable','範圍為本次盤中追蹤名單，缺棒、過期或衝突需待核對。',intraday.get('as_of'))
    chips=[c.get('chip') or {} for c in cs]
    n=sum(c.get('status')=='available' and all(c.get('sample_counts',{}).get(k,0)>=w for k,w in [('institutional_5d_sum',5),('investment_trust_10d_sum',10)]) for c in chips)
    add('籌碼',n,len(cs),'available' if n==len(cs) and cs else 'partial','範圍為報告候選，須同時符合日期、股數單位與各窗口樣本數。',max((str(c.get('latest_date') or '') for c in chips),default=None))
    add('產業分類',sum(bool(c.get('sector')) for c in cs),len(cs),'partial','分類來源與生效日期未驗證者不推定主題輪動')
    news=context.get('news_events',[])
    failed=sum(s['status']=='failed' for s in run['sources'] if any(x in s['endpoint'] for x in ('news','events')))
    add('新聞／事件',len(news),None,'partial' if failed else 'fetched' if news else 'unavailable','僅已取回資料；空結果不等於無重大事件；未查詢的來源仍未知')
    company=context.get('company_evidence') or {}
    add('官方營收／公告',len(company.get('items',[])),None,company.get('status','unavailable'),'資料月份不等於發布日期；以封存與發布時間限制可知範圍',company.get('checked_at'))
    breadth=intraday.get('market_breadth') or {}
    add('市場廣度',breadth.get('valid_count'),breadth.get('universe_count'),breadth.get('status','unavailable'),'有效報價與應交易名冊分開',breadth.get('data_cutoff'))
    activity=context.get('capital_activity') or {}
    limit = _turnover_limit(activity)
    add('盤中成交額', activity.get('valid'), activity.get('expected'),
        'unavailable' if limit else activity.get('status', 'unavailable'),
        (limit or '涵蓋數包含混合商品，產業摘要只列普通股。') + '成交額只反映交易活躍度。', activity.get('as_of'))
    market=context.get('market_context') or {}
    add('現貨／宏觀',None,None,'fetched' if market.get('updated_at') else 'unavailable','晚於截止或缺時間的資料不作歷史判斷',market.get('updated_at'))
    context['source_completeness']=sources
    context['source_requests']=run['sources']
    discovery=intraday.get('market_discovery') or {}
    plans=context.get('observation_plans',[])
    context['opportunity_funnel']={'valid_market_sample':discovery.get('valid_sample_count'), 'discovery_eligible':discovery.get('eligible_count'),
        'displayed':len(discovery.get('items',[])), 'queued':sum(q.get('status')=='queued' for q in intraday.get('queue',[])),
        'tracked':len(items),'minute_current':sum(i.get('quality')=='current' for i in items),
        'confirmed_observations':sum(i.get('execution_status')=='triggered' for i in items),
        'next_session_plans':sum(bool(p.get('plan_id')) for p in plans),'rejection_reasons':dict(Counter(r for p in plans if not p.get('plan_id') for r in p.get('reasons',[])))}
    context['repair_queue']=[{'source':s['name'],'priority':1 if s['name'] in ('日K','分鐘確認') else 2,
                            'status':'needs_evidence','reason':s['reason']} for s in sources if s['status'] not in ('available','fetched')]
    return context


def before_cutoff(records, cutoff):
    """Unknown publication times are retained as unverified, not promoted as dated evidence."""
    result=[]
    limit=datetime.fromisoformat(cutoff)
    for row in records:
        published = parse_aware(row.get('published_at'))
        available = parse_aware(row.get('available_at')) if row.get('available_at') is not None else published
        if published and available and max(published, available) <= limit:
            result.append({**row,'publication_status':'verified_timestamp'})
    run=RUN.get()
    if run:run['unverified_or_late_news']=run.get('unverified_or_late_news',0)+len(records)-len(result)
    return result


def lines(context):
    labels={'available':'完整','partial':'部分可用','unavailable':'未取得','stale':'過期','fetched':'已取得部分證據'}
    rows=['### 資料來源完整度','', '| 資料 | 有效／應有 | 狀態 | 截止與限制 |','|---|---:|---|---|']
    for s in context.get('source_completeness',[]):
        status = '已取得，範圍待核對' if s['status'] == 'available' and s['expected'] is None else labels.get(s['status'],'待確認')
        if s['name'] == '盤中成交額' and not _count(s['expected']):
            reason = _turnover_limit(context.get('capital_activity') or {})
            rows.append(f"| 盤中成交額 | 無可用分母 | 未取得 | {s.get('cutoff') or '未提供'}，{reason} |")
            continue
        rows.append(f"| {s['name']} | {s['valid'] if s['valid'] is not None else '未知'}／{s['expected'] if s['expected'] is not None else '未知'} | {status} | {s.get('cutoff') or '未提供'}，{s['reason']} |")
    contract=context.get('evidence_contract') or {}
    rows += ['', f"- 分析截止：{contract.get('analysis_cutoff','未提供')}；版本：{contract.get('run_id','未建立')}。"]
    if contract.get('cutoff_basis') == 'actual_ready_context':
        rows.append(f"- 預定排程時間 {contract['scheduled_cutoff']}；資料就緒檢查 {contract['readiness_checked_at']}。")
    elif contract.get('cutoff_basis') == 'prior_frozen_context':
        rows.append('- 使用首次凍結的截止時間，重新產製時保留相同的可知資料範圍。')
    rows.append(f"- {contract.get('notice','來源缺漏不補零。')}")
    f=context.get('opportunity_funnel') or {}
    rows += ['','### 機會篩選流程','',f"- 全市場有效樣本 {f.get('valid_market_sample','未知')} → 入選 {f.get('discovery_eligible','未知')} → 分鐘追蹤 {f.get('tracked','未知')} → 分鐘品質合格 {f.get('minute_current','未知')} → 條件已觸發 {f.get('confirmed_observations','未知')}。各層可能含不同批次，並非轉換率。"]
    for reason,count in f.get('rejection_reasons',{}).items(): rows.append(f'- 次日未建計畫：{reason}，{count} 檔。')
    company=context.get('company_evidence') or {}
    rows += ['', '### 官方公司資料與事件', '']
    candidates={c.get('ticker') for c in context.get('candidates',[])}
    relevant=[r for r in company.get('items',[]) if r.get('ticker') in candidates]
    for row in relevant[:30]:
        title=str(row.get('title','')).replace('\n',' ').replace('|','／')
        rows.append(f"- {security_label(row, context)}：{title}；來源 {row['source']}；發布 {row.get('published_at') or '時刻未提供'}；首次取得 {row.get('available_at','未提供')}。")
    if not relevant:rows.append('- 尚無截止前已封存且可對應候選的官方公司資料，不代表沒有重大事件。')
    summary=(context.get('signal_backtest_summary') or {}).get('independent_events') or {}
    if summary.get('identity_basis')=='first_known_setup':
        rows.append(f"- 可識別且首次出現的型態 {summary['count']} 筆，重複型態 {summary['duplicates']} 筆，身份未確認的歷史觀察 {summary['unknown_identity']} 筆。1／3／5／10 日分組驗證另列於結構化資料。")
    elif summary:
        rows.append('- 舊版資料保留逐日價格驗證，型態身份待核對。')
    rows += ['', '- 固定天數價格上漲比例不是成交勝率；缺資料及未成熟訊號不列入成功／失敗分母。','']
    activity=context.get('capital_activity') or {}
    rows += ['### 股票產業成交活躍度','',f"- 截止 {activity.get('as_of','未取得')}；封存採樣 {activity.get('sample_count',0)} 次；最近 5 分鐘區間。"]
    if not activity.get('sectors'):
        rows.append('- 缺少合格的普通股產業區間，無法判讀成交熱度。')
    elif activity.get('closing_status')!='close_observed':rows.append('- 尚未取得可用的收盤區間；以下僅為最後可用盤中摘要，不代表完整收盤成交分布。')
    for r in activity.get('sectors',[])[:10]:
        if r.get('instrument_type')!='stock':continue
        def number(value):return f'{value:.2f}' if isinstance(value,(int,float)) else '未提供'
        rows.append(f"- {r['sector']}：成交額 {r['amount']:,.0f} 元，占普通股樣本 {number(r.get('share_pct'))}%；較前一可比區間 {number(r.get('share_change_pp'))} 個百分點；最大單股占比 {number(r.get('top1_pct'))}%。")
    for r in activity.get('leaders',[])[:15]:
        change=r.get('observed_price_change_pct')
        text=f"採樣首見後價格變化 {change:+.2f}%（價格截止 {r.get('latest_price_at') or '舊版未提供'}）" if isinstance(change,(int,float)) else '後續價格比較未提供'
        rows.append(f"- {security_label(r, context)}：首次列入成交額前十名 {r['first_seen_at']}；{r['status']}；{text}。")
    session=activity.get('session_summary') or {}
    rows += ['', '### 全天股票熱度與異常事件', '']
    if session.get('status')=='available':
        rows.append(f"- 連續可觀測 {session['observed_minutes']:.2f}／截至分析時刻應有 {session['expected_minutes']:.2f} 分鐘；時間涵蓋 {session['coverage_pct']:.1f}%。不是個股資料完整率。")
        for row in session.get('sectors',[])[:10]:
            if row.get('instrument_type')!='stock':continue
            top=row.get('maximum_top1_pct');top_text=f'{top:.1f}%' if isinstance(top,(int,float)) else '未提供'
            rows.append(f"- {row['sector']}：觀測期間時間加權成交占比 {row['weighted_share_pct']:.2f}%；有效 {row['observed_minutes']:.2f} 分鐘；觀測到的最大單股集中度最高 {top_text}。")
        rows.append(f"- {session['notice']}")
    else:rows.append('- 全天連續採樣不足，無法推算全天輪動。')
    abnormal=activity.get('abnormal_activity') or {}
    for row in abnormal.get('events',[])[:30]:
        change=row.get('observed_price_change_pct');change_text=f'{change:+.2f}%' if isinstance(change,(int,float)) else '未提供'
        rows.append(f"- {security_label(row, context)}：首次異常 {row['first_seen_at']}，三次確認 {row['confirmed_at']}；{row['label']}。確認後價格變化 {change_text}，價格截止 {row.get('latest_price_at') or '未提供'}；觀測熱度 {row['observed_hot_minutes']:.2f} 分鐘、最長連續 {row['longest_continuous_minutes']:.2f} 分鐘；後續缺採樣 {row['missing_followup_samples']} 次。僅列觀察。")
    if not abnormal.get('events'):rows.append('- 尚無符合五日歷史、流動性及三次連續條件的已封存異常事件；不代表沒有交易機會。')
    if len(abnormal.get('events',[]))>30:rows.append(f"- 本節列出前 30 件；完整 {len(abnormal['events'])} 件保留於結構化報告資料。")
    rows += [f"- {activity.get('reason') or activity.get('scope_note','沒有截止前封存，不能推斷當時成交熱度。')}",
             f"- {activity.get('classification_note','分類生效日期未驗證。')}",
             '- 成交額不是淨流入，盤中估計無法辨識法人身份；盤後法人資料另列。僅供觀察，不保證獲利。','']
    return rows

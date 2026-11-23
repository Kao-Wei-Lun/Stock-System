"""Render evidence facts without allowing model-authored prices or conditions."""
import json
import re
import time
from datetime import datetime
from urllib.error import HTTPError
from .security_names import security_label, fact_line


def fetch_report_context(http_json, base_url, payload, *, wait_seconds=105):
    """Submit once, then poll the exact build rather than waiting on one socket."""
    endpoint=f'{base_url}/api/reports/afterhours-context-jobs'
    deadline=time.monotonic()+wait_seconds
    identity=None
    while time.monotonic()<deadline:
        if identity is None:
            try:
                state=http_json(endpoint,method='POST',json_body=payload,timeout=8)
            except HTTPError as exc:
                if exc.code!=404:
                    raise
                # Keep the CLI compatible with a backend during phased rollout.
                value=http_json(f'{base_url}/api/reports/afterhours-contexts',method='POST',
                                json_body=payload,timeout=min(90,wait_seconds))
                break
            identity=state.get('job_id')
            if not identity and state.get('status')!='busy':
                return {'status':'unavailable','reason_code':'invalid_context_job_response'}
        else:
            state=http_json(f'{endpoint}/{identity}',timeout=8)
            if state.get('status')=='ready':
                value=state['context']
                break
            if state.get('status')=='failed':
                return {'status':'unavailable','reason_code':state.get('reason_code','context_build_failed')}
        time.sleep(min(2,max(0,deadline-time.monotonic())))
    else:
        return {'status':'unavailable','reason_code':'context_job_pending'}
    if (value.get('report_date')!=payload['report_date'] or value.get('schema_version')!='afterhours_research_context_v1'
            or datetime.fromisoformat(value['cutoff'])!=datetime.fromisoformat(payload['cutoff'])
            or not value.get('data_revision')):
        return {'status':'unavailable','reason_code':'context_revision_mismatch'}
    return value


def context_lines(context, *, name_context=None):
    if context.get('schema_version')!='afterhours_research_context_v1':return ['### 盤後研究資料','- 研究證據尚未建立，保留既有日報資料判斷。','']
    lines=['### 盤後研究資料與次日條件','',f"- 證據版本：`{context['data_revision']}`。"]
    labels_context = name_context or context
    lines += [fact_line(f, context, labels_context) for f in context.get('facts',[])]
    scope=context.get('quality_summary',{}).get('plan_scope',{})
    if scope.get('notice'):lines.append('- '+scope['notice'])
    if scope.get('at_limit'):lines.append('- 本次已達計畫清單上限；更早紀錄請至觀察計畫版本歷史查看。')
    progress=context.get('observation_progress',{})
    if progress:
        lines.append('- '+progress['notice'])
        for horizon,value in progress.get('price_horizons',{}).items():
            lines.append(f"- {horizon} 日價格觀察：成熟 {value['mature']} 筆，未成熟／缺資料 {value['pending_or_missing']} 筆。")
        reasons={'minute_dataset_incomplete':'分鐘資料有缺漏','corporate_action_basis_unverified':'除權息／分割基準未確認',
                 'daily_history_incomplete':'日 K 歷史不足','benchmark_missing':'指數比較資料不足',
                 'baseline_features_unavailable':'原版策略對照證據不足','daily_source_contract_unverified':'日 K 單位或來源未確認'}
        for reason,count in progress.get('blocked_reasons',{}).items():
            lines.append(f"- 計畫待補證據：{reasons.get(reason,'其他來源證據待確認')}，{count} 份。")
    for label,key in [('前次計畫狀態','prior_plan_feedback'),('次日計畫附表','watch_plans')]:
        values=context.get(key,[])
        if not values:continue
        lines+=['',f'#### {label}','', '| 股票 | 版本 | 目標日 | 生命週期 | 訊號 | 資料 |','|---|---:|---|---|---|---|']
        states={'frozen':'已凍結','watching':'待觀察','triggered':'已確認條件','cancelled':'已失效／取消','expired':'已到期'}
        signals={'confirmed_uptrend':'已確認上升','new_breakout':'新突破','watch_only':'持續觀察','failed_breakout':'突破失敗','invalidated':'已失效'}
        for p in values[:200]:
            state=p.get('state',{});lines.append(f"| {security_label(p, labels_context)} | {p['revision']} | {p['target_session']} | {states.get(state.get('lifecycle_status'),'草稿')} | {signals.get(state.get('signal_status'),'持續觀察')} | {'可核對' if p['evidence_status']=='verified' and state.get('quality','current')=='current' else '資料不足'} |")
    signals=context.get('signal_validation',[])
    if signals:
        lines+=['','#### 1／3／5／10 日價格觀察','', '| 標的 | 訊號日 | 1日 | 3日 | 5日 | 10日 |','|---|---|---:|---:|---:|---:|']
        for row in signals[:200]:
            values=[f"{row[f'return_{h}d']:.2f}%" if row.get(f'return_{h}d') is not None else '未成熟／缺資料' for h in (1,3,5,10)]
            lines.append('| '+' | '.join([security_label(row, labels_context),row.get('signal_date','未提供'),*values])+' |')
        lines+=['','- 價格觀察不是可成交收益，未成熟樣本不列為失敗。']
    return lines+['']


def validated_memo(text,context, *, name_context=None):
    """AI may select fact IDs; unsupported free text falls back as a whole."""
    facts={r['evidence_id']:r for r in context.get('facts',[])}
    stripped=re.sub(r'<!--.*?-->','',text or '',flags=re.S).strip()
    if stripped.startswith('```'):
        stripped=re.sub(r'^```(?:json)?\s*|\s*```$','',stripped).strip()
    try:
        payload=json.loads(stripped);ids=payload['evidence_ids']
        if set(payload)!={'evidence_ids'} or not isinstance(ids,list) or not ids or len(ids)>20 or any(not isinstance(k,str) or k not in facts for k in ids):raise ValueError('invalid_evidence')
        return '\n'.join(fact_line(facts[key], context, name_context) for key in dict.fromkeys(ids))
    except (ValueError,TypeError,KeyError):
        return '- AI 文字未通過證據引用檢查，以下採用固定事實摘要。\n'+'\n'.join(fact_line(value, context, name_context) for value in facts.values())

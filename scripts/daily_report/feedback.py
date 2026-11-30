"""Report feedback from stored observations; never infer fills from touch events."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo
from .evidence import RUN, parse_aware
from .scope import public_report_context


def market_breadth_lines(intraday, report_date):
    """Render only saved, dated evidence; sample share is not full-market share."""
    lines = ['', '### 股票市場與產業廣度', '']
    breadth = intraday.get('market_breadth') or {}
    if not breadth or breadth.get('date') != report_date:
        return lines + ['- 尚無當日市場廣度快照；不能以觀察名單推定全市場漲跌。']
    labels = {'available': '名冊樣本資料可用', 'partial': '部分資料可用', 'unavailable': '資料不足'}
    fmt = lambda value: '未提供' if value is None else f'{value:.2f}%'
    lines += [f"- 狀態：{labels.get(breadth.get('status'), '未驗證')}；來源：{breadth.get('source', '未提供')}；資料截止：{breadth.get('data_cutoff', '未提供')}。",
              '- 涵蓋率分母是資料庫股票名冊，上漲占比分母是有效報價樣本；不是官方全市場完整率。',
              '', '| 市場 | 有效／名冊股票 | 名冊涵蓋率 | 漲／跌／平 | 有效樣本上漲占比 |', '|---|---:|---:|---|---:|']
    market_notes = []
    for market in breadth.get('markets', []):
        name = {'TSE': '上市', 'OTC': '上櫃'}.get(market.get('market'), '未知')
        lines.append(f"| {name} | {market['valid_count']}／{market['universe_count']} | {fmt(market.get('coverage_pct'))} | {market['up']}／{market['down']}／{market['unchanged']} | {fmt(market.get('observed_up_pct'))} |")
        details = '；'.join(f"{r['reason']} {r['count']} 檔" for r in market.get('exclusions', []))
        market_notes.append(f"- {name}：行情日期 {market.get('snapshot_date') or '未取得'}；名冊行情日期 {'、'.join(market.get('universe_dates', [])) or '未取得'}；未納入名冊的股票樣本 {market.get('unregistered_stock_count', 0)} 檔。{market.get('reason') or details}")
    lines += [''] + market_notes
    # Early snapshots remain useful but cannot masquerade as a closing review.
    try:
        cutoff = datetime.fromisoformat(breadth.get('data_cutoff', ''))
        if cutoff.tzinfo is None:
            raise ValueError('Unverified timezone')
        cutoff = cutoff.astimezone(ZoneInfo('Asia/Taipei'))
        incomplete = cutoff.date().isoformat() != report_date or (cutoff.hour, cutoff.minute) < (13, 30)
    except (ValueError, TypeError):
        incomplete = True
    if incomplete:
        lines.append('- 市場廣度尚未涵蓋收盤或截止時間未驗證，以下僅為當時樣本。')
    if breadth.get('sectors'):
        lines += ['', '| 產業 | 有效／名冊股票 | 漲／跌／平 | 有效樣本上漲占比 | 缺資料 |', '|---|---:|---|---:|---:|']
        for group in breadth['sectors']:
            lines.append(f"| {group['sector']} | {group['valid_count']}／{group['universe_count']} | {group['up']}／{group['down']}／{group['unchanged']} | {fmt(group.get('observed_up_pct'))} | {group['unavailable']} |")
    lines.append(f"- {breadth.get('notice', '單日廣度僅供觀察，不保證獲利。')}")
    return lines


def build_feedback(log_dir, context):
    folder = Path(log_dir)
    day = context['report_date']
    history = []
    warnings = []
    for path in sorted(folder.glob('codex_report_context_*.json')):
        if path.stem[-10:] >= day:
            continue
        try:
            old = json.loads(path.read_text(encoding='utf-8'))
            history.append({'date': old['report_date'], 'market_context': old.get('market_context', {}),
                            'data_quality': old.get('data_quality', {}),
                            'plan_count': len([p for p in old.get('observation_plans', []) if p.get('plan_id')]) if 'observation_plans' in old else None})
        except (ValueError, KeyError):
            warnings.append(f'{path.name} 無法讀取')
    history = history[-5:]
    path = folder / 'opportunities' / f'opportunities_{day}.json'
    intraday = {'status': 'unavailable', 'items': [], 'events': [], 'notice': '尚無當日盤中追蹤紀錄，不能判定沒有機會'}
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            run = RUN.get()
            observed = parse_aware(saved.get('as_of'))
            cutoff = parse_aware(run['analysis_cutoff']) if run else None
            if cutoff and (not observed or observed > cutoff or observed.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat() != day):
                warnings.append('盤中追蹤快照缺少可驗證時間或晚於分析截止，未納入報告。')
            else:
                intraday = public_report_context(saved)
                if observed and observed.astimezone(ZoneInfo('Asia/Taipei')).strftime('%H:%M') < '13:31':
                    warnings.append('盤中追蹤尚未涵蓋收盤，不能視為完整日內紀錄')
        except ValueError:
            warnings.append('盤中追蹤快照無法讀取')
    breadth_history = []
    for path in sorted((folder / 'opportunities').glob('opportunities_*.json')):
        if path.stem[-10:] >= day: continue
        try:
            old = json.loads(path.read_text(encoding='utf-8')).get('market_breadth') or {}
            if old.get('date') != path.stem[-10:] or old.get('status') not in ('available', 'partial'): continue
            breadth_history.append({k: old.get(k) for k in ('date','data_cutoff','source','status',
                'universe_count','valid_count','coverage_pct','observed_up_pct')})
        except (ValueError, AttributeError):
            warnings.append(f'{path.name} 市場廣度無法讀取')
    # Never treat repeated daily plans for the same setup as independent trades.
    independent = {}
    evaluations = sorted(context.get('plan_evaluations', []), key=lambda e: (e.get('signal_date', ''), e.get('plan_id', '')))
    for item in evaluations:
        key = item.get('setup_id') or item.get('plan_id')
        if key:
            independent.setdefault(key, item)
    groups = defaultdict(list)
    for item in independent.values():
        groups[item.get('strategy_id') or 'unknown'].append(item)
    performance = []
    for strategy, items in sorted(groups.items()):
        values = [float(i['net_return_pct']) for i in items if i.get('execution_status') == 'closed'
                  and i.get('net_return_pct') is not None and math.isfinite(float(i['net_return_pct']))]
        performance.append({'strategy_id': strategy, 'distinct_setups': len(items), 'mature_count': len(values),
            'state_counts': dict(Counter(i.get('execution_status') for i in items)),
            'win_rate_pct': sum(v > 0 for v in values) / len(values) * 100 if values else None,
            'mean_net_return_pct': mean(values) if values else None,
            'median_net_return_pct': median(values) if values else None,
            'interpretation': '固定計畫模擬，非盤中真實成交；重複型態只計最早計畫，沒有共用資金報酬。'})
    rejected = [{k: p.get(k) for k in ('ticker', 'signal_status', 'execution_status', 'reasons')}
                for p in context.get('observation_plans', []) if not p.get('plan_id')]
    return {'version': 'decision-feedback-v1', 'market_history': history, 'intraday': intraday, 'breadth_history': breadth_history[-5:],
            'strategy_performance': performance, 'rejected_plans': rejected, 'warnings': warnings,
            'notice': '盤中觸發事件不代表成交；1／3／5／10日訊號驗證仍以原章節為準。'}


def feedback_lines(context):
    from .security_names import security_label
    feedback = context.get('decision_feedback') or {}
    intraday = feedback.get('intraday') or {}
    lines = ['### 今日盤中計畫追蹤', '',
             '- 觸發不等於成交；以下是已完成分鐘棒的條件事件，不是盤中交易勝率。',
             f"- 快照截止：{intraday.get('as_of', '未取得')}；超過追蹤上限未處理：{intraday.get('omitted_plans', 0)} 個。"]
    if intraday.get('status') != 'available':
        lines.append('- 尚無當日追蹤資料，不能解讀為沒有交易機會。')
    lines += ['', '| 股票 | 狀態變化時間 | 事件 | 說明 |', '|---|---|---|---|']
    for event in intraday.get('events', [])[-20:]:
        delayed = '（回補辨識）' if event.get('delayed_observation') else ''
        lines.append(f"| {security_label(event, context)} | {event.get('bar_time', '—')} | {event.get('label', '觀察')}{delayed} | {event.get('reason', '—')} |")
    if not intraday.get('events'):
        lines.append('| — | — | 尚無可核實事件 | 不將缺資料計為失敗 |')
    for item in intraday.get('items', []):
        if item.get('quality') != 'current':
            lines.append(f"- {security_label(item, context)}：{'；'.join(item.get('reasons') or ['資料未驗證'])}。")
    breadth = intraday.get('watchlist_breadth') or {}
    lines += ['', '### 盤中量能與觀察名單廣度', '']
    if breadth:
        lines.append(f"- 僅追蹤股票名單，非全市場：可用 {breadth.get('valid_count', 0)}／{breadth.get('total_count', 0)} 檔；漲 {breadth.get('up', 0)}、跌 {breadth.get('down', 0)}、平 {breadth.get('unchanged', 0)}；缺資料 {breadth.get('unavailable', 0)}。")
        for group in breadth.get('sectors', []):
            lines.append(f"- 名單內 {group['sector']}：漲 {group['up']}／跌 {group['down']}／平 {group['unchanged']}，缺資料 {group['unavailable']}。")
        lines.append(f"- {breadth.get('notice', '')}")
    else:
        lines.append('- 尚無新版名單廣度快照，不以缺資料推定市場平盤。')
    lines += ['', '| 股票 | 同時段累積量比 | 完整歷史天數 | 分鐘截止／資料說明 |', '|---|---:|---:|---|']
    seen = set()
    for item in intraday.get('items', []):
        if item.get('ticker') in seen:
            continue
        seen.add(item.get('ticker'))
        volume = item.get('same_time_volume') or {}
        value = volume.get('ratio')
        text = f'{value:.2f} 倍' if volume.get('status') == 'available' and value is not None else '未提供'
        detail = volume.get('cutoff') or volume.get('reason') or '舊快照未提供'
        if volume.get('status') != 'available' and volume.get('reason'):
            detail = f"{detail}；{volume['reason']}" if volume.get('cutoff') else volume['reason']
        count = volume.get('sample_count')
        lines.append(f"| {security_label(item, context)} | {text} | {count if count is not None else '未計算'} | {detail} |")
    if not seen:
        lines.append('| — | 未提供 | — | 尚無盤中量能快照 |')
    lines.append('- 量比使用前五個有日K交易日中至少三天完整、同來源同時段資料；僅供觀察，不改寫原觸發條件，也不是獲利或勝率證據。')
    lines += market_breadth_lines(intraday, context.get('report_date'))
    breadth_history = feedback.get('breadth_history', [])
    lines += ['', '### 近五次股票廣度對照', '', '| 日期 | 資料截止 | 有效／名冊股票 | 有效樣本上漲占比 |', '|---|---|---:|---:|']
    today_breadth = intraday.get('market_breadth') or {}
    for row in breadth_history + ([today_breadth] if today_breadth.get('date') == context.get('report_date') else []):
        share = row.get('observed_up_pct')
        lines.append(f"| {row.get('date')} | {row.get('data_cutoff', '未取得')} | {row.get('valid_count', '未知')}／{row.get('universe_count', '未知')} | {f'{share:.2f}%' if share is not None else '未提供'} |")
    if len(breadth_history) < 3:
        lines.append('- 歷史廣度不足三次，不宣稱已有跨日確認。')
    lines.append('- 各日截止時間、名冊及有效樣本可能不同，不能把樣本差異直接解讀為市場轉強；缺資料不補零。')
    lines += ['', '### 近五次市場快照變化', '', '| 日期 | 風險 | 盤勢 | 操作姿態 | 合格計畫數 |', '|---|---|---|---|---:|']
    history = feedback.get('market_history', [])
    labels = {'high': '高', 'medium': '中', 'low': '低', 'unknown': '未知', 'risk_off': '風險趨避',
              'risk_on': '風險偏好', 'neutral': '中性', 'offensive': '偏進攻', 'defensive': '偏防守', 'balanced': '均衡',
              'bullish': '偏多', 'bearish': '偏空', 'aggressive': '積極', 'conservative': '保守', 'wait': '觀望',
              'selective_rotation': '選擇性輪動', 'selective': '選擇性觀察', 'selective_watchlist': '精選觀察清單'}
    for item in history + [{'date': context.get('report_date'), 'market_context': context.get('market_context', {}),
                           'plan_count': len([p for p in context.get('observation_plans', []) if p.get('plan_id')]) if 'observation_plans' in context else None}]:
        market = item['market_context']
        values = [labels.get(market.get(k), str(market.get(k) or '未提供')) for k in ('overall_risk', 'regime', 'trade_posture')]
        count = item['plan_count'] if item['plan_count'] is not None else '舊格式未提供'
        lines.append(f"| {item['date']} | {' | '.join(values)} | {count} |")
    if len(history) < 3:
        lines.append('- 歷史快照不足三次，暫不宣稱已有跨日確認。')
    lines += ['', '### 不追價觀察名單', '']
    for item in feedback.get('rejected_plans', [])[:10]:
        lines.append(f"- {security_label(item, context)} 暫不建立進場計畫：{'；'.join(item.get('reasons') or ['條件未完整'])}。")
    lines.extend(f'- 資料警示：{warning}' for warning in feedback.get('warnings', []))
    return lines + ['']

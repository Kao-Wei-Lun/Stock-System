"""Report feedback from stored observations; never infer fills from touch events."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
from statistics import mean, median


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
            intraday = json.loads(path.read_text(encoding='utf-8'))
            if str(intraday.get('as_of', ''))[11:16] < '13:31':
                warnings.append('盤中追蹤尚未涵蓋收盤，不能視為完整日內紀錄')
        except ValueError:
            warnings.append('盤中追蹤快照無法讀取')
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
    return {'version': 'decision-feedback-v1', 'market_history': history, 'intraday': intraday,
            'strategy_performance': performance, 'rejected_plans': rejected, 'warnings': warnings,
            'notice': '盤中觸發事件與日K模擬成交分開；1／3／5／10日訊號驗證仍以原章節為準。'}


def feedback_lines(context):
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
        lines.append(f"| {event.get('ticker', '—')} | {event.get('bar_time', '—')} | {event.get('label', '觀察')}{delayed} | {event.get('reason', '—')} |")
    if not intraday.get('events'):
        lines.append('| — | — | 尚無可核實事件 | 不將缺資料計為失敗 |')
    for item in intraday.get('items', []):
        if item.get('quality') != 'current':
            lines.append(f"- {item.get('ticker')}：{'；'.join(item.get('reasons') or ['資料未驗證'])}。")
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
        lines.append(f"| {item.get('ticker')} | {text} | {count if count is not None else '未計算'} | {detail} |")
    if not seen:
        lines.append('| — | 未提供 | — | 尚無盤中量能快照 |')
    lines.append('- 量比使用前五個有日K交易日中至少三天完整、同來源同時段資料；僅供觀察，不改寫原觸發條件，也不是獲利或勝率證據。')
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
    lines += ['', '### 策略計畫驗證與不追價名單', '', '| 策略 | 獨立型態 | 成熟筆數 | 成本後勝率 | 平均／中位報酬 |', '|---|---:|---:|---:|---|']
    names = {'stock_compression_breakout': '收斂突破', 'stock_trend_pullback': '趨勢拉回再轉強'}
    fmt = lambda n: '待驗證' if n is None else f'{n:.2f}%'
    for item in feedback.get('strategy_performance', []):
        lines.append(f"| {names.get(item['strategy_id'], '其他研究')} | {item['distinct_setups']} | {item['mature_count']} | {fmt(item['win_rate_pct'])} | {fmt(item['mean_net_return_pct'])}／{fmt(item['median_net_return_pct'])} |")
    lines.append('- 未觸發、尚未退出與資料不足不當成虧損；這是獨立計畫的樣本統計，不是組合資產報酬或未來勝率。')
    for item in feedback.get('rejected_plans', [])[:10]:
        lines.append(f"- {item.get('ticker')} 暫不建立進場計畫：{'；'.join(item.get('reasons') or ['條件未完整'])}。")
    lines.extend(f'- 資料警示：{warning}' for warning in feedback.get('warnings', []))
    return lines + ['']

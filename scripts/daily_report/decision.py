"""Deterministic decision summary; all prices come from frozen research plans."""
import hashlib
import json
from .feedback import feedback_lines
from .evidence import lines as evidence_lines, minute_scope_summary, research_progress_summary
from .security_names import security_label
from .trade_plans import valid_long_thresholds


def snapshot_id(context):
    payload = {k: v for k, v in context.items() if k != "snapshot_id"}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def decision_lines(context, *, degraded=False, market_summary=None, move_details=False):
    pending = [p for p in context.get("observation_plans", []) if p.get("execution_status") == "pending_trigger"]
    plans = [p for p in pending if valid_long_thresholds(
        p.get('stop_price'), p.get('entry_trigger'), p.get('max_entry_price'))]
    lines = ["## 0A) 下一交易時段觀察摘要", "",
        f"- 資料日期：{context.get('report_date', '未提供')}；快照：`{context.get('snapshot_id', '未建立')}`。",
        f"- 日報出刊資料{'待核對' if degraded else '就緒'}。市場狀態為{market_summary or '待核對'}。",
        "- 適用時段：股票下一個交易日；所列價格為盤後研究條件。",
        "- 持倉檢查：本報告未取得真實持倉與可用資金，無法判斷個人持倉失效或整體曝險。",
        ("- 資料降級，次日新機會不可判定。以下計畫僅供延續研究。" if degraded else
         f"- 符合日 K 觀察條件 {len(plans)} 檔，優先顯示至多 5 檔。")]
    cutoff = (context.get('evidence_contract') or {}).get('analysis_cutoff')
    if cutoff:
        lines.insert(3, f'- 分析截止：{cutoff}。')
    for summary in (minute_scope_summary(context), research_progress_summary(context)):
        if summary:
            lines.append(f'- {summary}')
    if len(pending) > len(plans):
        lines.append(f"- 待核對 {len(pending) - len(plans)} 份計畫，價格缺漏或順序不成立，已省略價格條件。")
    lines.extend(['', '| 股票 | 日 K 研究策略 | 觸發價 | 追價上限 | 計畫失效價 | 有效期限 |',
                  '|---|---|---:|---:|---:|---|'])
    labels = {"stock_compression_breakout": "收斂突破", "stock_trend_pullback": "趨勢拉回再轉強"}
    for plan in plans[:5]:
        lines.append(f"| {security_label(plan, context)} | {labels.get(plan['strategy_id'], '研究')} | {plan['entry_trigger']:.2f} | {plan['max_entry_price']:.2f} | {plan['stop_price']:.2f} | 後續{plan['expiry_trading_bars']}根交易日K |")
    if not plans:
        lines.append("| — | 尚無合格計畫 | — | — | — | 等待資料或條件成立 |")
    else:
        lines.extend(['', '- 計畫失效價採近 3 個交易日最低價。型態參考低點另列於分級表。'])
    lines += ["", "- 強勢：觸及已記錄觸發價且未超過追價上限才列入後續觀察。震盪：未觸發續等，期限到即失效。轉弱：先觸及失效價即取消。未建立計畫者不推算價格。",
              "- 風險提醒：所有候選僅供觀察；歷史表現不保證未來收益，跳空與流動性可能擴大損失。", ""]
    if not move_details:
        lines.extend(research_details(context))
    return lines


def research_details(context):
    lines = ["### 前次計畫與訊號驗證", "- 保留已記錄觀察條件與盤中事件；1／3／5／10 日訊號表依實際價格驗證，不代表已成交。", ""]
    if context.get('decision_feedback'):
        lines.extend(feedback_lines(context))
    if context.get('source_completeness'):
        lines.extend(evidence_lines(context))
    if context.get('afterhours_research_context'):
        from .afterhours import context_lines
        lines.extend(context_lines(context['afterhours_research_context'], name_context=context))
    return lines

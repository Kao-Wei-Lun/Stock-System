"""Deterministic decision summary; all prices come from frozen research plans."""
import hashlib
import json
from .feedback import feedback_lines
from .evidence import lines as evidence_lines
from .security_names import security_label


def snapshot_id(context):
    payload = {k: v for k, v in context.items() if k != "snapshot_id"}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def decision_lines(context, *, degraded=False):
    plans = [p for p in context.get("observation_plans", []) if p.get("execution_status") == "pending_trigger"]
    lines = ["## 0A) 下一交易時段觀察摘要", "",
        f"- 資料日期：{context.get('report_date', '未提供')}；快照：`{context.get('snapshot_id', '未建立')}`。",
        "- 適用時段：股票下一個交易日；價格為盤後資料，不是即時報價。",
        "- 持倉檢查：本報告未取得真實持倉與可用資金，無法判斷個人持倉失效或整體曝險。",
        "- 新機會狀態：" + ("資料降級，新機會不可判定；以下計畫僅供延續研究。" if degraded else f"符合研究條件 {len(plans)} 檔，優先顯示至多5檔；不符合時不湊名額。"),
        "", "| 股票 | 研究策略 | 觸發價 | 追價上限 | 失效價 | 有效期限 |",
        "|---|---|---:|---:|---:|---|"]
    labels = {"stock_compression_breakout": "收斂突破", "stock_trend_pullback": "趨勢拉回再轉強"}
    for plan in plans[:5]:
        lines.append(f"| {security_label(plan, context)} | {labels.get(plan['strategy_id'], '研究')} | {plan['entry_trigger']:.2f} | {plan['max_entry_price']:.2f} | {plan['stop_price']:.2f} | 後續{plan['expiry_trading_bars']}根交易日K |")
    if not plans:
        lines.append("| — | 尚無合格計畫 | — | — | — | 等待資料或條件成立 |")
    lines += ["", "- 強勢：觸及已記錄觸發價且未超過追價上限才列入後續觀察。震盪：未觸發續等，期限到即失效。轉弱：先觸及失效價即取消。未建立計畫者不推算價格。",
        "", "### 前次計畫與訊號驗證", "- 保留已記錄觀察條件與盤中事件；1／3／5／10日訊號表依實際價格驗證，不代表已成交。"]
    if context.get('decision_feedback'):
        lines.extend(feedback_lines(context))
    if context.get('source_completeness'):
        lines.extend(evidence_lines(context))
    if context.get('afterhours_research_context'):
        from .afterhours import context_lines
        lines.extend(context_lines(context['afterhours_research_context'], name_context=context))
    lines += ["- 風險提醒：所有候選是觀察清單，歷史表現不保證未來收益；資料缺漏、跳空與流動性可能擴大損失。", ""]
    return lines

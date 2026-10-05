"""Deterministic decision summary; all prices come from frozen research plans."""
from collections import Counter
import hashlib
import json
from .feedback import feedback_lines


def snapshot_id(context):
    payload = {k: v for k, v in context.items() if k != "snapshot_id"}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def decision_lines(context, *, degraded=False):
    plans = [p for p in context.get("observation_plans", []) if p.get("execution_status") == "pending_trigger"]
    lines = ["## 0A) 下一交易時段觀察摘要", "",
        f"- 資料日期：{context.get('report_date', '未提供')}；快照：`{context.get('snapshot_id', '未建立')}`。",
        "- 適用時段：股票下一個交易日；19:30產製的期貨摘要屬夜盤進行中觀察，價格不是即時報價。",
        "- 持倉檢查：本報告未取得真實持倉與可用資金，無法判斷個人持倉失效或整體曝險。",
        "- 新機會狀態：" + ("資料降級，新機會不可判定；以下計畫僅供延續研究。" if degraded else f"符合研究條件 {len(plans)} 檔，優先顯示至多5檔；不符合時不湊名額。"),
        "", "| 股票 | 研究策略 | 觸發價 | 追價上限 | 失效價 | 有效期限 |",
        "|---|---|---:|---:|---:|---|"]
    labels = {"stock_compression_breakout": "收斂突破", "stock_trend_pullback": "趨勢拉回再轉強"}
    for plan in plans[:5]:
        lines.append(f"| {plan['ticker']} | {labels.get(plan['strategy_id'], '研究')} | {plan['entry_trigger']:.2f} | {plan['max_entry_price']:.2f} | {plan['stop_price']:.2f} | 後續{plan['expiry_trading_bars']}根交易日K |")
    if not plans:
        lines.append("| — | 尚無合格計畫 | — | — | — | 等待資料或條件成立 |")
    lines += ["", "- 強勢：觸及已記錄觸發價且未超過追價上限才進入模擬評估。震盪：未觸發續等，期限到即失效。轉弱：先觸及失效價即取消。未建立計畫者不推算價格。",
        "- 模型假設：一般股票每邊手續費0.1425%、賣出稅0.3%、每邊滑價0.1%，未套用當沖優惠；2R僅是出場研究假設。",
        "", "### 前次計畫與訊號驗證"]
    statuses = {"pending_trigger": "未觸發", "open": "模擬持有中", "closed": "已結束", "expired": "已到期",
        "cancelled": "已取消", "unfillable": "無法假設成交", "ambiguous": "順序不明", "data_unavailable": "缺資料"}
    evaluations = context.get("plan_evaluations", [])
    counts = Counter(e.get("execution_status") for e in evaluations)
    lines.append("- 前次計畫：" + ("、".join(f"{statuses.get(k, k)} {v}筆" for k, v in counts.items()) if counts else "尚無可驗證的前次計畫。"))
    lines += ["- 同一setup_id的連日計畫不是獨立樣本；此處不將它們加總為策略勝率。",
        "| 日期 | 股票 | 執行狀態 | 成本後報酬 |", "|---|---|---|---:|"]
    for item in evaluations[-10:]:
        value = item.get("net_return_pct")
        lines.append(f"| {item.get('signal_date', '—')} | {item.get('ticker', '—')} | {statuses.get(item.get('execution_status'), '待核對')} | {f'{value:.2f}%' if value is not None else '未成熟／不可判定'} |")
    lines += ["", "### 期貨策略研究健康度"]
    health = context.get("futures_research_health") or {}
    items = health.get("items") or []
    lines.append("- 各Bot為獨立模擬資金，不可加總成單一帳戶。尚未提供共用資金組合績效。")
    if not items:
        lines.append("- 本次未取得新版策略健康度資料，無法判定期貨策略是否有成本後優勢。")
    for item in items:
        assessment = item.get("assessment") or {}
        reasons = "；".join(assessment.get("reasons") or []) or "仍須跨盤勢與前向驗證"
        lines.append(f"- Bot {item.get('bot_id')}／{item.get('family', '研究')}：成熟交易{assessment.get('sample_size', 0)}筆；{reasons}。")
    if context.get('decision_feedback'):
        lines.extend(feedback_lines(context))
    lines += ["- 風險提醒：所有候選是觀察清單，歷史與模擬績效不保證未來收益；資料缺漏、跳空與流動性可能擴大損失。", ""]
    return lines

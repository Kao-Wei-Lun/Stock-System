"""Daily report scope, including legacy externally generated AI text."""
import re


REPORT_SCOPE = "僅分析股票、ETF、基金、REIT 與現貨大盤；不列入期貨、選擇權、夜盤、模擬交易、Bot、模擬計畫績效或共用資金預算試算。保留觀察條件及1／3／5／10日實際價格訊號驗證。"
_DERIVATIVES = re.compile(r"期貨|期权|期權|選擇權|台指|臺指|小台|微台|夜盤|\b(?:futures?|TAIFEX|TXF|TMF|MXF)\b", re.I)
_SIMULATIONS = re.compile(r'模擬|模拟|\b(?:bots?|paper[ _-]?trad(?:e|ing))\b|共用股票資金|共用資金預算|成本後報酬|策略計畫驗證', re.I)
_PRIVATE_RESEARCH_KEYS = {'plan_evaluations', 'strategy_performance', 'portfolio_budget', 'portfolio_risk',
                         'paper_trading', 'paper_trading_health', 'bot_states', 'simulation_results', 'research_assessment'}
_PRIVATE_RESEARCH_KEYS.update({'execution_results','research_runs','net_pnl','gross_pnl','net_win_rate','profit_factor','equity_curve'})


def public_report_context(value):
    """Remove simulation inputs before AI/hash/export, preserving signal validation."""
    if isinstance(value, dict):
        return {key: (REPORT_SCOPE if key == 'report_scope' else public_report_context(item))
                for key, item in value.items() if key not in _PRIVATE_RESEARCH_KEYS}
    if isinstance(value, list): return [public_report_context(item) for item in value]
    return value


def stock_only_markdown(text: str) -> str:
    """Exclude derivative sections and explicit references without altering prices.

    The generation contract is the primary control. This final boundary also
    handles older AI files; nested headings must not leak an excluded section.
    """
    kept = []
    excluded_level = None
    for line in text.splitlines():
        heading = re.match(r"^\s{0,3}(#{1,6})\s+(.+)", line)
        if heading:
            level = len(heading.group(1))
            if excluded_level is not None and level <= excluded_level:
                excluded_level = None
            if excluded_level is None and (_DERIVATIVES.search(heading.group(2)) or _SIMULATIONS.search(heading.group(2))):
                excluded_level = level
        if excluded_level is None and not (_DERIVATIVES.search(line) or _SIMULATIONS.search(line)):
            kept.append(line)
    return "\n".join(kept).strip() + "\n"

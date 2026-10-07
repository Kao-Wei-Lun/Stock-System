"""Daily report scope, including legacy externally generated AI text."""
import re


REPORT_SCOPE = "僅分析股票、ETF、基金、REIT 與現貨大盤；不列入期貨、選擇權、夜盤或期貨 Bot 資訊。"
_DERIVATIVES = re.compile(r"期貨|期权|期權|選擇權|台指|臺指|小台|微台|夜盤|\b(?:futures?|TAIFEX|TXF|TMF|MXF)\b", re.I)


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
            if excluded_level is None and _DERIVATIVES.search(heading.group(2)):
                excluded_level = level
        if excluded_level is None and not _DERIVATIVES.search(line):
            kept.append(line)
    return "\n".join(kept).strip() + "\n"

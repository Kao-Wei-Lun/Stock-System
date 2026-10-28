"""Frozen report labels; names are metadata, never trading evidence or ticker aliases."""
from html import escape


def _name(value, ticker):
    text = str(value or '').strip()
    return text if text and text not in (ticker, '名稱待補', '未知', '—') else ''


def freeze_names(context, universe):
    """Keep exact market-qualified tickers and prefer names already in the evidence.

    Only store referenced securities. A local registry supplies missing labels;
    it must not change historical evidence, plan prices, or research revisions.
    Call before hashing the outer report snapshot, never during delivery.
    """
    names, tickers = {}, set()

    def visit(value):
        if isinstance(value, dict):
            ticker = value.get('ticker')
            if isinstance(ticker, str) and ticker:
                tickers.add(ticker)
                name = _name(value.get('name'), ticker)
                if name:
                    names.setdefault(ticker, name)
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(context)
    for row in universe:
        if not isinstance(row, dict):
            continue
        ticker = row.get('ticker')
        name = _name(row.get('name'), ticker)
        if ticker in tickers and name:
            names.setdefault(ticker, name)
    return {ticker: names[ticker] for ticker in sorted(names)}


def security_label(row, context=None):
    """Markdown-safe label; unknown names remain explicitly unknown."""
    ticker = str(row.get('ticker') or '—')
    name = _name(row.get('name'), ticker) or _name(
        (context or {}).get('security_names', {}).get(ticker), ticker)
    text = f'{name or "名稱待補"}（{ticker}）' if ticker != '—' else ticker
    text = ' '.join(text.split())
    # Escape HTML and Markdown delimiters without altering the stored name.
    text = escape(text, quote=False)
    for char in ('\\', '|', '`', '*', '_', '[', ']'):
        text = text.replace(char, f'&#{ord(char)};')
    return text


def fact_line(fact, context, name_context=None):
    """Annotate the referenced plan; preserve the exact immutable fact and ID."""
    refs = fact.get('references', [])
    plan = next((p for p in context.get('watch_plans', [])
                 if len(refs) >= 2 and [p.get('plan_id'), p.get('revision')] == refs[:2]), None)
    label = f'標的：{security_label(plan, name_context or context)}；' if plan else ''
    return f"- {label}{fact['text']}（證據 `{fact['evidence_id']}`）"

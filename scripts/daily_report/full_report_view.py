"""Standalone reading view of the frozen daily report and its original chapters."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape
import re

from .brief_report_view import qualified_observation_plans
from .evidence import (
    TZ, breadth_summary, comparable_closing_breadth, index_reference_summary,
    minute_scope_summary, parse_aware, research_progress_summary,
)
from .rendering import inline_markdown_to_html, is_markdown_table_separator, split_markdown_table_row
from .scope import stock_only_markdown


NAVIGATION = (
    ('market', '市場摘要'), ('plans', '明日計畫'), ('radar', '候選清單'),
    ('events', '族群與事件'), ('verify', '訊號驗證'), ('evidence', '資料與證據'),
)

FOLD_LABELS = {
    'market': '展開原始市場解讀', 'plans': '展開原始計畫與情境條件',
    'radar': '展開評級、技術與商品分類原表', 'events': '展開原始主題、產業與事件表',
    'verify': '展開完整訊號與歷史統計', 'evidence': '展開原始資料與證據明細',
}

STYLES = '''
:root{color-scheme:light;--bg:#eef3f5;--ink:#182d39;--muted:#405965;--navy:#122c3d;
      --teal:#164c59;--tint:#f0f7f5;--border:#d9e3e8;--radius:14px}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);line-height:1.6;font-size:15px;
     font-family:"Microsoft JhengHei","PingFang TC","Noto Sans TC",sans-serif}
a{color:var(--teal);text-underline-offset:3px}
a:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:3px solid #357d86;outline-offset:3px}
.wrap{width:min(1030px,calc(100% - 36px));margin:22px auto 40px}
.hero{background:var(--navy);color:#fff;border-radius:var(--radius);padding:24px 27px}
.hero h1{margin:5px 0 2px;font-size:32px;line-height:1.25}
.hero p{margin:0;color:#d5e4eb;font-size:14px}
.nav{position:sticky;top:0;z-index:1;display:grid;grid-template-columns:repeat(6,minmax(0,1fr));
     gap:5px;background:var(--bg);padding:10px 0}
.nav a{min-height:40px;display:grid;place-items:center;text-align:center;background:#fff;
       border:1px solid var(--border);border-radius:8px;text-decoration:none;font-size:13px;font-weight:bold}
.nav a:hover{background:var(--tint);border-color:#7fa9a2}
.report-card{background:#fff;border:1px solid var(--border);border-radius:var(--radius);
             margin:0 0 12px;padding:22px 26px;min-width:0}
section[id]{scroll-margin-top:70px}
h2{margin:0 0 8px;font-size:22px;line-height:1.33}
h3{margin:15px 0 6px;font-size:17px}
h4,h5,h6{margin:12px 0 6px;font-size:15px}
p{margin:6px 0}
.muted{color:var(--muted);font-size:14px}
.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;margin:11px 0}
.metric{padding:10px 12px;border:1px solid var(--border);border-radius:9px;background:#f5f8f9;min-width:0}
.metric b,.metric span{display:block;overflow-wrap:anywhere}
.metric span{font-size:13px;color:var(--muted)}
.metric b{font-size:20px;line-height:1.45;color:#16564f;font-variant-numeric:tabular-nums}
.callout{padding:11px 14px;background:var(--tint);border-left:4px solid #367567;border-radius:8px;margin:9px 0}
.table-wrap{overflow-x:auto;max-width:100%;margin:9px 0 12px;border:1px solid var(--border);border-radius:8px}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;vertical-align:top;padding:6px 9px;border-bottom:1px solid #e2eaf0;overflow-wrap:anywhere}
th{background:#eaf2f4;color:#164552}
tbody tr:last-child td{border-bottom:0}
tbody tr:nth-child(even){background:#fafcfc}
.source-fold{border:1px solid var(--border);border-radius:8px;margin:8px 0 0}
summary{cursor:pointer;color:var(--teal);padding:8px 11px;font-weight:bold;overflow-wrap:anywhere}
details[open]>summary{border-bottom:1px solid var(--border);background:#f5f8f9}
.fold-inner{padding:0 12px 11px;min-width:0}
.source-chapter p,.source-chapter li,.source-chapter code{overflow-wrap:anywhere}
.source-chapter ul{padding-left:20px}
.source-table table{min-width:max(360px,calc(var(--cols)*84px))}
.source-table th,.source-table td{min-width:76px}
footer{padding:9px 4px;color:var(--muted);font-size:13px;overflow-wrap:anywhere}
@media(max-width:700px){
 .wrap{width:calc(100% - 24px);margin:12px auto 28px}
 .hero{padding:17px 15px}.hero h1{font-size:26px}
 .nav{grid-template-columns:repeat(3,minmax(0,1fr));padding:7px 0}
 .nav a{min-height:39px;font-size:12px}
 section[id]{scroll-margin-top:105px}.report-card{padding:15px 14px}
 .metrics{gap:5px}.metric{padding:6px 7px}.metric b{font-size:clamp(12px,3.5vw,15px)}
 .metric span{font-size:12px}
 .read-table table,.read-table tbody,.read-table tr{display:block}
 .read-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
 .read-table tr{padding:5px 8px;border-bottom:1px solid var(--border)}
 .read-table tr:last-child{border-bottom:0}
 .read-table td{display:grid;grid-template-columns:74px minmax(0,1fr);gap:6px;padding:3px 0;border:0}
 .read-table td::before{content:attr(data-label);color:var(--muted);font-size:12px;font-weight:bold}
}
@media(max-width:350px){.metrics{grid-template-columns:1fr}}
'''

_INDEX_LINE = re.compile(
    r'^\s*-\s*大盤（\^TWII）收\s*=\s*(?P<close>[0-9][0-9,.]*)'
    r'[，,]\s*漲跌\s*=\s*[+\-−]?[0-9,.]+\s*（(?P<change>[+\-−]?[0-9]+(?:\.[0-9]+)?)%）', re.MULTILINE,
)
_STOCK_TYPES = {'個股', '普通股', '股票', 'stock', 'common_stock'}
_TW_TICKER = re.compile(r'^\d{4,6}[A-Z]?\.TW(?:O)?$')
_PLAN_LABELS = {'stock_compression_breakout': '收斂突破', 'stock_trend_pullback': '趨勢拉回再轉強'}


def cash_index_reading(markdown: str) -> tuple[Decimal, Decimal] | None:
    """Use the dated cash index line, whose percentage is the close-to-close change."""
    match = _INDEX_LINE.search(markdown)
    if not match:
        return None
    close = match['close'].replace(',', '')
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', close):
        return None
    return Decimal(close), Decimal(match['change'].replace('−', '-'))


@dataclass
class _Chapter:
    title: str
    lines: list[str]


def _chapters(markdown: str) -> list[_Chapter]:
    chapters = [_Chapter('', [])]
    for line in markdown.splitlines():
        if line.startswith('## '):
            chapters.append(_Chapter(line[3:].strip(), []))
        elif not line.startswith('# '):
            chapters[-1].lines.append(line)
    return chapters


def _destination(title: str) -> str:
    if any(label in title for label in ('今日結論', '資料狀態警示')):
        return 'market'
    if any(label in title for label in ('下一交易時段', '隔日三情境')):
        return 'plans'
    if any(label in title for label in ('優先觀察', '法人偏多', '強勢股', '潛伏起漲', 'ETF/基金/REIT 候選')):
        return 'radar'
    if any(label in title for label in ('主題', '轉強族群', '新聞與事件')):
        return 'events'
    if any(label in title for label in ('訊號驗證', '訊號後績效')):
        return 'verify'
    return 'evidence'


def _table(headers, rows, *, label: str, source: bool = False, cell=str) -> str:
    table_class = 'source-table' if source else 'read-table'
    columns = f' style="--cols:{len(headers)}"' if source else ''
    tags = [f'<div class="table-wrap {table_class}" tabindex="0" role="region" aria-label="{escape(label)}">',
            f'<table{columns}><thead><tr>',
            *(f'<th scope="col">{cell(header)}</th>' for header in headers), '</tr></thead><tbody>']
    for row in rows:
        tags.append('<tr>')
        tags.extend(f'<td data-label="{escape(header)}">{cell(row[index]) if index < len(row) else ""}</td>'
                    for index, header in enumerate(headers))
        tags.append('</tr>')
    return ''.join([*tags, '</tbody></table></div>'])


def _source_chapter(chapter: _Chapter) -> str:
    blocks = ['<section class="source-chapter">']
    to_html = inline_markdown_to_html
    if chapter.title:
        blocks.append(f'<h3>{to_html(chapter.title)}</h3>')
    index = 0
    while index < len(chapter.lines):
        line = chapter.lines[index].strip()
        index += 1
        if not line:
            continue
        if line.startswith('|') and index < len(chapter.lines) and is_markdown_table_separator(chapter.lines[index]):
            index += 1
            rows = []
            while index < len(chapter.lines) and chapter.lines[index].strip().startswith('|'):
                rows.append(split_markdown_table_row(chapter.lines[index]))
                index += 1
            blocks.append(_table(split_markdown_table_row(line), rows, label='原始報告明細', source=True, cell=to_html))
        elif line.startswith('- '):
            items = [line[2:]]
            while index < len(chapter.lines) and chapter.lines[index].strip().startswith('- '):
                items.append(chapter.lines[index].strip()[2:])
                index += 1
            blocks.extend(['<ul>', *(f'<li>{to_html(item)}</li>' for item in items), '</ul>'])
        elif (heading := re.match(r'^(#{3,6})\s+(.+)$', line)):
            level = min(6, len(heading[1]) + 1)
            blocks.append(f'<h{level}>{to_html(heading[2])}</h{level}>')
        else:
            blocks.append(f'<p>{to_html(line)}</p>')
    return ''.join([*blocks, '</section>'])


def _count(value) -> str:
    return f'{value:,}' if type(value) is int and value >= 0 else '—'


def _count_pair(value, expected) -> str:
    if type(value) is not int or type(expected) is not int or not 0 <= value <= expected:
        return '尚待核對'
    return f'{_count(value)}／{_count(expected)}'


def _metric(label, value, detail) -> str:
    return f'<div class="metric"><span>{escape(label)}</span><b>{escape(value)}</b><span>{escape(detail)}</span></div>'


def _label(value, fallback='—') -> str:
    text = str(value).strip() if value is not None else ''
    return escape(stock_only_markdown(text).strip() or fallback)


def _security(row, context) -> str:
    ticker = row.get('ticker') or '—'
    name = row.get('name') or (context.get('security_names') or {}).get(ticker) or '名稱待補'
    return _label(f'{name}（{ticker}）')


def _market(markdown, context, research) -> str:
    index = cash_index_reading(markdown)
    spot_value, spot_detail = '未取得', '當日現貨基準'
    if index:
        spot_value = f'{index[1]:+.2f}%'.replace('-', '−')
        spot_detail = f'{index[0]:,.2f} 點'
    quality = context.get('data_quality') or {}
    coverage = quality.get('report_date_coverage') or (context.get('coverage') or {}).get('report_date_coverage') or {}
    minutes = research.get('quality_summary') or {}
    counts = minutes.get('counts') or {}
    market = context.get('market_context') or {}
    regime = {'risk_off': '風險模型偏防守', 'risk_on': '風險模型偏進攻', 'mixed': '風險模型多空分歧'}
    risk = {'low': '風險偏低', 'medium': '風險中等', 'high': '風險偏高'}
    status = '、'.join(filter(None, (regime.get(market.get('regime')), risk.get(market.get('overall_risk')))))
    coverage_text = '應有檔數已就緒' if coverage.get('report_ready_coverage_pct') == 100 else '有效／應有檔數'
    notes = ([status] if status else [])
    if quality.get('degraded') is True:
        notes.append('報告資料有缺口')
    complete, universe = counts.get('complete'), minutes.get('universe_count')
    metrics = [
        _metric('加權指數', spot_value, spot_detail),
        _metric('普通股日 K', _count_pair(coverage.get('latest_covered_count'), coverage.get('required_traded_count')), coverage_text),
        _metric('分鐘研究', _count_pair(complete, universe), '本次檢查的完整檔數'),
    ]
    body = ['<div class="metrics">', *metrics, '</div>']
    if notes:
        body.append(f'<p>{"，".join(notes)}。</p>')
    references = index_reference_summary(context)
    if references:
        body.append(f'<p class="muted">{escape(references)}</p>')
    minutes = minute_scope_summary(context)
    if minutes:
        body.append(f'<p class="muted">{escape(minutes)}</p>')
    breadth = breadth_summary(context)
    if breadth:
        body.append(f'<p>{escape(breadth)}</p>')
    samples = comparable_closing_breadth(context)
    if len(samples) > 1:
        rows = [(row['date'], _count_pair(row['valid_count'], row['universe_count']),
                 f"{row['observed_up_pct']:.2f}%") for row in samples]
        body.append(_table(('日期', '有效報價／普通股名冊', '有效樣本上漲占比'), rows, label='同來源、同時段收盤廣度'))
    return ''.join(body)


def _plans(context, research) -> str:
    stage = (context.get('data_quality') or {}).get('degraded')
    rows = []
    permitted = qualified_observation_plans(context)
    if permitted is not None:
        message = f'<strong>{len(permitted):,} 檔日 K 觀察計畫符合條件</strong>。'
        for row in permitted[:5]:
            rows.append((_security(row, context), _PLAN_LABELS.get(row.get('strategy_id'), '研究計畫'),
                         f"{row['entry_trigger']:,.2f}", f"{row['stop_price']:,.2f}", f"{row['max_entry_price']:,.2f}"))
    elif stage is True:
        message = '資料有缺口，次日新機會暫不可判定。'
    else:
        message = '次日合格計畫數尚未取得，請查看原始計畫證據。'
    content = [f'<p class="callout">{message}</p>']
    if rows:
        content.append(_table(('標的', '策略', '計畫觸發價', '計畫失效價', '追價上限'), rows, label='符合條件的日 K 觀察計畫'))
    progress = research.get('observation_progress') or {}
    research_summary = research_progress_summary(context)
    if research_summary:
        content.append(f'<p>{escape(research_summary)}</p>')
        blockers = {'daily_price_basis_unverified': '日 K 價格基準待核對',
                    'minute_dataset_incomplete': '分鐘資料不完整',
                    'sector_cohort_unverified': '產業樣本待核對',
                    'daily_source_unverified': '日 K 來源待核對',
                    'baseline_features_unavailable': '對照策略證據不足', 'benchmark_missing': '指數比較缺資料'}
        counted = [(blockers[key], count) for key, count in (progress.get('blocked_reasons') or {}).items()
                   if key in blockers and type(count) is int and count > 0]
        top = sorted(counted, key=lambda item: item[1], reverse=True)[:2]
        if top:
            reasons = '、'.join(f'{label} {_count(count)} 份' for label, count in top)
            content.append(f'<p class="muted">主要待補證據為{reasons}，同一份計畫可有多項原因。</p>')
    return ''.join(content)


def _canonical_tables(chapter, fields):
    subheading = ''
    for i, line in enumerate(chapter.lines[:-1]):
        if line.startswith('### '):
            subheading = line[4:].strip()
        if not line.lstrip().startswith('|') or not is_markdown_table_separator(chapter.lines[i + 1]):
            continue
        header = split_markdown_table_row(line)
        if not all(field in header for field in fields):
            continue
        indexes = [header.index(field) for field in fields]
        widest = max(indexes)
        rows = []
        for data in chapter.lines[i + 2:]:
            if not data.lstrip().startswith('|'):
                break
            cells = split_markdown_table_row(data)
            if widest < len(cells):
                rows.append(tuple(cells[index] for index in indexes))
        yield subheading, rows


def _canonical_rows(chapters, chapter_label, headers):
    for chapter in chapters:
        if chapter_label in chapter.title:
            _, rows = next(_canonical_tables(chapter, headers), ('', []))
            return rows
    return []


def _details(title, body) -> str:
    return f'<details class="source-fold"><summary>{escape(title)}</summary><div class="fold-inner">{body}</div></details>'


def _technical_pool(chapters) -> str:
    records = {}
    labels = {'3A.': '強勢', '3B.': '多頭', '3C.': '沿 5 日線'}
    for chapter in chapters:
        if not chapter.title.startswith('3)'):
            continue
        for heading, rows in _canonical_tables(chapter, ('代號', '名稱', '族群/產業')):
            label = next((name for prefix, name in labels.items() if heading.startswith(prefix)), None)
            if label:
                for ticker, name, sector in rows:
                    if _TW_TICKER.fullmatch(ticker):
                        record = records.setdefault(ticker, (name, sector, []))
                        if label not in record[2]:
                            record[2].append(label)
    if not records:
        return ''
    ordered = sorted(records.items(), key=lambda item: len(item[1][2]), reverse=True)
    rows = [(_label(f'{name}（{ticker}）'), _label(sector), '、'.join(tags))
            for ticker, (name, sector, tags) in ordered]
    return _details(f'展開強勢、多頭與沿 5 日線合併清單（{len(rows):,} 檔）',
                    '<p class="muted">同一代號只列一次，保留全部入選條件。</p>'
                    + _table(('標的', '產業', '入選條件'), rows, label='合併技術候選'))


def _radar(context, chapters) -> str:
    graded = context.get('graded_candidates') or []
    stock_rows = [row for row in graded if row.get('instrument_type') in _STOCK_TYPES]
    grade_counts = Counter(row.get('candidate_grade') for row in stock_rows)
    content = ['<h3>個股研究雷達</h3>']
    if stock_rows:
        counts = '、'.join(f'{grade} 級 {_count(grade_counts[grade])} 檔' for grade in 'ABC' if grade_counts[grade])
        if counts:
            content.append(f'<p>已封存分級包含 {counts}。候選價格參考線可在原表查閱。</p>')
    rows, secondary = [], []
    for row in stock_rows:
        grade = row.get('candidate_grade')
        if grade in ('A', 'B', 'C'):
            risks = '、'.join(row.get('risk_flag_labels') or [])
            collection = secondary if grade == 'C' else rows
            collection.append((grade, _security(row, context), _label(row.get('primary_theme')),
                               _label(row.get('grade_reason')), _label(risks)))
    fields = ('分級', '標的', '主題', '入選理由', '主要風險')
    if rows:
        content.append(_table(fields, rows[:5], label='A／B 級候選'))
    else:
        content.append('<p class="muted">目前沒有可列示的 A／B 級個股，其他候選可在原表查閱。</p>')
    if secondary:
        content.append(_details(f'展開 C 級候選（{len(secondary):,} 檔）', _table(fields, secondary, label='C 級候選')))
    content.append(_technical_pool(chapters))
    content.append('<h3>ETF、基金與 REIT</h3>')
    instruments = {'ETF/ETN': 'ETF／ETN', 'ETF': 'ETF', 'ETN': 'ETN', '基金': '基金',
                   'REIT/受益證券': 'REIT／受益證券', 'REIT': 'REIT'}
    published = _canonical_rows(chapters, 'ETF/基金/REIT 候選', ('類型', '代號'))
    counts = Counter(instruments[kind] for kind, ticker in published if kind in instruments and ticker != '—')
    if counts:
        amounts = '、'.join(f'{kind} {_count(count)} 檔' for kind, count in counts.items())
        content.append(f'<p>原報告列有 {amounts}。各類型明細可在原表查閱。</p>')
    else:
        content.append('<p class="muted">商品候選請查看原表。</p>')
    return ''.join(content)


def _news(chapters) -> str:
    fields = ('標的', '日期', '類型', '標題/事件', '來源', '連結')
    visible_rows = _canonical_rows(chapters, '新聞與事件雷達', fields)
    rows, mismatches = [], 0
    for ticker, day, kind, title, source, reference in visible_rows:
        label = re.match(r'^(\d{4,6}[A-Z]?)\.TW(?:O)?\b', ticker)
        # Flag explicit leading codes or parenthesized codes, ignoring volume and prices.
        stated = set(re.findall(r'[（(]\s*(\d{4,6}[A-Z]?)\s*[）)]', title))
        leading = re.match(r'^(\d{4,6}[A-Z]?)\s', title)
        if leading:
            stated.add(leading[1])
        if label and stated and label[1] not in stated:
            mismatches += 1
            continue
        if title and ticker != '—':
            # A media story relaying an announcement is kept under its published source.
            rows.append((_label(ticker), _label(day), '媒體報導' if kind == '新聞' else _label(kind), _label(title),
                         f'{_label(source)}　{inline_markdown_to_html(reference)}'))
    result = ['<h3>新聞與事件</h3>']
    if rows:
        result.append(_table(('標的', '日期', '類型', '內容', '來源'), rows[:3], label='新聞與事件摘要'))
    else:
        result.append('<p class="muted">本次沒有可在摘要列示的新聞或事件。</p>')
    if mismatches:
        result.append(f'<p class="muted">另有 {_count(mismatches)} 筆原始新聞的標的代碼待核對，保留在原表。</p>')
    return ''.join(result)


def _events(context, chapters) -> str:
    themes = {}
    # These two source chapters often share themes. Preserve the repeated rows
    # in the canonical fold, with each theme shown once in the reading view.
    for row in (context.get('theme_rotation') or []) + (context.get('electronic_theme_rotation') or []):
        name = str(row.get('theme') or '').strip()
        if name:
            themes.setdefault(name.casefold(), row)
    parts = []
    if themes:
        rows = [(_label(row['theme']), _label(row.get('strength_score')), _count(row.get('count')),
                 _count(row.get('breakout_count')), _count(row.get('volume_count'))) for row in list(themes.values())[:6]]
        parts.extend(['<h3>主題族群</h3><p class="muted">主題分數反映樣本價量與轉強狀態。</p>',
                      _table(('主題', '強度', '樣本數', '突破／轉強', '量能放大'), rows, label='價量主題族群')])
    sectors = context.get('sector_rotation') or []
    if sectors:
        rows = [(_label(row.get('sector')), _label(row.get('rotation_score')), _count(row.get('count')),
                 _label(row.get('representatives'))) for row in sectors[:3]]
        parts.extend(['<h3>交易所產業</h3>', _table(('產業', '轉強分數', '候選數', '代表標的'), rows, label='交易所產業摘要')])
    parts.append(_news(chapters))
    return ''.join(parts)


def _verify(context) -> str:
    summary = context.get('signal_backtest_summary') or {}
    samples = summary.get('horizon_samples') or {}
    if not samples:
        return '<p>本次沒有可摘要的歷史價格樣本，完整驗證收錄於原始明細。</p>'
    periods, count = _count(summary.get('lookback_signal_days')), _count(summary.get('evaluated_signal_count'))
    def up_share(day):
        value = summary.get(f'avg_hit_{day}d')
        return f'{value:.2f}%' if type(value) in (int, float) and 0 <= value <= 100 else '—'

    rows = [(f'{day} 日', _count(samples.get(day, {}).get('mature')),
             _count(samples.get(day, {}).get('pending')), up_share(day)) for day in ('1', '3', '5', '10')]
    parts = [f'<p>歷史日報近 {periods} 個訊號交易日，共納入 {count} 筆逐日價格觀察。</p>',
             _table(('期限', '成熟樣本', '待成熟／缺資料', '收盤上漲占比'), rows, label='後續價格觀察成熟度')]
    independent = summary.get('independent_events') or {}
    if independent:
        parts.append(f'<p>當中可辨識的獨立型態有 {_count(independent.get("count"))} 筆。'
                     f'型態身分未知的 {_count(independent.get("unknown_identity"))} 筆只計入逐日價格觀察。'
                     '各策略與訊號狀態的樣本及上漲占比請見完整明細。</p>')
    omitted = summary.get('omitted_signal_count')
    if type(omitted) is int and omitted > 0:
        parts.append(f'<p class="muted">另有 {_count(omitted)} 筆超出本次查詢範圍，未納入統計。</p>')
    parts.append('<p class="muted">統計以後續收盤價為準，費用、滑價與實際成交條件未計入。每檔最近一次訊號的研究樣本另列於證據明細。</p>')
    return ''.join(parts)


def _day(value) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _hero(context, research) -> str:
    day = _day(context.get('report_date'))
    date_line = f'{day:%Y/%m/%d}（{"一二三四五六日"[day.weekday()]}）' if day else '台股現貨'
    stamp = parse_aware((context.get('evidence_contract') or {}).get('analysis_cutoff'))
    cutoff = f'分析截止 {stamp.astimezone(TZ):%H:%M}（台北）' if stamp else '分析截止請見原始資料'
    target = '下一交易日'
    if day:
        dates = {_day(row.get('target_session')) for row in research.get('watch_plans') or []
                 if _day(row.get('report_date')) == day}
        if len(dates) == 1:
            next_date = dates.pop()
            if next_date and next_date > day:
                target = f'{next_date:%m/%d}'
    return (f'<header class="hero"><p>{date_line}</p><h1>台股盤後完整報告</h1>'
            f'<p>{cutoff} · 供 {target} 現貨觀察</p></header>')


def render_full_report(markdown: str, *, title: str, context: dict) -> str:
    """Build a standalone report. The caller supplies the canonical, scoped Markdown."""
    chapters = _chapters(markdown)
    research = context.get('afterhours_research_context') or {}
    content = {
        'market': _market(markdown, context, research),
        'plans': _plans(context, research),
        'radar': _radar(context, chapters),
        'events': _events(context, chapters),
        'verify': _verify(context),
        'evidence': '<p>可展開來源品質、AI 證據編號、逐筆研究觀察及完整資料池檢查。</p>',
    }
    grouped = {anchor: [] for anchor, _ in NAVIGATION}
    for chapter in chapters:
        if chapter.title or any(chapter.lines):
            grouped[_destination(chapter.title)].append(_source_chapter(chapter))
    sections = []
    for anchor, label in NAVIGATION:
        sections.append(f'<section class="report-card" id="{anchor}" aria-labelledby="{anchor}-title">'
                        f'<h2 id="{anchor}-title">{label}</h2>{content[anchor]}')
        if grouped[anchor]:
            sections.append(_details(FOLD_LABELS[anchor], ''.join(grouped[anchor])))
        sections.append('</section>')
    navigation = ''.join(f'<a href="#{anchor}">{label}</a>' for anchor, label in NAVIGATION)
    return ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(title)}</title><style>{STYLES}</style></head><body><div class="wrap">'
            f'{_hero(context, research)}<nav class="nav" aria-label="報告章節">{navigation}</nav><main>'
            + ''.join(sections)
            + '</main><footer>風險提醒　候選僅供研究與觀察。跳空、流動性與交易成本會影響結果。'
              '</footer></div></body></html>')

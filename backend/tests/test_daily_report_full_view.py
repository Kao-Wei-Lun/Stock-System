from decimal import Decimal
from html.parser import HTMLParser

from scripts.daily_report.full_report_view import cash_index_reading, render_full_report
from scripts.daily_report.scope import stock_only_markdown


class ReportStructure(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.anchors = set()
        self.targets = set()
        self.tables = 0
        self.folds = 0
        self.feed(html)

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        if tag == 'section' and attrs.get('id'):
            self.targets.add(attrs['id'])
        if tag == 'a' and attrs.get('href', '').startswith('#'):
            self.anchors.add(attrs['href'][1:])
        self.tables += tag == 'table'
        self.folds += tag == 'details'


def test_full_view_preserves_all_original_chapters_and_navigation():
    markdown = stock_only_markdown('''# 報告
## 1) 今日結論（可執行）
- 大盤（^TWII）收=41252.01，漲跌=-288.03（-0.69%），開/高/低=42262.38/42655.36/40884.15
## 1A) Codex/AI 綜合分析
- 證據 `evidence-demo`
## 1B) 今日優先觀察清單
| 代號 | 說明 |
|---|---|
| 2330.TW | <script>throw 3</script> |
## 10) 隔日三情境交易策略
- 不追價
## 附錄 B) API/資料池檢查
- 資料證據
## 期貨觀察
- 禁止出現在本文
''')
    html = render_full_report(markdown, title='<日報>', context={'report_date': '2026-12-02'})
    doc = ReportStructure(html)
    assert doc.anchors == doc.targets == {'market', 'plans', 'radar', 'events', 'verify', 'evidence'}
    assert doc.tables == 1 and doc.folds == 4
    assert '41,252.01 點' in html and '−0.69%' in html
    for heading in ('今日結論（可執行）', 'Codex/AI 綜合分析', '優先觀察清單', '隔日三情境交易策略', 'API/資料池檢查'):
        assert heading in html
    assert '不追價' in html and '風險提醒' in html and 'evidence-demo' in html
    assert '<script>' not in html and '&lt;script&gt;throw 3&lt;/script&gt;' in html
    assert '禁止出現在本文' not in html and '<title>&lt;日報&gt;</title>' in html


def test_full_view_discloses_candidate_and_research_scopes_separately():
    plan = {'ticker': '6443.TW', 'strategy_id': 'stock_compression_breakout', 'name': '元晶', 'signal_date': '2026-12-02',
            'execution_status': 'pending_trigger', 'entry_trigger': 28.85,
            'max_entry_price': 30.0, 'stop_price': 29.0, 'plan_id': 'conflicting'}
    context = {'report_date': '2026-12-02', 'data_quality': {'degraded': False},
               'observation_plans': [plan], 'graded_candidates': [
                   {'instrument_type': '個股', 'candidate_grade': 'B', 'ticker': '6443.TW',
                    'name': '元晶', 'breakout_price': 28.85, 'risk_flag_labels': ['短線乖離']}],
               'afterhours_research_context': {'observation_progress': {'drafts': 80, 'frozen': 0}}}
    html = render_full_report('# title', title='日報', context=context)
    assert '0 檔日 K 觀察計畫符合條件' in html and '共 80 份草稿，0 份已凍結' in html
    assert '元晶（6443.TW）' in html and '短線乖離' in html and '28.85' not in html
    plan['stop_price'] = 26.75
    html = render_full_report('', title='日報', context=context)
    assert '1 檔日 K 觀察計畫符合條件' in html and '28.85' in html and '26.75' in html
    context['data_quality']['degraded'] = True
    html = render_full_report('', title='日報', context=context)
    assert '次日新機會暫不可判定' in html and '28.85' not in html
    html = render_full_report('', title='日報', context={})
    assert '次日合格計畫數尚未取得' in html and '0 檔日 K 觀察計畫符合條件' not in html


def test_full_view_combines_same_theme_and_displays_maturity_and_news_status():
    markdown = '''## 9) 新聞與事件雷達
| 標的 | 類型 | 日期 | 標題/事件 | 來源 | 連結 |
|---|---|---|---|---|---|
| 00683L.TW | 新聞 | 2026-12-02 | 00909 標的實際不同 | 測試 | [來源](https://example.com/a) |
| 4198.TWO | 新聞 | 2026-12-02 | 欣大健康 (4198) | 測試 | [來源](https://example.com/b) |
'''
    theme = {'theme': '光電/LED', 'strength_score': 85.8, 'count': 4}
    context = {'theme_rotation': [theme], 'electronic_theme_rotation': [theme],
               'signal_backtest_summary': {'lookback_signal_days': 20, 'evaluated_signal_count': 659,
                                           'horizon_samples': {'1': {'mature': 601, 'pending': 58}}}}
    html = render_full_report(markdown, title='日報', context=context)
    visible = html.split('<details class="source-fold">', 1)[0]
    assert visible.count('光電/LED') == 1 and '媒體報導' in visible
    assert '另有 1 筆原始新聞的標的代碼待核對' in visible and 'https://example.com/a' not in visible
    assert 'https://example.com/a' in html and '659 筆逐日價格觀察' in html and '601' in html
    assert '收盤上漲占比' in html
    assert cash_index_reading('- 大盤（^TWII）收=41,252.01，漲跌=−288.03（−0.69%）') == (Decimal('41252.01'), Decimal('-0.69'))
    assert cash_index_reading('- 台股指數近月回穩 5.36%') is None


def test_full_view_discloses_exchange_dates_and_omits_unverified_index_change():
    context = {'report_date': '2026-12-14', 'market_context': {'index_references': {
        'TWII': {'status': 'available', 'source_date': '2026-12-14', 'previous_source_date': '2026-12-11',
                 'change_pct': .58, 'source': 'yahoo_finance'},
        'SOX': {'status': 'pending', 'source_date': '2026-12-14', 'change_pct': -2.08},
    }}}
    html = render_full_report('', title='日報', context=context)
    assert '加權指數 2026-12-14 收盤較 2026-12-11 為 +0.58%' in html
    assert '費城半導體指數收盤漲跌待核對' in html and '−2.08%' not in html
    context['market_context']['index_references']['SOX'].update(
        status='available', source_date='2026-12-11', previous_source_date='2026-12-10', change_pct=4.24,
    )
    html = render_full_report('', title='日報', context=context)
    assert '費城半導體指數 2026-12-11 收盤較 2026-12-10 為 +4.24%' in html

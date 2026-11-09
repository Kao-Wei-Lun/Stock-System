"""Versioned attention-priority rules, never a buy/sell or probability model."""
from datetime import date
import math
import re

VERSION = 'market-importance-v1'
REVENUE_FIELDS = {'current':'營業收入-當月營收', 'previous_month':'營業收入-上月營收',
                  'previous_year':'營業收入-去年當月營收'}


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(str(value).replace(',', '').strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def revenue_evidence(raw):
    return {key:number(raw.get(field)) for key,field in REVENUE_FIELDS.items()}


def assess(item):
    """Deterministic output: timestamps are attached by the immutable archive,
    not generated here, so an unchanged input never creates a new revision."""
    result = dict(version=VERSION, method='rules', status='insufficient_evidence',
                  level='unrated', confidence='low', category='unknown', reasons=[],
                  missing=[], metrics={}, price_confirmation='not_evaluated',
                  notice='重要度代表注意優先程度，不代表利多利空、買賣訊號或獲利機率。')
    def rated(level, category, reason, *, status='assessed', confidence='high'):
        result.update(level=level, category=category, status=status, confidence=confidence)
        result['reasons'].append(reason)
    kind = item.get('kind')
    official = item.get('source_class') == 'official'
    title = str(item.get('title') or '')
    entities = item.get('entities') or []
    if not title or not item.get('url'):
        result['missing'].append('缺少標題或原始來源連結')
        return result
    if kind == 'release':
        evidence = item.get('revenue_evidence') or {}
        values = {key:number(evidence.get(key)) for key in REVENUE_FIELDS}
        result['category'] = 'revenue'
        result['metrics'] = values.copy()
        if not official or not entities or not item.get('data_period'):
            result['missing'].append('缺少官方來源、公司身分或資料年月')
        if any(v is None or v < 0 for v in values.values()):
            result['missing'].append('當月、上月與去年同月營收缺值或格式無效')
        elif values['previous_month'] == 0 or values['previous_year'] == 0:
            result['missing'].append('比較基期為零，不能計算有效增減率')
        if result['missing']:
            return result
        yoy = (values['current']/values['previous_year']-1)*100
        mom = (values['current']/values['previous_month']-1)*100
        if not math.isfinite(yoy) or not math.isfinite(mom):
            result['missing'].append('增減率超出有效數值範圍')
            return result
        result['metrics'].update(yoy_pct=round(yoy,2), mom_pct=round(mom,2))
        # Both directions count as important: a large decline needs attention
        # too. This classification has no sentiment or expected-return meaning.
        if max(abs(yoy),abs(mom)) > 300:
            rated('medium','revenue','增減率超過300%，可能受基期影響，需人工核對',confidence='medium')
            result['missing'].append('尚未排除極端基期、合併或一次性因素')
        elif abs(yoy) >= 30-1e-8 and abs(mom) >= 20-1e-8 and yoy*mom > 0:
            rated('high','revenue','年增減達30%、月增減達20%，且方向一致')
        elif max(abs(yoy),abs(mom)) >= 15-1e-8:
            rated('medium','revenue','年增減或月增減達15%，值得追蹤變化')
        else:
            rated('low','revenue','年增減與月增減均未達15%注意門檻')
        result['limitations']=['未調整季節性、合併範圍與一次性因素；單月資料不足以判定趨勢']
        return result
    if kind == 'event':
        event_type = item.get('event_type')
        result['category'] = event_type or 'unknown'
        try:
            date.fromisoformat(str(item.get('event_date') or ''))
        except ValueError:
            result['missing'].append('缺少有效事件日期')
        if event_type in ('expiry','ex_dividend') and not entities:
            result['missing'].append('缺少實際契約或證券身分')
        valid_source = official or (event_type=='expiry' and item.get('source')=='taifex_expiry')
        if not valid_source:
            result['missing'].append('事件日期尚缺官方或實際契約來源證據')
        if result['missing']:
            return result
        if event_type == 'expiry':
            rated('high','expiry','已取得實際契約到期日期，涉及換月及契約存續')
        elif event_type == 'ex_dividend':
            rated('medium','ex_dividend','已取得官方除權息日期，須留意價格及權益調整')
        elif event_type == 'macro':
            # Do not turn every BLS series into a high-priority macro event.
            major = re.search(r'FOMC|利率|Consumer Price|Employment Situation|CPI|非農', title, re.I)
            rated('high' if major else 'medium','macro','已取得主要利率／通膨／就業日程' if major else '已取得官方經濟資料發布日程')
        else:
            result['missing'].append('此事件類型尚無可用的評估規則')
        if not item.get('event_time'):
            result['limitations']=['來源僅提供日期，發布或發生時刻未定']
        return result

    # Headlines are not full source evidence. Explicit denials, speculation and
    # questions cannot confirm the adverse event mentioned inside the headline.
    uncertain = re.search(r'否認|澄清|傳聞|傳出|謠言|傳[\w\u4e00-\u9fff]{0,20}(?:擬|將|斥資)|可能|預估|若|是否|[？?]|denies|rumou?r|reportedly|may\b', title, re.I)
    if uncertain:
        rated('medium','unconfirmed','標題含澄清、傳聞或假設，僅列待核實事項',status='preliminary',confidence='low')
        result['missing'].append('缺少事件已發生及影響範圍的直接證據')
        return result
    rules = [
        ('material_risk', r'停止交易|暫停交易|終止上市|終止上櫃|違約|破產|重大資安|重大災害|重編財報|trading halt|bankruptcy|default on', '交易資格、履約或營運重大風險事項', 'high'),
        ('monetary_policy', r'FOMC|聯準會|Fed\b|利率決策|升息|降息|貨幣政策|monetary policy|federal funds', '利率及貨幣政策事項', 'high'),
        ('corporate_action', r'併購|收購|合併|庫藏股|增資|減資|分割|反分割|acquisition|merger|buyback', '公司資本、控制權或商品單位變動事項', 'medium'),
        ('exchange_rules', r'上市案|承銷|競價拍賣|融資融券|處置有價證券|注意交易資訊|變更交易|交易制度', '上市、交易資格或市場制度事項', 'medium'),
        ('regulatory', r'金檢|審查不實|監管|裁罰|海外曝險|行政處分|enforcement action', '金融監理或曝險事項，實際影響仍需核對', 'medium'),
        ('operations', r'擴廠|停工|停產|離職|接任|供應中斷|汽柴油|油價|退稅|tariff', '營運、人事、供給或成本變動事項', 'medium'),
        ('financial_results', r'營收|財報|財務報告|獲利|每股|EPS|earnings|revenue|profit', '公司營運或財務結果事項', 'medium'),
        ('market_data', r'指數|成交|股市|股價|美股|台股|臺股|通膨|就業|買超|賣超|CPI|employment|inflation', '市場走勢、法人交易或經濟數據事項', 'medium'),
        ('meeting', r'法說|法人說明|業績發表|investor meeting', '法說活動公告，需核對公司與個別日程', 'low'),
        ('industry_context', r'論壇|博覽會|講座|座談|簽署合作備忘錄|來訪|交流|圓滿落幕|盛大開幕|計畫.*登場', '產業活動或交流背景，尚無直接財務影響證據', 'low'),
        ('general_information', r'學童|防詐騙|請勿輕易匯款|今彩539|樂透|開獎', '一般資訊，未辨識到直接證券市場影響', 'low'),
    ]
    for category, pattern, reason, priority in rules:
        if re.search(pattern, title, re.I):
            # A title match can identify a topic, never its verified severity.
            rated('medium' if priority=='high' else priority, category, reason+'；依標題初步分類',
                  status='preliminary',confidence='medium' if official else 'low')
            result['missing'].append('未取得完整內容、量化影響或獨立交叉核對')
            return result
    result['missing'].append('標題未能辨識可評估事件，且缺少結構化影響證據')
    return result


def with_assessment(item):
    assessment = assess(item)
    return {**item, 'importance':assessment['level'], 'assessment':assessment}

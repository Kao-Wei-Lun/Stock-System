"""Next release times explicitly published in DOL's copies of BLS releases."""
from datetime import datetime
from io import BytesIO
import re
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from pypdf import PdfReader

URL = 'https://www.dol.gov/newsroom/economicdata'
SERIES = {'empsit': 'Employment Situation', 'cpi': 'Consumer Price Index', 'ppi': 'Producer Price Index'}


def documents(html):
    soup = BeautifulSoup(html, 'html.parser')
    result = {}
    for link in soup.select('main a[href]'):
        href = link['href']
        match = re.fullmatch(r'/newsroom/economicdata/(empsit|cpi|ppi)_(\d{8})\.pdf', href)
        if not match or link.get_text(' ', strip=True) != SERIES[match[1]]:
            continue
        stamp = datetime.strptime(match[2], '%m%d%Y').date()
        if match[1] not in result or stamp > result[match[1]][0]:
            result[match[1]] = stamp, urljoin(URL, href)
    if set(result) != set(SERIES):
        raise ValueError('dol_bls_document_list_incomplete')
    return result


def next_release(pages, series, document_date, url):
    label = SERIES[series]
    pattern = re.compile(
        rf'\b{label}(?: news release)? for ([A-Z][a-z]+ 20\d{{2}}) '
        r'is scheduled to be published on ([A-Z][a-z]+, [A-Z][a-z]+ \d{1,2}, 20\d{2}), '
        r'at (\d{1,2}:\d{2}) ([ap])\.m\. \(ET\)',
        re.IGNORECASE,
    )
    matches = set(pattern.findall(' '.join(' '.join(pages).split())))
    if len(matches) != 1:
        raise ValueError('dol_bls_next_release_missing_or_ambiguous')
    period, day, clock, half = matches.pop()
    date = datetime.strptime(day, '%A, %B %d, %Y')
    time = datetime.strptime(f'{clock} {half.upper()}M', '%I:%M %p')
    at = date.replace(hour=time.hour, minute=time.minute, tzinfo=ZoneInfo('America/New_York'))
    if not 0 < (at.date() - document_date).days <= 90 or at.strftime('%A') != day.split(',')[0]:
        raise ValueError('dol_bls_next_release_date_invalid')
    return {'source_id': f'{series}:{period}', 'kind': 'event', 'event_type': 'macro',
            'title': f'{label} for {period}', 'url': url, 'event_time': at.isoformat(),
            'event_date': at.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat(),
            'original_timezone': 'America/New_York', 'original_date': day,
            'source_class': 'official', 'retrieval_method': 'official_dol_republication',
            'summary': '美國勞工部轉載的 BLS 公報所列下次發布時間；僅涵蓋就業報告、CPI 與 PPI。',
            'markets': ['US', 'GLOBAL'], 'entities': [], 'importance': 'high'}


def read_pdf(payload, series, document_date, url):
    reader = PdfReader(BytesIO(payload))
    # Release announcements are within the first narrative pages, before the
    # statistical tables. Bound PDF extraction even if the document grows.
    return next_release([page.extract_text() or '' for page in reader.pages[:8]], series, document_date, url)

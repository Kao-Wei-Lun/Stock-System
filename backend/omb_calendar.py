"""Date-only releases from OMB's published annual PFEI documents."""
import hashlib
from datetime import date, datetime
from io import BytesIO
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

INDEX = 'https://www.whitehouse.gov/omb/information-resources/guidance/us-principal-federal-economic-indicators/'
SERIES = {
    'The Employment Situation': ('employment', '美國就業報告'),
    'Producer Price Indexes': ('ppi', '美國生產者物價指數（PPI）'),
    'Consumer Price Index': ('cpi', '美國消費者物價指數（CPI）'),
}


def documents(html, years):
    urls = {}
    for link in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
        match = re.fullmatch(r'Schedule of Release Dates for Principal Federal Economic Indicators for (\d{4})',
                             ' '.join(link.stripped_strings), re.I)
        if not match or int(match[1]) not in years:
            continue
        year = int(match[1])
        url = urljoin(INDEX, link['href'])
        parsed = urlsplit(url)
        if (parsed.scheme, parsed.netloc) != ('https', 'www.whitehouse.gov') or not parsed.path.endswith('.pdf'):
            raise ValueError('unexpected_omb_document_url')
        if year in urls and urls[year] != url:
            raise ValueError('ambiguous_omb_document_year')
        urls[year] = url
    if min(years) not in urls:
        raise ValueError('current_omb_document_missing')
    return urls


def parse_schedule(pages, year, url, document_sha256):
    pages = [page for page in pages if 'BUREAU OF LABOR STATISTICS' in page]
    if len(pages) != 1 or not re.search(rf'\bINDICATORS FOR {year}\b', pages[0]):
        raise ValueError('omb_calendar_year_or_section_mismatch')
    if not re.search(r'\bJAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC\b', pages[0]):
        raise ValueError('omb_calendar_month_header_mismatch')
    section = pages[0].split('BUREAU OF LABOR STATISTICS', 1)[1]
    rows = []
    for label, (key, title) in SERIES.items():
        lines = re.findall(rf'^[ \t]*{re.escape(label)}[ \t]*\n'
                           r'\(Data are for previous month\)[ \t]*\n([0-9 \t]+)$', section, re.M)
        days = lines[0].split() if len(lines) == 1 else []
        if len(days) != 12 or any(len(day) > 2 for day in days):
            raise ValueError('omb_calendar_month_columns_mismatch')
        for month, day in enumerate(days, start=1):
            stamp = date(year, month, int(day))
            rows.append(dict(source_id=f'{key}:{year}-{month:02}', title=f'{title}（預定）', kind='event',
                event_type='macro', release_series=key, release_month=f'{year}-{month:02}',
                url=url, published_at=None, event_date=stamp.isoformat(), event_time=None,
                original_timezone='date_only', original_date=stamp.isoformat(), markets=['US', 'GLOBAL'],
                entities=[], importance='high', source_class='official', retrieval_method='official_pdf',
                document_sha256=document_sha256,
                summary='OMB 年度預定日期（美東）。請以 BLS 最新公告為準，發布時刻待確認。'))
    return rows


def read_pdf(payload, year, url):
    from pypdf import PdfReader

    if not payload.startswith(b'%PDF-') or len(payload) > 2_000_000:
        raise ValueError('invalid_omb_pdf')
    reader = PdfReader(BytesIO(payload))
    if not 1 <= len(reader.pages) <= 10:
        raise ValueError('unexpected_omb_page_count')
    # Plain text avoids decorative geometry from the official page layout.
    pages = [page.extract_text() for page in reader.pages]
    return parse_schedule(pages, year, url, hashlib.sha256(payload).hexdigest())


def bls_release_key(item):
    """Match by explicitly named reference period, including delayed releases."""
    title = item['title']
    aliases = {'employment': 'employment situation', 'ppi': 'producer price index', 'cpi': 'consumer price index'}
    series = next((key for key, label in aliases.items() if label in title.lower()), None)
    match = re.search(r'([A-Za-z]+)\s+(20\d{2})\s*$', title)
    if not series or not match:
        return None
    try:
        reference = datetime.strptime(match[0], '%B %Y')
    except ValueError:
        return None
    month = reference.month % 12 + 1
    year = reference.year + int(month == 1)
    return series, f'{year}-{month:02}'

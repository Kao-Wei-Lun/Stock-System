from datetime import date

import pytest

from dol_bls_calendar import documents, next_release


def test_dol_uses_explicit_next_release_and_eastern_time():
    result = next_release(['Consumer Price Index news release for November 2026 '
                           'is scheduled to be published on Thursday, December 10, 2026, at 8:30 a.m. (ET).'],
                          'cpi', date(2026, 11, 10), 'https://www.dol.gov/newsroom/economicdata/cpi_11102026.pdf')
    assert result['event_time'] == '2026-12-10T08:30:00-05:00'
    assert result['retrieval_method'] == 'official_dol_republication'


def test_dol_does_not_infer_a_time_or_use_other_sites():
    with pytest.raises(ValueError, match='release_missing'):
        next_release(['Consumer Price Index news release for November 2026 is scheduled for December.'],
                     'cpi', date(2026, 11, 10), 'https://www.dol.gov/newsroom/economicdata/cpi_11102026.pdf')
    with pytest.raises(ValueError, match='document_list_incomplete'):
        documents('<main><a href="https://example.com/newsroom/economicdata/cpi_11102026.pdf">'
                  'Consumer Price Index</a></main>')

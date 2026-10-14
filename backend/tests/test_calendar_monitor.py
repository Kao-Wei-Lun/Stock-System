from datetime import date
import pytest
from calendar_monitor import parse_notices


def test_only_explicit_dated_full_market_closure_is_automatic():
    p={'stat':'ok','data':[[1,'臺灣證券交易所集中交易市場115年10月15日休市一天','115年10月14日','abc'],
                         [2,'部分地區停止上班，集中市場不休市','115年10月14日','xyz']]}
    closed,review=parse_notices(p,date(2026,10,15))
    assert list(closed)==['2026-10-15'] and closed['2026-10-15']['status']=='closed'
    assert len(review)==1
    assert parse_notices(p,date(2026,10,25))==({},[])


def test_unknown_notice_schema_is_not_success():
    for p in ({'stat':'error','data':[]},{'stat':'ok','data':[]},{'stat':'ok','data':[[1,'休市','bad','x']]}):
        with pytest.raises(ValueError):parse_notices(p,date(2026,10,15))

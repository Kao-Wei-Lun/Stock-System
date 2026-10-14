from datetime import date
import pytest
from asset_benchmark import parse_month,comparison,select,atomic,IDENTIFIER,TITLE,attach


def test_price_index_wrong_month_duplicates_and_nan_rejected():
    p={'stat':'OK','title':'115年10月 '+TITLE,'date':'20261001','fields':['日期',TITLE],'data':[['115/10/12','1,000.00'],['115/10/13','1,100.00']]}
    assert parse_month(p,date(2026,10,1))['2026-10-13']==1100
    for patch in ({'title':'價格指數'},{'date':'20260901'},{'data':p['data']*2},{'data':[['115/10/12','NaN']]}):
        with pytest.raises(ValueError):parse_month({**p,**patch},date(2026,10,1))


def test_total_return_alignment_currency_and_missing_days(tmp_path):
    series=[{'date':'2026-10-12'},{'date':'2026-10-13'}]
    assert comparison(series,15,'TWD',tmp_path)['benchmark_status']=='unavailable'
    select(IDENTIFIER,tmp_path)
    atomic(tmp_path/'2026-10.json',{'id':IDENTIFIER,'currency':'TWD','total_return':True,'source':'https://www.twse.com.tw/indicesReport/MFI94U','values':{'2026-10-12':1000,'2026-10-13':1100}})
    r=comparison(series,15,'TWD',tmp_path)
    assert r['benchmark_total_return_pct']==10 and r['excess_return_pp']==5
    assert comparison(series,15,'USD',tmp_path)['benchmark_total_return_pct'] is None
    assert comparison([series[0],{'date':'2026-10-14'}],15,'TWD',tmp_path)['benchmark_total_return_pct'] is None
    assert comparison(series,None,'TWD',tmp_path)['excess_return_pp'] is None

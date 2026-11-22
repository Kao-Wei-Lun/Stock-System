from datetime import date, datetime
from zoneinfo import ZoneInfo
import pytest
from taiwan_security_status import exchange_date, parse_events, table_rows, ticker, TaiwanSecurityStatusService
from scheduler import next_security_status_sync


def test_exchange_dates_reject_bad_values():
    assert ticker('2887Z1','TSE') == '2887Z1.TW'
    for value in ('1151015','20261015','115/10/15','115-10-15','115年10月15日'):
        assert exchange_date(value)==date(2026,10,15)
    for value in ('','115','115/02/30','not a date'):
        with pytest.raises(ValueError): exchange_date(value)


def test_tpex_pairs_separate_resume_rows_and_caps_unconfirmed_future():
    base=dict(SecuritiesCompanyCode='1788',DateOfSuspendedTrading='',TimeOfSuspendedTrading='',
              DateOfResumedTrading='',TimeOfResumedTrading='')
    payload=[dict(base,DateOfResumedTrading='1151016',TimeOfResumedTrading='080000'),
             dict(base,DateOfSuspendedTrading='1151014',TimeOfSuspendedTrading='080000')]
    result=parse_events('tpex_halts',payload,date(2026,10,16))
    assert result[0]['effective_to']==datetime(2026,10,16,8)
    result=parse_events('tpex_halts',payload[1:],date(2026,10,16))
    assert result[0]['effective_to']==datetime(2026,10,17)


def test_altered_trading_is_not_suspension_and_date_is_not_fetch_date():
    payload=[dict(Date='1151015',SecuritiesCompanyCode='2067',SuspensionOfTrading='Ｙ',AlteredTrading=''),
             dict(Date='1151015',SecuritiesCompanyCode='3064',SuspensionOfTrading='',AlteredTrading='Ｙ')]
    events=parse_events('tpex_stop',payload,date(2026,10,16))
    assert len(events)==1 and events[0]['ticker']=='2067.TWO'
    assert events[0]['effective_to']==datetime(2026,10,16)


def test_official_tables_require_complete_pages_and_named_fields():
    payload={'stat':'ok','tables':[{'fields':['股票代號','終止上櫃日期'],
                                  'data':[['8183','115-10-01']],'totalCount':1}]}
    assert parse_events('tpex_delisted',payload,date(2026,10,16))[0]['effective_from']==datetime(2026,10,1)
    payload['tables'][0]['totalCount']=2
    with pytest.raises(ValueError): table_rows(payload,['股票代號'])
    with pytest.raises(ValueError): parse_events('twse_delisted',[{'Code':'1234'}],date(2026,10,16))


def test_current_stop_requires_dated_title_and_has_bounded_end():
    payload={'stat':'ok','tables':[{'title':'115年10月16日 停止買賣','fields':['證券代號','停止買賣開始日期'],
                                 'data':[['1589','115年04月07日']]}]}
    result=parse_events('twse_stop',payload,date(2026,10,16))
    assert result[0]['effective_to']==datetime(2026,10,17)
    with pytest.raises(ValueError):parse_events('twse_stop',payload,date(2026,10,17))


def test_listed_feed_rejects_empty_or_stale_snapshot():
    with pytest.raises(ValueError):parse_events('twse_listed',[],date(2026,10,16))
    with pytest.raises(ValueError):parse_events('twse_listed',[{'公司代號':'2330','上市日期':'19940905','出表日期':'1150901'}],date(2026,10,16))


def test_listed_observation_is_dated_and_canceled_halt_has_no_interval():
    events = parse_events('twse_listed',[{'公司代號':'2301','上市日期':'19951117','出表日期':'1151015'}],date(2026,10,16))
    assert [e['kind'] for e in events] == ['listed','listed_observed']
    assert events[1]['effective_from'] == datetime(2026,10,15)
    payload = {'stat':'OK','fields':['證券代號','暫停交易日期','暫停交易時間','恢復交易日期','恢復交易時間'],
               'data':[['2330','115/10/15','8:00','115/10/15','8:00']]}
    assert parse_events('twse_halts',payload,date(2026,10,16)) == []


@pytest.mark.anyio
async def test_failure_is_audited_without_writing_or_deleting_events(monkeypatch):
    saved=[]
    class DB:
        async def get_security_status_health(self): return []
        async def store_security_status_batch(self,*args,**kwargs):saved.append((args,kwargs))
    def fetch(url): raise TimeoutError('network down')
    async def no_sleep(*args): pass
    monkeypatch.setattr('taiwan_security_status.asyncio.sleep', no_sleep)
    result=await TaiwanSecurityStatusService(DB(),fetch).sync(as_of='2026-10-16')
    assert result['status']=='partial' and len(saved)==25
    assert all(args[2]==[] and kw['error']=='TimeoutError' for args,kw in saved)


def test_scheduled_refresh_includes_preopen_postclose_and_evening():
    tz=ZoneInfo('Asia/Taipei')
    assert next_security_status_sync(datetime(2026,10,16,8,tzinfo=tz)).hour==8
    assert next_security_status_sync(datetime(2026,10,16,9,tzinfo=tz)).hour==14
    assert next_security_status_sync(datetime(2026,10,16,15,tzinfo=tz)).hour==18
    assert next_security_status_sync(datetime(2026,10,16,19,tzinfo=tz)).day==17


def test_corporate_action_uses_trading_dates_not_shareholder_book_closure():
    subject = ('Example (code：4155) will suspend alteration of shareholders register during the period of '
               'October 12, 2026 to October 16, 2026. Trading of the old stocks will be suspended during the period of '
               'October 7,2026, to October 16,2026. The new shares will be listed on October 19, 2026.')
    payload = {'stat':'ok','fields':['Issuing Date','Reference No.','Subject','id'], 'total':1,
               'data':[['2026/09/15','1150018542',subject,'notice-id']]}
    events = parse_events('twse_corporate_halts',payload,date(2026,10,16))
    assert events[0]['effective_from']==datetime(2026,10,7)
    assert events[0]['effective_to']==datetime(2026,10,17)
    from trading_status import classify_exclusions
    events[0]['verified']=True
    assert '4155.TW' in classify_exclusions(['4155.TW'],events,'2026-10-15')[0]
    assert not classify_exclusions(['4155.TW'],events,'2026-10-19')[0]
    payload['data'][0][2]=subject.split(' Trading')[0]
    assert not parse_events('twse_corporate_halts',payload,date(2026,10,16))
    payload['data'][0][2]='Trading of the old stocks will be suspended; dates not confirmed.'
    with pytest.raises(ValueError):parse_events('twse_corporate_halts',payload,date(2026,10,16))


@pytest.mark.parametrize('dates', ['12/3, 2026 to 12/11, 2026', '12/3 ,2026 to 12/11 , 2026'])
def test_corporate_numeric_dates_preserve_trading_interval(dates):
    subject = ('Example (code:2431) transfer book closed from 12/7, 2026 to 12/11, 2026. '
               'Trading of the old stocks will be suspended during the period of '+dates+'.')
    payload = {'stat':'ok','fields':['Issuing Date','Reference No.','Subject','id'],'total':1,
               'data':[['2026/11/18','1150023254',subject,'notice-id']]}
    event = parse_events('twse_corporate_halts',payload,date(2026,11,23))[0]
    assert event['ticker']=='2431.TW'
    assert event['effective_from']==datetime(2026,12,3)
    assert event['effective_to']==datetime(2026,12,12)
    payload['data'][0][2]=subject.replace(dates,'13/3, 2026 to 13/11, 2026')
    with pytest.raises(ValueError):parse_events('twse_corporate_halts',payload,date(2026,11,23))

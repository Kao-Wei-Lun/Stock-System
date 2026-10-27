from afterhours_review import activity_labels,daily_review,events
from opportunity_queue import save_json


def sample(ratio,confirmed=True,quality='available'):
    return {'ratio':ratio,'confirmed':confirmed,'quality':quality,'price_change_pct':1}


def test_missing_day_does_not_look_like_cooling_or_first_appearance():
    assert activity_labels([sample(1),sample(4,quality='unknown')])==['資料不足']
    assert '熱度消退' in activity_labels([sample(1),sample(4)])
    assert set(activity_labels([sample(4),sample(3),sample(2)]))=={'連續活躍','逐日增強'}
    assert '新出現' not in activity_labels([sample(4),sample(3,False),sample(2,False)])


def test_empty_review_does_not_fabricate_samples(tmp_path):
    result=daily_review(tmp_path,'2026-10-20','2026-10-20T13:25:00+08:00')
    assert result['status']=='unavailable' and result['events']==[] and result['comparison']==[]
    assert result['session_summary']['status']=='insufficient_evidence'


def test_late_event_is_hidden_and_missing_followup_is_unknown(tmp_path):
    event={'event_id':'e','ticker':'2330.TW','confirmed_at':'2026-10-20T09:20:00+08:00','price':100,
           'availability_status':'known','available_at':'2026-10-20T10:00:00+08:00'}
    save_json(tmp_path/'flow_activity'/'signals_2026-10-20.json',{'signals':[event]})
    assert events(tmp_path,'2026-10-20','2026-10-20T09:30:00+08:00','as_observed')==[]
    result=events(tmp_path,'2026-10-20','2026-10-20T10:05:00+08:00','as_observed')
    assert result[0]['followup_status']=='followup_unknown'

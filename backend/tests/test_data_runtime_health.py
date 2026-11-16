from data_runtime_health import scheduler_data_health


def test_alive_tasks_do_not_hide_collection_failure():
    summary={'active_count':28,'failed_count':0,'jobs':{
        'opportunity-market':{'details':{'market':{'status':'partial'}}},
        'stock-flow-maintenance':{'details':{'subscriptions':{'desired_tickers':['2330.TW'],'ready':False}}}}}
    assert scheduler_data_health(summary)['status']=='partial'
    assert len(scheduler_data_health(summary)['warnings'])==2
    assert not scheduler_data_health({'jobs':{}})['warnings']

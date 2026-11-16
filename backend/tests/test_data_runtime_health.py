from data_runtime_health import scheduler_data_health


def test_alive_tasks_do_not_hide_collection_failure():
    summary={'active_count':28,'failed_count':0,'jobs':{
        'opportunity-market':{'details':{'market':{'status':'partial','source_errors':[{'component':'TSE'}]}}},
        'stock-flow-maintenance':{'details':{'subscriptions':{'desired_tickers':['2330.TW'],'ready':False}}}}}
    assert scheduler_data_health(summary)['status']=='partial'
    assert len(scheduler_data_health(summary)['warnings'])==2
    assert not scheduler_data_health({'jobs':{}})['warnings']


def test_partial_quality_is_not_reported_as_a_connection_failure():
    result=scheduler_data_health({'jobs':{'opportunity-market':{'details':{'market':{'status':'partial','source_errors':[]}}}}})
    assert result['warnings']==[] and result['notes']

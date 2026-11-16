"""Report last collection failures separately from a task's liveness."""
def scheduler_data_health(summary):
    warnings = []
    for name, job in summary.get('jobs', {}).items():
        details = job.get('details') or {}
        if name == 'opportunity-market' and (details.get('market') or {}).get('status') == 'partial':
            warnings.append('最近市場快照收集不完整，請檢查行情來源')
        if name == 'opportunity-minutes' and (details.get('minutes') or {}).get('failures'):
            warnings.append('最近分鐘資料收集有失敗或逾時')
        if name == 'stock-flow-maintenance':
            subscriptions = details.get('subscriptions') or {}
            if subscriptions.get('desired_tickers') and not subscriptions.get('ready'):
                warnings.append('即時行情訂閱尚未完整恢復')
    return {'status': 'partial' if warnings else 'no_reported_failure', 'warnings': warnings,
            'notice': '依最近採樣結果；排程存活不等於行情完整。'}

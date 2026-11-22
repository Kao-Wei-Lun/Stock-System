"""Report last collection failures separately from a task's liveness."""
def scheduler_data_health(summary):
    warnings = [];notes=[]
    for name, job in summary.get('jobs', {}).items():
        details = job.get('details') or {}
        if job.get('last_error'):
            warnings.append(f"資料工作 {name} 最近失敗：{job['last_error']}")
        if name == 'opportunity-market':
            market=details.get('market') or {}
            if market.get('source_errors'):
                warnings.append('最近行情來源或名冊收集失敗，請查看市場涵蓋率明細')
            elif market.get('status')=='partial':
                notes.append('部分報價未通過時效或品質檢查；部分可用不等於行情來源連線失敗。')
            if (details.get('flow_analysis') or {}).get('status')=='failed':
                warnings.append('原始快照已保存，但區間分析失敗；請檢查工作與儲存狀態')
        if name == 'opportunity-minutes' and (details.get('minutes') or {}).get('failures'):
            warnings.append('最近分鐘資料收集有失敗或逾時')
        if name == 'stock-flow-maintenance':
            subscriptions = details.get('subscriptions') or {}
            if subscriptions.get('desired_tickers') and not subscriptions.get('ready'):
                warnings.append(f"即時行情訂閱尚未完整恢復：{len(subscriptions.get('healthy_tickers',[]))}／{len(subscriptions['desired_tickers'])} 檔健康")
    return {'status': 'partial' if warnings else 'no_reported_failure', 'warnings': warnings,'notes':notes,
            'notice': '依最近採樣結果；排程存活不等於行情完整。'}

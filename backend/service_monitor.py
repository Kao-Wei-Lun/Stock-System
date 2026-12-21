"""Read-only foreground monitor for a backend running in any Windows session."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from service_watchdog import watchdog_status

ROOT = Path(__file__).resolve().parents[1]


def read_api(path):
    # Fixed loopback GETs only. This viewer never starts/stops/recycles a process.
    try:
        with urlopen('http://127.0.0.1:8001' + path, timeout=2) as response:
            return json.load(response)
    except HTTPError as exc:
        # /api/ready returns structured diagnostics with HTTP 503.
        try:
            return json.loads(exc.read())
        except (ValueError, OSError):
            return {}
    except (URLError, OSError, ValueError):
        return {}


def read_record(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def count(value):
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError):
        return 0


def summarize(ready, scheduler, state=None, restart=None):
    ready = ready if isinstance(ready, dict) else {}
    scheduler = scheduler if isinstance(scheduler, dict) else {}
    state, restart = state or {}, restart or {}
    components = ready.get('components') or {}
    database = components.get('database') or {}
    frontend = components.get('frontend') or {}
    provider = components.get('provider_warmup') or {}
    active, total = count(scheduler.get('active_count')), count(scheduler.get('task_count'))
    failed = count(scheduler.get('failed_count')) + count(scheduler.get('unexpected_stopped_count'))
    business_failed=count(scheduler.get('business_failed_count'))
    feed_warnings = [key for key, item in (scheduler.get('data_health') or {}).get('feeds', {}).items()
                     if item.get('status') == 'warning' and key in
                     ('market_snapshot', 'market_intervals', 'buy_sell_pressure')]
    scheduler_ok = bool(scheduler.get('running') and total > 0 and active == total and not failed and not business_failed)
    api_ok = ready.get('ready') is True
    # An alive process, old health file, or HTTP 200 alone is not service health.
    if not api_ok or database.get('connected') is not True or frontend.get('available') is not True:
        status = 'error'
    elif feed_warnings or not scheduler_ok or ready.get('degraded') or provider.get('state') in {'scheduled','running','failed','cancelled'}:
        status = 'warning'
    else:
        status = 'healthy'
    return {
        'checked_at':datetime.now().astimezone().isoformat(timespec='seconds'),
        'status':status, 'api_ready':api_ok, 'database_connected':database.get('connected') is True,
        'frontend_available':frontend.get('available') is True,
        'provider_state':provider.get('state','unknown'),
        'scheduler_ok':scheduler_ok, 'active_tasks':active, 'total_tasks':total, 'failed_tasks':failed,
        'business_failed_jobs':business_failed,
        'feed_warnings':feed_warnings,
        'recorded_backend_pid':count(state.get('process_pid')) or None,
        'started_at':state.get('started_at'), 'crash_restarts':count(state.get('restart_count')),
        'last_restart_at':restart.get('completed_at'),
    }


def collect_snapshot(runtime_dir=ROOT / '.runtime', fetch=read_api):
    state = summarize(fetch('/api/ready'),fetch('/api/scheduler/health'),
                      read_record(runtime_dir/'backend-service.json'),
                      read_record(runtime_dir/'backend-service-last-restart.json'))
    return {**state, 'watchdog': watchdog_status(runtime_dir)}


def local_time(value, missing='無紀錄'):
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone().strftime('%m/%d %H:%M:%S')
    except (TypeError,ValueError):
        return missing


def status_line(snapshot, ascii_only=False):
    # UTF-8 alone cannot make legacy Windows console raster fonts draw CJK.
    # Keep an explicit ASCII display path; never replace unrenderable text with '?'.
    guard = snapshot.get('watchdog') or {}
    if ascii_only:
        label={'healthy':'HEALTHY','warning':'WARNING','error':'NOT READY'}[snapshot['status']]
        return (f"[{local_time(snapshot['checked_at'], 'no record')}] {label} | "
                f"API: {'ready' if snapshot['api_ready'] else 'not ready'} | "
                f"DB: {'OK' if snapshot['database_connected'] else 'unknown'} | "
                f"UI: {'OK' if snapshot['frontend_available'] else 'unknown'} | "
                f"Jobs: {snapshot['active_tasks']}/{snapshot['total_tasks']} "
                f"task errors: {snapshot['failed_tasks']} job failures: {snapshot.get('business_failed_jobs',0)}"
                + (f" | Data: {', '.join(snapshot['feed_warnings'])}" if snapshot.get('feed_warnings') else "")
                + (f" | Watchdog: {guard['status']} ({guard['code']})" if guard else ""))
    label = {'healthy':'正常','warning':'需注意','error':'尚未就緒／無法連線'}[snapshot['status']]
    return (f"[{local_time(snapshot['checked_at'])}] {label} | "
            f"API：{'就緒' if snapshot['api_ready'] else '未就緒'} | "
            f"資料庫：{'正常' if snapshot['database_connected'] else '無法確認'} | "
            f"前端：{'可用' if snapshot['frontend_available'] else '無法確認'} | "
            f"排程：{snapshot['active_tasks']}/{snapshot['total_tasks']} 異常 {snapshot['failed_tasks']} 工作失敗 {snapshot.get('business_failed_jobs',0)}"
            + (f" | 行情異常：{len(snapshot['feed_warnings'])} 項" if snapshot.get('feed_warnings') else "")
            + (f" | 獨立監測：{guard['message']}" if guard else ""))


def main(argv=None):
    parser = argparse.ArgumentParser(description='QuantVision 唯讀服務狀態監控')
    parser.add_argument('--once',action='store_true',help='檢查一次後結束；異常時回傳 1')
    parser.add_argument('--json',action='store_true',help='以 JSON 顯示單次檢查')
    parser.add_argument('--ascii',action='store_true',help='使用純英文監控文字，相容舊版 CMD 字型')
    args = parser.parse_args(argv)
    if args.once or args.json:
        snapshot = collect_snapshot()
        print(json.dumps(snapshot,ensure_ascii=args.ascii,indent=2) if args.json else status_line(snapshot,args.ascii),flush=True)
        return 0 if snapshot['status']=='healthy' else 1
    if args.ascii:
        print('QuantVision Status Monitor (checks every 5 seconds)\n'
              'Closing this window / Ctrl+C stops the MONITOR ONLY.\n'
              'To stop the backend: start.bat stop\n'
              'To start the system: start.bat\n'
              'Logs: log\\backend.log, log\\scheduler.log\n',flush=True)
    else:
        print('QuantVision 服務狀態監控（每 5 秒檢查）\n'
          '關閉本視窗／Ctrl+C 只結束監控；停止系統請執行 start.bat stop。\n'
          '系統未啟動時請執行 start.bat；更詳細資料請看設定頁「系統與資料品質」。\n'
          '日誌：log\\backend.log、log\\scheduler.log\n',flush=True)
    previous = None
    try:
        while True:
            started = time.monotonic()
            snapshot = collect_snapshot()
            print(status_line(snapshot,args.ascii),flush=True)
            details = (snapshot['recorded_backend_pid'],snapshot['started_at'],snapshot['last_restart_at'],
                       snapshot['crash_restarts'],snapshot['provider_state'])
            if details != previous:
                provider_label = {'ready':'已就緒','running':'連線中','scheduled':'等待連線',
                                  'failed':'連線失敗','cancelled':'已中止','unconfigured':'未設定'}.get(details[4],'待確認')
                if args.ascii:
                    provider=details[4] if details[4] in {'ready','running','scheduled','failed','cancelled','unconfigured'} else 'unknown'
                    print(f"  Recorded PID: {details[0] or 'none'}; started: {local_time(details[1], 'no record')}; "
                          f"last maintenance restart: {local_time(details[2], 'no record')}; "
                          f"crash restarts: {details[3]}; provider: {provider}",flush=True)
                else:
                    print(f"  監督記錄 PID：{details[0] or '無'}；最近啟動：{local_time(details[1])}；"
                      f"最近維護重啟：{local_time(details[2])}；崩潰重啟：{details[3]}；行情：{provider_label}",flush=True)
                previous = details
            time.sleep(max(0.1,5-(time.monotonic()-started)))
    except KeyboardInterrupt:
        print('\nMonitor closed; backend was not stopped.' if args.ascii else '\n已結束監控；未停止後端服務。',flush=True)
        return 0


if __name__ == '__main__':
    raise SystemExit(main())

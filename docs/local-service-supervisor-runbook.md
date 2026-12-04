# QuantVision 本機服務監督與日誌手冊

## Production 架構

Production 只需要一個後端程序。FastAPI 同時提供 API、WebSocket 與已編譯的 Vue `frontend/dist`，因此不會另外開啟 Vite service CMD；Vite 僅供 `start-dev.bat` 開發使用。

## 啟動、狀態與停止

```bat
start.bat
start.bat status
start.bat stop
start.bat monitor
monitor.bat
```

一般手動執行 `start.bat`，開啟網頁後會保留「QuantVision Status Monitor」視窗，每 5 秒檢查 API、資料庫、前端與排程，並顯示 PID 記錄、最近啟動／維護重啟與行情暖機狀態。使用 SYSTEM 開機自啟的後端位於 Session 0，桌面看不到服務 CMD 屬正常現象；此時直接雙擊根目錄 `monitor.bat` 即可查看。

監控只讀取狀態，不會建立第二個後端。關閉監控視窗或按 Ctrl+C 不會停止系統；停止服務請執行 `start.bat stop`。API 無回應時監控會持續顯示無法連線，重新啟動後可自行恢復顯示，不會因舊 PID 記錄仍存在就顯示正常。`status` 保留單次 JSON 查詢，`backend` 保留給自動啟動及服務主控使用。

啟動器會先檢查 8001 埠：

- 空閒：啟動 supervisor 與 uvicorn。
- 已由同一 supervisor 管理，或符合相同專案 venv 完整 uvicorn 簽章：沿用既有後端，不建立第二份。
- 程序身分無法確認（包含桌面帳號無權讀取 SYSTEM 程序）：停止啟動新服務，顯示警告並開啟唯讀監控；不終止、替換該程序，也不自動開啟未確認的網頁。

`start.bat stop` 會先比對 `.runtime/backend-service.json`，或同專案 venv 路徑、PID、port 與 `uvicorn main:app` 完整命令簽章；只有確認相符才送出 planned shutdown。這也讓導入 supervisor 後第一次啟動能安全沿用舊版 launcher 的現存程序。`.runtime/` 不包含憑證或啟動參數，且不提交 Git。

## 崩潰復原

- 非零結束碼視為非預期崩潰。
- 重啟退避依序為 1、2、4、8、16 秒，上限 30 秒。
- 5 分鐘內發生 5 次崩潰會開啟 restart breaker，不再無限重啟。
- 正常結束碼、Ctrl+C 或 `start.bat stop` 都屬 planned shutdown，不會重啟。
- 健康狀態寫檔遇到短暫的 Windows 檔案占用時會有限次重試。健康紀錄仍寫不進去時，監管會繼續檢查後端。監管在建立程序後遇到非預期例外，會先清理自己啟動的程序，再記錄退出。
- breaker 狀態位於 `.runtime/backend-service-breaker.json`，不含命令列或秘密。

## 受控維護重啟

應用程式可寫入版本化的 `.runtime/backend-service.restart`，要求 Supervisor
正常回收目前 child process 並建立新程序：

- planned restart 不計入 crash count，也不會打開 restart breaker。
- `.runtime/backend-service.stop` 與 restart 同時存在時，以停止為優先。
- Supervisor 只會處理自己建立的 child process，不會終止不明的 8001 程序。
- 完成後的摘要位於 `.runtime/backend-service-last-restart.json`，只包含時間、
  reason code 與 source，不包含帳號、ticker、命令列或秘密。
- `start.bat status` 會顯示 `planned_restart_pending` 與
  `last_planned_restart`。

排除問題後重新執行 `start.bat`，新一輪監督會清除舊 breaker；若 8001 仍被不明程序占用，需由使用者確認該程序用途後自行處理。

## 主動故障監測

Windows 工作排程器的 **QuantVision Proactive Monitor** 在目前使用者登入時與每分鐘執行一次。它會獨立於瀏覽器與後端保留偵測及恢復時間，並在確認異常、恢復或需要人工處理時向 Windows 要求顯示通知。Windows 的通知設定會影響實際提示顯示。需要在其他電腦重新登錄同一監測工作時，使用 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\install-windows-watchdog.ps1`。

- 既有 supervisor 優先復原後端。當它已退出，獨立監測連續兩次確認後端無回應後，可核對 8001 埠上殘留的程序。自動清理須同時確認本機 TCP 連線歸屬、同帳號、專案 venv 命令、程序建立時間與監管啟動紀錄，並在監管鎖內再次核對。其他使用者或用途不明的程序保留給人工檢查。
- 復原前確認同帳號的 **QuantVision Local Recovery** 工作仍綁定原啟動腳本且 MySQL 就緒。確認 8001 釋出才執行既有復原工作。同一次中斷最多嘗試一次，超過三分鐘仍無法就緒時保留失敗狀態。最近一次清理時間可在 `.runtime/service-watchdog.json` 的 `last_reclaimed_at` 查閱。
- 若受控重啟請求已逾時，只有原應用程式排程送出的富邦維護請求可在確認舊後端清理及埠釋出後封存到 `.runtime/backend-service-last-stale-restart.json`。近期請求、人工請求、停止及熔斷標記仍會保留並阻擋復原。
- `.runtime/service-watchdog-notification.json` 記錄最後一次 Windows 通知請求的時間、類型、原因與結果。Windows 接受請求後，仍會依桌面通知設定決定是否顯示。
- `start.bat stop` 會保留停止意圖，重啟上限也會保留。需要恢復服務時，明確執行 `start.bat`。資料庫不可用、前端檔案缺漏及程序歸屬不明時，監測會提示需要處理的原因。
- 「設定 → 系統 → 故障偵測與復原」顯示背景工作及資料異常、可用的復原方式與上次狀態。通知中心保存事件明細。網頁無法打開時，`monitor.bat` 仍會顯示本機監測的最近狀態。
- 系統開機且使用者登入後才能提供本機監測與提示。主機關機、睡眠或未登入的期間，須由另一台主機才能即時通知。

## 日誌隔離

| 檔案 | 用途 |
|---|---|
| `log/backend.log` | production API、provider 與一般執行期事件 |
| `log/scheduler.log` | 背景同步、排程與定時備份事件 |
| `log/backup.log` | CLI 備份、還原與儲存維護 |
| `log/test.log` | pytest 執行期事件 |
| `log/test-scheduler.log` | pytest 中的排程事件 |

所有檔案都會先經敏感文字遮罩。富邦失敗訊息包含 `category` 與已遮罩的 `message`，不記錄完整報價 payload、憑證、token 或帳號秘密。

## 輪替與保留

```dotenv
LOG_FILE_ENABLED=true
LOG_FILE_PATH=log/backend.log
LOG_MAX_BYTES=10485760
LOG_BACKUP_COUNT=14
LOG_RETENTION_DAYS=14
```

日誌在跨日或達到大小上限時輪替；歷史檔同時受數量與天數限制。`LOG_FILE_PATH` 只覆寫 production 主日誌，test、scheduler 與 backup 仍使用隔離檔名。

## 常見狀況

- `unconfirmed process`：8001 程序無法由目前帳號確認，可能是其他程序，也可能是無權讀取 SYSTEM 服務命令列。監控顯示的是本機 API 實際回應；若要停止 SYSTEM 服務，需由具備權限的帳號執行 `start.bat stop`，不能只憑監控數字就終止未確認程序。
- `restart breaker is open`：先查看 `backend.log` 最早的失敗原因，不要反覆重開。
- 後端 healthy 但頁面未開：確認 `frontend/dist/index.html` 存在，再看啟動器的 `/app/` 檢查結果。
- 排程異常但 API 正常：優先查看 `scheduler.log` 與設定頁「系統與資料品質」。

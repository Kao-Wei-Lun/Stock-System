# 啟動誤判修復與部署阻礙

## 最終部署更新

舊服務已於 11 月 12 日 07:10:32 依監管停止標記正常退出（exit code 0、planned=true）。當時顯示「Confirmed backend did not accept」是停止後的埠檢查誤判：本機已無監聽者，Windows connect_ex 卻回傳 10035／連線逾時，而非一般拒絕連線。

新增 Windows 獨佔 bind 驗證：只有能以 SO_EXCLUSIVEADDRUSE 綁定同一本機埠，才將這種不明連線結果判為空埠；不使用 address reuse，不以逾時直接推定服務已停止。實際有監聽者的 socket 測試必須拒絕判空。

45 項相關測試通過，提交 `99b9c7c`。原服務消失且埠驗證為 free 後，使用既有 service_supervisor 啟動新版，服務建立時間 2026-11-12 07:12:21。verify-ready 已確認 managed=true／ready=true；API 非 degraded，28／28 排程存活、0 失敗，歷史下載維持 factor=1。沒有新增第二套後端，沒有寄送報告。以下為修復過程的歷史記錄。

正式工作驗收：07:16:22 已跨過 240 秒啟動等待，開始 11 月 11 日盤後時窗的日 K 缺口同步；07:16:48 顯示 14／2662 項同步進度。讀取實際入庫價格，11 月 11 日有效普通股由 16／1929（0.83%）增加至 24／1929（1.24%），證明工作有實際寫入，不只是存活。尚未完成整批補齊，不宣稱已達 99% 報告門檻；後續由原排程持續處理。12 個模擬 Bot 運行，無人工重設。

本機證據：`log/service-recovery-2026-11-12/runtime.json`、`coverage-before.json`、`coverage-after.json`、`acceptance.json`；啟動／同步記錄 `log/service-recovery-2026-11-12.stderr.log`。監管程序於背景執行；若需要可見監控視窗，可在專案目錄執行 `start.bat monitor`，不會另開後端。

11 月 12 日實際 API 驗收仍是 11 月 9 日 14:54 啟動的服務，tw-full-history-sync 保留 11 月 9 日 14:58 的失敗狀態，28 項工作僅 27 項運行。11 月 11 日 start.bat 顯示就緒不等於重啟成功。

已修正：

- Windows netstat 失敗回傳未知歸屬，不當成空埠；沒有監聽列時再以 TCP 連線檢查，防止已可連線的服務被當成未啟動。
- 新啟動後必須通過 `service_supervisor.py verify-ready`：監聽程序符合專案命令、屬於監管紀錄，且 API 就緒；舊的或未知歸屬 HTTP 回應不再足以宣告啟動成功。
- 新增 `scripts/diagnose-service-ownership.ps1` 唯讀診斷，保存管理員權限、可見程序 ID、命令比對結果；不保存完整命令列／帳號，不停止程序。

35 項監管、日曆恢復及排程測試通過。實際 verify-ready 拒絕目前無監管紀錄的舊服務，未誤報成功。Git 不包含執行紀錄或憑證。

目前仍無法部署後端：診斷顯示代理程序不是 elevated token，Windows 將監聽者 PID 隱藏為 0；已建立連線可見 PID 16988，但其命令不可讀。連線 PID 本身不足以確認專案歸屬，不能直接 taskkill 或繞過既有保護。

請使用「以系統管理員身分執行」的 CMD：

```bat
cd /d C:\Users\Alan\Desktop\Stock-System
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\diagnose-service-ownership.ps1
start.bat stop
```

只有停止成功後才執行 `start.bat`。如果仍為 unconfirmed process，先提供 `log/service-ownership-diagnostic.json`；不要反覆啟動、刪監管紀錄或直接強制終止候選 PID。

以上操作不補寄任何歷史報告。正式日 K 排程修正仍需成功重啟後驗收，不能宣稱已生效。

## 管理員診斷後修正

使用者 07:08 的管理員診斷顯示 elevated=true，PID 16988 的專案 Python 與 Uvicorn 命令均符合，但 LISTENING 列仍是 PID 0。因此不能只歸因為未使用管理員；Windows 監聽者列與已接受連線的擁有者資訊不同。

已增加即時連線核對：工具建立本機 TCP 連線，收到唯讀 `/api/health` 回應後保持連線，找出 server local endpoint 與工具專屬 client endpoint 完全反向吻合、狀態為 ESTABLISHED 的唯一正整數 PID。拒絕其他現存連線、過期診斷、PID 0、多重候選與不可讀命令。這只是取得候選 PID，仍須通過既有專案 Python／Uvicorn 命令驗證才可停止。

42 項相關測試通過，涵蓋錯誤 endpoint、反向客戶端列、TIME_WAIT、多重候選、未知命令不可停止。實機唯讀核對得到 PID 16988；目前代理權限仍讀不到其命令，因此仍回報 collision，沒有自行強制停止。

修正後可在使用者原管理員 CMD 執行單行：

```bat
cd /d "C:\Users\Alan\Desktop\Stock-System" && call start.bat stop && call start.bat
```

`&&` 保證停止指令成功才繼續啟動。仍須驗收新的服務建立時間與日 K 同步工作，不能以指令已執行視為完成。

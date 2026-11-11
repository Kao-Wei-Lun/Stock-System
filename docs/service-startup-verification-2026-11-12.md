# 啟動誤判修復與部署阻礙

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

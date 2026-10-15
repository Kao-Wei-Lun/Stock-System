# 背景服務與可見狀態視窗

## 原因

實際後端及 supervisor 位於 Windows Session 0。`install-windows-autostart.ps1` 使用 SYSTEM／AtStartup，服務與使用者桌面隔離。`start.bat` 偵測既有後端時會沿用，不會另開服務 CMD；受控重啟沿用原 supervisor 的執行環境。

## 修改與驗收計畫

1. 新增唯讀狀態監控 CLI：持續查 API readiness、資料庫與前端狀態、排程完整性及最近重啟。API 中斷時持續顯示異常，恢復後更新。不能只憑 PID 或舊檔案宣稱正常。針對故障、降級及恢復測試後 Git。
2. 提供根目錄 `monitor.bat` 和 `start.bat monitor`。一般手動啟動完成後保留監控畫面；`backend`、`status`、`stop` 等原模式仍各自運作。更新操作手冊，驗證批次檔入口、正式服務狀態與可見視窗後 Git。

關閉監控視窗只結束查看；停止後端仍使用 `start.bat stop`。不用為了看狀態重啟後端，不變更 SYSTEM 開機自啟設定，也不操作任何交易。

## 驗收

- 分析先提交 `27dd21e`；監控 CLI 與故障／恢復測試於 26 項相關測試通過後提交 `4d0d59c`。
- 啟動入口相關 32 項測試通過；正式單次查詢確認 API、資料庫、前端正常，排程 18／18、異常 0。
- 實際在使用者 Session 1 開啟「QuantVision Status Monitor」Windows Terminal 視窗；原 Session 0 後端與 supervisor PID 均未改變。
- 實測普通桌面帳號無法確認 SYSTEM 服務的完整命令列，因此預檢可能回報 collision。一般啟動遇到此情況會保留警告、改開唯讀監控，不降低停止／替換程序的身分驗證規則。

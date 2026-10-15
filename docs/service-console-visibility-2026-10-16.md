# 背景服務與可見狀態視窗

## 原因

實際後端及 supervisor 位於 Windows Session 0。`install-windows-autostart.ps1` 使用 SYSTEM／AtStartup，服務與使用者桌面隔離。`start.bat` 偵測既有後端時會沿用，不會另開服務 CMD；受控重啟沿用原 supervisor 的執行環境。

## 修改與驗收計畫

1. 新增唯讀狀態監控 CLI：持續查 API readiness、資料庫與前端狀態、排程完整性及最近重啟。API 中斷時持續顯示異常，恢復後更新。不能只憑 PID 或舊檔案宣稱正常。針對故障、降級及恢復測試後 Git。
2. 提供根目錄 `monitor.bat` 和 `start.bat monitor`。一般手動啟動完成後保留監控畫面；`backend`、`status`、`stop` 等原模式仍各自運作。更新操作手冊，驗證批次檔入口、正式服務狀態與可見視窗後 Git。

關閉監控視窗只結束查看；停止後端仍使用 `start.bat stop`。不用為了看狀態重啟後端，不變更 SYSTEM 開機自啟設定，也不操作任何交易。

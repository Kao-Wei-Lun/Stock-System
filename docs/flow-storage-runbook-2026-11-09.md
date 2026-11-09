# 行情封存容量操作說明

## 容量設定

設定在既有服務環境中，修改後透過既有監管程序重啟：

| 設定 | 預設 | 用途 |
| --- | ---: | --- |
| FLOW_ARCHIVE_BUDGET_BYTES | 68719476736（64GiB） | 行情、研究、覆蓋率與壓縮驗證紀錄 |
| HISTORY_TELEMETRY_BUDGET_BYTES | 1073741824（1GiB） | 歷史下載限速監控，獨立配額 |
| FLOW_ARCHIVE_MIN_FREE_BYTES | 2147483648（2GiB） | 兩類寫入共同遵守的整機磁碟剩餘空間下限 |

達80%顯示警告，90%為critical，100%或磁碟剩餘不足停止受影響類別寫入。這些設定不改變券商下載限速或試驗資格。容量保護不是精確逐筆空間預留；目錄用量快取60秒，磁碟剩餘與設定每次重新判斷。

## 自動壓縮

既有後端排程新增 `flow-archive-maintenance`，啟動90秒後執行，之後每300秒執行一批。每批最多200個檔案、15秒處理預算（目前檔案完成驗證及目錄盤點可稍微超過時間預算）。僅處理台北日期早於今天的 `capital_flow`、`flow_snapshots`、`flow_daily` JSON。當日資料、latest、可變訊號、監控狀態都不壓縮。

每筆保留原始bytes與原始可知時間；gzip先寫暫存、fsync、解壓SHA256核對，再原子發布。已有gzip會先驗證內容一致；確認來源未變、寫入驗證收據後，才移除其未壓縮副本。失敗保留原件並記錄檔案，不阻擋其他檔案。OS鎖防止多個維護程序同時操作，程序退出會釋放鎖。中斷遺留的暫存檔僅在原件仍在、超過1小時、取得同一鎖且路徑在封存範圍內時清理。

舊JSON與新JSON.gz並存相容；歷史索引與API仍以原始JSON邏輯名稱辨識，不變更前端日期或截止時間。部署相容讀取後才執行正式轉換。不要直接手動gzip其他資料夾，也不要把舊版後端部署到已轉換的封存上；回退需保留相容讀取模組或另行驗證解壓還原。

## 檢查與手動維護

在專案根目錄執行：

```powershell
.\venv\Scripts\python.exe -X utf8 scripts/maintain_flow_archives.py --output log/flow-storage-preview.json
.\venv\Scripts\python.exe -X utf8 scripts/maintain_flow_archives.py --apply --max-files 200 --max-seconds 15 --output log/flow-storage-result.json
```

未指定 `--apply` 僅盤點。此工具不下載行情、不登入券商、不寄信、不下單。`busy`代表其他維護程序持鎖，等待下一批即可。錯誤有非零exit code；不能靠刪除錯誤紀錄當作修復。

- 設定 → 系統 → 行情封存容量：各類占用、配額、磁碟剩餘、預估可收集天數與維護結果。
- `GET /api/capital-flow/storage`：同一組結構化資料。
- `GET /api/system/data-quality`：容量與維護異常納入整體issues。
- `GET /api/scheduler/health`：查看維護與機會偵測最後成功時間。
- `log/flow_storage/maintenance.json`：最後一批結果；`receipts/YYYY-MM-DD.jsonl`：逐檔原始SHA256與壓縮前後大小。

估計天數以最近5個已封存日期的實體檔案量計算，混合壓縮進度與不同市場資料量可能使估計變動；不是保證。磁碟有限，若未來長期增長接近預警，仍須調整可負擔的配額或安排可索引、可驗證的冷儲存，不自動刪除證據。

## 驗收界線

恢復寫入必須看新的封存檔與業務成功紀錄，不只看ready。歷史容量阻擋期間若未保存來源快照，壓縮無法重建；來源逾時、稀疏交易、分鐘來源契約與策略樣本成熟度也不能因容量正常而判定通過。

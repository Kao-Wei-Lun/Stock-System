# 分鐘資料與盤後研究實作紀錄

依 MD-REQ-20261027、AR-REQ-20261027 分階段實作。需求以兩份規格為準，本頁只記實際交付；未完成階段不得視為可用。

| 階段 | 狀態 | 驗證 |
|---|---|---|
| MD0 | 基線查核完成；來源時間標記與商品能力仍待逐項證據 | 原分鐘/下載生命週期/診斷測試20 passed |
| MD1 | 程式與隔離測試完成，未部署 | 33 passed；當日/歷史分流、完成棒、錯誤去識別 |
| MD2–MD5 | 待實作 | 尚未驗收 |
| AR0–AR6 | 待實作 | 尚未驗收 |

## MD0

- SDK 2.2.8；既有後端ready=true、degraded=false、scheduler running。
- 磁碟可用約3.69 TB（查核時）；仍須測量實際分鐘資料每日增長，不把磁碟空間當成容量驗收完成。
- 10/27分鐘回補紀錄：7個返回資料、33個ValueError。原紀錄沒有細分理由，不能直接把全部歸因於日期錯誤。
- 確認跨到今天的歷史請求會被日期guard拒絕；優先修復分流，不放寬日期保護。
- 來源文件已在規格引用；分鐘成交量和日線不同，既有volume不原地換單位。舊棒取得時間不可靠，不能回填成當時已知。
- 測試：`venv/Scripts/python.exe -m pytest backend/tests/test_stock_minute_history.py backend/tests/test_history_request_lifecycle.py backend/tests/test_history_download_diagnostics.py -q` → 20 passed。
- 唯讀證據：`log/minute-data-acceptance-2026-10-27/md0-baseline.json`；沒有登入、壓測、觸發全市場下載或寄信。
- 正式交易日資料驗收與策略證據成熟：pending。

## MD1

- 今天與歷史日期分開請求；16:35前不能以歷史接口要求今天資料；16:35後僅受控finalize路徑允許，不直接宣稱final。
- 歷史批次最多5個交易日；休市不請求、日曆未知阻擋。未完成分鐘棒不納入回補；既有棒與其他來源保留。
- 空資料/來源缺日與逐分鐘完整性分開，成功下載仍是partial/pending_recheck；429/404/日期與連線錯誤只存safe reason。
- 測試：`venv/Scripts/python.exe -m pytest backend/tests/test_minute_repair_routing.py backend/tests/test_stock_minute_history.py backend/tests/test_fubon_data_fetcher.py backend/tests/test_history_request_lifecycle.py backend/tests/test_history_download_diagnostics.py -q` → 33 passed。
- 正式資料/部署仍pending，沒有重啟、補抓或更動原始紀錄。

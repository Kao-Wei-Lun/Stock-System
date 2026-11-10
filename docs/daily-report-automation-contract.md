# 每日盤後 AI 報告執行契約

## 等待與診斷（2026-11-11 更新）

排程只處理本次台北日期，不自動補寄過去日期（包含使用者明確要求不補寄的 2026-11-10）。開始時檢查 `/api/ready` 與 `/api/scheduler/health`，首頁 HTTP 200 不代表資料同步工作正常。

報告命令使用 Python `-u`。`report_readiness_DATE.json` 在檢查開始時先寫入 ready=false／status=checking，之後每輪檢查都保存進度；不能單憑檔案存在或舊 ready=true 繼續寄送。須同時有當次命令退出碼 0、ready=true 與一致快照。等待間隔 300 秒內沒有新輸出不代表死鎖，應持續輪詢原程序直到成功或 180 分鐘等待結束，不啟動第二份程序。

`--check-data-only` 只進行一輪資料檢查，保存 readiness 後退出（就緒 0／未就緒 2），不產製 context、正式報告或寄信；即使同時指定 `--skip-data-ready-wait` 也不能跳過檢查。直接資料庫備援的連線／查詢限制 45 秒，關閉連線另限 5 秒。

全市場日 K 同步遇到 CalendarUnavailable 時暫停下載並每最多 5 分鐘重新確認，日曆恢復後才繼續同一個有效盤後時窗。不假設未知日期開市，不降低覆蓋率門檻。

排程維持平日19:30、本機專案、原模型與收件人設定。使用專案 `venv/Scripts/python.exe`，先產製 context-only，再由 Codex 閱讀固定快照撰寫分析，最後以 `--require-snapshot` 寄送。主／備援腳本依共用官方股票年度日曆判斷；收到 skipped_market_closed 時應結束該次流程，不沿用舊 context 或繼續寄送。未知年份或無效日曆應停止並回報，不能自行假設平日開市。目前內附 2026 年；臨時休市仍須核對官方公告並更新覆寫檔，維護方式見 docs/trading-calendar-release-2026-10-12.md。

分析第一行必須為 `<!-- snapshot_id: 快照中的完整ID -->`。數值唯一來源為 JSON；優先讀取 decision_feedback、observation_plans、signal_backtest_summary。decision_feedback 提供盤中條件事件、近五次市場快照與股票廣度對照；觸發不是成交。保留 1／3／5／10 日實際價格訊號驗證，不把未成熟算失敗，不推算未提供的持倉或觸發價，不宣稱新策略已證實獲利。每日報告僅分析股票、ETF、基金、REIT 與現貨大盤；不加入期貨、選擇權、夜盤、任何模擬交易帳戶或 Bot、模擬持倉、模擬損益與勝率、計畫模擬成交績效、共用資金預算試算。這些研究資料只留在系統介面及研究紀錄；不得讀取舊 plan_evaluations 或其他研究檔案補進報告。其餘原有完整章節與風險提醒保留。

產製階段會固定預覽，記錄 `log/report_snapshot_DATE.json`；正式階段驗證 context、preview 的 SHA-256 與 AI 的 snapshot_id，任何不符應重做整個快照與分析。`log/report_deliveries` 保存寄送狀態，只含雜湊與日期，不保存收件人。相同日期、內容與收件人集合不得重寄；pending_or_unknown 不能因逾時而自動解鎖，須先核對 SMTP 紀錄。確定尚未送出的失敗可人工留存舊紀錄後處理，不得自動刪除紀錄。

`auto` 與 `backend` 寄送失敗均停止，避免 API 已成功寄出但回應逾時後再次 SMTP 寄送。SMTP DATA 開始後的錯誤及部分收件人拒收視為結果未明，不自動重試。context-only 及 dry-run 不寄信；測試不接觸真實收件人。

報告腳本於每次執行載入新版程式，本次報告範圍調整無須重啟後端。排程不應自行停止既有 Bot。

排程機制參考：[OpenAI 官方排程文件](https://learn.chatgpt.com/docs/automations?surface=app)。本文件記錄本專案的流程規則，實際排程設定透過 Codex automation 工具更新。

盤中量能與廣度：`decision_feedback.intraday` 的 `same_time_volume` 和 `watchlist_breadth` 為已保存快照。量比僅在至少三天完整同來源同時段資料時提供；廣度只代表本輪追蹤股票名單，不能稱全市場廣度。應引用樣本數、資料時間與缺資料原因；沒有數值或未計算不能寫成零、平盤或低勝率，也不可把新觀察指標宣稱為已驗證策略優勢。

`market_breadth` 是股票名冊樣本的兩市與產業廣度；涵蓋率以資料庫名冊為分母，不宣稱官方全市場完整率。`breadth_history` 僅使用前五份日期吻合的歷史快照；對照時一併看截止時間、有效檔數及名冊分母，不把樣本變動直接判為市場轉強。
## 指定日期的資料就緒條件（2026-10-15 更新）

報告腳本的本機 API 預設為 `http://127.0.0.1:8001`，避免 Windows 的 localhost 優先嘗試未監聽的 IPv6 位址而讓每次呼叫延遲；仍可透過 `QV_API_BASE` 或 `--base` 明確覆寫。

報告讀取 K 線一律指定 `auto_sync=false`，只使用已入庫價格；缺少歷史驗證期間時保留未驗證，不在報告產製中觸發歷史回補。圖表與既有 API 的預設補資料行為保持相容。

產生 context 前必須執行 `--wait-for-data-ready --min-stock-kline-ready-pct 99`，以報告日期的有效富邦普通股日 K 覆蓋率及當日 TWSE／TPEX 官方籌碼來源判定。歷史回補佇列、ETF 補檔與「曾經有日 K」不等於當日日報是否就緒。

僅有同日期收盤快照明確記載零成交量、零成交金額且沒有 OHLC，並通過來源完整性檢查的標的，才另列「核實無成交」並從應有日 K 分母排除。原始覆蓋率仍保留，報告同時列出有效日 K、核實無成交與待查缺漏數。不補造 K 線；所有缺當日有效 K 線的普通股均排除於新候選。不能以盤中零成交、隔日快照或空回應代替此證據。

第一步命令退出碼不是 0，或 `log/report_readiness_YYYY-MM-DD.json` 的 `ready` 不是 true 時，立即停止 AI 分析及正式寄送，回報該檔的缺漏原因；不得沿用同日期舊 context／preview 繼續寄送，也不得降低門檻。休市結果仍依下文規則跳過。逾時回傳退出碼 2，保留檢查紀錄，沒有生成新的正式報告。資料補齊後需重新執行第一步產生全新快照；最後寄送的 `--skip-data-ready-wait` 僅用於第一步已就緒且通過快照核對的同一份資料。

# 分鐘資料與盤後研究實作紀錄

依 MD-REQ-20261027、AR-REQ-20261027 分階段實作。需求以兩份規格為準，本頁只記實際交付；未完成階段不得視為可用。

| 階段 | 狀態 | 驗證 |
|---|---|---|
| MD0 | 基線查核完成；來源時間標記與商品能力仍待逐項證據 | 原分鐘/下載生命週期/診斷測試20 passed |
| MD1 | 程式與隔離測試完成，未部署 | 33 passed；當日/歷史分流、完成棒、錯誤去識別 |
| MD2 | 儲存契約與隔離測試完成；正式遷移/容量/接線待後續階段 | 25 passed；新增5表，不改原schema checksum |
| MD3 | 收集接線/持久佇列與隔離測試完成，來源契約/正式環境驗收待MD5 | 46 passed |
| MD4 | 品質API與健康面板完成基本測試；完整生產驗收待MD5 | backend 15 passed；frontend 344 passed/1 skipped；build通過 |
| MD5 | 待正式驗收 | 尚未驗收 |
| AR0 | clock/registry與原版基線已凍結 | 7 passed |
| AR1 | 盤後模式/時間軸與來源clock完成基本測試 | backend 15 passed；熱力圖8 passed；build通過 |
| AR2 | 盤後摘要/多日標籤與商品分組基礎完成 | backend22、熱力圖8 passed；build通過 |
| AR3–AR6 | 待實作 | 尚未驗收 |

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

## MD2

- additive migration 20261027_0001新增5表：分鐘證據、持久工作、母體、品質、資料集；原始schema checksum不變。
- 新證據保存原量、明確單位、來源契約、行情/取得/耐久保存時間；未知契約不進入合格研究。
- 行情證據與missing-only相容投影同交易，commit後才發布available_at；重複寫入不覆寫首次發布時間，存檔失敗不發布。
- 來源修正保留版本且隔離衝突；已完成棒與provisional版本分開。as_observed拒絕未來取得或legacy_unknown資料，重建模式有明確標示。
- 隔離測試：分鐘證據、migrations、transaction、repair routing與原分鐘測試共25 passed。原遷移測試固定版本/表數已加入新migration；未刪除checksum保護。
- 正式資料庫尚未遷移；writer/queue於MD3接線，不把基礎模組存在當成收集已啟用。

## MD3

- 加入DB lease佇列、120秒lease/30秒heartbeat、冪等單日工作、取消與安全錯誤、10/30/60分鐘有界重試。逾期但未知的請求blocked，不直接重派。
- 原後端內新增stock-minute-archive工作；盤後16:35凍結母體後排隊，盤中不派送背景請求；P3受17:00–08:30與每日300次保守計數限制。
- 共用原來源pool與1倍速guard，未知來源契約阻擋背景下載，未清除429證據；來源契約存於`.runtime/stock-minute-contracts.json`，支持逐ticker或market:instrument_type。
- 新即時/歷史取得接入證據writer；尚未驗證契約時仍保留legacy路徑但研究quality為unknown；經驗證的證據採missing-only投影，不以新的來源版本覆寫原棒。
- 新品質核心按分鐘解釋缺口並聚合；部分資料不是完整，成功返回稀疏資料會重試後保留partial。
- 儲存限制同時量測新表data/index與分鐘檔案大小，保留20GiB/2GiB保護。
- 46項隔離回歸通過（分鐘佇列/品質/證據、scheduler、fetcher、routing、history及migration）。沒有正式請求、來源能力認證或正式DB遷移；完整日驗收pending。

## MD4

- 新增coverage/jobs/cancel/bars/backfills/datasets API；GET不抓行情，回補預設dry-run，實際工作202排隊。查詢最多5交易日/10,000來源revision；超限要求縮小範圍，不靜默截斷。
- 母體內未收集標的列unknown；無母體不是0機會。5/15分聚合缺棒仍partial，不補造OHLC。
- 機會面板增加「分鐘資料健康與回補」：日期、市場/品質篩選、分頁、缺漏提示與回補預覽。來源錯誤不呈現成完整率0。
- 基本隔離API/品質/佇列/證據15 passed；全前端344 passed、1既有skip，正式建置通過。新增API與UI未代替正式MySQL整合、來源契約與效能門檻驗收。
- dataset建立目前為單檔最多5交易日的有界manifest；大型研究需組合多個manifest，不在GET擴大掃描。

## AR0

- 凍結S0原版程式hash、RULES與S1–S3初始參數，保存`stock-research-baseline-2026-10-27.json`。
- clock明確區分最近完成交易日、當時已知、事後重建；legacy或晚於cutoff取得不能進as_observed。
- 新策略前瞻起點仍為pending_deployment；既有flow 2026-11-16留出日未改。
- 新clock/registry及原opportunity研究共7 passed。

## AR1

- 增加歷史交易日、時間軸及review API；歷史視圖用選定clock判斷180秒有效性，不關閉即時保護。
- 新封存先耐久寫入再發布available_at，原分鐘封存不覆寫；舊檔只在事後重建模式呈現。
- 兩個熱力圖共享模式/日期/時間；盤後不呼叫即時力道或當日snapshot冒充歷史，缺資料有明確說明。
- 後端15項、熱力圖8項測試及正式建置通過；測試包含歷史熱度不因牆上時間過期、review不請求即時串流。
- 全日/多日摘要、計畫抽屜與圖形視覺驗收仍屬後續階段，不把本階段當完整AR交付。

## AR2

- 盤後新增全天事件、族群集中、多日比較頁籤；資料基礎與cutoff沿用共享時間軸。
- 新異常事件記錄available_at，舊事件只允許重建。追蹤資料不足標followup_unknown，不視為熱度消失。
- 近3/5交易日同時段比較，新出現/連續活躍/增強/消退/放量滯漲皆有版本與原始樣本；缺日保留未知。
- 新compact archive額外保存各商品sector，舊stock-only資料不冒充ETF/基金/REIT；非股票尚無既有持續異常事件時顯示缺事件紀錄。
- 22項後端測試、8項熱力圖測試與build通過；視覺/效能與完整自然交易日仍待AR6。

## AR3

- 新增SQLite WAL計畫修訂／凍結／事件保存與API，expected_revision防止覆寫；草稿由伺服器本機日K、分鐘manifest與封存推導，不接受前端自行填入已驗證指標。
- 凍結後保留原available_at，取消不刪歷史；晚加入計畫不追認先前訊號。S0–S3只觀察，不觸發bot或下單。
- 新規則沿用原20檔公平佇列與分鐘下載，沒有另開下載器；事件另存stock_observation_plans/signals_日期.json。
- 觀察卡支援建立、凍結、修訂、停止與歷史；分鐘健康頁可保存固定資料集供計畫引用。
- 日K單位、股務調整、基準來源與相同族群母體缺證據時保留草稿且禁止凍結。現場契約尚未認證，不將這些限制隱藏成「沒有機會」。
- 基本後端27 passed、前端4 passed、build通過；後續AR6需整合測試、自然事件與視覺驗收。

## AR4

- 新增獨立SQLite研究佇列、固定規則／dataset／計畫／cost／Git hash登錄、冪等、取消、逐計畫checkpoint、單CPU executor及30分鐘總時限；不讀寫模擬交易帳本。
- 下一根可用分鐘開價、成本分列、1.5/2倍可變摩擦、跳空/雙觸價/限價/流動性/持有缺口均保守處理。股票成本版本由本機`.runtime/stock-research-costs.json`證據配置讀入，不套用期貨費率或未核對稅率。
- 加入120/20/20日期切分、邊界10日purge、Wilson、按日bootstrap、100筆/60日門檻與固定100萬元/最多5檔組合；未解持倉使完整資產曲線比較不可用。
- UI可排入與取消研究、讀進度、成本敏感性、樣本外結果與結構化輸出；GET不啟動工作。完整研究需資料日數、同母體基準及真實凍結觸發；缺成本或來源交易限制證據時拒絕推造交易。
- 當前29項後端與3項前端通過、build通過；市場環境分類證據尚缺時明列unavailable，正式研究成熟度與效能仍待AR6。

## AR5

- 以`afterhours_research_context_v1`保存日報與UI共用、不可覆寫的SQLite證據版本；日K/分鐘/快照品質分開，股票/ETF/ETN/基金/REIT分開。
- 日報加入固定條件／前次計畫／1、3、5、10日價格觀察，既有章節與寄送冪等保留。來源不足降級，回補不觸發寄信。
- 新context使用白名單，排除期貨、bot、損益與執行勝率。新AI契約採更嚴格的「選取已有evidence_id、由模板呈現原事實」，無證據自由文字整段回退；預覽與正式組裝使用相同驗證。
- UI可讀同日報告的固定hash與實際cutoff，明示與上方盤中回放clock不同，不重算舊信件。
- 報告/context/正式組裝隔離測試53 passed；新增UI2 passed與build通過。未呼叫真實AI或SMTP，尚需AR6完整fixture與效能驗收。

## MD5 / AR6：整合補強（部署前）

- 配額使用新增 migration 20261027_0002 的每日共享 row lock；隔離 MySQL 併行測試實際發現 INSERT IGNORE 升級鎖死結，改為直接取得 exclusive lock 後通過。299 次後兩個 worker 僅一個取得工作。
- 新增內容雜湊 gzip 封存及 SQLite 索引、冷／熱合併有界讀取；原始證據不自動刪除。研究 SQLite 線上備份包含已提交 WAL，還原演練在獨立暫存目錄。MySQL 備份範圍加入新表。
- 停牌／下市／收盤核實無成交接入品質分母；與有效交易矛盾時保留衝突。未知來源契約不能當作完整，但已核實不適用時不必多發下載。
- 新增獨立開關、健康與容量／工作／安全重排 UI；未知請求歸屬仍禁止重派。過期計畫釋放名額並保留事件；連續三根後續完成棒才標 confirmed_uptrend；基準市場環境按規格固定分層。
- 回放時間軸共用請求且最多保留5個日期／基礎索引，多日比較分頁、熱但未漲、事件詳情及帶入計畫；快速切換及卸載仍有版本防護。
- 有限來源認證入口每次僅對一標的一日取1m與5m兩次，使用原shared pool，以至少3組完整聚合且排除另一時間標記解釋；不升速、不新增登入、不將猜測寫成驗證。尚未在正式端點執行。
- 全後端回歸1248 passed（39.71s）、全前端350 passed／1既有skip（9.20s）、build通過；新增備份與分鐘補強合併28 passed（0.37s）。
- `scripts/audit_minute_isolated_db.py` 實際獨立MySQL驗證schema重跑、transaction rollback、耐久時間不覆寫、gzip還原hash、併行配額與安全resume。265根匿名fixture raw236587 bytes、gzip28032 bytes，棒查詢25次p95=12.32ms。此數字不是全母體容量或完整API效能結論。
- Playwright三種寬度390／1024／1440，歷史日→採樣缺口→事件→草稿→凍結3 passed（5.7s）；使用獨立fixture服務與合成API，不接正式券商／SMTP。
- 正式遷移、受控重啟、來源認證、容量設定、完整自然交易日及策略樣本成熟仍待後續發布驗收。

## 發布前最後整合：來源證據、分類與查詢

- 修正 `days=3/5` HTTP query 422，加入實際 GET 參數測試。大型歷史 frame 最多快取5份，以檔案 identity/mtime/size 更新；時間與知識截止每次重新檢查，JSON 編碼移到 thread。當時已知模式使用已發布時間軸索引，未完成索引的孤立檔案不冒充已發布。
- 商品分類優先採正式 securityType；名稱含「基金」的普通股與 REIT 題材 ETF 不再誤分類。新分類版本另記錄，跨分類版本的多日推論保留未知，舊封存不改寫。
- 原共用限速 pool 加入白名單的除權息、資本變動、單日 ticker 交易限制。盤後每天最多一輪股務來源；盤中每個已准入股票每天一次交易限制，仍共用 1 倍、至少 1.1 秒間隔，無新增登入。失敗不當成「沒有股務事件」。來源支援與現場回傳仍須發布後核實。
- 新研究預設使用有日期／來源的保守普通股成本版本；一般賣出稅率、標準手續費，不套個人折扣或當沖優惠，價差與滑價明列為假設。過期或不適用商品拒絕使用。
- S1 區分5個可比較交易日與持續異常事件，不要求5日全部異常；新草稿不取代已凍結計畫。報告每份計畫只呈現截止時的一版並揭露最近200份範圍。
- 全後端 `venv/Scripts/python.exe -X utf8 -m pytest backend/tests -q`：**1257 passed / 37.05s**。初次全測試揭露 Windows 同時間／同大小檔案快取失效，加入 atomic replacement identity 後再全測試通過。
- 前端 `npm test -- --run`：**350 passed、1既有skip / 9.09s**；`npm run build`：**通過 / 4.70s**。Playwright `npx playwright test e2e/afterhours-research.spec.js`：**3 passed / 5.5s**，390/1024/1440 px，截圖位於 frontend/test-results。完整凍結→次日觸發→預覽→成熟度 fixture 已補後端整合測試；注入價格驗證資料只驗證顯示，不冒充正式報酬。
- 正式已套用兩個 additive migration，日K固定20筆樣本 hash 不變；四個股票/ETF市場類別時間契約核實。盤後收集目前仍暫停，待最終部署及備份驗證後啟用。線上 MySQL 備份的還原列數核對曾因 sync_log 持續增加失敗，下一步將在受控停止期間重新備份，不能把失敗寫為通過。

## MD5/AR6：正式日稽核與還原驗證

- 新增 `scripts/audit_minute_rollout.py`，僅讀既有localhost服務，按市場/商品列品質；未知標的保留預期265分鐘，休市/資料未齊不判通過；ready非degraded、25項排程與錯誤計數納入驗收。未啟動新自動化。
- 日報將生命週期、訊號狀態、資料品質分欄，明示最近200份計畫限制。前次突破失敗不再只顯示通用「取消」字樣。
- 稽核CLI、context/報告/禁止模擬資訊及AI回歸合併：`pytest backend/tests/test_minute_rollout_audit.py backend/tests/test_afterhours_context.py backend/tests/test_daily_report_pipeline.py backend/tests/test_report_no_simulation.py backend/tests/test_daily_report_ai_analysis.py -q` → **49 passed / 0.53s**。
- 正式備份全程停止寫入後，既有MySQL還原演練通過且自動清理該次隔離DB。先前兩次驗證失敗原因分別為線上sync_log列數變動、恢復服務後資產帳本checksum變動；既有工具拿還原結果與當下正式帳本比較，因此本次讓備份/核對全程停寫。失敗紀錄保留，不覆寫。
- 新SQLite/研究證據備份5個現存來源證據檔hash及獨立目錄還原通過；WAL/冷封存資料庫還原另有隔離fixture與真MySQL測試，不假稱目前空研究庫已有自然資料。
- 本機歷史frame解析+JSON編碼10次：舊日當時已知模式冷2.01ms/暖max1.47ms（正確缺資料）；重建模式冷102.62ms/暖max38.47ms，回應6,473,649bytes。完整HTTP端點效能仍以下列部署實測為準。

## 正式母體序列化修正

- 啟用正式收集後，MySQL日期物件使凍結母體的JSON hash失敗，當日工作尚未排入；因此未宣稱正式收集成功。
- 在母體hash前將DB DATE/DATETIME統一轉為JSON型別，保持持久化與工作引用完全相同；不放寬分鐘原始數據驗證。增加真實日期型別、hash關聯與重跑冪等測試。
- `pytest backend/tests/test_minute_ingestion.py backend/tests/test_minute_evidence.py backend/tests/test_minute_rollout.py backend/tests/test_stock_minutes_api.py backend/tests/test_scheduler.py -q` → **28 passed / 3.70s**；通過後提交，再依原supervisor重啟驗收。

## 正式大母體查詢修正

- 日期修正後已排入2341檔工作並保存正式行情/股務證據；正式稽核進一步發現大JSON母體隨ORDER BY進入MySQL sort buffer導致1038。改為先排record_id，再依不可變id載入原payload；品質ROW_NUMBER同樣只排列key，沒有調大正式DB設定或刪資料。
- 擴充真MySQL隔離驗收為v2：1,024,970bytes母體可讀、最新品質選擇正確並排除分鐘明細、原transaction/冷還原/併行配額全通過；265棒25次p95=20.35ms。
- API/證據/rollout/唯讀稽核回歸 **17 passed / 0.28s**。修正前最新全後端為 **1260 passed / 38.05s**；SQL修正另以真DB重現後驗證，避免只靠小型mock。

## 最終交付與界線

- SQL修正後完整 `pytest backend/tests -q`：**1260 passed / 36.54s**。無新前端更動，前述350 passed/1skip、build與三寬度Playwright結果仍適用。
- 正式來源、容量、備份、啟動、查詢、品質與隊列證據已整理於 `minute-afterhours-release-2026-10-27.md`，包含所有失敗與修正，不以最終pass抹去過程。
- 程式已部署、分鐘收集啟用、共用限速未變；正式全日品質partial，佇列自然收集中。首次完整盤中運作日最早2026-10-28，策略樣本尚未成熟。ETN/REIT無足夠來源認證樣本，保持隔離；不以股票/ETF契約代替。
- 沒有新增或恢復已暫停的Codex排程、手動寄信、下單或呼叫真實AI做驗收。現有應用日報與其他既有排程維持原本運作。

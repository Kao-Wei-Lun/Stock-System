# 股票分鐘資料收集、回補與研究品質需求規格書

- 文件代號：MD-REQ-20261027；版本：1.0；日期：2026-10-27。
- 狀態：待實作規格；本文件不代表功能已完成、資料完整或已通過正式驗收。
- 適用專案：Stock-System；時區：Asia/Taipei。
- 配套文件：[盤後研究、機會追蹤與策略驗證規格](afterhours-opportunity-research-requirements-2026-10-27.md)。
- 實作順序：先完成本文件 MD0–MD4 的資料契約，再完成配套規格依賴分鐘資料的功能。歷史熱度瀏覽可在契約固定後先開發。

## 1. 目標與範圍

建立可持續保存、可追溯取得時間、可區分缺漏與無成交的台股 1 分 K 資料層。讓盤後回放、分鐘條件確認及離線策略評估使用相同的資料與品質規則。

必須達成：

1. 保留現有日 K、分鐘資料、API、排程與報告相容性，不重寫整套系統。
2. 修復既有分鐘回補的日期路由與錯誤分類，再加入持久化佇列、盤後增量收集及覆蓋率稽核。
3. 不把「API 回應成功」「有幾筆 K 線」當成完整資料；完整性以逐標的、逐交易日、逐研究區間計算。
4. 分開回答「事後知道的行情」與「當時系統已經知道的行情」。
5. 新資料自啟用日起保存；舊資料僅在來源確實提供時回補，不製造 K 線，不重新改寫歷史訊號。

第一版母體：當日有效上市／上櫃普通股、ETF、ETN、基金、REIT；商品類型分開。指數只作基準，不與股票成交量混算。興櫃、權證、零股、鉅額、盤後定價及期貨不在本版完整性承諾內；來源不支援的商品明列 unsupported。

不包含：真實下單、模擬交易帳本、券商多 Key 試壓或升速、全市場歷史立即重抓、重新啟用已暫停的 Codex 追蹤排程。

## 2. 已確認現況與待修缺口

| 現有模組 | 已有能力 | 本次責任 |
|---|---|---|
| `backend/repositories/market_data.py`、`backend/models/schema.py` | `ohlcv` 已按 ticker/date/interval 儲存 | 保留相容讀取；新增版本證據與品質資訊 |
| `backend/fubon_data_fetcher.py` | 盤中分鐘接口及歷史接口；寫入 DB | 明確路由、單位、完成棒與來源契約 |
| `backend/opportunity_service.py` | 每輪約 20 檔重點收集及歷史回補 | 保留低延遲追蹤；把大量盤後工作移交持久化佇列 |
| `backend/stock_minute_history.py` | 有限區間、missing-only 回補 | 修正當日請求與已完成日期限制；細分錯誤 |
| `backend/stock_bar_time.py`、`backend/minute_quality.py` | 時間正規化、衝突與缺棒判斷 | 延伸已知／未知時間、交易時段、無成交證據 |
| `backend/scheduler.py` | `opportunity-minutes`、`stock-minute-backfill` | 沿用排程框架與單一監管後端，不新增第二個後端 |
| `backend/capital_flow.py`、`backend/flow_storage.py` | 市場快照封存、容量保護 | 快照不得冒充 OHLCV；提供獨立容量與品質摘要 |

2026-10-27 唯讀查核：台股 `.TW/.TWO` 的 1 分 K，10/20 有 220 檔／25,184 筆，10/21 有 150 檔／17,786 筆，10/22 有 210 檔／23,204 筆，10/27 有 218 檔／24,350 筆。數字包含 ETF 等商品，僅為當時 DB 存量，不是完整率、普通股數或持續更新承諾。

已發現的確定程式路徑：受損標的回補可傳入今天，但歷史回補拒絕 `end >= today`。今日紀錄另有多筆 ValueError；不得未經逐項診斷就認定全部同因。實作先增加安全的 reason_code，再修復日期路由。

日報舊欄位 `daily_bars_1m` 代表「近一個月日 K」，不是 1 分 K。保留相容欄位及說明；新增功能一律用明確 `interval`，不得誤接。

## 3. 來源契約與能力核對（MD-SOURCE）

富邦官方歷史 Candles 文件列出分鐘週期、分 K 起始日 2023-05-23、每交易日盤後 16:30 前更新，以及不同商品的成交量單位。這些是文件描述，並非本機帳號每個商品及日期均可取得的保證。[官方文件](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/)（核對日：2026-10-27）。

正式收集前建立版本化 provider capability manifest：SDK 版本、接口、商品類型、可用 timeframe、時間戳為棒起點或終點、時段定義、單位、查詢區間與分頁／筆數限制、來源文件日期、去識別驗證結果。不輸出登入憑證、Key、帳號姓名或身分資料。

- 歷史接口：初始每批最多 5 個交易日；保留現有每次至多 32 個日曆日的較保守上限。發現截斷則縮小至單日，不能因 HTTP 200 就標成功。
- 當日盤中接口：不得把 `period='5d'` 視為確實返回 5 天；依接口實際返回範圍記錄。
- 上市／上櫃整股分鐘 volume 的來源單位與日 K 不同；新證據必須保留 raw_volume、volume_unit、normalization_version。需股數時透過明確轉換產生 volume_shares，不覆寫舊 `ohlcv.volume` 語意。
- 指數的 volume 不按股票張數轉換；ETF/ETN/基金/REIT 的單位由商品能力表確認，未知即阻擋依賴量的研究。
- 不以 `close * volume` 假造精確成交金額。來源未提供分鐘金額時標示 unavailable，熱度沿用快照差額來源；兩者不可混為相同量測。
- VWAP 所需金額／股數或累積均價含義未確認前，不宣稱精確 VWAP。
- 時區或棒標籤不明、交易範圍或股務事件價格基準不明，皆不得進入可成交研究資料集。

能力探測只用既有權限與共用限速下的有限代表樣本（不同市場及商品），不登入新帳號，不壓測。遇不支援即記錄並跳過該範圍，不阻塞其他商品。

## 4. 交易日、母體與時間規則（MD-TIME）

### 4.1 當日有效母體

每天保存一份不可變的 universe manifest，包含 `universe_id/date/version/generated_at/available_at/source_hash` 及逐商品的 ticker、market、instrument_type、上市／下市生效日期、交易狀態及其證據時間。來源更正另建版本。

- 優先沿用既有交易日曆與交易狀態模組。停牌／下市只能依有效證據移出適用區間的應收分母，不能因抓不到資料就排除。
- 新上市自生效日納入；盤中恢復交易按區間處理。
- 母體狀態未知者另外列數量，總體涵蓋不能藉由排除未知狀態變高。
- 歷史研究不得用今天仍上市的名單取代當年的母體；舊日沒有可靠名冊時標示 `universe_unverified`，僅允許已知樣本研究。

### 4.2 棒與區間

- API 輸出採帶時區 ISO 8601；內部以 UTC 或明確台北時間處理。相容 `ohlcv.date` 仍由既有 canonical 規則管理。
- 標準棒區間採 `[bar_start, bar_end)`；來源若以終點標記，僅在能力契約確認後轉換。尚未結束的棒保留 provisional，不進入確認與回測。
- 每個交易日由版本化 session profile 定義開盤、連續交易、集合競價、收盤事件。第一版一般連續研究區間為 09:00–13:25；開盤區間策略另須完整 09:00–09:15。
- 既有市場快照驗收仍是 09:15–13:25，排除暖機及收盤集合競價。它與分鐘 OHLCV 完整性是兩個指標，不互相替代。
- 13:25–13:30 不硬要求連續成交棒；13:30 收盤事件依來源契約另列。不可硬編「每檔每天 270／271 筆才完整」。
- 假日不得建立當日正常交易缺漏；交易日曆未知標 `calendar_unavailable`，不得自行認定開市或休市。

### 4.3 三種時間

每筆新證據保存 `event_time/bar_end`（行情時間）、`received_at`（取得時間）、`persisted_at`（耐久保存時間）。本系統可用時間 `available_at = max(bar_end, received_at, persisted_at)`。

舊資料只有 created_at/updated_at 時，不把它們當成已證明的首次可用時間；設 `availability_status='legacy_unknown'`。可在「事後重建」模式使用，但不能冒充當時已知資料。

## 5. 收集與回補行為（MD-COLLECT）

### 5.1 優先序與排程

| 優先級 | 工作 | 規則 |
|---|---|---|
| P0 | 既有盤中重點觀察、必要日報資料 | 不被盤後大批回補堵住 |
| P1 | 最近完成交易日的母體分鐘歸檔 | 先清單後執行；所有商品輪替，不能只抓贏家 |
| P2 | 近期已知缺漏、未完成工作 | 依日期與等待時間公平排程 |
| P3 | 舊歷史回補 | 分批、可暫停、可續跑；背景低優先級 |

- 沿用共用 request coordinator／quota monitor，維持目前至少 1.1 秒間隔及 factor=1；以既有更嚴格限制為準。不同接口是否共用額度未確認時，採保守共用限制。
- 多 Key 只沿用既有分攤，不宣稱獨立額度；不得清除 `aggregate_limit_observed` 或自動升速。
- 收集排程執行在現有 supervisor 後端；任務需 DB lease，避免多 worker、重啟或手動呼叫造成重複請求。
- P3 每日預設最多 300 個來源請求，預設可工作 17:00–翌日 08:30；P1/P2 不受此 300 次上限，但受全域速率及 08:30 停止派送邊界限制。未完成留在佇列並告警，不偷偷略過。
- 背景請求之間檢查 P0；已送出的來源請求不假裝可立即取消。沿用現有 thread 完成前仍持有額度保護的修復。
- 無法證明即時請求不受影響前，P1–P3 在 08:30–13:35 不派送；P0 仍按既有盤中排程。

### 5.2 當日與歷史路由

1. 盤中至 16:35 前：今天的缺口只能使用當日接口嘗試修復，標示 intraday/provisional；跨日請求拆成歷史部分與當日部分。
2. 每交易日 16:35 建立當日 P1 清單；此為本系統保守啟動時間，不是來源完成證明。
3. 16:35 後允許今天經受控 finalization 路徑取得歷史資料；必須通過日期、完整性、來源完成證據檢查才標 final。原 `end >= today` 禁制改成 context 驗證，不能直接刪掉防護。
4. 返回舊日、空陣列、未更新或缺少尾段：標 `source_not_final` 或具體缺漏，預設 10、30、60 分鐘後重試，當日同工作最多 3 次重試。隔日依清單續接，不無限循環。
5. 來源沒有明確 final 標記時，以完成時段、有效棒／已證實無成交覆蓋及可核對日摘要共同驗收；資料不全不得僅憑兩次結果相同當成 final。
6. 日報等待時間不得因本功能變成無限；達既有 deadline 後依原政策處理，新增研究段落標示部分／待補，不能偽稱全市場研究完成。

### 5.3 工作生命週期與冪等

`queued → running → succeeded | partial | retry_wait | blocked | failed`；另有 `cancel_requested → cancelled`。partial 不是 succeeded；實際取得完整性後再終結。由明確重新排程建立 retry attempt，保留原紀錄。

`job_key = hash(provider, market, ticker, interval, requested_start, requested_end, purpose, contract_version)`。重複排程回傳既有工作；歷史資料相同不重寫事件。來源修正需要新 observation revision，不能直接覆蓋研究證據。

Lease 預設 120 秒，每 30 秒 heartbeat；只有能確認舊執行者與底層請求已結束，才可回收派送。失聯但底層狀態不明時 blocked，避免逾時後雙重下載。維護重啟採可重入工作；程序中斷後從已提交 checkpoint 恢復。

### 5.4 錯誤分類

| reason_code | 處理 |
|---|---|
| invalid_request_range / unsupported_interval | 修正設定／路由後才能重排，不自動重試 |
| unsupported_instrument / before_source_start | 顯示範圍限制；不算已完成 |
| non_trading_date / verified_suspension | 有日曆／狀態證據時標不適用 |
| not_found_unknown / empty_unverified | 404 或空資料但原因未證實；不可推成停牌或無成交 |
| source_not_final / truncated_response | bounded retry、縮短日期範圍、保留缺漏 |
| invalid_timestamp / invalid_ohlcv / unit_unknown / conflicting_revision | 隔離；禁止研究使用 |
| rate_limited / auth_unavailable | 沿用全域保護；429 停止背景派送並尊重既有退避／Retry-After；不換 Key 規避 |
| connection_failed / provider_timeout | 有界重試；保留仍在執行中的 request lease |
| storage_failed / capacity_reached | 停止新增該工作，保留舊證據、通知需要處理 |

錯誤摘要只輸出匿名來源編號、HTTP 狀態、safe reason、時間及重試數；原始錯誤本文須去除憑證，不能存登入回應。

## 6. 資料模型與遷移（MD-SCHEMA）

下列是新增模型的最低欄位契約；可延用既有同義表，但不得遺漏語意。透過既有 versioned migration 加表與索引，不在一般 GET 執行 DDL。

| 模型 | 最低欄位／索引 |
|---|---|
| `minute_universe_manifests` | id、trade_date、version、available_at、source_hash、members/evidence_ref；unique(date,version) |
| `minute_ingestion_jobs` | job_key、purpose、ticker、market、interval、range、state、priority、attempts、next_retry_at、lease_owner/expires_at、checkpoint、reason_code、counts、created/updated_at；unique(job_key)、index(state,next_retry_at,priority) |
| `minute_bar_observations` | id、ticker、market、instrument_type、bar_start/end、source、source_contract_version、raw OHLCV/unit、normalized_volume、price_basis、received/persisted/available_at、finality、revision_hash、raw_ref；unique(source,ticker,bar_start,revision_hash)、index(ticker,bar_start,available_at) |
| `minute_quality_daily` | ticker、trade_date、universe_id、session_version、dataset_revision、range、counts、gap_ranges/evidence_ref、status、reason_codes、checked_at；unique(ticker,date,range,dataset_revision) |
| `minute_dataset_manifests` | dataset_id、mode、cutoff、created_at、universe/version、observation selection/hash、quality/version、source contracts、corporate_action_evidence、storage_refs；內容不可變 |

- 行情觀測證據 append-only；raw response 以內容 hash 去重，壓縮封存至設定的研究資料目錄。禁止將原始行情或憑證加入 Git。
- 原 `ohlcv` 留作相容投影，新研究透過 dataset manifest 讀取確定版本。證據寫入與投影更新應同交易提交；檔案需先暫存、驗證 hash、atomic rename，再提交可讀索引，失敗可清理孤立暫存檔。
- 同棒同 hash 冪等；同棒不同價格／來源保留全部 revision 並隔離衝突。來源更正只有經明確規則核對才成為現行投影；既有 dataset 不改。
- 舊資料遷移先 dry-run、備份、樣本驗證。混合 UTC／台北字串先用 stock_bar_time 正規化；衝突不可任選一筆或直接刪除。
- `research_reconstructed` 可使用事後回補資料，必須顯示其觀測限制；`as_observed` 僅使用 available_at<=cutoff 的證據。legacy_unknown 不得混入後者。
- 個資、Key、原始憑證禁止進入 hash manifest 或錯誤檔；保存白名單的行情欄位。

## 7. 品質、涵蓋率與聚合（MD-QUALITY）

逐分鐘狀態：`valid_bar / provisional / verified_no_trade / not_applicable / missing / invalid / conflict / unknown`。

- 無成交必須有明確來源證明，或已驗證的連續觀測區間與可靠累積量不變；兩個不連續快照相等不夠。只存無成交證據，不建立可成交的假 OHLC。
- `applicable_minutes` = 研究區間內可交易分鐘，扣除有證據的不適用區間。
- `resolved_minutes` = valid_bar + verified_no_trade；`coverage_pct = resolved/applicable * 100`。分母為 0 時為 null/not_applicable，不是 100%。
- provisional、missing、invalid、conflict、unknown 不計入 resolved；另列資料狀態未知的標的及分鐘。
- 個股當日 `complete` 需適用區間 100% 可解釋、無未解衝突且 finality 符合用途；`partial` 仍可瀏覽，不得通過完整區間策略門檻。
- 全市場摘要同時顯示應收商品數、已嘗試、完整、部分、未知、不支援、有證據排除數；加列完整商品率與分鐘覆蓋率，不用量加權數字遮住漏收小型股。
- 系統上市驗收運作目標為支援母體完整商品率>=95%、適用分鐘覆蓋率>=99%；這是運作品質門檻，不放寬個別策略所需區間的 100% 條件。未達仍完成軟體交付，但生產資料驗收記 partial/failed，不能宣稱全市場完整。
- 每個策略所需回看／訊號／持有區間逐一查品質；不得用全市場平均率通過單一交易。

5／15 分鐘棒以交易時段起點對齊，不跨午間／集合競價邊界。OHLC 由真實交易棒第一開、最大高、最小低、最後收組成；量在單位一致時相加。區間全部無成交則只有 no_trade 狀態；含無法解釋缺漏則標 partial。來源原生 5／15 分 K 與本地聚合分開標 source，不能悄悄互補。

## 8. API 與操作介面（MD-API）

新增端點（實作時套用既有驗證、錯誤格式與本機授權方式）：

| 方法與路徑 | 輸入／輸出 |
|---|---|
| GET `/api/market-data/minutes/coverage` | date必填；market/type/status/page/page_size；回傳逐檔品質、分母與排除原因；預設100、最多200 |
| GET `/api/market-data/minutes/jobs` | state、date、cursor、limit<=100；不輸出憑證 |
| GET `/api/market-data/minutes/jobs/{id}` | 狀態、進度、請求與來源範圍、safe error、next_retry_at |
| GET `/api/market-data/minutes/bars` | ticker,start,end,interval=1m/5m/15m,mode,cutoff；每次最多5交易日、cursor分頁每頁最多2000棒 |
| POST `/api/market-data/minutes/backfills` | tickers或universe_id、start/end、purpose、dry_run（預設true）；回傳預估請求數、重複工作與缺漏；真正排程回202及job ids |
| POST `/api/market-data/minutes/jobs/{id}/cancel` | 停止後續派送；不假稱底層請求已取消 |
| POST `/api/market-data/minutes/datasets` | 範圍、母體、mode、cutoff；建立版本化manifest，不自動下載行情；長工作回202 |

`bars` 必須同時回傳 mode、data_revision、price_basis、volume_unit、quality、source時刻及available_at。GET 永不觸發抓取、回補或重算大量研究。400/422參數錯、404資源不存在、409重複／保護條件；沒有行情是帶 reason 的空結果，不回500。

新增「分鐘資料健康」面板：今日／歷史品質表、原因篩選、工作進度、資料容量、預估待處理量；容量或錯誤不可只有後端 log。手動回補先顯示 dry-run 摘要再排程，不另外要求每個子請求確認。

## 9. 保存、效能與營運（MD-OPS）

- 1 分 K 證據不隨一般 log 的 14 日輪替刪除。預設最近 90 日為熱資料，其餘可壓縮歸檔，但每個已引用 dataset 必須可讀回。
- 初版不自動刪除研究證據；歸檔、索引、hash、還原抽驗通過才允許移除熱副本。來源資料使用限制於部署前核對，不外部分享原始行情。
- 沿用既有 flow archive 20 GiB／最少2 GiB可用空間的保護，不偷偷放寬。新增分鐘封存設獨立可配置 budget；預設20 GiB，80%提示、100%停止新增；整機可用空間小於2 GiB立即停止寫入。DB容量亦納入監測。
- 容量配置是安全起始值，MD0 必須實測每日筆數、row/index/raw壓縮大小、可用磁碟與90日估算，若不足就先採冷存儲或調整配置，不啟用無法持續的全母體收集。
- 請求數按母體N、每檔日期批次B估算 N*B；最低串行間隔耗時約 N*B*1.1秒，另加來源延遲與重試；不得保證固定完成時刻。
- 基準測試用匿名fixture；品質摘要API warm p95<=1秒、cold<=3秒，分頁棒API p95<=2秒，排程API<=1秒回202。超限需查索引／快取，不能提高行情速率。
- 慢掃描放背景thread/worker，不能阻塞API事件迴圈；每日品質預計算，不能每次打開UI掃全表。
- 重啟後續跑；只使用既有 supervisor。確認程序歸屬、ready非degraded、scheduler健康及新runtime能力欄位；不另開重複後端。

## 10. 測試矩陣與驗收（MD-TEST）

| ID | 情境 | 預期 |
|---|---|---|
| MD-T01 | 跨日缺棒含今天，16:35前／後 | 拆分正確；不再無效歷史請求；未final不可冒充final |
| MD-T02 | 歷史全非交易日、早於來源起點、未知404 | 三種原因不同；未知不當無成交 |
| MD-T03 | 秒／時區／UTC與本地重複 | 正規化與衝突可重現；無靜默刪資料 |
| MD-T04 | 張、股、指數金額、未知商品單位 | 各自正確；未知阻擋；舊volume不變 |
| MD-T05 | 來源回傳截斷、少日期、舊日期、空值 | partial並縮批／退避；不標succeeded |
| MD-T06 | 來源修正與事後回補 | as_observed不見未來revision，舊manifest hash不變 |
| MD-T07 | 無成交、停牌、恢復交易、下市、新上市 | 分母與證據正確；不製造零量可成交棒 |
| MD-T08 | 開盤15分鐘、收盤競價、未完成棒 | 策略需求與一般連續時段分開檢查 |
| MD-T09 | 5／15分聚合、全無成交、缺棒 | 對齊與OHLCV正確，missing不被隱藏 |
| MD-T10 | 重複提交、worker失聯、SDK逾時、429 | 同一工作不雙重執行，保留quota lease與原限速 |
| MD-T11 | DB／磁碟寫失敗、容量不足、斷電重啟 | 保留舊證據、狀態可解釋、可續跑 |
| MD-T12 | GET與dry-run | 無券商請求、無行情修改、無郵件、無下單 |
| MD-T13 | 舊DB遷移／重跑／停用新功能 | 日K/舊API不退化，既有資料列數與hash核對 |
| MD-T14 | 一完整交易日的正式收集 | 逐市場商品品質與排除清單齊全；未通過原因可追蹤 |

測試分三層：純fixture單元測試 → 隔離DB/API整合測試 → 既有正式排程自然產生資料的唯讀驗收。正式驗收不可壓測、寄信或觸發交易。測試前確認測試DB隔離，不能在正式DB執行truncate或fixture寫入。

現有回歸至少涵蓋 `test_stock_minute_history.py`、`test_history_request_lifecycle.py`、`test_history_download_diagnostics.py`、`test_fubon_data_fetcher.py`、`test_opportunity_tracking.py`、`test_scheduler.py`；新增MD-T01–14測試對應。不以測試檔名存在代替通過證據。

## 11. 實作階段與 Git 門檻

| 階段 | 交付 | 完成門檻／預定commit |
|---|---|---|
| MD0 | 既有失敗分類、來源能力與單位契約、容量/索引盤點、fixture | 調查可重現且無敏感資訊；`docs: baseline minute data contracts and audit` |
| MD1 | 當日/歷史路由與錯誤修復 | MD-T01/02/05及原歷史下載回歸通過；`fix: route stock minute repairs by source readiness` |
| MD2 | additive schema、版本證據、相容投影與manifest | MD-T03/04/06/13通過；`feat: persist versioned stock minute evidence` |
| MD3 | 持久化佇列、盤後母體增量、限速/重啟續跑 | MD-T05/10/11/12通過；`feat: schedule resumable stock minute archives` |
| MD4 | 逐檔品質、聚合、唯讀API、健康面板 | MD-T07/08/09與前端測試/建置通過；`feat: expose stock minute coverage and research datasets` |
| MD5 | 容量/效能/遷移還原、正式自然交易日驗收 | MD-T14與全受影響回歸；`docs: record minute data rollout acceptance` |

每階段先測試再commit；記錄實際指令、通過/失敗/skip數、耗時、fixture/dataset版本、風險與尚未驗收部分，證據放 `log/minute-data-acceptance-YYYY-MM-DD/`（不入Git），摘要放docs。功能flag停用新收集可回復舊流程，但不得刪表或證據作為rollback。

不要求等到歷史數年全部補完才交付；需分別列出「程式交付」「正式日資料驗收」「歷史回補進度」。只有符合條件的日期與區間可供配套研究使用。

## 12. 實作時的決策與禁止事項

- 文件中的時間、批次、容量與品質門檻是第一版工程預設，改動須有理由、測試及版本記錄；不能為了讓稽核通過而降低資料需求。
- 來源棒起終點、分鐘單位、歷史截斷和final標記需在MD0落實契約；未確認的商品隔離，不猜測。這是驗證工作，不要求使用者自行回答券商技術細節。
- 不保證所有市場／逐筆完整、不宣稱取得1分鐘快照等於完整1分K、不改寫原觀察結果、不清除原429證據。
- 相依規格任何執行報酬或勝率功能，必須使用可追溯dataset與成本模型，不能直接拿缺漏的legacy ohlcv全表計算。

## 13. 後續實作者的啟動清單

1. 讀本文件、配套規格及AGENTS.md；檢查git status，不覆蓋其他未提交變更。
2. 將既有 `log/minute_backfill` 的安全錯誤統計、runtime版本、日期/單位/容量查核存成MD0證據；不靠重試正式下載重現所有失敗。
3. 新模組建議：`backend/stock_minute_ingestion.py`（路由/佇列）、`backend/stock_minute_dataset.py`（版本/manifest）、`backend/stock_minute_coverage.py`（品質）、`backend/routers/stock_minutes.py`（端點）。同義功能若已存在，優先擴充，避免重複服務。
4. 以現有 `backend/database/migrations.py` 的版本機制登錄schema；先建立fixture與隔離DB測試，再啟用新writer。
5. 每階段驗收記錄採 `{stage, git_revision, commands, results, fixture_ids, runtime_checked, production_data_status, blockers}`。尚未取得完整交易日用 `production_data_status=pending`，不可填passed。
6. 測試命令範例（專案根目錄）：`./venv/Scripts/python.exe -m pytest backend/tests/test_stock_minute_history.py backend/tests/test_history_request_lifecycle.py backend/tests/test_history_download_diagnostics.py -q`；測試新增模組時擴充清單，不以這三個測試代表全部驗收。
7. 發布前以既有 `/api/ready`、`/api/scheduler/health` 確認ready非degraded、工作註冊及實際完成時間；新健康欄位需附分鐘收集/品質版本、最後成功日、pending/failed數及限速狀態。
8. 本次只批准規格文件；之後收到實作指示才開始程式修改、遷移、正式收集與部署。進行實作時依既有授權範圍採分階段測試和Git，不重複要求一般可逆修改的許可。

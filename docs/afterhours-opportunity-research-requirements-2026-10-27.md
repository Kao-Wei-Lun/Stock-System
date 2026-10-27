# 盤後研究、機會追蹤、策略驗證與每日報告需求規格書

- 文件代號：AR-REQ-20261027；版本：1.0；日期：2026-10-27。
- 狀態：待實作規格；所有新策略是待驗證假設，不代表能提高勝率或保證收益。
- 前置文件：[股票分鐘資料規格](stock-minute-data-requirements-2026-10-27.md)，下文以 MD0–MD5 表示其階段。
- 使用者目標：白天發現並確認觀察機會；晚上及假日研究市場變化；保存次日計畫；以可重現證據評估規則。
- 本版不實作真實下單、不使用模擬 bot 帳本，也不重新啟動已暫停的外部追蹤排程。

## 1. 交付範圍與不變約束

本需求包含四個相連模組：

1. 台股成交活躍度熱力圖與 ETF／基金／REIT 成交熱度的盤後模式、時間軸、全日摘要及多日比較。
2. 分開「發現候選」與「確認條件」的機會流程，以及可凍結、可追蹤的次日觀察卡。
3. 預先固定規則、隔離樣本、納入成本與缺漏限制的離線策略研究工作區。
4. 每日盤後 AI 報告整合資料品質、族群變化、次日條件與前次名單驗證。

必須維持：既有日報章節與API相容；繁體中文；股票與ETF/基金/REIT清楚區分；每日JSON訊號；1/3/5/10交易日後續驗證；既有信號分類與分項評分。報告排除期貨、模擬交易持倉、bot交易紀錄與模擬損益。報告不得將候選寫成保證買賣指令。

不以成交額、成交占比或內外盤量推論特定法人淨流入；ETF成交熱度不等同申購贖回。新研究預設 `research_only=true`，不能自動升級為買賣建議。

## 2. 既有實作與本次增量

| 檔案／模組 | 沿用 | 新增或調整 |
|---|---|---|
| `frontend/src/components/workspaces/TaiwanHeatmap.vue` | 股票／其他商品共用畫面、四種顯示模式 | 盤後clock、日期時間控制、空狀態、摘要與個股抽屜 |
| `frontend/src/utils/flowPresentation.js` | 即時180秒／力道10秒、品質呈現 | live/review分開計算；不直接關掉過期保護 |
| `backend/capital_flow.py`、`backend/routers/alerts.py` | 已有帶日期/cutoff快照與daily API | 明確查閱模式、交易日清單、索引、封存重建標記 |
| `backend/flow_baseline.py`、`backend/flow_activity.py` | 同時段基準、持續異常事件 | 歷史availability契約、UI整合、比較與缺漏說明 |
| `backend/flow_daily_review.py` | 時間加權占比、首次/確認/缺採樣等摘要 | 全日事件時間軸與條件化多日比較 |
| `backend/market_discovery.py`、`backend/opportunity_queue.py` | 全市場候選與有限追蹤佇列 | 候選多樣性／公平性呈現、完整輸入證據 |
| `backend/opportunity_tracking.py`、`backend/opportunity_service.py` | 凍結計畫、條件事件 | 版本化計畫、盤後編修、次日狀態與分鐘品質 |
| `backend/opportunity_research.py`、`backend/flow_research.py`、`backend/flow_validation.py` | 既有研究規則、forward驗證 | 原版本不改；新增獨立策略版本及離線執行模型 |
| `scripts/daily_report/*`、`scripts/ai_daily_report_tw.py` | 日報證據、訊號與回饋 | 統一研究context與受控文字敘述 |

既有條件如同時段至少5日、流動性門檻、異常>=2倍、3次連續來源樣本、30分鐘冷卻等應沿用原版本；不因新UI而降低門檻。未見有效資料時顯示原因，不能改顏色讓它看似可用。

## 3. 使用流程與畫面規格（AR-UX）

### 3.1 模式與預設

- 交易日正常盤中：預設「盤中監控」。盤後／假日：預設「盤後研究」，選最近已完成交易日。
- 最近完成交易日由專案交易日曆、當地時間與session profile決定，不使用檔案修改時間或最後有資料日期替代。若最近完成日缺資料，顯示缺漏並提供「查看上一個有資料日」，不靜默跳日。
- 使用者手動切換／選日後，在同一瀏覽工作階段保持選擇；只顯示可切回即時的提示，不強制切換。
- 研究頁有 `as_observed`（當時已知）與 `research_reconstructed`（事後重建）資料基礎標籤。預設當時已知；歷史取得時間未證明者只能在重建模式看，且不可混入即時研究成效。
- 「最新封存時間」「來源行情時間」「資料取得時間」「選定時間」分開顯示。

### 3.2 主畫面布局

由上而下：

1. 模式／日期／時間軸工具列，右側資料品質與來源時間。
2. 三至四個摘要卡：可用樣本/應收母體、可比較歷史天數、持續異常數、族群集中程度；缺值顯示未知，不顯示0。
3. 熱力圖及可切換的排行列表；旁列族群廣度或在窄畫面置於圖下。
4. 「全天事件」「近3/5日」「次日觀察」分頁；避免巨大的無內容空白區。
5. 點選標的開啟詳情抽屜：價格/熱度時間線、首次與確認時刻、資料缺口、入選理由、計畫入口。

使用既有深色設計token與元件，所有選擇器有可見標籤、鍵盤焦點、載入／失敗／空狀態；顏色之外須有數字與文字標籤。一般卡片內圖高預設320px，沒有資料時保留約200px的解釋區；全螢幕模式使用可用高度。桌面1440px雙欄、1024px依可讀性切單欄、手機390px單欄。觸控不依賴hover。

### 3.3 日期、回放與模式相容

- 日期選擇列出交易日、封存有無與品質；未來日期不可選。
- 時間軸以來源封存時刻索引，預設最新可用點；可播放/暫停、前後一步，預設每秒一步。拖拉請求250ms debounce，取消舊請求，response需比對日期/時間/request_id才更新，禁止舊回應蓋新畫面。
- 支援1/5/15分鐘及全日摘要。全日不是把重疊5分鐘金額相加；累積成交額用同範圍有效累積端點或非重疊增量，無法證明則不提供。
- 活躍倍數/成交規模/產業輪動分開；力道僅在該時間確實有封存且品質合格時開啟，15分鐘不支援者清楚停用，不能借最新串流補歷史。
- 盤後資料有效性以所選cutoff判斷來源新鮮度，不以現在的牆上時間判「歷史都過期」。as_observed還須available_at<=cutoff。
- 3次持續確認、冷卻和同時段比較均依當時來源時間；不得在歷史重算時利用收盤後結果改寫原事件。
- 兩張熱力圖預設共享模式、日期、cutoff、window；商品類型篩選獨立。切換畫面不發券商抓取。

### 3.4 明確的空狀態

至少區分：該日無封存、所選時段有缺口、尚未達同時段基準天數、無符合門檻標的、商品不支援、來源未知、資料容量停止新增、服務讀取失敗。各狀態列出可採取動作（改時間／查品質／查看上一日），不可全部顯示「沒有機會」。

## 4. 盤後研究與比較（AR-REVIEW）

### 4.1 全天摘要

輸出首度異常、連續確認、有效持續分鐘、最長連續時間、最後可見時間、失去活躍條件、後續已知價格變化、缺採樣分鐘與涵蓋區間。被資料中斷不能被判定熱度消失；事件狀態應另列 `followup_unknown`。

族群顯示時間加權成交占比、有效觀測分鐘、上漲家數/有效樣本、top1/top3集中度與樣本數。以相同時間/商品範圍的可比較交集計算，維持既有至少90%交集覆蓋條件；不能用樣本換了的占比推論輪動。

收盤最後5分鐘熱度不等於全天熱度；普通股族群、ETF資產類別、基金/REIT、指數基準分開。ETF至少區分股票型、債券型、槓桿/反向及未知；資產地區與對應市場休市資訊可顯示，沒有分類證據不猜測。槓桿/反向產品不放入普通股策略比較。

### 4.2 多日標籤

預設比較最近5個已完成交易日，可切3日；日名單與同時段基準必須用cutoff前已知資料。五日資料不足時顯示實際天數，不湊足。

| 標籤 | 第一版判定（固定版本，缺資料則未知） |
|---|---|
| 新出現 | 今日有持續異常事件，前3個完整可比日均無；缺日不能稱首次 |
| 連續活躍 | 最近至少3個連續交易日均有相同規則持續異常事件 |
| 逐日增強 | 3個可比日同一選定時段的活躍倍數嚴格遞增，今日>=2；另列原始值 |
| 熱度消退 | 前一日同時段>=2、今日<2，雙日品質通過；缺採樣不等於消退 |
| 熱但未漲 | 合格異常事件存在，該研究區間價差<=0；只描述數據，不推論吸籌 |
| 放量滯漲 | 同時段倍數>=2、區間收尾價差<=0；與前項分別標示事件/區間基礎，不重複計算機會 |

所有標籤有 rule_version、sample_dates、values、quality_reasons。它們是研究描述，不直接修改既有五種signal_status。

## 5. 候選發現與次日觀察計畫（AR-PLAN）

### 5.1 發現與確認分層

- 發現層使用全母體合格快照、日K及歷史熱度；保存完整候選輸入證據，UI預設前50筆、可分頁，不因只顯示50筆就丟掉其他候選。
- 確認層使用MD品質合格的已完成分鐘棒；保留每輪有限追蹤及現有防飢餓機制。UI顯示已追蹤、排隊、資料不足與未入選，不能把排隊當成無訊號。
- 保留既有活躍計畫優先、過久等待提升、族群集中上限；新增規則不得覆寫原優先順序而讓舊計畫無法追蹤。新算法需要queue_version及固定fixture對照。
- 更多機會來自不同結構與更廣涵蓋，不以降低資料品質、重複事件或強迫增加交易頻率達成。

### 5.2 計畫資料契約

新增或擴充 `stock_observation_plan_v2`：

```json
{
  "schema_version": "stock-observation-plan-v2",
  "plan_id": "stable-id",
  "revision": 1,
  "ticker": "2330.TW",
  "instrument_type": "stock",
  "research_only": true,
  "strategy_id": "heat_breakout_retest",
  "strategy_version": "research-v1",
  "signal_status": "watch_only",
  "lifecycle_status": "draft",
  "evidence_cutoff": "2026-10-27T18:00:00+08:00",
  "created_at": "2026-10-27T18:01:00+08:00",
  "available_at": "2026-10-27T18:01:00+08:00",
  "target_session": "2026-10-28",
  "dataset_ids": [],
  "trigger": {"rule_id": "versioned-rule", "parameters": {}},
  "invalidation": {"rule_id": "versioned-rule", "parameters": {}},
  "no_chase": {"rule_id": "versioned-rule", "parameters": {}},
  "data_quality": {"status": "pending", "reasons": []},
  "evidence_refs": [],
  "scores": {"price_score": null, "breakout_score": null, "volume_score": null, "institutional_score": null, "kline_score": null, "total_score": null}
}
```

範例不含價格且尚不可凍結；實作schema要求每個策略對應的完整數值、單位、來源與規則版本。缺必要參數返回422；不能以AI生成的文字代替可計算條件。

- 計畫卡顯示入選證據、3–5日變化、確認條件、失效條件、不追價條件、觀察有效期、資料品質與風險提醒。
- 草稿可編修；凍結後不可原地修改。修改建立新revision，保留舊版與生效時間，不回溯改變已發生事件。
- 預設只適用下一交易日，收盤後到期；延長需新版本並重新檢查證據。日曆未知不得自猜下一日。
- 最晚08:45自動凍結可用的系統研究草稿；08:45後建立的計畫只從實際available_at起追蹤，標 late_plan，不能宣稱盤前已知。個人手動草稿未明確凍結不自動啟用。
- 日報當時凍結的版本不因翌晨資料變動被覆蓋；更正以新revision與差異說明呈現。

### 5.3 狀態機

`lifecycle_status`：draft → frozen → watching → triggered / expired / cancelled。資料不足為獨立quality狀態，不清除原進度。triggered代表條件觀察成立，不是成交。

`signal_status`沿用五類：confirmed_uptrend、new_breakout、watch_only、failed_breakout、invalidated。只由版本化訊號規則更新，不能把生命週期或回測成交狀態塞進此欄。

- watch_only → new_breakout：已完成棒通過策略突破/回測規則，且所需品質完整。
- confirmed_uptrend：沿用現行多日趨勢分類的固定版本，不由一次盤中突破直接升級。
- new_breakout → failed_breakout：後續有效棒符合已凍結的突破失敗條件。
- 任一有效觀察 → invalidated：符合已凍結失效條件；缺資料只變quality，不當失效。
- failed_breakout/invalidated不能以同setup自動重設成新機會；重新形成條件需新setup及冷卻。

新研究條件成立時，仍維持 `research_only=true`；日報不得因signal_status名稱而宣稱完成策略驗證。

### 5.4 評分與事件

沿用現有price/breakout/volume/institutional/kline分項、權重與版本。機構資料缺失不當0分亦不把其權重平均分給其他項以製造高分：保留各分項、列score_coverage；必要證據不足則total_score=null。不得在同一排名混用不同score_version。顯示分數不是勝率機率。

事件至少包含event_id、plan_id/revision、strategy/version、ticker、bar_start/end、observed_at/available_at、from/to狀態、reason_code、rule_inputs、dataset/evidence_refs。unique(plan_id,revision,rule_id,transition,source_bar_end)；同setup第一次確認後不因資料修補再算新成功。

保存 `signals_YYYY-MM-DD.json` 的結構化日檔與不可變事件；依既有子目錄命名空間保存，不覆蓋舊訊號。多程序寫檔需鎖與atomic replace或由單一事件writer產生。Markdown解析僅作舊報告回溯fallback。

## 6. 第一版研究策略登錄（AR-STRATEGY）

本節固定三個候選假設及一個原版對照；參數是研究起始規則，不是已被證明的最佳值。任何改參數須新strategy_version、記錄試驗次數，不能覆蓋舊結果。

### 6.1 共用定義

- 第一輪可成交研究只用普通股多方、一般整股時段；ETF/基金/REIT先提供描述研究與價格驗證。未完成商品成本/單位/交易時段模型不得混跑。
- D為盤後計畫日，T為下一交易日。MA5/MA20為截止D的可比收盤價均值；ATR14為14日真實波幅均值，明列計算式與初始化；股務事件跨區間未解則剔除並計數。
- `H20/L20`為截止D之前20個交易日最高/最低（不含D）；V20為同區間中位日成交股數。所有基準需完整所需日數，不能不足以平均補齊。
- 流動性：D及前19日的日成交金額中位數>=2,000萬元；金額須可靠來源，缺值不以收盤價乘成交量補造。此工程研究預設可版本化調整。
- 若現有日K儲存未保留turnover，AR0需定義額外的日成交金額來源/日期/available_at證據，不以目前ohlcv欄位足以滿足為前提。歷史補取得的數值只能進入重建資料集，前瞻使用自保存起的已知證據。
- 市場環境分層固定使用該市場基準在D的未來不可見前資料：收盤>MA20且5日報酬>0為偏強；收盤<MA20且5日報酬<0為偏弱；其餘為混合。缺基準或歷史則unknown；分層只作呈現，第一版不事後篩掉虧損環境。
- 日內確認使用1分已完成棒，時間在09:15–13:20；連續性要覆蓋開盤特徵、條件觸發與後續持有區間。不跨集合競價推論路徑。
- 不追價上限為參考突破價+0.5*ATR14；失效/停損距離須>0且<=2*ATR14。不符則跳過並保存原因。
- 一股票、一策略、一交易日最多一次新setup；同策略前一setup尚未結束時不能計入新交易。跨策略同股保留重疊標記，不能把其總和當獨立機會。

### 6.2 S0 原版對照

凍結目前開盤區間回測／相對強勢規則的程式版本與RULES，建立不可變baseline manifest。以同一母體、相同資料版本、相同執行/成本模型重跑，不以舊報告不同樣本的結果當對照。原事件與歷史結論不改寫。

### 6.3 S1 持續活躍＋突破回測（heat_breakout_retest）

- D：收盤>H20；既有持續活躍事件至少一次，且同時段可比日>=5；5日相對市場報酬>0；同族群有效樣本>=5、上漲占比>=60%。缺某一來源則unavailable。
- T：依時間順序先出現已完成棒收盤>H20，之後另一棒low<=H20*1.002且close>=H20；同棒突破與回測不成立。
- frozen失效位：D最低價；確認前若完整棒low<=失效位即invalidated。確認價須高於失效位且通過共用不追價與距離條件。
- 研究對照：日線突破基本規則、基本+熱度、基本+族群、完整組合。只登錄這四組，不無上限搜尋。

### 6.4 S2 強勢趨勢＋量縮回檔（trend_pullback_recovery）

- D：MA5>MA20、MA20(D)>MA20(D-3)、5日相對市場報酬>0；D收盤>=MA20；D最低<=MA5、D成交股數<V20。
- T：完整1分棒收盤首次高於D最高價；價格不得超過D最高價+0.5*ATR14。
- 失效位：D最低價；先破失效位再回升不在同setup重新啟用。D最高與最低相同或ATR缺失不可建立計畫。
- 對照：現行趨勢回檔基礎規則與加入量縮/相對強勢組合，使用相同持有與成本假設。

### 6.5 S3 族群擴散＋尚未過度延伸（sector_broadening）

- D及前2日同一有效觀測區間、相同可比較母體：族群時間加權成交占比逐日增加；D上漲占比>=60%、有效樣本>=5；D top1集中度不高於前一日。
- 個股：收盤>MA20、5日相對市場報酬>0，且收盤-MA20<=1.5*ATR14。
- T：09:00–09:15開盤區間完整；之後先收盤突破開盤高點，後續另一棒回測low<=開盤高點*1.002且close>=開盤高點。
- 失效位：開盤區間低點；不追價依開盤高點+0.5*ATR14，該價格於09:15後才可確定，計畫需明列「條件公式／尚未取得值」，不能在盤前填入未來數字。
- 對照：相同個股條件與完整族群過濾組合；比較的是同一候選母體，不能只留下後來領漲的族群。

三策略皆先以觀察模式運行；研究未通過不等於軟體失敗，也不准為了完成需求而挑選另一組看起來更好看的數字。

## 7. 離線研究與成效規格（AR-EVAL）

### 7.1 價格觀察與執行研究分離

| 類別 | 定義 | 呈現位置 |
|---|---|---|
| 價格觀察 | 自訊號參考價起1/3/5/10交易日收盤變化、相對市場表現；未成熟/缺價格分開 | 研究頁及日報訊號追蹤 |
| 規則觸發 | 事前計畫在available_at後是否符合條件、何時失效 | 盤中與盤後觀察卡 |
| 離線執行回測 | 固定進出場、成本、可成交假設下的獨立封閉交易 | 研究工作區；不放進每日報告 |

離線回測結果不寫入paper trading帳本，不需要重啟bot，不引用其交易資料。日報不呈現其模擬損益或交易勝率。

### 7.2 資料隔離與研究登錄

每次研究保存run_id、登錄時間、Git revision、策略/規則hash、dataset manifest、母體、session/quality/cost版本、train/validation/holdout日期、嘗試次數、random_seed、排除原因計數與結果hash。

- 舊flow研究的2026-11-16留出期與原規則繼續保留，不改日期。新策略需獨立前瞻起點，不早於規則凍結與資料收集啟用；不能把其結果併入舊版本。
- 所有切分按日期；禁止隨機打散分鐘。起始預設為連續120交易日訓練、20日驗證、20日測試，每20日滾動；不足則insufficient_history，不能縮小到有好結果為止。
- 切分邊界剔除標籤/持有期間重疊樣本；若共同分析1/3/5/10日結果，purge至少涵蓋最大10交易日標籤跨度。特徵回看只讀當時已知資料，不因lookback存在就把未來樣本塞入訓練。
- 前瞻留出結果可只讀監看，不用來反覆調整同一版本。改規則須新版本與新的未使用驗證範圍。
- 補回歷史分鐘可供reconstructed研究；沒有當時快照/名冊/available_at的熱度策略不能拿價格回填推造當時熱度。
- 所有已嘗試參數組合都登錄，包含失敗結果；不得只保存冠軍。

反覆從大量策略選出最高回測表現可能造成選擇偏差與過度擬合，僅留出一段資料也不是充分保證。此規格使用版本登錄、固定比較與前瞻證據限制該風險。[研究依據](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)。

### 7.3 第一版執行假設

- 多方、無槓桿；開倉時間不得早於訊號實際available_at。使用其後第一根可取得且已確認為有效交易棒的開價，加不利滑價；若中間是missing而不是verified_no_trade，該交易inconclusive，不直接跳到較晚好價格。
- 首版僅日內持有；研究截止13:20之後不開倉，13:24棒收盤強制評價/退出並標假設。尾段資料缺失則unresolved，不能當0收益或直接忽略。其他跨日持有另開strategy/execution版本。
- 進場前已失效／開盤跳過不追價上限／停損距離不合格，skip並保留reason。
- 停損採計畫失效位；目標價=實際假設入場價+2R（R=入場價-失效位）。跳空穿越停損按較不利可觀察價格計，不在不存在的停損價成交。
- 同分鐘同時碰停損與目標：主結果採停損先；另列ambiguous_bar_count及敏感性。價格觸碰不等於可成交；鎖漲跌停、無量、來源限制不明或所需流動性不合格時不可默認成交。
- 單筆基準名目部位10萬元、向下取整至商品整股交易單位；不足一單位則skip。最大參與率為該成交棒股數1%；未取得適用tick/lot規則、單位或無法滿足部位即unavailable/skip。所有規則均為研究假設。
- 手續費、最低費、買賣稅別、商品與生效日、價差及滑價分欄；沿用已驗證成本設定，未確認不得硬編現行稅率。除基本成本外呈現1.5倍與2倍交易摩擦情境（法定稅費不倍增，僅對可變摩擦成本加壓）。
- 跨股回撤須用固定資本100萬元、最多5個同時部位及固定排序處理同時訊號；不使用事後最賺排序。優先按凍結分數降序、建立時間、ticker；分數缺失排其後。被資本限制跳過者單獨列出。
- 同股票跨策略重疊於各策略研究保留，但組合層一次僅持有一部位；不相加成獨立交易總數。

### 7.4 指標與解讀門檻

必須輸出：候選數、觸發數、有效封閉交易數、跳過/未解/缺資料數、獨立日期/股票數、每週機會數、淨勝率、平均淨盈虧、盈虧比、profit factor、最長連虧、資產曲線最大回撤、月別及市場環境分布、成本敏感性。

- 淨勝率=net_pnl>0的已結束交易數/有效已結束交易數；打平列獨立數且不算贏。缺漏或未結束不塞分母，必須同頁列其比例。
- 淨期望=平均net_pnl或平均net_return；不要再次扣已扣過的成本。PF無虧損時標undefined/no_losses，不能用無限大代表穩定。
- 顯示勝率95% Wilson區間及依交易日分組的bootstrap（1000次、固定seed）期望差異區間；不能假設同日所有股票都是獨立證據。
- 原flow規則的最低20前瞻日/50事件保留但只是原研究門檻。新執行研究可顯示初步統計，未達100筆有效封閉交易及60個不同交易日一律insufficient_evidence；這是解讀門檻，不是獲利保證。
- 比較是否改善需同期間/母體/成本的基準；預設要求樣本外淨期望為正、按日分組的期望差異95%區間下界>0、最大回撤不劣於基準、每週機會數至少基準的80%，且1.5倍可變摩擦下期望仍正。
- 未同時通過時顯示「未證實兼顧回撤與機會」，保留各指標，不強行選贏家。若基準沒有交易或資料不足，狀態為不可比較。
- 不提供未校準的「下一筆成功機率」，不顯示「最高勝率策略」徽章。跨多重比較的結論須標試驗數及探索性，不聲稱上述門檻消除了過擬合。

## 8. 每日報告規格（AR-REPORT）

### 8.1 Context與章節

由程式產生版本化 `afterhours_research_context_v1`，包含report_date、cutoff、data_revision、source_times、quality_summary、market/sector_review、watch_plans、prior_plan_feedback、signal_validation、risk_notice。報告與UI讀同一context/manifest，不各自重算不同口徑。

保留原章節，優先改進既有同義段落以避免重複：

1. 資料狀態：日K、分鐘、快照、法人/事件來源各自的截止與品質；「日報可產生」和「分鐘研究完整」分開。
2. 市場與族群：3–5日變化、廣度、集中度與當日事件。只用有證據的描述。
3. 次日優先觀察：每商品分類最多5個主要卡片，其餘附表；每卡列原因、確認/失效/不追價條件與資料限制。沒有合格標的明確說明，不湊數。
4. 前次名單：已確認、待觀察、突破失敗、失效、到期與資料不足；保留原plan revision。
5. 訊號驗證：只呈現1/3/5/10日價格觀察與樣本成熟度；非可成交收益、非模擬交易戰績。
6. 風險提醒：觀察不等於買賣建議；資料缺漏/成本/隔日跳空等與實際條件相關的限制。

股票、ETF/基金/REIT有各自章節／表格；期貨與模擬交易資訊在context白名單階段就排除，不只靠prompt要求AI不要提。

### 8.2 產生、驗證與寄送

- AI只將已計算事實轉為文字，不能自行新增價位、條件、勝率、法人動向或資料完整結論。條件與數字由確定性模板輸出，AI段落引用evidence_id。
- 產生後驗證ticker、日期、數值、plan revision與證據引用；不合格段落回退固定模板。模型不可改分數、觸發規則或列入未提供候選。
- 來源不足時降級相應章節，不虛構資料；沿用既有日報ready判斷、deadline及寄送冪等。分鐘回補不觸發額外寄信。
- 已寄出的報告保存原context及hash；補資料只更新新研究revision，不重寫歷史信件，也不自動補寄。
- 測試產生預覽檔而不寄信。正式寄送沿用既有授權與日報排程，不新增第二套發送器。

## 9. API與持久化契約（AR-API）

所有GET唯讀，不抓行情、不啟動回測、不寄信。新輸出採schema_version與明確null/unknown。既有呼叫省略新參數時保持舊行為，新前端則明確傳mode。

| 方法與路徑 | 契約 |
|---|---|
| GET `/api/capital-flow/calendar` | start/end最多93天；交易日、封存有無、最新cutoff及品質，不載入全天行情 |
| GET `/api/capital-flow/timeline` | report_date、mode；封存來源/可用時間索引與缺口，最多該日一筆/來源分鐘 |
| GET `/api/capital-flow` | 延伸mode=live/review、basis=as_observed/research_reconstructed；原report_date/cutoff保留；新欄位不改舊stale語意，以review_valid另表達 |
| GET `/api/capital-flow/daily` | 延伸basis、type及days=3/5；回全日摘要/多日對照；日期與時區必須一致 |
| GET `/api/opportunities/plans` | report_date、target_session、type、cursor，limit預設50最多200 |
| POST `/api/opportunities/plans` | 建立草稿；evidence/dataset refs及策略參數需schema驗證；不下單 |
| POST `/api/opportunities/plans/{id}/revisions` | 編修產生新revision；expected_revision避免遺失更新，衝突409 |
| POST `/api/opportunities/plans/{id}/freeze` | expected_revision；檢查必要證據、條件與target_session，記凍結時間 |
| POST `/api/opportunities/plans/{id}/cancel` | 只終止後續觀察，保留事件與舊版 |
| GET `/api/research/strategies` | registry與規則/成本/證據要求、研究狀態 |
| POST `/api/research/runs` | 策略版本、dataset_id、split/cost版本、idempotency_key；只排離線研究，202回run_id |
| GET `/api/research/runs/{id}` | queued/running/completed/failed/cancelled；進度、指標、排除數、可下載結果引用 |
| POST `/api/research/runs/{id}/cancel` | checkpoint處取消；不改已保存結果 |

長回測使用獨立背景工作、初始concurrency=1，不佔行情下載executor，單次deadline30分鐘且可checkpoint續跑。重複idempotency_key同參數回原run，不同參數409；參數不合格422。

建議新增持久化models：`observation_plan_revisions`（unique plan/revision）、`observation_plan_events`（unique event_id）、`research_run_manifests`（unique run_id與idempotency_key）、`afterhours_context_manifests`（unique date/revision）。若沿用JSON目錄需有單writer、原子寫入、索引和版本，不能每次UI掃全部舊檔。

研究raw/結果放研究資料目錄，code與已去識別驗收摘要入Git。動態路由不得接受任意檔案路徑，所有download/evidence id由已登錄manifest解析，禁止目錄穿越。

## 10. 效能與相容性（AR-NFR）

- 日期清單/時間軸warm p95<=500ms；單個回放點warm<=1秒、cold<=3秒；全日摘要由背景預計算，不在API事件迴圈解析數百檔JSON。
- 前端播放不預載整月資料，每次相鄰最多5個frame，cache包含日期、cutoff、basis、type、revision；同畫面請求去重。
- 新模式不得改變即時180秒／力道10秒的安全顯示；保留既有API/schema與舊報告Markdown fallback。
- 日報新增context處理不含AI時間，代表性完整fixture下p95<=10秒；超出則先快取/索引，不擴大報告deadline。
- 可用feature flags分別停用review UI、新候選規則、新研究引擎、報告新增段落；停用保留所有歷史證據，日報與既有監控仍可使用。
- performance門檻以MD0記錄的同機fixture和冷/暖快取條件驗證；硬體差異需記錄，不隱瞞超標。

## 11. 測試與可驗收情境（AR-TEST）

| ID | 情境 | 必須成立 |
|---|---|---|
| AR-T01 | 盤中、盤後、假日、交易日曆未知、最近日缺檔 | 預設模式/日期正確；不靜默換日或宣稱完整 |
| AR-T02 | 歷史clock、未來available_at、事後回補 | review可看歷史但不能偷看未來；basis清楚 |
| AR-T03 | 快速換日期、拖拉、舊請求晚回、播放缺口 | 不顯示錯日資料；缺口不平滑補造 |
| AR-T04 | 無符合條件vs資料不足、未滿5日、無歷史力道 | 空狀態不同，不能當0／無機會 |
| AR-T05 | 重疊5分鐘、不同母體、單股集中、商品混合 | 不重複累計；缺可比性停用推論 |
| AR-T06 | 3/5日標籤、缺日、缺採樣、版本差異 | 不把資料缺漏當消退，不跨規則版本比較 |
| AR-T07 | 草稿/凍結/新revision/08:45後建立 | 原計畫不可變，事件僅在available_at後發生 |
| AR-T08 | 同棒突破回測、先失效後回升、重跑修補 | 不確認同棒順序、不重複計成功 |
| AR-T09 | 追蹤20檔上限、大族群擠占、久候 | 原公平性不退化，排隊≠無訊號 |
| AR-T10 | 訊號狀態、生命週期、quality、缺分項 | 欄位分開；不產生假高分/假勝率 |
| AR-T11 | 策略固定fixture含正反與邊界案例 | S0–S3有明確預期觸發/拒絕；結果可重現 |
| AR-T12 | 未完成棒、缺持有段、跳空、漲跌停、雙觸價 | 保守假設與unresolved計數正確 |
| AR-T13 | 日內/跨日標籤切分、未來股務事件、legacy資料 | 無lookahead、時間purge正確、未驗證資料不能冒充前瞻 |
| AR-T14 | 稅費/滑價/整股/參與率/資本同時限制 | 單位與成本不重扣；組合不能無限開倉 |
| AR-T15 | 勝率/打平/PF/回撤/樣本不足/重疊事件 | 手算fixture相符、信賴區間與樣本限制可見 |
| AR-T16 | 報告數字/條件/商品分類/模型捏造 | context一致，非法內容回退模板；不含期貨/模擬交易 |
| AR-T17 | 寄送失敗重試/回補後重產生 | 沿用冪等；測試不寄信，補資料不觸發新信 |
| AR-T18 | 390/1024/1440px、鍵盤與深色對比 | 控制可操作、無裁切、空狀態可理解 |
| AR-T19 | 舊API/舊報告/新flag停用/重啟 | 既有流程不退化，歷史檔案與事件保留 |
| AR-T20 | 完整日回放及次日觀察自然驗收 | UI、context、訊號日檔與資料hash一致；收益未成熟照實顯示 |

至少在匿名fixture完成E2E：選歷史日→看缺口→選事件→建立/凍結計畫→下一日觸發→日報預覽→查看1/3/5/10日未成熟/成熟狀態。另跑離線回測fixture與資料不足反例；不透過真實bot、券商下單或寄信。

## 12. 階段、依賴與 Git 記錄

| 階段 | 依賴 | 交付／測試門檻 | 預定commit |
|---|---|---|---|
| AR0 | MD0/MD2契約固定 | 統一clock、schema、registry、baseline manifest；AR-T02/13設計fixture | `docs: freeze afterhours research contracts and baselines` |
| AR1 | 原快照可用、MD品質介面契約 | 盤後日期/時間軸/圖表/空狀態；AR-T01–04/18，Vitest及build | `feat: add historical heatmap review mode` |
| AR2 | AR1 | 全日摘要、多日/族群比較；AR-T05/06、缺資料反例 | `feat: summarize daily activity and sector changes` |
| AR3 | MD4、AR0 | 觀察卡、凍結/修訂、隊列與S0–S3觀察規則；AR-T07–11 | `feat: persist versioned next-session observation plans` |
| AR4 | MD4及可追溯資料集 | 離線執行研究、成本與切分；AR-T12–15，無資料也可正確拒絕 | `feat: evaluate stock setups with reproducible cost models` |
| AR5 | AR2/AR3 | 統一報告context與模板fallback；AR-T16/17/19，不寄信預覽 | `feat: integrate afterhours evidence into daily reports` |
| AR6 | MD5可用正式證據、AR1–5 | 整體E2E/效能/重啟/正式自然日；AR-T18–20 | `docs: record afterhours research rollout acceptance` |

建議總順序：本規格commit → MD0 → MD1 → MD2 → MD3 → MD4 → AR0 → AR1 → AR2 → AR3 → AR4 → AR5 → MD5/AR6。可在等待自然交易日時完成fixture/UI工作，但不能以fixture代替正式資料驗收。

每階段：先實作與測試 → 修正失敗 → 記錄結果 → Git commit。具體執行命令至少包括受影響backend pytest、`npm --prefix frontend test`、`npm --prefix frontend run build`；含端到端互動時再跑隔離fixture的Playwright。新增DB測試必須確認隔離，不能使用正式資料庫。

證據保存在 `log/afterhours-research-acceptance-YYYY-MM-DD/`；docs寫去識別摘要、指令、通過/失敗/skip、Git revision、dataset版本、截圖位置與未完成事項。不得將大型行情、credentials或個資加入Git。

## 13. 完成定義與後續驗收界線

交付需分開標示三種狀態：

1. **軟體功能完成**：API、UI、資料契約、測試、相容性與Git記錄齊備。
2. **正式資料驗收完成**：至少一完整交易日的指定市場/時段/商品有可追溯品質證據；沒有通過的區間仍明列限制。
3. **策略證據成熟**：實際樣本、成本、樣本外與前瞻門檻通過；可能暫時沒有任何策略通過，系統仍應正常顯示研究中或未證實改善。

交付不能宣稱最高勝率、穩定獲利、所有市場所有時段完整或券商Key獨立額度。使用者後續要求執行本規格時，不需重新設計整個方案；按階段落實，對來源能力與現場狀態作必要查核，將任何規格變更記錄為新revision後再執行。

## 14. 後續實作者的啟動清單

1. 先確認MD各階段的真實狀態；不能因文件已入Git就認為分鐘資料基礎已建好。
2. AR0建立版本化registry與JSON schema，凍結原S0程式/參數hash，核對每個規則的日金額、分鐘、族群、成本來源；不足者在fixture驗證拒絕邏輯。
3. 優先擴充現有Heatmap、OpportunityPanel及daily_report模組；可抽出 `HeatmapReviewControls.vue`、`ObservationPlanCard.vue`、`ResearchResultsPanel.vue`，不得整頁重寫造成舊互動退化。
4. 新增研究執行模組建議 `backend/stock_strategy_registry.py`、`backend/stock_execution_research.py`、`backend/afterhours_context.py`；與現行flow_validation的價格觀察統計分離，但共用dataset與品質契約。
5. 需求追蹤表逐項記AR-T01–20對應測試、證據與commit。文件中列的14+20項是情境群組數，不是承諾實際只有34個測試案例。
6. 先跑fixture的前端測試/建置及後端受影響測試，再做跨頁E2E；正式資料只讀核對。規格文件提交本身只做文件格式、來源路徑、連結與範例JSON驗證，不宣稱已通過功能測試。
7. 不等待策略一定賺錢才宣布程式完成；也不能因程式測試通過，就把尚未成熟的研究標成有效策略。

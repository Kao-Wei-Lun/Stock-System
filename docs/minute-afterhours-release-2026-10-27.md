# 分鐘資料與盤後研究發布驗收

本文件搭配兩份2026-10-27需求規格及 `minute-afterhours-implementation-2026-10-27.md`。程式交付、正式交易日品質、策略成熟度分別記錄；不保證勝率或所有市場完整。

## 階段紀錄

| 階段 | Git |
|---|---|
| MD0 調查與基線 | 7cd46a3 |
| MD1 分鐘來源路由 | 6048ec9 |
| MD2 版本化證據與schema | 7513f7c |
| MD3 可續跑佇列 | 1f1270b |
| MD4 品質API與UI | 667d217 |
| AR0 固定規則與clock | e569ec3 |
| AR1 歷史熱力圖 | ede1df0 |
| AR2 全日/多日研究 | 670b9e9 |
| AR3 觀察計畫與事件 | 0b699f7 |
| AR4 成本後執行研究 | 58a2b9c |
| AR5 日報證據context | 79ea0bf |
| MD5/AR6 整合補強 | f2aed29 |
| 來源、分類、查詢與版本修正 | b6129d1 |

每階段測試結果見實作紀錄。最後完整回歸1257項後端通過、350項前端通過/1既有skip、build通過、Playwright三種寬度3項通過；另新增正式日唯讀稽核CLI與測試，結果見後續驗收。

## 操作方式

- 總覽的兩張台股熱力圖共用日期／時間／資料基礎。舊資料使用「事後重建」，不能冒充盤中當時已知。事件詳情可建立次日觀察草稿。
- 分鐘健康面板顯示母體、逐檔原因、容量與排隊狀態；回補先預覽。完整資料集必須先保存版本，計畫及研究引用其編號。
- 觀察計畫證據未齊時保持草稿；凍結後才納入原本20檔公平觀察隊列。策略不接交易下單。
- 研究工作預設使用有期限的保守普通股成本，顯示假設、成本敏感度、未解持倉及樣本門檻。不把價格觀察當執行收益。
- 日報沿用原排程與寄送冪等，新增固定證據章節及1/3/5/10日價格觀察。期貨與模擬交易資訊不加入此context，沒有額外寄送器。

## 資料契約與容量

- 新增 migrations `20261027_0001`、`20261027_0002`，沒有重寫原日K。遷移前後固定2330日K20筆樣本SHA256均為 `328ee76180f846a9d8c189183c2317bad4eb4a2c88134da846a8a80b7103a1fc`。
- 已用2026-10-22的獨立1m與5m OHLCV聚合核對 TSE普通股、OTC普通股、TSE ETF、OTC ETF，確認起點時間標記。比對成功完整5分鐘組分別53、45、53、50組；稀疏ETF樣本僅1組時沒有認證，改以同類別活躍樣本核實。不是完整日市場涵蓋率證明。
- regular分鐘量為張、日K為股，原始量不改寫，新研究另存標準化股數。未知商品／契約不自動放行。
- 分鐘資料獨立配置256GiB，原flow 20GiB保護不變；至少保留2GiB可用磁碟，無自動刪除證據。匿名265棒raw236587bytes/gzip28032bytes；以2975檔及90交易日保守raw估計約125GiB，部署前空間約3.69TB。此估計不代表實際MySQL索引增長保證，UI持續量測DB與archive合計。
- 原來源共用至少1.1秒間隔、factor=1；已觀察aggregate429保護保留。不推論各Key獨立額度。
- 官方來源：[歷史K線](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/historical/candles/)、[交易限制](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/intraday/ticker/)、[除權息](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/corporate-actions/dividends/)、[資本變動](https://www.fbs.com.tw/TradeAPI/docs/market-data/http-api/corporate-actions/captital-changes/)。普通股成本來源與明確假設保存於 `backend/research_costs/stock_standard_2026.json`，有效至2026-12-31；之後未提供新證據時阻擋執行研究。

## 驗收對應

下列為情境群組，不能以檔案存在當成通過；本次實際命令結果在實作紀錄與log。

| 規格案例 | 自動測試／證據 |
|---|---|
| MD-T01/02/05 | test_stock_minute_history、test_minute_repair_routing、test_minute_ingestion |
| MD-T03/04/06 | test_minute_evidence、test_minute_rollout |
| MD-T07/08/09 | test_minute_coverage、test_minute_rollout、test_stock_observation_plans |
| MD-T10/11/12 | test_minute_ingestion、test_stock_minutes_api、test_history_request_lifecycle、隔離MySQL audit |
| MD-T13 | migrations回歸、隔離DB rollback/schema重跑、正式日K hash、受控停止/啟動 |
| MD-T14 | `scripts/audit_minute_rollout.py`，正式完整交易日仍須自然累積 |
| AR-T01/02/04 | test_flow_review、test_afterhours_review、clock與registry回歸 |
| AR-T03/18 | TaiwanHeatmap/共享clock前端測試、Playwright390/1024/1440px截圖 |
| AR-T05/06 | test_afterhours_review、capital_flow/sector/baseline既有回歸；跨分類版本拒絕推論 |
| AR-T07/08/10/11 | test_stock_observation_plans、test_afterhours_context |
| AR-T09 | test_opportunity_queue、test_opportunity_tracking；沿用20檔公平佇列 |
| AR-T12/13/14/15 | test_stock_execution_research、test_stock_reference_evidence；固定成本與資料不足反例 |
| AR-T16/17/19 | test_afterhours_context、既有daily_report/send/ready/report_no_simulation回歸、flags與服務驗收 |
| AR-T20 | 合成跨日計畫/預覽/成熟度整合已通過；正式自然日、次日訊號及成熟價格尚待累積 |

每日唯讀稽核（不啟動服務、不補抓、不寄信）：

```powershell
.\venv\Scripts\python.exe -X utf8 scripts/audit_minute_rollout.py --date 2026-10-28 --output log/minute-data-acceptance-2026-10-28/production-audit.json
```

退出碼0代表指定範圍通過，2代表partial/pending/failed，查看JSON原因。按TSE/OTC及商品類別分組；未收集仍保留未知分鐘分母，不以少量已稽核標的遮蔽缺資料。收盤後取得的歷史分鐘資料不能證明盤中當時已知。

## 尚待自然資料的條件

本次盤後才部署，因此不可能驗證今天從開盤起完整運作。新版本前瞻觀察最早從2026-10-28開始，實際可用仍取決於來源、完整度及計畫是否及時凍結；原flow留出日2026-11-16不變。正式軟體可在資料不足時正常顯示原因，不能將此狀態改成策略通過。

最低研究門檻仍為100筆已平倉交易、60個不同日期及固定120/20/20切分與10日purge等條件；新版本目前沒有成熟策略。未啟動或恢復先前暫停的Codex監控排程。

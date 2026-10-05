# 策略品質改善實作紀錄

分支：`codex/strategy-quality-improvements`。所有交易流程限模擬與研究。

| 階段 | 內容 | 驗證 | 狀態 |
|---|---|---|---|
| 分析基線 | 分析報告與唯讀證據 | JSON 格式與 git diff --check | 已提交 ace8ec4 |
| 1A 訊號品質 | 未成熟績效、舊 JSON 相容、版本留存、正備援共用規則、驗證取樣 | signal quality + daily report pipeline + AI analysis：43 passed | 已完成 |
| 1B 成本與撮合 | 新成本模型按契約金額計稅、跳空撮合、進場當日保護、風險額度含成本、跨午夜一致損益 | execution / backtest / paper trading / risk / indicators：53 passed | 已完成 |
| 2 股票觀察計畫 | 收斂突破／趨勢拉回版本、觸發與追價上限、失效／到期／不可成交狀態、固定每日計畫與後續驗證，整合 signals 與 AI context | stock plans + daily report pipeline + AI analysis：40 passed | 已完成 |
| 3 期貨研究評估 | 唯讀健康度端點、成本後期望值與樣本門檻、最大回撤留存、固定時間切分與加倍滑價研究 CLI、獨立資金明示 | research + paper trading + execution：35 passed；前端 production build | 已完成 |
| 4 日報與排程 | 首頁條件計畫／前次驗證、成熟樣本明示、資料降級、快照與AI版本核對、寄送防重及不明結果停止重試 | report snapshot / pipeline / AI / email / readiness：51 passed | 已完成 |
| 5 資產報酬衡量 | 估值區間現金流調整TWR、單一解MWR、短期間不年化、排除入出金回撤、前端明示方法限制 | asset metrics / service / use cases / routes：47 passed；前端312 passed、1 skipped | 已完成 |
| 整合驗收 | 完整報告到dry-run郵件、快照不同步阻擋、API成本預覽、舊帳戶新模擬升級v2、Windows研究CLI | 全後端714 passed；前端312 passed、1 skipped；production build；研究CLI --help | 已完成 |

資產報酬採估值日末入出金近似，不宣稱精確日內TWR；基期為零、估值缺漏或MWR有多重解風險時不填假數值。保留舊簡單報酬欄位。含息基準與跨策略共用帳本尚未接入，畫面明示未提供。官方完整交易日曆尚待來源接入，排程已要求確認休市並跳過。排程ai更新成功，保留原時段、模型、收件人及啟用狀態。

期貨研究至少要求60個有資料日期；提供時間順序60/20/20切分與隔離資料日，不自動最佳化。健康度只供研究升降級，不自動停止既有Bot或放大資金。目前尚無新模型足量樣本外成果，不能宣稱策略已驗證。各Bot仍為獨立實驗，共用帳戶組合須另以統一持倉與資金帳本實作，不能把各Bot本金及獲利相加。

股票計畫 v1 僅研究一般股票，明示固定費稅、滑價與2R出場假設；ETF等商品維持原有觀察章節，暫不套用一般股票執行模型。歷史訊號漲跌與可成交計畫績效分開；新計畫從首次產製開始累積，不能把舊名單回填為已知的前向成果。

成本模型 v2 使用每口每邊稅額四捨五入至元的模擬假設；實際券商對帳的彙總與取整差異需另核對。明確指定 v1.0 的歷史模型可重現，未指定版本的新模擬預設 v2.0。風控日採 15:00 至次日 15:00 的風險窗，不冒充交易所假日／結算日曆。股票開盤進場後同根 K 棒可觸發停損／停利，同根先後未知時停損優先。

以上為第一輪可測試的程式改善，每階段通過對應測試才提交；既有歷史原始結果不會被重新解讀為新模型績效。共用資金帳本、完整交易日曆與含息基準尚未完成；足量歷史資料、跨盤勢樣本外研究及未來前向績效仍需累積，不將這些事項標成已驗證。

整合查核發現舊帳戶都保存v1成本，因此新啟動Bot及新回放會沿用自訂費用並升級v2；只有回放明確传入 `cost_model_version: v1.0` 才重現舊模型。舊資料庫結果不覆寫。口數API新增可選reference_price／estimated_cost_per_contract；未提供時保留舊預覽值但明示未含成本。

本次沒有重啟既有後端、停止Bot、寄送真實郵件或執行真實交易。後端程式需在保存既有模擬結果並安排維護重啟後載入；資產前端已通過正式建置。排程已更新並回讀確認時段、模型與啟用狀態保留，下一次排程使用新版腳本。沒有推送遠端。

研究CLI：`venv/Scripts/python.exe scripts/run_strategy_research.py input.json --out-dir log/strategy_research`。輸入包含time、OHLC、volume的tx_bars與product_bars，以及risk_config、strategy_config、cost_model和product_symbol；不足60個資料日期會拒絕，固定設定依時間切分並測試加倍滑價，輸出以資料與設定雜湊命名。不得以合成資料的測試通過代替真實市場研究成果。

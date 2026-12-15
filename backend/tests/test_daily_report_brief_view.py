from scripts.daily_report.brief_report_view import render_report_brief


def _context():
    return {
        "report_date": "2026-12-02",
        "evidence_contract": {"analysis_cutoff": "2026-12-02T11:29:30Z"},
        "data_quality": {"degraded": False},
        "market_context": {"overall_risk": "medium", "regime": "mixed"},
        "source_completeness": [
            {"name": "日K", "target_date": "2026-12-02", "status": "available", "valid": 1930, "expected": 1930},
        ],
        "observation_plans": [{"ticker": "2330.TW", "signal_date": "2026-12-02", "execution_status": "not_eligible"}],
        "afterhours_research_context": {
            "watch_plans": [{"report_date": "2026-12-02", "target_session": "2026-12-03"}],
            "quality_summary": {"counts": {"unknown": 1499, "partial": 1450, "complete": 38}},
            "observation_progress": {
                "drafts": 80, "frozen": 0,
                "blocked_reasons": {"minute_dataset_incomplete": 68, "daily_price_basis_unverified": 76},
            },
        },
        "theme_rotation": [{"theme": "光電/LED", "count": 4, "volume_count": 4, "breakout_count": 4}],
        "signal_backtest_summary": {
            "lookback_signal_days": 20,
            "horizon_samples": {day: {"mature": count} for day, count in zip(("1", "3", "5", "10"), (601, 485, 437, 256))},
        },
    }


def test_brief_uses_frozen_facts_and_points_to_an_email_attachment():
    markdown = (
        "## 1) 今日結論（可執行）\n"
        "- 大盤（^TWII）收=41252.01，漲跌=-288.03（-0.69%），開/高/低=42262.38/42655.36/40884.15\n"
    )
    plain, html = render_report_brief(title="台股盤後摘要｜2026-12-02", context=_context(), markdown=markdown)
    for part in (plain, html):
        for text in (
            "分析截止 19:29（台北）", "供 12/03 現貨觀察", "加權指數 −0.69%（41,252.01 點）",
            "日 K 1,930／1,930 檔普通股就緒", "分鐘研究資料仍有缺口",
            "尚無合格計畫（0 檔）", "80 份草稿，0 份已凍結", "日 K 價格基準待核對、分鐘資料不齊",
            "光電／LED 量能放大", "601／485／437／256", "完整報告 HTML 附件", "不追價", "風險提醒",
        ):
            assert text in part
        assert "https://" not in part
    assert "href=" not in html
    assert len(html.encode()) < 8_000


def test_brief_shows_unknown_instead_of_zero_for_unverified_plan_data():
    context = _context()
    context["data_quality"]["degraded"] = True
    context["source_completeness"][0]["target_date"] = "2026-12-01"
    del context["signal_backtest_summary"]["horizon_samples"]["10"]
    context["market_context"] = {"drivers": [{"label": "台股指數回穩", "value": "+5.36%"}]}
    for part in render_report_brief(title="待核對", context=context):
        assert "合格計畫不可判定" in part
        assert "尚無合格計畫（0 檔）" not in part
        assert "普通股日 K 就緒狀態待核對" in part
        assert "+5.36%" not in part
        assert "1／3／5／10 日訊號的已成熟樣本數待核對" in part


def test_brief_does_not_treat_an_empty_or_previous_day_registry_as_today_zero():
    context = _context()
    for plans in ([], [{"ticker": "2330.TW", "signal_date": "2026-12-01"}]):
        context["observation_plans"] = plans
        plain, _ = render_report_brief(title="摘要", context=context)
        assert "合格計畫不可判定" in plain
        assert "尚無合格計畫（0 檔）" not in plain


def test_brief_deduplicates_qualified_cash_stock_plans_and_escapes_labels():
    context = _context()
    plan = {
        "plan_id": "first", "ticker": "2330.TW", "signal_date": context["report_date"],
        "execution_status": "pending_trigger", "stop_price": 190, "entry_trigger": 200, "max_entry_price": 201,
    }
    context["security_names"] = {"2330.TW": "測試 <股份>", "2317.TW": "過期名稱", "2454.TW": "價格衝突"}
    context["observation_plans"] = [
        plan, {**plan, "plan_id": "another"},
        {**plan, "ticker": "2317.TW", "signal_date": "2026-12-01"},
        {**plan, "ticker": "2454.TW", "stop_price": 250},
        {**plan, "ticker": "0050.TW", "instrument_type": "ETF"},
        {**plan, "ticker": "TXF"},
    ]
    context["theme_rotation"][0].update(volume_count=2, breakout_count=3)
    plain, html = render_report_brief(title="摘要 <2026-12-02>", context=context)
    assert "符合觀察條件 1 檔。測試 <股份>（2330.TW）" in plain
    assert "測試 &lt;股份&gt;（2330.TW）" in html
    assert "<title>摘要 &lt;2026-12-02&gt;</title>" in html
    for part in (plain, html):
        assert "2 檔量能放大、3 檔出現突破或轉強型態" in part
        assert all(ticker not in part for ticker in ("2317.TW", "2454.TW", "0050.TW", "TXF"))


def test_brief_separates_daily_k_minute_universe_and_multi_strategy_drafts():
    context = _context()
    context["data_quality"]["degraded"] = False
    context["source_completeness"].append(
        {"name": "分鐘確認", "target_date": "2026-12-02", "status": "partial", "valid": 0, "expected": 2}
    )
    context["observation_plans"] = [{
        "plan_id": "solo", "ticker": "4105.TWO", "name": "東洋", "signal_date": "2026-12-02",
        "execution_status": "pending_trigger", "stop_price": 80.9, "entry_trigger": 88, "max_entry_price": 89.32,
    }]
    research = context["afterhours_research_context"]
    research["quality_summary"] = {"universe_count": 2990, "counts": {"complete": 33, "partial": 1391, "unknown": 1565}}
    research["observation_progress"] = {"drafts": 20, "frozen": 0}
    research["watch_plans"] = [
        {"report_date": "2026-12-02", "target_session": "2026-12-03", "ticker": ticker}
        for ticker in ("2330.TW", "2468.TW", "6163.TWO", "6140.TWO", "2317.TW") for _ in range(4)
    ]

    for part in render_report_brief(title="摘要", context=context):
        assert "日 K 1,930／1,930 檔普通股就緒" in part
        assert "分鐘研究名冊 2,990 檔，完整 33 檔" in part and "未知 1,565 檔" in part
        assert "本次盤中追蹤通過分鐘品質檢查 0／2 檔" in part
        assert "日 K 研究符合觀察條件 1 檔。東洋（4105.TWO）" in part
        assert "計畫觸發價 88.00，追價上限 89.32，計畫失效價 80.90" in part
        assert "多策略盤後研究涵蓋 5 檔普通股，共 20 份草稿，0 份已凍結" in part


def test_breadth_compares_only_saved_same_source_at_same_close():
    context = _context()
    current = {"date": "2026-12-02", "status": "partial", "source": "fubon_neo", "valid_count": 1918,
               "universe_count": 1951, "observed_up_pct": 32.59, "data_cutoff": "2026-12-02T13:30:00+08:00",
               "up": 625, "down": 1147, "unchanged": 146}
    prior = {**current, "date": "2026-12-01", "data_cutoff": "2026-12-01T05:30:00Z",
             "valid_count": 1916, "observed_up_pct": 7.52}
    context["decision_feedback"] = {
        "intraday": {"market_breadth": current},
        "breadth_history": [
            prior,
            {**prior, "source": "other", "observed_up_pct": 88},
            {**prior, "data_cutoff": "2026-12-01T12:30:00+08:00", "observed_up_pct": 78},
            {**prior, "date": "2026-12-03", "data_cutoff": "2026-12-03T13:30:00+08:00", "observed_up_pct": 99},
        ],
    }

    for part in render_report_brief(title="摘要", context=context):
        assert "普通股收盤樣本 1,918 檔，漲 625、跌 1,147、平 146，上漲占比 32.59%" in part
        assert "7.52%（1,916 檔樣本）" in part
        assert all(percentage not in part for percentage in ("88.00%", "78.00%", "99.00%"))

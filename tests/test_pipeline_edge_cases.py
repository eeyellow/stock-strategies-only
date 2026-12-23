import gspread
import pandas as pd
import pytest

import main as main_mod
import premarket as premarket_mod
from scripts import migrate_sheet_zh as mig
from stock_strategies import evaluate as eval_mod
from stock_strategies import holdings, performance, presentation, sheet
from tests.test_sheet_zh import _FakeSpreadsheet, _FakeWs


def _make_px(days: int = 30, base: float = 100.0) -> pd.DataFrame:
    dates = pd.date_range("2026-10-01", periods=days, freq="B").strftime("%Y-%m-%d").tolist()
    return pd.DataFrame(
        [(d, base, base + 1, base - 1, base, 1000) for d in dates],
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def _set_required_env(monkeypatch):
    for k in ("FINMIND_TOKEN", "GOOGLE_SHEET_ID", "GOOGLE_CREDS_JSON", "LINE_CHANNEL_ACCESS_TOKEN", "LINE_USER_ID"):
        monkeypatch.setenv(k, "test-val")


def test_main_runs_multi_strategy_pipeline_and_sends_single_message(monkeypatch):
    _set_required_env(monkeypatch)
    monkeypatch.setattr(main_mod.time, "sleep", lambda *_: None)

    watchlist = [
        {"stock_id": "2330", "name": "台積電", "category": "半導體業", "strategy": "保守型策略"},
        {"stock_id": "00981A", "name": "主動統一台股增長", "category": "ETF", "strategy": "長期策略"},
        {"stock_id": "2855", "name": "統一證", "category": "金融保險", "strategy": ""},
        {"stock_id": "2002", "name": "中鋼", "category": "鋼鐵工業", "strategy": "不存在的策略"},
    ]
    strategies = [
        {"id": "default", "name": "預設策略", "params": {"market_filter_enabled": True, "market_filter_ma_period": 20, "stop_loss": 0.08, "target_return": 0.10, "hold_days": 20}},
        {"id": "conservative", "name": "保守型策略", "params": {"market_filter_enabled": True, "market_filter_ma_period": 20, "stop_loss": 0.05, "target_return": 0.08, "hold_days": 15}},
        {"id": "long", "name": "長期策略", "params": {"market_filter_enabled": True, "market_filter_ma_period": 60, "stop_loss": 0.08, "target_return": 0.15, "hold_days": 90}},
    ]
    monkeypatch.setattr(main_mod, "read_watchlist", lambda: watchlist)
    monkeypatch.setattr(main_mod, "list_strategies", lambda: strategies)

    seen_periods = []

    def fake_market_state(ma_period=20):
        seen_periods.append(ma_period)
        return {"bullish": ma_period != 20, "note": f"MA{ma_period} state"}

    monkeypatch.setattr(main_mod, "get_market_state", fake_market_state)
    monkeypatch.setattr(main_mod, "get_night_session", lambda: None)
    monkeypatch.setattr(main_mod, "night_filter_note", lambda _: "夜盤中性")

    seen_eval = {}

    def fake_evaluate(sid, name, strategy=None):
        seen_eval[sid] = strategy["id"] if strategy else None
        return {
            "stock_id": sid,
            "name": name,
            "action": "BUY",
            "signal_score": 75.0,
            "strategy_id": strategy["id"],
            "strategy_name": strategy["name"],
            "market_filter_enabled": True,
            "market_filter_ma_period": strategy["params"]["market_filter_ma_period"],
            "entry_price": 100,
            "stop_loss_price": 92,
            "target_price": 110,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": [],
            "components": {"fundamental_pass": True, "tech_score": 70, "backtest_winrate": 0.7, "backtest_samples": 20},
        }

    monkeypatch.setattr(main_mod, "evaluate", fake_evaluate)
    monkeypatch.setattr(main_mod, "append_signals", lambda *_: None)
    monkeypatch.setattr(main_mod, "read_performance", lambda: [])
    monkeypatch.setattr(main_mod, "update_performance", lambda *_: [])
    monkeypatch.setattr(main_mod, "write_performance", lambda *_: None)
    # 即使已完成追蹤 >= 5 筆，也不可額外發送第 2 則推播
    monkeypatch.setattr(main_mod, "perf_summary", lambda *_: {"count": 6, "winrate_t20": 66.7, "avg_t20": 3.5, "hit_target": 4, "hit_stop": 1})

    captured_holding_strats = {}
    monkeypatch.setattr(main_mod, "read_holdings", lambda: [{"stock_id": "2330", "entry_date": "2026-12-01", "entry_price": 100}])
    monkeypatch.setattr(main_mod, "fetch_futures", lambda days=420: pd.DataFrame())
    monkeypatch.setattr(main_mod, "get_index_history", lambda *a, **k: pd.DataFrame())

    def fake_eval_holdings(items, strategy_by_stock_id=None):
        captured_holding_strats.update(strategy_by_stock_id or {})
        return [{"stock_id": "2330", "name": "台積電", "action": "HOLD", "ret_pct": 1.0}]

    monkeypatch.setattr(main_mod, "evaluate_holdings", fake_eval_holdings)
    monkeypatch.setattr(main_mod, "upload_daily_report", lambda *a, **k: None)  # 模擬上傳失敗仍要發通知

    sent = []
    monkeypatch.setattr(main_mod, "send_notifications", lambda msgs: sent.append(msgs))

    main_mod.main()

    assert seen_eval == {
        "2330": "conservative",
        "00981A": "long",
        "2855": "default",
        "2002": "default",
    }
    assert sorted(seen_periods) == [20, 60]
    assert captured_holding_strats["2330"]["id"] == "conservative"
    assert len(sent) == 1
    assert len(sent[0]) == 1  # 固定單則精簡推播
    assert "持股監控" in sent[0][0]
    assert "完整報告" not in sent[0][0]


def test_main_continues_when_holdings_and_performance_fail(monkeypatch):
    _set_required_env(monkeypatch)
    monkeypatch.setattr(main_mod, "read_watchlist", lambda: [])
    monkeypatch.setattr(main_mod, "list_strategies", lambda: [])
    monkeypatch.setattr(main_mod, "get_market_state", lambda ma_period=20: {"bullish": True, "note": "ok"})
    monkeypatch.setattr(main_mod, "get_night_session", lambda: None)
    monkeypatch.setattr(main_mod, "night_filter_note", lambda _: "")
    monkeypatch.setattr(main_mod, "append_signals", lambda *_: None)
    monkeypatch.setattr(main_mod, "read_performance", lambda: (_ for _ in ()).throw(RuntimeError("perf boom")))
    monkeypatch.setattr(main_mod, "read_holdings", lambda: (_ for _ in ()).throw(RuntimeError("hold boom")))
    monkeypatch.setattr(main_mod, "fetch_futures", lambda days=420: (_ for _ in ()).throw(RuntimeError("nv boom")))
    monkeypatch.setattr(main_mod, "upload_daily_report", lambda *a, **k: "https://example.workers.dev/r/2026-12-23")

    sent = []
    monkeypatch.setattr(main_mod, "send_notifications", lambda msgs: sent.append(msgs))

    main_mod.main()
    assert len(sent) == 1
    assert len(sent[0]) == 1
    assert "https://example.workers.dev/r/2026-12-23" in sent[0][0]


def test_premarket_uploads_with_premarket_type_and_handles_missing_data(monkeypatch):
    _set_required_env(monkeypatch)
    monkeypatch.setattr(premarket_mod, "get_night_session", lambda: None)
    monkeypatch.setattr(premarket_mod, "read_latest_signals", lambda limit=300: (_ for _ in ()).throw(RuntimeError("sheet err")))

    captured = {}

    def fake_upload(html_content, date_str=None, report_type="daily"):
        captured["date_str"] = date_str
        captured["report_type"] = report_type
        return f"https://example.workers.dev/p/{date_str}"

    sent = []
    monkeypatch.setattr(premarket_mod, "upload_daily_report", fake_upload)
    monkeypatch.setattr(premarket_mod, "send_notifications", lambda msgs: sent.append(msgs))

    premarket_mod.main()
    assert captured["report_type"] == "premarket"
    assert len(captured["date_str"]) == 10
    assert len(sent) == 1 and len(sent[0]) == 1
    assert "夜盤資料暫時取不到" in sent[0][0]


def test_evaluate_holdings_dedupes_fetch_sorts_and_handles_errors(monkeypatch):
    monkeypatch.setattr(holdings.time, "sleep", lambda *_: None)
    calls = []

    def fake_px(sid, years=1):
        calls.append(sid)
        if sid == "ERR1":
            raise RuntimeError("api down")
        return _make_px(days=25, base=100.0)

    monkeypatch.setattr(holdings, "get_price_history", fake_px)
    items = [
        {"stock_id": "2330", "entry_date": "2026/11/02", "entry_price": "100", "stop_loss_pct": "5%", "shares": "1,000"},
        {"stock_id": "2330", "entry_date": "2026.10.01", "entry_price": "100"},  # 持有滿 20 日 → SELL
        {"stock_id": "ERR1", "entry_date": "2026-10-01", "entry_price": 50},
    ]
    res = holdings.evaluate_holdings(items)
    assert calls == ["2330", "ERR1"]  # 2330 兩筆部位只抓一次價量
    assert res[0]["action"] == "SELL"
    assert res[-1]["action"] == "ERROR"


def test_performance_legacy_fallback_dedup_and_sticky_flags(monkeypatch):
    px = _make_px(days=25, base=100.0)
    monkeypatch.setattr(performance, "get_price_history", lambda *a, **k: px)

    # 舊紀錄不含策略欄位 → 退回 CONFIG 預設（20日）且保留已標記的 hit_target='Y'
    legacy = [{
        "signal_date": px.iloc[0]["date"],
        "stock_id": "2330",
        "name": "台積電",
        "entry_close": 100,
        "entry_open": "",
        "t5_date": "", "t5_close": "", "t5_ret": "",
        "t10_date": "", "t10_close": "", "t10_ret": "",
        "t20_date": "", "t20_close": "", "t20_ret": "",
        "hit_target": "Y",
        "hit_stop": "",
        "status": "追蹤中",
    }]
    today_buy = [{"date": px.iloc[0]["date"], "stock_id": "2330", "name": "台積電", "action": "BUY", "entry_price": 100}]
    updated = performance.update_performance(legacy, today_buy)
    assert len(updated) == 1  # 同日同股不重複新增
    assert updated[0]["hit_target"] == "Y"  # sticky 不被覆蓋成 N
    assert updated[0]["hit_stop"] == "N"
    assert updated[0]["status"] == "完成"

    # summary 對只有 t20_ret 的舊完成紀錄仍能統計
    stats = performance.summary([{"status": "完成", "t20_ret": 5.0, "hit_target": "Y", "hit_stop": "N"}])
    assert stats == {
        "count": 1,
        "winrate_t20": 100.0,
        "avg_t20": 5.0,
        "hit_target": 1,
        "hit_stop": 0,
        "first_tp": 0,
        "first_sl": 0,
        "first_timeout": 0,
    }
    assert performance.summary([])["count"] == 0


def test_supplementary_metrics_partial_failure_and_nan(monkeypatch):
    monkeypatch.setenv("FINMIND_TOKEN", "tok")
    monkeypatch.setattr(eval_mod, "get_valuation", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("val down")))
    monkeypatch.setattr(
        eval_mod,
        "get_month_revenue",
        lambda *a, **k: pd.DataFrame([{"revenue_year": 2026, "revenue_month": 11, "yoy": float("nan")}]),
    )
    assert eval_mod._fetch_supplementary_metrics("2330") == {}

    monkeypatch.setattr(
        eval_mod,
        "get_valuation",
        lambda *a, **k: pd.DataFrame([{"date": "2026-12-22", "per": float("nan"), "pbr": 3.5, "dividend_yield": 2.1}]),
    )
    assert eval_mod._fetch_supplementary_metrics("2330") == {"pb": 3.5, "dividend_yield": 2.1}


def test_watchlist_add_reenable_remove_and_latest_signals_order(monkeypatch):
    ws = _FakeWs(
        sheet.SHEET_WATCHLIST,
        [
            sheet.WATCHLIST_HEADERS,
            ["2330 台積電", "2330", "台積電", "半導體業", "啟用", "預設策略"],
            ["2855 統一證", "2855", "統一證", "金融保險", "停用", "預設策略"],
        ],
    )
    sig_ws = _FakeWs(
        sheet.SHEET_SIGNALS,
        [
            sheet.SIGNALS_HEADERS,
            ["2026-12-21", "2330", "台積電", "WATCH", 60],
            ["2026-12-22", "2330", "台積電", "BUY", 75],
            ["2026-12-23", "2855", "統一證", "SKIP", 40],
        ],
    )
    ss = _FakeSpreadsheet([ws, sig_ws])
    monkeypatch.setattr(sheet, "get_gsheet", lambda: ss)

    assert sheet.add_to_watchlist("2330", "台積電")["status"] == "exists"
    assert sheet.add_to_watchlist("2855", "統一證")["status"] == "reenabled"
    assert ws._values[2][4] == "啟用"

    assert sheet.remove_from_watchlist("2330")["status"] == "disabled"
    assert ws._values[1][4] == "停用"
    assert sheet.remove_from_watchlist("9999")["status"] == "not_found"

    latest = sheet.read_latest_signals(limit=2)
    assert [r["date"] for r in latest] == ["2026-12-23", "2026-12-22"]


def test_presentation_all_sentiment_branches_and_edge_cases():
    assert presentation.market_sentiment_info([])[1] == "neutral"
    assert presentation.market_sentiment_info([{"trend": {"chg_5d": 2, "above_ma20": True}}])[1] == "bull"
    assert presentation.market_sentiment_info([
        {"trend": {"chg_5d": 2, "above_ma20": False}},
        {"trend": {"chg_5d": 1, "above_ma20": False}},
        {"trend": {"chg_5d": -1, "above_ma20": False}},
    ])[1] == "warn"
    assert presentation.market_sentiment_info([
        {"trend": {"chg_5d": 1, "above_ma20": False}},
        {"trend": {"chg_5d": -1, "above_ma20": False}},
    ])[1] == "caution"
    assert presentation.market_sentiment_info([{"trend": {"chg_5d": -2, "above_ma20": False}}])[1] == "bear"

    ranked = presentation.rank_sectors([{"stock_id": "9999", "action": "BUY"}], [])
    assert ranked == [{"category": "其他", "count": 1, "avg_chg_5d": 0.0, "buy": 1, "watch": 0}]

    assert presentation.fmt_price("abc") == "abc"
    assert presentation.fmt_winrate("bad") == "bad"
    assert presentation.explain_action_reason({
        "signal_score": 60,
        "risk_notes": ["大盤跌破月線，自動降為 WATCH"],
        "components": {"fundamental_pass": True, "tech_score": 45},
    }) == "大盤跌破月線，自動降為 WATCH / 技術分僅45(<50) / 綜合分60(<65)"


def test_migrate_sheet_zh_is_idempotent_on_second_run(monkeypatch):
    wl = _FakeWs("Watchlist", [["stock_id", "name", "category", "enabled"], ["2330", "台積電", "AI", "TRUE"]], sheet_id=1)
    sig = _FakeWs("Signals", [["date", "stock_id", "action"]], sheet_id=2)
    perf = _FakeWs("Performance", [["signal_date", "stock_id", "hit_target", "hit_stop", "status"]], sheet_id=3)
    hold = _FakeWs("Holdings", [["stock_id", "entry_price", "status"]], sheet_id=4)
    ss = _FakeSpreadsheet([wl, sig, perf, hold])

    monkeypatch.setattr(mig, "get_gsheet", lambda: ss)
    mig.migrate()
    first_count = len(ss.worksheets())
    mig.migrate()
    assert len(ss.worksheets()) == first_count

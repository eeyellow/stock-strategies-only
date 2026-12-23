"""階段一基礎資料補強測試：point-in-time 財報、估值/籌碼快照、三重障礙首觸標記、表頭自動擴充。"""
import pandas as pd

from stock_strategies import data as data_mod
from stock_strategies import evaluate as eval_mod
from stock_strategies import performance, report, sheet
from tests.test_sheet_zh import _FakeSpreadsheet, _FakeWs


def test_get_fundamental_respects_as_of_publish_deadline(monkeypatch):
    # 2025 年財報發布上限為 2026-03-31
    fs = pd.DataFrame([
        {"date": "2024-03-31", "type": "EPS", "value": 10.0},
        {"date": "2024-06-30", "type": "EPS", "value": 10.0},
        {"date": "2024-09-30", "type": "EPS", "value": 10.0},
        {"date": "2024-12-31", "type": "EPS", "value": 10.0},
        {"date": "2025-03-31", "type": "EPS", "value": 12.0},
        {"date": "2025-06-30", "type": "EPS", "value": 12.0},
        {"date": "2025-09-30", "type": "EPS", "value": 12.0},
        {"date": "2025-12-31", "type": "EPS", "value": 12.0},
    ])
    captured = {}

    def _fake_cached(dataset, sid, start, end_date=None):
        captured[dataset] = end_date
        return fs

    monkeypatch.setattr(data_mod, "fetch_finmind_cached", _fake_cached)
    early = data_mod.get_fundamental("2330", as_of="2026-03-15")
    assert 2024 in early["eps"]
    assert 2025 not in early["eps"]
    assert captured["TaiwanStockFinancialStatements"] == "2026-03-15"

    after = data_mod.get_fundamental("2330", as_of="2026-04-01")
    assert 2025 in after["eps"]
    assert after["eps"][2025] == 48.0


def test_fetch_supplementary_metrics_passes_as_of_and_collects_chips(monkeypatch):
    monkeypatch.setenv("FINMIND_TOKEN", "fake")
    seen_as_of = {}

    def _rec(name, df):
        def _fn(sid, start, as_of=None):
            seen_as_of[name] = as_of
            return df
        return _fn

    monkeypatch.setattr(eval_mod, "get_valuation", _rec("val", pd.DataFrame([{"per": 18.5, "pbr": 4.2, "dividend_yield": 2.3}])))
    monkeypatch.setattr(eval_mod, "get_month_revenue", _rec("rev", pd.DataFrame([{"revenue_year": 2026, "revenue_month": 11, "yoy": 0.25}])))
    monkeypatch.setattr(
        eval_mod,
        "get_institutional",
        _rec("inst", pd.DataFrame([
            {"date": f"2026-12-{d:02d}", "foreign_net": 1000, "trust_net": 500, "total_net": 1600}
            for d in range(10, 16)
        ])),
    )
    monkeypatch.setattr(eval_mod, "get_margin", _rec("margin", pd.DataFrame([{"short_margin_ratio": 0.1234}])))
    monkeypatch.setattr(eval_mod, "get_shareholding", _rec("sh", pd.DataFrame([{"foreign_ratio": 72.345}])))

    m = eval_mod._fetch_supplementary_metrics("2330", as_of="2026-12-22", is_etf_flag=False)
    assert all(v == "2026-12-22" for v in seen_as_of.values())
    assert m["inst_5d_net"] == 8000  # 只取最近 5 日
    assert m["foreign_5d_net"] == 5000
    assert m["trust_5d_net"] == 2500
    assert m["short_margin_ratio"] == 12.34
    assert m["foreign_ratio"] == 72.34 or m["foreign_ratio"] == 72.35

    # ETF 略過估值／月營收，但仍保留籌碼欄位
    seen_as_of.clear()
    m_etf = eval_mod._fetch_supplementary_metrics("0050", as_of="2026-12-22", is_etf_flag=True)
    assert "val" not in seen_as_of and "rev" not in seen_as_of
    assert m_etf["inst_5d_net"] == 8000
    assert "pe" not in m_etf


def test_performance_first_barrier_conservative_tiebreak_and_timeout(monkeypatch):
    dates = pd.date_range("2026-10-01", periods=25, freq="B").strftime("%Y-%m-%d").tolist()
    # 案例 1：第 2 天 (index=2) 盤中同時觸及 TP (+10%) 與 SL (-8%) → 保守先判 SL
    rows_both = [(d, 100.0, 101.0, 99.0, 100.0, 1000) for d in dates]
    rows_both[2] = (dates[2], 100.0, 112.0, 90.0, 101.0, 1000)
    px_both = pd.DataFrame(rows_both, columns=["date", "open", "high", "low", "close", "volume"])
    monkeypatch.setattr(performance, "get_price_history", lambda sid, years=1: px_both)

    rec = [{
        "signal_date": dates[0], "stock_id": "2330", "name": "台積電",
        "entry_close": 100, "entry_open": "", "status": "追蹤中",
        "target_pct": 10.0, "stop_loss_pct": 8.0, "hold_days": 10,
    }]
    out = performance.update_performance(rec, [])[0]
    assert out["hit_target"] == "Y"
    assert out["hit_stop"] == "Y"
    assert out["first_barrier"] == "SL"
    assert out["first_barrier_day"] == 2
    assert out["first_barrier_ret"] == -8.0

    # 案例 2：第 3 天先觸 TP
    rows_tp = [(d, 100.0, 101.0, 99.0, 100.0, 1000) for d in dates]
    rows_tp[3] = (dates[3], 100.0, 111.0, 99.0, 105.0, 1000)
    rows_tp[5] = (dates[5], 100.0, 101.0, 90.0, 92.0, 1000)
    px_tp = pd.DataFrame(rows_tp, columns=["date", "open", "high", "low", "close", "volume"])
    monkeypatch.setattr(performance, "get_price_history", lambda sid, years=1: px_tp)
    out_tp = performance.update_performance([{**rec[0]}], [])[0]
    assert out_tp["first_barrier"] == "TP"
    assert out_tp["first_barrier_day"] == 3
    assert out_tp["first_barrier_ret"] == 10.0

    # 案例 3：皆未觸及 → TIMEOUT，摘要計數正確
    rows_to = [(d, 100.0, 102.0, 98.0, 103.0, 1000) for d in dates]
    px_to = pd.DataFrame(rows_to, columns=["date", "open", "high", "low", "close", "volume"])
    monkeypatch.setattr(performance, "get_price_history", lambda sid, years=1: px_to)
    out_to = performance.update_performance([{**rec[0]}], [])[0]
    assert out_to["first_barrier"] == "TIMEOUT"
    assert out_to["first_barrier_day"] == 10
    assert out_to["first_barrier_ret"] == 3.0

    st = performance.summary([out, out_tp, out_to])
    assert st["first_sl"] == 1
    assert st["first_tp"] == 1
    assert st["first_timeout"] == 1


def test_append_signals_expands_old_headers_non_destructively(monkeypatch):
    old_headers = sheet.SIGNALS_HEADERS[:14]
    ws = _FakeWs(
        sheet.SHEET_SIGNALS,
        [old_headers, ["2026-12-20", "2330", "台積電", "WATCH", 77, 2100, 1932, 2310, 1.25, 20, 0.7, 100, "", ""]],
        col_count=14,
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([ws]))
    sheet.append_signals([{
        "date": "2026-12-23", "stock_id": "2330", "name": "台積電", "action": "WATCH",
        "signal_score": 78, "entry_price": 2150, "stop_loss_price": 1978, "target_price": 2365,
        "risk_reward_ratio": 1.25, "position_size_pct": 20, "strategy_id": "default", "risk_notes": [],
        "components": {
            "backtest_winrate": 0.73, "backtest_samples": 200, "tech_signals": ["KD黃金交叉"],
            "pe": 21.5, "pb": 5.8, "dividend_yield": 1.9, "revenue_yoy": 30.1,
            "inst_5d_net": 5000, "short_margin_ratio": 8.2, "foreign_ratio": 72.1,
            "volatility": {"small_pct": 1.2, "big_pct": 2.8, "atr_pct": 2.1},
        },
    }])
    assert ws.col_count == len(sheet.SIGNALS_HEADERS)
    assert ws._values[0] == sheet.SIGNALS_HEADERS
    assert len(ws._values[1]) == 14  # 舊列完好保留
    assert ws._values[2][sheet.SIGNALS_HEADERS.index("策略ID")] == "default"
    assert ws._values[2][sheet.SIGNALS_HEADERS.index("三大法人5日淨額")] == 5000
    assert ws._values[2][sheet.SIGNALS_HEADERS.index("ATR14%")] == 2.1

    # HTML 報告也會顯示籌碼 chips 與首觸障礙統計
    doc = report.render_daily_report_html(
        [{
            "stock_id": "2330", "name": "台積電", "action": "WATCH", "signal_score": 78,
            "components": {"fundamental_pass": True, "tech_score": 70, "inst_5d_net": 5000, "short_margin_ratio": 8.2, "foreign_ratio": 72.1},
        }],
        perf_stats={"count": 6, "winrate_t20": 66.7, "avg_t20": 3.2, "hit_target": 3, "hit_stop": 1, "first_tp": 3, "first_sl": 1, "first_timeout": 2},
    )
    assert "法人5日" in doc and "券資比 8.2%" in doc and "外資持股 72.1%" in doc
    assert "先停利 3 筆 / 先停損 1 筆 / 到期 2 筆" in doc

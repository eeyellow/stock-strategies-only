import pandas as pd

from stock_strategies import evaluate as eval_mod
from stock_strategies import holdings, market, notify, performance, report


def _make_daily_px(days: int = 35, start_price: float = 100.0, peak: float | None = None) -> pd.DataFrame:
    dates = pd.date_range("2026-10-01", periods=days, freq="B").strftime("%Y-%m-%d").tolist()
    rows = []
    for i, d in enumerate(dates):
        hi = peak if (peak is not None and i == 3) else start_price + 1
        rows.append((d, start_price, hi, start_price - 1, start_price, 1000))
    return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])


def test_apply_market_filter_respects_per_strategy_ma_period():
    results = [
        {"stock_id": "2330", "action": "BUY", "market_filter_enabled": True, "market_filter_ma_period": 20, "risk_notes": []},
        {"stock_id": "2002", "action": "BUY", "market_filter_enabled": True, "market_filter_ma_period": 60, "risk_notes": []},
        {"stock_id": "2855", "action": "BUY", "market_filter_enabled": False, "market_filter_ma_period": 20, "risk_notes": []},
    ]
    states = {
        20: {"bullish": False, "note": "🔴 加權跌破 20 日線"},
        60: {"bullish": True, "note": "🟢 加權站上 60 日線"},
    }
    downgraded = market.apply_market_filter(results, states[20], market_states=states)
    assert downgraded == 1
    assert results[0]["action"] == "WATCH"
    assert results[0]["risk_notes"] == ["大盤跌破月線，自動降為 WATCH"]
    assert results[1]["action"] == "BUY"
    assert results[2]["action"] == "BUY"

    # 60 日線轉空時，標註正確天數
    states[60] = {"bullish": False, "note": "🔴 加權跌破 60 日線"}
    downgraded2 = market.apply_market_filter(results, states[20], market_states=states)
    assert downgraded2 == 1
    assert results[1]["action"] == "WATCH"
    assert results[1]["risk_notes"] == ["大盤跌破 60 日線，自動降為 WATCH"]


def test_evaluate_holding_inherits_strategy_defaults_and_allows_override():
    px = _make_daily_px(days=25, start_price=100.0)
    entry_date = px.iloc[0]["date"]
    conservative = {
        "name": "保守型策略",
        "params": {"stop_loss": 0.05, "target_return": 0.08, "hold_days": 15},
    }
    # 留空 → 繼承 conservative (-5% / +8% / 15日)，已持有 24 日應到期出場
    res = holdings.evaluate_holding(
        {"stock_id": "2330", "entry_date": entry_date, "entry_price": 100},
        px,
        strategy=conservative,
    )
    assert res["stop_loss_pct"] == 5.0
    assert res["target_pct"] == 8.0
    assert res["max_hold_days"] == 15
    assert res["strategy_name"] == "保守型策略"
    assert res["action"] == "SELL"
    assert any("到期" in r for r in res["reasons"])

    # 手動覆寫 → 優先於策略預設
    res_override = holdings.evaluate_holding(
        {
            "stock_id": "2330",
            "entry_date": entry_date,
            "entry_price": 100,
            "stop_loss_pct": 3,
            "target_pct": 25,
            "max_hold_days": 60,
        },
        px,
        strategy=conservative,
    )
    assert res_override["stop_loss_pct"] == 3.0
    assert res_override["target_pct"] == 25.0
    assert res_override["max_hold_days"] == 60
    assert res_override["action"] == "HOLD"


def test_performance_tracks_per_strategy_hold_days_and_targets(monkeypatch):
    px = _make_daily_px(days=30, start_price=100.0, peak=109.0)  # 高點 +9%，觸及 8% 但未達 10%
    monkeypatch.setattr(performance, "get_price_history", lambda sid, years=1: px)

    sig_date = px.iloc[0]["date"]
    # 新增一筆 conservative (15日 / 停利 8% / 停損 5%) 的 BUY 紀錄
    created = performance.update_performance(
        [],
        [{
            "date": sig_date,
            "stock_id": "2330",
            "name": "台積電",
            "action": "BUY",
            "entry_price": 100,
            "strategy_name": "保守型策略",
            "target_pct": 8.0,
            "stop_loss_pct": 5.0,
            "hold_days": 15,
        }],
    )
    assert len(created) == 1
    assert created[0]["hold_days"] == 15
    assert created[0]["target_pct"] == 8.0

    # 再跑一次更新：應依 15 日到期填上 exit_date / exit_ret，並判定 hit_target == 'Y'
    updated = performance.update_performance(created, [])
    rec = updated[0]
    assert rec["status"] == "完成"
    assert rec["hit_target"] == "Y"
    assert rec["hit_stop"] == "N"
    assert rec["exit_date"] == px.iloc[16]["date"]
    assert rec["exit_ret"] == 0.0

    stats = performance.summary(updated)
    assert stats["count"] == 1
    assert stats["hit_target"] == 1


def test_fetch_supplementary_metrics_graceful_and_populated(monkeypatch):
    monkeypatch.delenv("FINMIND_TOKEN", raising=False)
    assert eval_mod._fetch_supplementary_metrics("2330") == {}

    monkeypatch.setenv("FINMIND_TOKEN", "fake")
    monkeypatch.setattr(
        eval_mod,
        "get_valuation",
        lambda *a, **k: pd.DataFrame([{"date": "2026-12-22", "per": 21.34, "pbr": 5.82, "dividend_yield": 1.9}]),
    )
    monkeypatch.setattr(
        eval_mod,
        "get_month_revenue",
        lambda *a, **k: pd.DataFrame([{"revenue_year": 2026, "revenue_month": 11, "yoy": 0.324}]),
    )
    monkeypatch.setattr(eval_mod, "get_institutional", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(eval_mod, "get_margin", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(eval_mod, "get_shareholding", lambda *a, **k: pd.DataFrame())
    m = eval_mod._fetch_supplementary_metrics("2330", as_of="2026-12-22")
    assert m == {
        "pe": 21.34,
        "pb": 5.82,
        "dividend_yield": 1.9,
        "revenue_yoy": 32.4,
        "revenue_period": "2026/11",
    }


def test_report_and_summary_show_extra_market_notes_metrics_and_rule_table():
    s_default = {
        "stock_id": "2330",
        "name": "台積電",
        "action": "WATCH",
        "signal_score": 77.8,
        "strategy_id": "default",
        "strategy_name": "預設策略",
        "stop_loss_pct": 8.0,
        "target_pct": 10.0,
        "entry_price": 2195,
        "stop_loss_price": 2019.4,
        "target_price": 2414.5,
        "risk_reward_ratio": 1.25,
        "position_size_pct": 20.0,
        "risk_notes": ["大盤跌破 60 日線，自動降為 WATCH"],
        "strategy_params": {
            "eps_threshold": 5.0,
            "roe_threshold": 15.0,
            "backtest_years": 3,
            "hold_days": 20,
            "stop_loss_pct": 8.0,
            "target_pct": 10.0,
            "min_total_score_for_buy": 65,
            "weight_fundamental": 0.3,
            "weight_technical": 0.3,
            "weight_backtest": 0.4,
            "market_filter_enabled": True,
            "market_filter_ma_period": 20,
        },
        "components": {
            "fundamental_pass": True,
            "tech_score": 62,
            "backtest_winrate": 0.73,
            "backtest_samples": 211,
            "pe": 21.3,
            "pb": 5.8,
            "dividend_yield": 1.9,
            "revenue_yoy": 32.4,
            "revenue_period": "2026/11",
        },
    }
    s_long = {
        **s_default,
        "stock_id": "2002",
        "name": "中鋼",
        "strategy_id": "s-cf230017",
        "strategy_name": "長期價值存股穩健策略",
        "strategy_params": {
            **s_default["strategy_params"],
            "hold_days": 90,
            "target_pct": 15.0,
            "market_filter_ma_period": 60,
        },
    }
    market_info = {
        "note": "🔴 加權跌破 20 日線",
        "extra_notes": ["🟢 加權站上 60 日線"],
    }
    msg = notify.format_daily_summary([s_default, s_long], market=market_info, report_date="2026/12/23")
    assert "加權站上 60 日線" in msg
    assert "大盤跌破 60 日線降級" in msg

    doc = report.render_daily_report_html([s_default, s_long], market=market_info, report_date="2026/12/23")
    assert "PE 21.3" in doc
    assert "PB 5.8" in doc
    assert "殖利率 1.9%" in doc
    assert "+32.4%" in doc
    assert "今日採用策略規則總覽（2 組）" in doc
    assert "長期價值存股穩健策略" in doc
    assert "60日線" in doc
    assert "90日" in doc

import numpy as np
import pandas as pd

from stock_strategies import night_session, night_validation as nv, notify, report, sheet
from tests.test_sheet_zh import _FakeSpreadsheet, _FakeWs


def test_compute_dynamic_thresholds_fallback_and_percentiles():
    # 樣本不足 → 退回 CONFIG 固定預設
    fb = nv.compute_dynamic_thresholds([0.1, 0.2, 0.3], min_samples=60)
    assert fb["mode"] == "固定預設"
    assert fb["small"] == 0.5
    assert fb["big"] == 1.5

    # 足夠樣本：1..100 平均分布的絕對值，P40 ≈ 0.40、P80 ≈ 0.80 (受 clamp & min_gap 保護)
    vals = [x * 0.02 for x in range(1, 101)]  # 0.02% ~ 2.00%
    vals.extend([float("nan"), float("inf")])  # 應被安全忽略
    th = nv.compute_dynamic_thresholds(vals, window=100, min_samples=60)
    assert th["mode"] == "動態(100日)"
    assert th["samples"] == 100
    assert th["small"] == round(float(np.percentile(vals[:100], 40)), 2)
    assert th["big"] == round(float(np.percentile(vals[:100], 80)), 2)
    assert th["big"] >= th["small"] + nv.MIN_GAP_BETWEEN_SMALL_AND_BIG


def test_compute_stock_volatility_thresholds_regimes():
    assert nv.compute_stock_volatility_thresholds(pd.DataFrame()) is None

    dates = pd.date_range("2026-06-01", periods=80, freq="B")
    # 低波動股票（每日約 ±0.5%）
    low_prices = [100.0 * (1.005 if i % 2 == 0 else 0.995) for i in range(80)]
    low_df = pd.DataFrame({"date": dates, "close": low_prices, "atr": [1.0] * 80})
    low_vol = nv.compute_stock_volatility_thresholds(low_df)
    assert low_vol["regime"] == "低波動"
    assert low_vol["atr_pct"] is not None
    assert low_vol["suggested_stop_pct"] >= 3.0

    # 高波動股票（每日約 ±4.5%）
    high_prices = [100.0 * (1.045 if i % 2 == 0 else 0.955) for i in range(80)]
    high_df = pd.DataFrame({"date": dates, "close": high_prices, "atr": [5.0] * 80})
    high_vol = nv.compute_stock_volatility_thresholds(high_df)
    assert high_vol["regime"] == "高波動"
    assert high_vol["big_pct"] > low_vol["big_pct"]


def test_build_night_validation_records_alignment_and_summary():
    dates = pd.date_range("2026-08-03", periods=20, freq="B").strftime("%Y-%m-%d").tolist()
    rng = np.random.default_rng(42)
    night_pcts = rng.normal(0, 1.0, size=20).round(2)
    # 讓加權開盤跳空與同日夜盤高度正相關（模擬 lag=0 正確對齊）
    taiex_rows = []
    prev = 20000.0
    night_rows = []
    for i, d in enumerate(dates):
        gap = float(night_pcts[i]) * 0.8 + (0.1 if i % 2 == 0 else -0.1)
        tx_open = round(prev * (1 + gap / 100), 2)
        tx_close = round(tx_open * (0.995 if gap > 0 else 1.005), 2)  # 開高走低／開低走高
        taiex_rows.append({"date": d, "open": tx_open, "high": max(tx_open, tx_close) + 10, "low": min(tx_open, tx_close) - 10, "close": tx_close})
        night_rows.append({"date": d, "contract_date": "202609", "trading_session": "after_market", "close": tx_open, "spread": round(gap * 200), "spread_per": float(night_pcts[i]), "volume": 50000})
        # 價差單應被過濾掉
        night_rows.append({"date": d, "contract_date": "202609/202610", "trading_session": "after_market", "close": 100, "spread": 0, "spread_per": 99.0, "volume": 999999})
        prev = tx_close

    night_df = pd.DataFrame(night_rows)
    taiex_df = pd.DataFrame(taiex_rows)

    align = nv.check_date_alignment_correlation(night_df, taiex_df)
    assert align["lag_0_corr"] > 0.8
    assert abs(align["lag_1_corr"]) < align["lag_0_corr"]

    records = nv.build_night_validation_records(night_df, taiex_df, window=250, min_samples=60)
    assert len(records) == 19  # 第一日無前收可算跳空
    assert all(r["contract"] == "202609" for r in records)

    stats = nv.summarize_night_validation(records)
    assert stats["count"] == 19
    assert stats["open_hit_rate"] is not None
    assert stats["corr_open"] > 0.8
    assert len(stats["by_label"]) > 0


def test_apply_night_filter_uses_dynamic_threshold_and_stock_volatility():
    # 動態門檻設為 -1.0%，因此 -1.2% 即使未達舊的 -1.5% 也應觸發降級
    night_crash = {
        "pct": -1.2,
        "label": "大跌",
        "emoji": "🔴",
        "bias": "bear",
        "small_threshold": 0.4,
        "big_threshold": 1.0,
        "threshold_mode": "動態(250日)",
    }
    stocks = [{"stock_id": "2330", "action": "BUY", "risk_notes": []}]
    assert night_session.apply_night_filter(stocks, night_crash) == 1
    assert stocks[0]["action"] == "WATCH"
    assert "門檻 -1%" in stocks[0]["risk_notes"][0]

    # 小幅下跌（平盤內），但已超過低波動股自身常態波動 (±0.3%) → 加提醒不降級
    night_mild = {
        "pct": -0.35,
        "label": "平盤",
        "emoji": "⚪",
        "bias": "flat",
        "small_threshold": 0.5,
        "big_threshold": 1.5,
    }
    stocks2 = [{"stock_id": "2412", "action": "BUY", "risk_notes": [], "components": {"volatility": {"small_pct": 0.3}}}]
    assert night_session.apply_night_filter(stocks2, night_mild) == 0
    assert stocks2[0]["action"] == "BUY"
    assert any("常態波動" in n for n in stocks2[0]["risk_notes"])


def test_night_validation_sheet_upsert_and_report_rendering(monkeypatch):
    ss = _FakeSpreadsheet([])
    monkeypatch.setattr(sheet, "get_gsheet", lambda: ss)

    rec1 = {"date": "2026-12-22", "night_pct": -0.5, "predicted_label": "小跌", "open_hit": "Y", "close_hit": "N", "actual_open_gap_pct": -0.4, "pattern": "開低走高"}
    rec1_upd = {**rec1, "open_hit": "N"}
    rec2 = {"date": "2026-12-23", "night_pct": 1.2, "predicted_label": "小漲", "open_hit": "Y", "close_hit": "Y", "actual_open_gap_pct": 0.9, "pattern": "開高走高"}

    sheet.upsert_night_validation(rec1)
    sheet.upsert_night_validation(rec1_upd)
    all_recs = sheet.upsert_night_validation(rec2)
    assert len(all_recs) == 2
    assert [r["date"] for r in all_recs] == ["2026-12-22", "2026-12-23"]
    assert all_recs[0]["open_hit"] == "N"

    stats = nv.summarize_night_validation(all_recs)
    doc = report.render_daily_report_html(
        [{
            "stock_id": "2330",
            "name": "台積電",
            "action": "WATCH",
            "signal_score": 70,
            "entry_price": 2195,
            "stop_loss_price": 2019,
            "target_price": 2414,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20,
            "components": {
                "fundamental_pass": True,
                "tech_score": 65,
                "backtest_winrate": 0.7,
                "backtest_samples": 100,
                "volatility": {"small_pct": 1.2, "big_pct": 2.8, "atr_pct": 2.3, "regime": "中波動"},
            },
        }],
        night_stats=stats,
        report_date="2026/12/23",
    )
    assert "盤前夜盤驗證統計" in doc
    assert "中波動 ±1.2%/±2.8%｜ATR 2.3%" in doc

    pm_summary = notify.format_premarket_summary(
        {"date": "2026-12-23", "pct": 0.8, "spread": 200, "label": "小漲", "emoji": "🟢", "bias": "bull", "direction": "偏多", "small_threshold": 0.42, "big_threshold": 1.28, "threshold_mode": "動態(250日)"},
        [],
    )
    assert "門檻 ±0.42%/±1.28%" in pm_summary

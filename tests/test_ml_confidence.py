"""階段二訊號信心機率模型測試：三重障礙、Purged Walk-Forward 抗洩漏、自我把關與報告整合。"""
import numpy as np
import pandas as pd

from stock_strategies import ml_confidence as mlc
from stock_strategies import notify, report


def test_label_triple_barrier_deducts_cost_and_conservative_tiebreak():
    dates = pd.date_range("2026-01-01", periods=15, freq="B").strftime("%Y-%m-%d").tolist()
    # 同日觸及 TP 與 SL → 保守判 SL
    rows = [(d, 100.0, 101.0, 99.0, 100.0, 1000) for d in dates]
    rows[2] = (dates[2], 100.0, 115.0, 88.0, 102.0, 1000)
    px = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    lbl = mlc.label_triple_barrier(px, 0, hold_days=5, target_return=0.10, stop_loss=0.08, round_trip_cost=0.005)
    assert lbl is not None
    assert lbl["barrier"] == "SL"
    assert lbl["y"] == 0
    assert abs(lbl["net_ret"] - (-0.085)) < 1e-9

    # TIMEOUT 但淨報酬僅 +0.3% < 交易成本 0.5% → 扣完轉負，y=0
    rows_flat = [(d, 100.0, 101.0, 99.0, 100.3, 1000) for d in dates]
    px_flat = pd.DataFrame(rows_flat, columns=["date", "open", "high", "low", "close", "volume"])
    lbl_flat = mlc.label_triple_barrier(px_flat, 0, hold_days=5, target_return=0.10, stop_loss=0.08, round_trip_cost=0.005)
    assert lbl_flat is not None
    assert lbl_flat["barrier"] == "TIMEOUT"
    assert lbl_flat["net_ret"] < 0
    assert lbl_flat["y"] == 0


def test_walk_forward_activates_on_separable_signal_and_disables_on_noise():
    rng = np.random.default_rng(42)
    n = 240
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    exit_dates = dates + pd.Timedelta(days=10)

    # 可區分訊號資料集：tech_score 與 chg_5d 高時明顯更容易贏
    x_strong = rng.normal(0, 1, size=n)
    logits = 2.2 * x_strong
    probs = 1 / (1 + np.exp(-logits))
    y = (rng.uniform(0, 1, size=n) < probs).astype(int)
    net_ret = np.where(y == 1, 0.085, -0.065)

    good_df = pd.DataFrame({
        "stock_id": ["2330"] * n,
        "signal_date": dates.strftime("%Y-%m-%d"),
        "exit_date": exit_dates.strftime("%Y-%m-%d"),
        "hold_days": 10,
        "tech_score": x_strong,
        "ma20_dist_pct": x_strong * 0.5,
        "ma60_dist_pct": rng.normal(0, 1, n),
        "bb_pos": rng.normal(0.5, 0.2, n),
        "k_val": rng.uniform(0, 1, n),
        "kd_spread": rng.normal(0, 0.1, n),
        "chg_5d": x_strong * 1.2,
        "chg_20d": rng.normal(0, 2, n),
        "vol_ratio": rng.uniform(0.6, 1.8, n),
        "atr_pct": rng.uniform(1.0, 3.0, n),
        "market_ma20_dist_pct": rng.normal(0, 1, n),
        "y": y,
        "net_ret": net_ret,
    })

    model, summary = mlc.evaluate_walk_forward(good_df, min_train_samples=60, min_oos_samples=30)
    assert model is not None
    assert summary["status"] == "active"
    assert summary["enabled"] is True
    assert summary["auc"] >= 0.70
    assert summary["brier"] < summary["baseline_brier"]
    assert summary["filtered_avg_net_ret"] > summary["base_avg_net_ret"]

    # 純雜訊資料集 → 必須安全關閉（insufficient_edge），不誤導使用者
    noise_y = rng.integers(0, 2, size=n)
    noise_df = good_df.copy()
    for col in mlc.FEATURE_NAMES:
        noise_df[col] = rng.normal(0, 1, size=n)
    noise_df["y"] = noise_y
    noise_df["net_ret"] = np.where(noise_y == 1, 0.05, -0.055)

    _, noise_summary = mlc.evaluate_walk_forward(noise_df, min_train_samples=60, min_oos_samples=30)
    assert noise_summary["enabled"] is False
    assert noise_summary["status"] == "insufficient_edge"


def test_purge_gap_prevents_overlapping_exit_dates():
    # 所有訓練事件的 exit_date 若故意延後跨越驗證區間，必須被 purge 掉
    dates = pd.date_range("2024-01-01", periods=100, freq="B")
    df = pd.DataFrame({
        "stock_id": ["2330"] * 100,
        "signal_date": dates.strftime("%Y-%m-%d"),
        # 所有事件的 exit_date 都拖到最後一天，沒有任何事件能在 val_start 前結束
        "exit_date": [dates[-1].strftime("%Y-%m-%d")] * 100,
        "hold_days": 20,
        **{col: np.linspace(-1, 1, 100) for col in mlc.FEATURE_NAMES},
        "y": [0, 1] * 50,
        "net_ret": [-0.05, 0.05] * 50,
    })
    model, summary = mlc.evaluate_walk_forward(df, min_train_samples=30, min_oos_samples=10)
    assert model is None
    assert summary["status"] == "collecting"
    assert summary["oos_samples"] == 0


def test_report_and_notify_render_confidence_metrics():
    stock = {
        "stock_id": "2330",
        "name": "台積電",
        "action": "BUY",
        "signal_score": 78.5,
        "entry_price": 2100,
        "stop_loss_price": 1932,
        "target_price": 2310,
        "risk_reward_ratio": 1.25,
        "position_size_pct": 20.0,
        "confidence_prob": 68.4,
        "confidence_status": "active",
        "confidence_auc": 0.64,
        "components": {"fundamental_pass": True, "tech_score": 72, "backtest_winrate": 0.72, "backtest_samples": 120},
    }
    ml_summary = {
        "status": "active",
        "enabled": True,
        "total_events": 420,
        "oos_samples": 180,
        "auc": 0.642,
        "base_avg_net_ret": 1.2,
        "filtered_avg_net_ret": 3.4,
        "round_trip_cost_pct": 0.5,
        "reason": "已通過 Purged Walk-Forward 驗證",
    }
    msg = notify.format_daily_summary([stock], report_date="2026/12/23")
    assert "信心68%" in msg

    doc = report.render_daily_report_html([stock], report_date="2026/12/23", ml_summary=ml_summary)
    assert "訊號信心機率" in doc
    assert "信心機率 68.4%" in doc
    assert "0.642" in doc
    assert "+3.40%" in doc

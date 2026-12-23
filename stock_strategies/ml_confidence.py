"""階段二：訊號信心機率模型（純 NumPy L2 邏輯迴歸 + Triple-Barrier + Purged Walk-Forward）。

設計原則：
1. 零額外重型套件（僅使用 numpy / pandas，避免 CI 與排程安裝膨脹）。
2. 不取代既有 V3.2 規則，而是對「技術訊號觸發日」估計扣除台股來回交易成本 (0.5%) 後
   先觸及停利（或到期正報酬）的校準機率。
3. 嚴格防前視偏差：
   - 所有特徵僅使用 signal_date <= t 的歷史資料。
   - 訓練／驗證採 expanding purged walk-forward，兩者之間強制保留 purge 隔離帶。
   - 缺值中位數填補與標準化一律僅在 training fold 擬合。
4. 自我把關（Self-gating）：只有在樣本外同時滿足最小樣本數、AUC >= 0.55、
   Brier 優於基準常數率、且篩選後平均淨報酬優於未篩選時，才標記為 active。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .config import CONFIG
from .data import get_price_history
from .datasources import get_index_history
from .indicators import add_indicators, tech_score_at
from .loader import merge_params

ROUND_TRIP_COST = 0.005  # 台股來回手續費 + 證交稅保守估計 0.5%
HIGH_CONF_THRESHOLD = 0.55

FEATURE_NAMES: tuple[str, ...] = (
    "tech_score",
    "ma20_dist_pct",
    "ma60_dist_pct",
    "bb_pos",
    "k_val",
    "kd_spread",
    "chg_5d",
    "chg_20d",
    "vol_ratio",
    "atr_pct",
    "market_ma20_dist_pct",
)


def _safe_float(v: Any) -> float:
    try:
        x = float(v)
        return x if np.isfinite(x) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _extract_feature_row(
    px: pd.DataFrame,
    idx: int,
    params: dict,
    market_dist_map: dict[str, float] | None = None,
) -> dict[str, float]:
    """萃取第 idx 個交易日收盤當下可得的純歷史特徵（無 look-ahead）。"""
    row = px.iloc[idx]
    close = _safe_float(row.get("close"))
    ts = tech_score_at(row, params)["score"]

    ma20 = _safe_float(row.get("ma20"))
    ma60 = _safe_float(row.get("ma60"))
    bb_up = _safe_float(row.get("bb_upper"))
    bb_lo = _safe_float(row.get("bb_lower"))
    k = _safe_float(row.get("k"))
    d = _safe_float(row.get("d"))
    atr = _safe_float(row.get("atr"))

    ma20_dist = (close / ma20 - 1) * 100 if (close > 0 and np.isfinite(ma20) and ma20 > 0) else np.nan
    ma60_dist = (close / ma60 - 1) * 100 if (close > 0 and np.isfinite(ma60) and ma60 > 0) else np.nan
    bb_width = bb_up - bb_lo if (np.isfinite(bb_up) and np.isfinite(bb_lo)) else np.nan
    bb_pos = (close - bb_lo) / bb_width if (np.isfinite(bb_width) and bb_width > 0) else np.nan
    k_val = k / 100.0 if np.isfinite(k) else np.nan
    kd_spread = (k - d) / 100.0 if (np.isfinite(k) and np.isfinite(d)) else np.nan

    chg_5d = (close / _safe_float(px.iloc[idx - 5].get("close")) - 1) * 100 if idx >= 5 else np.nan
    chg_20d = (close / _safe_float(px.iloc[idx - 20].get("close")) - 1) * 100 if idx >= 20 else np.nan

    vol_5 = pd.to_numeric(px["volume"].iloc[max(0, idx - 4): idx + 1], errors="coerce").mean()
    vol_20 = pd.to_numeric(px["volume"].iloc[max(0, idx - 19): idx + 1], errors="coerce").mean()
    vol_ratio = float(vol_5 / vol_20) if (np.isfinite(vol_20) and vol_20 > 0) else np.nan
    atr_pct = (atr / close) * 100 if (close > 0 and np.isfinite(atr)) else np.nan

    date_str = pd.to_datetime(row.get("date")).strftime("%Y-%m-%d")
    mkt_dist = market_dist_map.get(date_str, np.nan) if market_dist_map else np.nan

    return {
        "tech_score": float(ts) / 100.0,
        "ma20_dist_pct": ma20_dist,
        "ma60_dist_pct": ma60_dist,
        "bb_pos": bb_pos,
        "k_val": k_val,
        "kd_spread": kd_spread,
        "chg_5d": chg_5d,
        "chg_20d": chg_20d,
        "vol_ratio": vol_ratio,
        "atr_pct": atr_pct,
        "market_ma20_dist_pct": mkt_dist,
    }


def _build_market_dist_map(index_df: pd.DataFrame | None) -> dict[str, float]:
    if index_df is None or index_df.empty or "close" not in index_df.columns:
        return {}
    df = index_df.copy().sort_values("date").reset_index(drop=True)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["ma20"] = df["close"].rolling(20).mean()
    df["dist"] = (df["close"] / df["ma20"] - 1) * 100
    df["date_str"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    out: dict[str, float] = {}
    for d, v in zip(df["date_str"], df["dist"]):
        if np.isfinite(v):
            out[str(d)] = float(v)
    return out


def label_triple_barrier(
    px: pd.DataFrame,
    signal_idx: int,
    hold_days: int,
    target_return: float,
    stop_loss: float,
    round_trip_cost: float = ROUND_TRIP_COST,
) -> dict[str, Any] | None:
    """以第 signal_idx+1 日開盤進場，逐日掃描最多 hold_days 日。

    同日若同時觸及停利與停損，保守先判停損（與 backtest.py 一致）。
    """
    entry_idx = signal_idx + 1
    if entry_idx >= len(px):
        return None
    entry_open = _safe_float(px.iloc[entry_idx].get("open"))
    if not np.isfinite(entry_open) or entry_open <= 0:
        return None

    future_end = entry_idx + 1 + hold_days
    if future_end > len(px):
        return None  # 尚不足完整持有期，避免截斷偏誤

    tp_price = entry_open * (1 + target_return)
    sl_price = entry_open * (1 - stop_loss)

    barrier = "TIMEOUT"
    gross_ret = 0.0
    exit_day = hold_days
    exit_date = pd.to_datetime(px.iloc[future_end - 1].get("date")).strftime("%Y-%m-%d")

    for step in range(hold_days):
        bar = px.iloc[entry_idx + 1 + step]
        lo = _safe_float(bar.get("low"))
        hi = _safe_float(bar.get("high"))
        if np.isfinite(lo) and lo <= sl_price:
            barrier = "SL"
            gross_ret = -stop_loss
            exit_day = step + 1
            exit_date = pd.to_datetime(bar.get("date")).strftime("%Y-%m-%d")
            break
        if np.isfinite(hi) and hi >= tp_price:
            barrier = "TP"
            gross_ret = target_return
            exit_day = step + 1
            exit_date = pd.to_datetime(bar.get("date")).strftime("%Y-%m-%d")
            break

    if barrier == "TIMEOUT":
        last_close = _safe_float(px.iloc[future_end - 1].get("close"))
        if not np.isfinite(last_close) or last_close <= 0:
            return None
        gross_ret = last_close / entry_open - 1.0

    net_ret = gross_ret - round_trip_cost
    y = 1 if (barrier == "TP" or (barrier == "TIMEOUT" and net_ret > 0)) else 0
    return {
        "barrier": barrier,
        "gross_ret": float(gross_ret),
        "net_ret": float(net_ret),
        "exit_day": int(exit_day),
        "exit_date": exit_date,
        "y": int(y),
    }


def build_event_dataset(
    stock_frames: dict[str, pd.DataFrame],
    index_df: pd.DataFrame | None = None,
    strategy_by_stock_id: dict[str, dict | None] | None = None,
    *,
    round_trip_cost: float = ROUND_TRIP_COST,
) -> pd.DataFrame:
    """從多檔個股歷史日 K 建立嚴格無前視偏差的 Triple-Barrier 事件資料集。"""
    market_map = _build_market_dist_map(index_df)
    strat_map = strategy_by_stock_id or {}
    rows: list[dict[str, Any]] = []

    for sid, raw_px in stock_frames.items():
        if raw_px is None or len(raw_px) < 100:
            continue
        params = merge_params(strat_map.get(sid))
        hold_days = int(params.get("hold_days", CONFIG["hold_days"]))
        min_tech = int(params.get("min_tech_score_for_signal", CONFIG["min_tech_score_for_signal"]))
        tp = float(params.get("target_return", CONFIG["target_return"]))
        sl = float(params.get("stop_loss", CONFIG["stop_loss"]))

        px = raw_px.sort_values("date").reset_index(drop=True)
        if "ma20" not in px.columns or "atr" not in px.columns:
            px = add_indicators(px)

        last_signal_idx = len(px) - hold_days - 2
        if last_signal_idx < 60:
            continue

        for i in range(60, last_signal_idx + 1):
            if tech_score_at(px.iloc[i], params)["score"] < min_tech:
                continue
            label = label_triple_barrier(
                px, i, hold_days=hold_days, target_return=tp, stop_loss=sl,
                round_trip_cost=round_trip_cost,
            )
            if label is None:
                continue
            feats = _extract_feature_row(px, i, params, market_map)
            sig_date = pd.to_datetime(px.iloc[i]["date"]).strftime("%Y-%m-%d")
            rows.append({
                "stock_id": str(sid),
                "signal_date": sig_date,
                "hold_days": hold_days,
                **feats,
                **label,
            })

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(["signal_date", "stock_id"]).reset_index(drop=True)


def build_latest_feature_vector(
    raw_px: pd.DataFrame,
    index_df: pd.DataFrame | None = None,
    strategy: dict | None = None,
) -> dict[str, float] | None:
    """為單檔個股最新一個交易日建立即時推論特徵向量。"""
    if raw_px is None or len(raw_px) < 65:
        return None
    params = merge_params(strategy)
    px = raw_px.sort_values("date").reset_index(drop=True)
    if "ma20" not in px.columns or "atr" not in px.columns:
        px = add_indicators(px)
    market_map = _build_market_dist_map(index_df)
    return _extract_feature_row(px, len(px) - 1, params, market_map)


def _sigmoid(z: np.ndarray) -> np.ndarray:
    z_clip = np.clip(z, -35.0, 35.0)
    return 1.0 / (1.0 + np.exp(-z_clip))


@dataclass
class LogisticConfidenceModel:
    """純 NumPy L2 正則化邏輯迴歸（以 training-fold 統計量做填補與標準化）。"""

    feature_names: tuple[str, ...]
    l2_reg: float = 5.0
    max_iter: int = 25
    medians_: np.ndarray | None = None
    means_: np.ndarray | None = None
    stds_: np.ndarray | None = None
    weights_: np.ndarray | None = None
    intercept_: float = 0.0

    def _transform(self, X_raw: np.ndarray) -> np.ndarray:
        assert self.medians_ is not None and self.means_ is not None and self.stds_ is not None
        X = np.array(X_raw, dtype=float, copy=True)
        for j in range(X.shape[1]):
            bad = ~np.isfinite(X[:, j])
            if np.any(bad):
                X[bad, j] = self.medians_[j]
        X = (X - self.means_) / self.stds_
        return np.clip(X, -5.0, 5.0)

    def fit(self, X_raw: np.ndarray, y: np.ndarray) -> "LogisticConfidenceModel":
        X_arr = np.asarray(X_raw, dtype=float)
        y_arr = np.asarray(y, dtype=float)
        n, d = X_arr.shape

        medians = np.zeros(d, dtype=float)
        for j in range(d):
            col = X_arr[:, j]
            finite = col[np.isfinite(col)]
            medians[j] = float(np.median(finite)) if len(finite) else 0.0
        self.medians_ = medians

        X_imp = X_arr.copy()
        for j in range(d):
            bad = ~np.isfinite(X_imp[:, j])
            if np.any(bad):
                X_imp[bad, j] = medians[j]

        self.means_ = X_imp.mean(axis=0)
        stds = X_imp.std(axis=0)
        stds[stds < 1e-8] = 1.0
        self.stds_ = stds

        X = self._transform(X_arr)
        p0 = float(np.clip(y_arr.mean(), 1e-4, 1 - 1e-4))
        w = np.zeros(d, dtype=float)
        b = float(np.log(p0 / (1.0 - p0)))

        # Newton-Raphson / IRLS（僅正則化權重 w，不懲罰截距 b）
        reg_diag = np.diag([0.0] + [self.l2_reg] * d)
        X_design = np.column_stack([np.ones(n), X])
        theta = np.concatenate([[b], w])

        for _ in range(self.max_iter):
            p = _sigmoid(X_design @ theta)
            s = np.clip(p * (1.0 - p), 1e-6, 0.25)
            grad = X_design.T @ (p - y_arr) + reg_diag @ theta
            H = (X_design.T * s) @ X_design + reg_diag + np.eye(d + 1) * 1e-6
            try:
                step = np.linalg.solve(H, grad)
            except np.linalg.LinAlgError:
                break
            theta = theta - step
            if np.max(np.abs(step)) < 1e-6:
                break

        self.intercept_ = float(theta[0])
        self.weights_ = theta[1:].astype(float)
        return self

    def predict_proba(self, X_raw: np.ndarray) -> np.ndarray:
        assert self.weights_ is not None
        X = self._transform(np.asarray(X_raw, dtype=float))
        return _sigmoid(X @ self.weights_ + self.intercept_)

    def predict_one(self, feat_dict: dict[str, float]) -> float:
        row = np.array([[_safe_float(feat_dict.get(name)) for name in self.feature_names]], dtype=float)
        return float(self.predict_proba(row)[0])


def compute_roc_auc(y_true: np.ndarray, y_score: np.ndarray) -> float | None:
    """純 NumPy rank-sum 計算 ROC-AUC（對平手取平均秩）。"""
    y = np.asarray(y_true, dtype=int)
    s = np.asarray(y_score, dtype=float)
    pos = y == 1
    neg = y == 0
    n_pos = int(pos.sum())
    n_neg = int(neg.sum())
    if n_pos == 0 or n_neg == 0:
        return None
    order = np.argsort(s)
    ranks = np.empty_like(order, dtype=float)
    i = 0
    n = len(s)
    while i < n:
        j = i
        while j + 1 < n and s[order[j + 1]] == s[order[i]]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    rank_sum_pos = float(ranks[pos].sum())
    return (rank_sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def evaluate_walk_forward(
    dataset: pd.DataFrame,
    *,
    feature_names: tuple[str, ...] = FEATURE_NAMES,
    n_splits: int = 3,
    min_train_samples: int = 60,
    min_oos_samples: int = 30,
    l2_reg: float = 5.0,
    high_conf_threshold: float = HIGH_CONF_THRESHOLD,
) -> tuple[LogisticConfidenceModel | None, dict[str, Any]]:
    """執行 expanding purged walk-forward 驗證並回傳最終模型與摘要報告。

    purge 條件：訓練集中所有事件的「實際出場日 exit_date」必須嚴格小於驗證集
    的「最小 signal_date」，從根本上消除重疊持有視窗造成的標籤洩漏！
    """
    summary: dict[str, Any] = {
        "status": "collecting",
        "enabled": False,
        "total_events": int(len(dataset)) if dataset is not None else 0,
        "oos_samples": 0,
        "auc": None,
        "brier": None,
        "baseline_brier": None,
        "base_winrate": None,
        "base_avg_net_ret": None,
        "filtered_count": 0,
        "filtered_winrate": None,
        "filtered_avg_net_ret": None,
        "threshold": high_conf_threshold,
        "round_trip_cost_pct": round(ROUND_TRIP_COST * 100, 2),
        "reason": "",
    }
    if dataset is None or len(dataset) < min_train_samples + 10:
        summary["reason"] = f"歷史事件樣本不足（{len(dataset) if dataset is not None else 0} 筆）"
        return None, summary

    df = dataset.copy()
    df["sig_dt"] = pd.to_datetime(df["signal_date"])
    if "exit_date" in df.columns:
        df["exit_dt"] = pd.to_datetime(df["exit_date"])
    else:
        df["exit_dt"] = df["sig_dt"] + pd.to_timedelta(df.get("hold_days", 20) * 1.5, unit="D")
    df = df.sort_values(["sig_dt", "stock_id"]).reset_index(drop=True)

    unique_dates = sorted(df["sig_dt"].unique())
    if len(unique_dates) < n_splits + 5:
        summary["reason"] = "獨立交易日數不足以切分 walk-forward 區間"
        return None, summary

    # 把後 50% 的交易日切成 n_splits 個連續驗證折
    first_val_pos = max(len(unique_dates) // 2, 1)
    val_chunks = [c for c in np.array_split(unique_dates[first_val_pos:], n_splits) if len(c) > 0]

    oos_y: list[int] = []
    oos_p: list[float] = []
    oos_r: list[float] = []
    oos_base_p: list[float] = []

    for chunk in val_chunks:
        val_start = pd.Timestamp(chunk[0])
        val_end = pd.Timestamp(chunk[-1])
        # Purged train set：出場日必須早於驗證集首日，絕不重疊持有期
        train_df = df[df["exit_dt"] < val_start]
        val_df = df[(df["sig_dt"] >= val_start) & (df["sig_dt"] <= val_end)]
        if len(train_df) < min_train_samples or val_df.empty:
            continue
        if train_df["y"].nunique() < 2:
            continue

        X_tr = train_df[list(feature_names)].to_numpy(dtype=float)
        y_tr = train_df["y"].to_numpy(dtype=int)
        X_va = val_df[list(feature_names)].to_numpy(dtype=float)
        y_va = val_df["y"].to_numpy(dtype=int)
        r_va = val_df["net_ret"].to_numpy(dtype=float)

        model = LogisticConfidenceModel(feature_names=feature_names, l2_reg=l2_reg).fit(X_tr, y_tr)
        preds = model.predict_proba(X_va)
        base_rate = float(y_tr.mean())

        oos_y.extend(y_va.tolist())
        oos_p.extend(preds.tolist())
        oos_r.extend(r_va.tolist())
        oos_base_p.extend([base_rate] * len(y_va))

    n_oos = len(oos_y)
    summary["oos_samples"] = n_oos
    if n_oos < min_oos_samples:
        summary["status"] = "collecting"
        summary["reason"] = f"樣本外驗證事件僅 {n_oos} 筆（門檻 {min_oos_samples} 筆）"
        return None, summary

    y_arr = np.asarray(oos_y, dtype=int)
    p_arr = np.asarray(oos_p, dtype=float)
    r_arr = np.asarray(oos_r, dtype=float)
    bp_arr = np.asarray(oos_base_p, dtype=float)

    auc = compute_roc_auc(y_arr, p_arr)
    brier = float(np.mean((p_arr - y_arr) ** 2))
    base_brier = float(np.mean((bp_arr - y_arr) ** 2))
    base_wr = float(y_arr.mean() * 100)
    base_ret = float(r_arr.mean() * 100)

    mask = p_arr >= high_conf_threshold
    f_cnt = int(mask.sum())
    f_wr = float(y_arr[mask].mean() * 100) if f_cnt else None
    f_ret = float(r_arr[mask].mean() * 100) if f_cnt else None

    summary.update({
        "auc": round(auc, 3) if auc is not None else None,
        "brier": round(brier, 4),
        "baseline_brier": round(base_brier, 4),
        "base_winrate": round(base_wr, 1),
        "base_avg_net_ret": round(base_ret, 2),
        "filtered_count": f_cnt,
        "filtered_winrate": round(f_wr, 1) if f_wr is not None else None,
        "filtered_avg_net_ret": round(f_ret, 2) if f_ret is not None else None,
    })

    if (
        auc is not None
        and auc >= 0.55
        and brier < base_brier
        and f_cnt >= 10
        and f_ret is not None
        and f_ret > base_ret
    ):
        summary["status"] = "active"
        summary["enabled"] = True
        summary["reason"] = "已通過 Purged Walk-Forward 驗證（優於基準且扣成本後報酬改善）"
    else:
        summary["status"] = "insufficient_edge"
        summary["enabled"] = False
        reasons = []
        if auc is None or auc < 0.55:
            reasons.append(f"AUC {summary['auc']} < 0.55")
        if brier >= base_brier:
            reasons.append(f"Brier {summary['brier']} ≥ 基準 {summary['baseline_brier']}")
        if f_cnt < 10:
            reasons.append(f"高信心樣本 {f_cnt} < 10")
        elif f_ret is not None and f_ret <= base_ret:
            reasons.append(f"篩選後淨報酬 {f_ret:+.2f}% ≤ 基準 {base_ret:+.2f}%")
        summary["reason"] = "尚未穩定勝過基準（" + "、".join(reasons) + "），僅供參考"

    # 用全部已完結歷史事件擬合最新部署模型
    final_model = None
    if df["y"].nunique() >= 2:
        final_model = LogisticConfidenceModel(feature_names=feature_names, l2_reg=l2_reg).fit(
            df[list(feature_names)].to_numpy(dtype=float),
            df["y"].to_numpy(dtype=int),
        )
    return final_model, summary


def score_signals_daily(
    results: list[dict],
    strategy_by_stock_id: dict[str, dict | None] | None = None,
    *,
    years: int = 3,
    index_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """每日排程自動重訓與推論（直接重用快取 parquet，失敗安全降級）。

    將 `confidence_prob` / `confidence_status` / `confidence_auc` 寫入每檔 result dict，
    並回傳 ml_summary 供 HTML 報告與推播摘要使用。
    """
    strat_map = strategy_by_stock_id or {}
    stock_frames: dict[str, pd.DataFrame] = {}
    for r in results:
        sid = str(r.get("stock_id", "")).strip()
        if not sid:
            continue
        try:
            px = get_price_history(sid, years=years)
        except Exception:
            continue
        if px is not None and len(px) >= 100:
            stock_frames[sid] = px

    if index_df is None:
        try:
            index_df = get_index_history("TAIEX")
        except Exception:
            index_df = pd.DataFrame()

    dataset = build_event_dataset(stock_frames, index_df=index_df, strategy_by_stock_id=strat_map)
    model, ml_summary = evaluate_walk_forward(dataset)

    if model is not None:
        for r in results:
            sid = str(r.get("stock_id", "")).strip()
            px = stock_frames.get(sid)
            if px is None:
                continue
            feat = build_latest_feature_vector(px, index_df=index_df, strategy=strat_map.get(sid))
            if feat is None:
                continue
            prob = round(model.predict_one(feat) * 100, 1)
            r["confidence_prob"] = prob
            r["confidence_status"] = ml_summary["status"]
            r["confidence_auc"] = ml_summary["auc"]
    return ml_summary

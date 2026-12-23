"""夜盤動態波動門檻、個股動態波動與盤前 vs 盤後驗證統計模組。

設計原則：
- 動態門檻採「過去 N 日（不含當日）|漲跌幅| 的百分位數」，避免極端黑天鵝把
  標準差拉爆整年，同時嚴格避免未來資訊（point-in-time）。
  - 小漲／小跌門檻 (small)：第 40 百分位（最平靜的 ~40% 交易日視為平盤）
  - 大漲／大跌門檻 (big)：  第 80 百分位（最劇烈的 ~20% 交易日視為大漲／大跌）
- 歷史樣本數不足 min_samples（預設 60 日）時，安全退回 CONFIG 固定預設值。
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from .config import CONFIG

DEFAULT_NIGHT_WINDOW = 250
DEFAULT_STOCK_VOL_WINDOW = 120
DEFAULT_MIN_SAMPLES = 60

NIGHT_SMALL_PERCENTILE = 40
NIGHT_BIG_PERCENTILE = 80
SMALL_CLAMP = (0.25, 1.50)
BIG_CLAMP = (0.80, 4.00)
MIN_GAP_BETWEEN_SMALL_AND_BIG = 0.30

STOCK_SMALL_CLAMP = (0.50, 4.00)
STOCK_BIG_CLAMP = (1.50, 9.50)
STOCK_MIN_GAP = 0.50

BIAS_ZH = {"bull": "偏多", "bear": "偏空", "flat": "中性"}


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def compute_dynamic_thresholds(
    pct_history: list[float] | pd.Series,
    *,
    window: int = DEFAULT_NIGHT_WINDOW,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    small_pct: int = NIGHT_SMALL_PERCENTILE,
    big_pct: int = NIGHT_BIG_PERCENTILE,
    fallback_small: float | None = None,
    fallback_big: float | None = None,
    small_clamp: tuple[float, float] = SMALL_CLAMP,
    big_clamp: tuple[float, float] = BIG_CLAMP,
    min_gap: float = MIN_GAP_BETWEEN_SMALL_AND_BIG,
) -> dict[str, Any]:
    """依歷史漲跌幅（%）計算動態 small / big 門檻（不含當日）。"""
    fb_small = float(CONFIG.get("night_gap_small", 0.5) if fallback_small is None else fallback_small)
    fb_big = float(CONFIG.get("night_gap_big", 1.5) if fallback_big is None else fallback_big)

    cleaned = []
    for v in pct_history:
        try:
            f = abs(float(v))
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            cleaned.append(f)

    recent = cleaned[-window:] if window > 0 else cleaned
    if len(recent) < min_samples:
        return {
            "small": round(fb_small, 2),
            "big": round(fb_big, 2),
            "mode": "固定預設",
            "samples": len(recent),
        }

    arr = np.asarray(recent, dtype=float)
    small = round(_clamp(float(np.percentile(arr, small_pct)), small_clamp[0], small_clamp[1]), 2)
    big_raw = float(np.percentile(arr, big_pct))
    big = round(_clamp(max(big_raw, small + min_gap), big_clamp[0], big_clamp[1]), 2)
    return {
        "small": small,
        "big": big,
        "mode": f"動態({len(recent)}日)",
        "samples": len(recent),
    }


def compute_stock_volatility_thresholds(
    px: pd.DataFrame,
    *,
    window: int = DEFAULT_STOCK_VOL_WINDOW,
    min_samples: int = 40,
) -> dict[str, Any] | None:
    """計算個股自身的動態波動門檻（依近 N 日 |日報酬%| 分位數與 ATR%）。"""
    if px is None or px.empty or "close" not in px.columns:
        return None
    closes = pd.to_numeric(px["close"], errors="coerce").dropna()
    if len(closes) < min_samples + 1:
        return None
    daily_ret_pct = closes.pct_change().dropna() * 100.0
    th = compute_dynamic_thresholds(
        daily_ret_pct.tolist(),
        window=window,
        min_samples=min_samples,
        fallback_small=1.0,
        fallback_big=2.5,
        small_clamp=STOCK_SMALL_CLAMP,
        big_clamp=STOCK_BIG_CLAMP,
        min_gap=STOCK_MIN_GAP,
    )

    atr_pct = None
    last_close = float(closes.iloc[-1])
    if "atr" in px.columns and last_close > 0:
        last_atr = px["atr"].iloc[-1]
        if last_atr is not None and pd.notna(last_atr):
            atr_pct = round(float(last_atr) / last_close * 100.0, 2)

    big = th["big"]
    if big >= 4.0:
        regime = "高波動"
    elif big >= 2.5:
        regime = "中波動"
    else:
        regime = "低波動"

    return {
        "small_pct": th["small"],
        "big_pct": th["big"],
        "atr_pct": atr_pct,
        "suggested_stop_pct": round(min(15.0, max(3.0, atr_pct * 2.0)), 1) if atr_pct is not None else None,
        "regime": regime,
        "mode": th["mode"],
        "samples": th["samples"],
    }


def _classify_intraday_pattern(open_gap_pct: float, intraday_pct: float) -> str:
    if open_gap_pct >= 0.1:
        return "開高走低" if intraday_pct < 0 else "開高走高"
    if open_gap_pct <= -0.1:
        return "開低走高" if intraday_pct > 0 else "開低走低"
    return "平盤震盪"


def _is_direction_hit(bias: str, actual_pct: float, flat_band: float) -> str:
    if bias == "bull":
        return "Y" if actual_pct > 0 else "N"
    if bias == "bear":
        return "Y" if actual_pct < 0 else "N"
    return "Y" if abs(actual_pct) <= flat_band else "N"


def build_night_validation_records(
    night_df: pd.DataFrame,
    taiex_df: pd.DataFrame,
    *,
    window: int = DEFAULT_NIGHT_WINDOW,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> list[dict[str, Any]]:
    """將台指期夜盤歷史與加權指數開／收盤對齊，產生 point-in-time 驗證紀錄。

    假設 FinMind `TaiwanFuturesDaily` 的 `after_market` session 以「結束日」標記，
    對應同一日期早上 09:00 開盤與 13:30 收盤的加權指數。
    """
    from .night_session import classify_gap

    if night_df is None or night_df.empty or taiex_df is None or taiex_df.empty:
        return []

    tx = taiex_df.copy()
    tx["date_str"] = pd.to_datetime(tx["date"]).dt.strftime("%Y-%m-%d")
    for col in ("open", "high", "low", "close"):
        if col in tx.columns:
            tx[col] = pd.to_numeric(tx[col], errors="coerce")
    tx = tx.dropna(subset=["open", "close"]).sort_values("date_str").reset_index(drop=True)
    tx["prev_close"] = tx["close"].shift(1)
    tx = tx.dropna(subset=["prev_close"]).reset_index(drop=True)
    tx_by_date = {row["date_str"]: row for _, row in tx.iterrows()}

    nd = night_df.copy()
    if "trading_session" in nd.columns:
        nd = nd[nd["trading_session"] == "after_market"]
    if "contract_date" in nd.columns:
        nd = nd[~nd["contract_date"].astype(str).str.contains("/")]
    if nd.empty:
        return []

    for col in ("close", "spread", "spread_per", "volume"):
        if col in nd.columns:
            nd[col] = pd.to_numeric(nd[col], errors="coerce")
    nd["date_str"] = pd.to_datetime(nd["date"]).dt.strftime("%Y-%m-%d")

    # 每日取成交量最大合約（近月最活躍）
    daily_night = (
        nd.sort_values(["date_str", "volume"], ascending=[True, False])
        .drop_duplicates(subset=["date_str"], keep="first")
        .sort_values("date_str")
        .reset_index(drop=True)
    )

    records: list[dict[str, Any]] = []
    pct_history: list[float] = []

    for _, row in daily_night.iterrows():
        date_str = str(row["date_str"])
        night_pct = float(row.get("spread_per") or 0.0)
        if not math.isfinite(night_pct):
            continue

        # 嚴格只用「當日以前」的歷史資料算動態門檻
        th = compute_dynamic_thresholds(
            pct_history,
            window=window,
            min_samples=min_samples,
        )
        pct_history.append(night_pct)

        tx_row = tx_by_date.get(date_str)
        if tx_row is None:
            continue

        gap = classify_gap(night_pct, small=th["small"], big=th["big"])
        prev_close = float(tx_row["prev_close"])
        tx_open = float(tx_row["open"])
        tx_close = float(tx_row["close"])
        if prev_close <= 0 or tx_open <= 0:
            continue

        open_gap_pct = (tx_open / prev_close - 1) * 100.0
        close_ret_pct = (tx_close / prev_close - 1) * 100.0
        intraday_pct = (tx_close / tx_open - 1) * 100.0

        bias = gap["bias"]
        records.append({
            "date": date_str,
            "contract": str(row.get("contract_date", "")),
            "night_pct": round(night_pct, 2),
            "night_spread": round(float(row.get("spread") or 0.0), 0),
            "night_close": round(float(row.get("close") or 0.0), 0),
            "night_volume": int(row.get("volume") or 0),
            "small_threshold": th["small"],
            "big_threshold": th["big"],
            "predicted_label": gap["label"],
            "predicted_bias": BIAS_ZH.get(bias, "中性"),
            "taiex_prev_close": round(prev_close, 2),
            "taiex_open": round(tx_open, 2),
            "taiex_close": round(tx_close, 2),
            "actual_open_gap_pct": round(open_gap_pct, 2),
            "actual_close_ret_pct": round(close_ret_pct, 2),
            "intraday_ret_pct": round(intraday_pct, 2),
            "open_hit": _is_direction_hit(bias, open_gap_pct, th["small"]),
            "close_hit": _is_direction_hit(bias, close_ret_pct, th["small"]),
            "pattern": _classify_intraday_pattern(open_gap_pct, intraday_pct),
        })

    return records


def check_date_alignment_correlation(night_df: pd.DataFrame, taiex_df: pd.DataFrame) -> dict[str, float | None]:
    """檢查夜盤與加權開盤跳空在 lag=0（同日）vs lag=+1（次一交易日）的相關係數，用來驗證日期無錯位。"""
    if night_df is None or night_df.empty or taiex_df is None or taiex_df.empty:
        return {"lag_0_corr": None, "lag_1_corr": None}

    tx = taiex_df.copy()
    tx["date_str"] = pd.to_datetime(tx["date"]).dt.strftime("%Y-%m-%d")
    tx["open"] = pd.to_numeric(tx["open"], errors="coerce")
    tx["close"] = pd.to_numeric(tx["close"], errors="coerce")
    tx = tx.dropna(subset=["open", "close"]).sort_values("date_str").reset_index(drop=True)
    tx["prev_close"] = tx["close"].shift(1)
    tx["open_gap_pct"] = (tx["open"] / tx["prev_close"] - 1) * 100.0
    tx["next_open_gap_pct"] = tx["open_gap_pct"].shift(-1)

    nd = night_df.copy()
    if "trading_session" in nd.columns:
        nd = nd[nd["trading_session"] == "after_market"]
    if "contract_date" in nd.columns:
        nd = nd[~nd["contract_date"].astype(str).str.contains("/")]
    nd["spread_per"] = pd.to_numeric(nd["spread_per"], errors="coerce")
    nd["volume"] = pd.to_numeric(nd["volume"], errors="coerce")
    nd["date_str"] = pd.to_datetime(nd["date"]).dt.strftime("%Y-%m-%d")
    daily_night = (
        nd.sort_values(["date_str", "volume"], ascending=[True, False])
        .drop_duplicates(subset=["date_str"], keep="first")[["date_str", "spread_per"]]
    )

    merged = pd.merge(daily_night, tx[["date_str", "open_gap_pct", "next_open_gap_pct"]], on="date_str", how="inner")
    if len(merged) < 10:
        return {"lag_0_corr": None, "lag_1_corr": None}

    c0 = merged["spread_per"].corr(merged["open_gap_pct"])
    c1 = merged["spread_per"].corr(merged["next_open_gap_pct"])
    return {
        "lag_0_corr": round(float(c0), 3) if pd.notna(c0) else None,
        "lag_1_corr": round(float(c1), 3) if pd.notna(c1) else None,
    }


def _to_float(v: Any) -> float | None:
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def summarize_night_validation(records: list[dict[str, Any]]) -> dict[str, Any]:
    """彙總盤前驗證統計：總命中率、相關係數、五級分類明細與最新動態門檻。"""
    if not records:
        return {
            "count": 0,
            "open_hit_rate": None,
            "close_hit_rate": None,
            "corr_open": None,
            "latest_thresholds": compute_dynamic_thresholds([]),
            "by_label": [],
        }

    open_hits = sum(1 for r in records if str(r.get("open_hit", "")).upper() == "Y")
    close_hits = sum(1 for r in records if str(r.get("close_hit", "")).upper() == "Y")
    pairs = [
        (_to_float(r.get("night_pct")), _to_float(r.get("actual_open_gap_pct")))
        for r in records
    ]
    valid_pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    corr_open = None
    if len(valid_pairs) >= 10:
        xs = np.asarray([p[0] for p in valid_pairs], dtype=float)
        ys = np.asarray([p[1] for p in valid_pairs], dtype=float)
        if xs.std() > 0 and ys.std() > 0:
            corr_open = round(float(np.corrcoef(xs, ys)[0, 1]), 3)

    pct_list = [p[0] for p in valid_pairs]
    latest_th = compute_dynamic_thresholds(pct_list)

    by_label = []
    for label in ("大漲", "小漲", "平盤", "小跌", "大跌"):
        bucket = [r for r in records if r.get("predicted_label") == label]
        if not bucket:
            continue
        cnt = len(bucket)
        o_hit = sum(1 for r in bucket if str(r.get("open_hit", "")).upper() == "Y") / cnt * 100
        c_hit = sum(1 for r in bucket if str(r.get("close_hit", "")).upper() == "Y") / cnt * 100
        gaps = [_to_float(r.get("actual_open_gap_pct")) for r in bucket]
        gaps = [g for g in gaps if g is not None]
        avg_gap = round(sum(gaps) / len(gaps), 2) if gaps else None
        fade_pat = "開高走低" if label in ("大漲", "小漲") else ("開低走高" if label in ("大跌", "小跌") else None)
        fade_rate = (
            round(sum(1 for r in bucket if r.get("pattern") == fade_pat) / cnt * 100, 1)
            if fade_pat else None
        )
        by_label.append({
            "label": label,
            "count": cnt,
            "avg_open_gap_pct": avg_gap,
            "open_hit_rate": round(o_hit, 1),
            "close_hit_rate": round(c_hit, 1),
            "fade_label": fade_pat,
            "fade_rate": fade_rate,
        })

    return {
        "count": len(records),
        "open_hit_rate": round(open_hits / len(records) * 100, 1),
        "close_hit_rate": round(close_hits / len(records) * 100, 1),
        "corr_open": corr_open,
        "latest_thresholds": latest_th,
        "by_label": by_label,
    }

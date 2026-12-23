"""夜盤盤前參考

抓台指期 (TX) 夜盤 (after_market session) 的近月合約，計算昨晚整段夜盤的
漲跌幅，作為「今日開盤方向」的領先預判。

夜盤交易時段為 15:00 ~ 隔日 05:00，FinMind 以「結束日」標記該段 session，
因此早上 08:00 排程跑時可抓到最近一筆完整夜盤（週一會自動抓到上週五夜盤）。
"""

import os
from datetime import datetime, timedelta

import pandas as pd
import requests

from .config import FINMIND_URL, FUTURES_ID, CONFIG
from .night_validation import DEFAULT_NIGHT_WINDOW, compute_dynamic_thresholds


def fetch_futures(days: int = 420) -> pd.DataFrame:
    """抓最近 N 天台指期日資料（含日盤與夜盤兩種 trading_session）。"""
    start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    token = os.environ.get("FINMIND_TOKEN", "")
    r = requests.get(
        FINMIND_URL,
        params={
            "dataset": "TaiwanFuturesDaily",
            "data_id": FUTURES_ID,
            "start_date": start,
            "token": token,
        },
        timeout=30,
    )
    r.raise_for_status()
    return pd.DataFrame(r.json().get("data", []))


# 保留舊名稱向後相容
_fetch_futures = fetch_futures


def classify_gap(
    pct: float,
    small: float | None = None,
    big: float | None = None,
) -> dict:
    """依夜盤漲跌幅分類開盤方向預判。未傳 small/big 時使用 CONFIG 固定預設。"""
    big_th = float(CONFIG.get("night_gap_big", 1.5) if big is None else big)
    small_th = float(CONFIG.get("night_gap_small", 0.5) if small is None else small)
    if pct >= big_th:
        return {
            "label": "大漲", "emoji": "🚀", "bias": "bull",
            "direction": "今日開盤偏多，留意開高走低、別追高",
        }
    if pct >= small_th:
        return {
            "label": "小漲", "emoji": "🟢", "bias": "bull",
            "direction": "今日開盤偏多，可留意強勢股表態",
        }
    if pct > -small_th:
        return {
            "label": "平盤", "emoji": "⚪", "bias": "flat",
            "direction": "夜盤波動有限，開盤方向中性，看量價表態",
        }
    if pct > -big_th:
        return {
            "label": "小跌", "emoji": "🟠", "bias": "bear",
            "direction": "今日開盤偏弱，等止穩再進場",
        }
    return {
        "label": "大跌", "emoji": "🔴", "bias": "bear",
        "direction": "夜盤重挫，開盤恐跳空走弱，謹慎觀望",
    }


def tailwind_tag(bias: str) -> str:
    """夜盤對多方訊號 (BUY/WATCH) 的順風/逆風短標籤。"""
    return {"bull": "夜盤順風🟢", "bear": "夜盤逆風🔴"}.get(bias, "夜盤中性⚪")


def bias_guidance(bias: str) -> str:
    """夜盤偏向對應的一句操作提示。"""
    if bias == "bull":
        return "夜盤偏多 — 回檔承接優於追高，開高別追、留意開高走低"
    if bias == "bear":
        return "夜盤偏弱 — 等開盤止穩再進、嚴設停損，空手者可先觀望"
    return "夜盤中性 — 開盤看量價表態，選股不選市"


def night_filter_note(night: dict | None) -> str:
    """產生 14:30 選股報告用的「夜盤濾鏡」說明行（含動態門檻）。"""
    if not night:
        return "⚠️ 夜盤資料取得失敗，未套用夜盤濾鏡"
    big = float(night.get("big_threshold", CONFIG.get("night_gap_big", 1.5)))
    small = float(night.get("small_threshold", CONFIG.get("night_gap_small", 0.5)))
    tag = {"bull": "順風", "bear": "逆風", "flat": "中性"}[night["bias"]]
    th_hint = f"｜門檻 ±{small:g}%/±{big:g}%"
    base = (
        f"{night['emoji']} 昨晚夜盤 {night['pct']:+.2f}%"
        f"（{night['label']}・{tag}{th_hint}）"
    )
    if night["bias"] == "bear" and night["pct"] <= -big:
        return base + "，BUY 全數降為 WATCH（情緒保守）"
    if night["bias"] == "bear":
        return base + "，BUY 保留但標逆風、留意開盤承壓"
    if night["bias"] == "bull":
        return base + "，順風環境、BUY 照常"
    return base + "，方向中性"


def apply_night_filter(results: list[dict], night: dict | None) -> int:
    """夜盤情緒風控濾鏡（套用在 main.py 的選股結果上）。

    規則：
        - 昨晚夜盤大跌（≤ -big_threshold，採動態門檻）→ BUY 降為 WATCH + 風險註記
        - 小跌（逆風）→ BUY/WATCH 保留，加逆風註記
        - 若個股有自身動態波動門檻，且夜盤跌幅超過該股常態波動（small_pct），額外提示

    回傳被降級的 BUY 數量。
    """
    if not night:
        return 0
    big = float(night.get("big_threshold", CONFIG.get("night_gap_big", 1.5)))
    pct = float(night["pct"])
    downgraded = 0
    if night["bias"] == "bear" and pct <= -big:
        for r in results:
            if r.get("action") == "BUY":
                r["action"] = "WATCH"
                r.setdefault("risk_notes", []).append(
                    f"昨晚夜盤大跌 {pct:+.1f}%（門檻 -{big:g}%），自動降為 WATCH"
                )
                downgraded += 1
    elif night["bias"] == "bear":
        for r in results:
            if r.get("action") in ("BUY", "WATCH"):
                r.setdefault("risk_notes", []).append(
                    f"昨晚夜盤逆風 {pct:+.1f}%，留意開盤承壓"
                )
    elif pct < 0:
        for r in results:
            if r.get("action") not in ("BUY", "WATCH"):
                continue
            vol = (r.get("components") or {}).get("volatility") or {}
            stock_small = vol.get("small_pct")
            if stock_small is not None and abs(pct) >= float(stock_small):
                r.setdefault("risk_notes", []).append(
                    f"昨晚夜盤 {pct:+.1f}% 已達該股常態波動 (±{float(stock_small):g}%)"
                )
    return downgraded


def get_night_session(dynamic: bool = True, days: int = 420) -> dict | None:
    """回傳最近一筆台指期夜盤近月資訊；抓不到回 None。

    dynamic=True 時以過去最多 250 個交易日（不含當日）的 |漲跌幅|
    百分位數計算動態門檻（small=P40, big=P80）；樣本不足自動退回 CONFIG。
    """
    try:
        df = _fetch_futures(days=days if dynamic else 14)
    except Exception as e:
        print(f"[night] 夜盤資料抓取失敗: {str(e)[:80]}")
        return None

    if df.empty or "trading_session" not in df.columns:
        return None

    night = df[df["trading_session"] == "after_market"].copy()
    if night.empty:
        return None

    # 排除價差組合單（contract_date 形如 "202606/202607"）
    night = night[~night["contract_date"].astype(str).str.contains("/")]
    if night.empty:
        return None

    for col in ["open", "max", "min", "close", "spread", "spread_per", "volume"]:
        if col in night.columns:
            night[col] = pd.to_numeric(night[col], errors="coerce")

    night["date"] = pd.to_datetime(night["date"])
    daily_night = (
        night.sort_values(["date", "volume"], ascending=[True, False])
        .drop_duplicates(subset=["date"], keep="first")
        .sort_values("date")
        .reset_index(drop=True)
    )
    row = daily_night.iloc[-1]
    latest_date = row["date"]
    pct = float(row.get("spread_per") or 0.0)

    if dynamic:
        prior_pcts = pd.to_numeric(daily_night["spread_per"].iloc[:-1], errors="coerce").dropna().tolist()
        th = compute_dynamic_thresholds(prior_pcts, window=DEFAULT_NIGHT_WINDOW)
    else:
        th = compute_dynamic_thresholds([], window=DEFAULT_NIGHT_WINDOW)

    gap = classify_gap(pct, small=th["small"], big=th["big"])
    return {
        "date": latest_date.strftime("%Y-%m-%d"),
        "contract": str(row.get("contract_date", "")),
        "open": float(row.get("open") or 0.0),
        "high": float(row.get("max") or 0.0),
        "low": float(row.get("min") or 0.0),
        "close": float(row.get("close") or 0.0),
        "spread": float(row.get("spread") or 0.0),
        "pct": pct,
        "volume": int(row.get("volume") or 0),
        "small_threshold": th["small"],
        "big_threshold": th["big"],
        "threshold_mode": th["mode"],
        "sample_count": th["samples"],
        **gap,
    }

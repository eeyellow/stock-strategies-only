"""半自動真實持股出場監控模組。

讀取 Google Sheet『Holdings』分頁中由使用者自行維護的持有中部位，
每日收盤後檢查固定停損、停利、持有到期、移動回撤與技術／量價轉弱警示。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import pandas as pd

from .config import CONFIG
from .data import get_price_history
from .indicators import add_indicators
from .night_validation import compute_stock_volatility_thresholds
from .volume import detect_patterns

_ACTION_ORDER = {"SELL": 0, "WARN": 1, "HOLD": 2, "ERROR": 3}

# 高點曾獲利達目標漲幅 60%（預設 +6%），且自高點回撤達 5% 時提出警示
_TRAILING_ACTIVATE_RATIO = 0.6
_TRAILING_DRAWDOWN_PCT = -5.0


def _parse_float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        text = str(value).strip().replace(",", "").replace("%", "")
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_int(value: Any) -> int | None:
    num = _parse_float(value)
    if num is None:
        return None
    return int(round(num))


def _normalize_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def evaluate_holding(
    holding: dict,
    px: pd.DataFrame,
    strategy: dict | None = None,
) -> dict:
    """依日 K 資料評估單筆真實持股的損益與出場建議（純函式，便於測試）。

    參數優先序：持股監控手動填寫 > 該檔在觀察清單採用的策略 > CONFIG 預設值。
    """
    sid = str(holding.get("stock_id", "")).strip()
    name = str(holding.get("name", "") or "").strip()
    note = str(holding.get("note", "") or "").strip()

    entry_price = _parse_float(holding.get("entry_price"))
    entry_date = _normalize_date(holding.get("entry_date"))
    shares = _parse_float(holding.get("shares")) or 0.0

    strat_params = (strategy or {}).get("params") or {}
    default_sl_pct = float(strat_params.get("stop_loss", CONFIG["stop_loss"])) * 100
    default_tp_pct = float(strat_params.get("target_return", CONFIG["target_return"])) * 100
    default_hold_days = int(strat_params.get("hold_days", CONFIG["hold_days"]))

    custom_sl = _parse_float(holding.get("stop_loss_pct"))
    custom_tp = _parse_float(holding.get("target_pct"))
    custom_hold = _parse_int(holding.get("max_hold_days"))

    sl_pct = abs(custom_sl if custom_sl is not None else default_sl_pct)
    tp_pct = abs(custom_tp if custom_tp is not None else default_tp_pct)
    max_hold = custom_hold if custom_hold is not None else default_hold_days

    base: dict[str, Any] = {
        "stock_id": sid,
        "name": name,
        "entry_date": entry_date or str(holding.get("entry_date", "")).strip(),
        "entry_price": entry_price,
        "shares": shares,
        "stop_loss_pct": round(sl_pct, 2),
        "target_pct": round(tp_pct, 2),
        "max_hold_days": max_hold,
        "strategy_name": (strategy or {}).get("name", ""),
        "note": note,
        "reasons": [],
        "warnings": [],
    }

    if not sid or entry_price is None or entry_price <= 0:
        return {**base, "action": "ERROR", "reasons": ["進場價無效"]}
    if px is None or px.empty:
        return {**base, "action": "ERROR", "reasons": ["價格資料不足"]}

    df = px.copy()
    df["date_str"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df = df.sort_values("date_str").reset_index(drop=True)
    if "ma20" not in df.columns:
        df = add_indicators(df)

    latest = df.iloc[-1]
    close = float(latest["close"])
    stop_price = round(entry_price * (1 - sl_pct / 100), 2)
    target_price = round(entry_price * (1 + tp_pct / 100), 2)
    ret_pct = round((close / entry_price - 1) * 100, 2)
    pnl_amount = round((close - entry_price) * shares) if shares > 0 else None

    if entry_date:
        since_entry = df[df["date_str"] >= entry_date]
        hold_days = int((df["date_str"] > entry_date).sum())
    else:
        since_entry = df.iloc[-1:]
        hold_days = 0

    if since_entry.empty:
        since_entry = df.iloc[-1:]

    period_high = float(since_entry["high"].max()) if "high" in since_entry.columns else close
    period_low = float(since_entry["low"].min()) if "low" in since_entry.columns else close
    drawdown_pct = round((close / period_high - 1) * 100, 2) if period_high > 0 else 0.0
    peak_ret_pct = round((period_high / entry_price - 1) * 100, 2)

    sell_reasons: list[str] = []
    warn_reasons: list[str] = []
    notes: list[str] = []

    if close <= stop_price:
        sell_reasons.append(f"觸及停損 -{sl_pct:g}%（{stop_price:g}）")
    elif period_low <= stop_price:
        notes.append(f"盤中曾觸及停損價 {stop_price:g}")

    if close >= target_price:
        sell_reasons.append(f"觸及停利 +{tp_pct:g}%（{target_price:g}）")
    elif period_high >= target_price:
        notes.append(f"盤中曾達目標價 {target_price:g}")

    if hold_days >= max_hold:
        sell_reasons.append(f"持有滿 {hold_days} 交易日到期")

    if peak_ret_pct >= tp_pct * _TRAILING_ACTIVATE_RATIO and drawdown_pct <= _TRAILING_DRAWDOWN_PCT:
        warn_reasons.append(f"高點 {period_high:g} 回撤 {drawdown_pct:+.1f}%（留意鎖利）")

    ma20 = latest.get("ma20")
    if ma20 is not None and pd.notna(ma20) and close < float(ma20):
        warn_reasons.append(f"跌破月線（{float(ma20):.2f}）")

    vp = detect_patterns(df) if len(df) >= 20 else {"patterns": []}
    if "放量滯漲" in vp.get("patterns", []):
        warn_reasons.append("出現放量滯漲（高檔爆量疑似出貨）")

    volatility = compute_stock_volatility_thresholds(df)

    if sell_reasons:
        action = "SELL"
        reasons = sell_reasons
        warnings = warn_reasons + notes
    elif warn_reasons:
        action = "WARN"
        reasons = warn_reasons
        warnings = notes
    else:
        action = "HOLD"
        reasons = []
        warnings = notes

    return {
        **base,
        "action": action,
        "close": round(close, 2),
        "latest_date": str(latest["date_str"]),
        "stop_loss_price": stop_price,
        "target_price": target_price,
        "ret_pct": ret_pct,
        "pnl_amount": pnl_amount,
        "hold_days": hold_days,
        "period_high": round(period_high, 2),
        "drawdown_pct": drawdown_pct,
        "volatility": volatility,
        "reasons": reasons,
        "warnings": warnings,
    }


def evaluate_holdings(
    holdings: list[dict],
    strategy_by_stock_id: dict[str, dict | None] | None = None,
) -> list[dict]:
    """批次評估所有持有中部位（同一檔股票只抓一次價量資料，可繼承觀察清單策略）。"""
    if not holdings:
        return []

    px_cache: dict[str, pd.DataFrame] = {}
    err_cache: dict[str, str] = {}
    results: list[dict] = []

    for h in holdings:
        sid = str(h.get("stock_id", "")).strip()
        if not sid:
            continue
        if sid not in px_cache and sid not in err_cache:
            try:
                px_cache[sid] = get_price_history(sid, years=1)
                time.sleep(0.2)
            except Exception as exc:
                err_cache[sid] = str(exc)[:80]

        if sid in err_cache:
            results.append({
                "stock_id": sid,
                "name": str(h.get("name", "") or "").strip(),
                "entry_date": str(h.get("entry_date", "")).strip(),
                "entry_price": _parse_float(h.get("entry_price")),
                "shares": _parse_float(h.get("shares")) or 0.0,
                "action": "ERROR",
                "reasons": [f"資料讀取失敗: {err_cache[sid]}"],
                "warnings": [],
            })
            continue

        strategy = (strategy_by_stock_id or {}).get(sid)
        results.append(evaluate_holding(h, px_cache[sid], strategy=strategy))

    results.sort(key=lambda r: (_ACTION_ORDER.get(r.get("action"), 4), r.get("ret_pct", 0.0)))
    return results


def holdings_summary(results: list[dict]) -> dict[str, Any]:
    """統計持股監控總覽（筆數與預估未實現損益）。"""
    pnls = [r["pnl_amount"] for r in results if r.get("pnl_amount") is not None]
    return {
        "total": len(results),
        "sell": sum(1 for r in results if r.get("action") == "SELL"),
        "warn": sum(1 for r in results if r.get("action") == "WARN"),
        "hold": sum(1 for r in results if r.get("action") == "HOLD"),
        "error": sum(1 for r in results if r.get("action") == "ERROR"),
        "total_pnl": sum(pnls) if pnls else None,
    }

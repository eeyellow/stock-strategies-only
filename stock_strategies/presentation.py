"""通知與 HTML 報告共用的純 Python 展示與資料整理工具。

不依賴 numpy / pandas / requests，方便在推播格式器、HTML 報告產生器
與排程入口腳本間共用，並維持單一資料邏輯來源。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

TW_TZ = timezone(timedelta(hours=8))

REQUIRED_RUNTIME_ENV = (
    "FINMIND_TOKEN",
    "GOOGLE_SHEET_ID",
    "GOOGLE_CREDS_JSON",
)

VOLUME_GLOSSARY: tuple[tuple[str, str], ...] = (
    ("倍量柱", "今日量 ≥ 昨日 2x（主力點火）"),
    ("梯量柱", "連續 3 日量能遞增（健康上攻）"),
    ("縮量柱", "下跌時量能遞減（洗盤，主力未退）"),
    ("低量柱", "極限窒息量（拋壓耗盡）"),
    ("放量滯漲", "高檔爆量但 K 收黑（主力倒貨）"),
)


def tw_now() -> datetime:
    """回傳目前台灣時間（UTC+8，不依賴系統 tzdata）。"""
    return datetime.now(TW_TZ)


def validate_runtime_env(has_notifier: bool) -> None:
    """檢查排程執行所需的環境變數；缺漏時印出錯誤並結束程序。"""
    missing = [k for k in REQUIRED_RUNTIME_ENV if not os.environ.get(k)]
    if not has_notifier:
        missing.append("LINE_CHANNEL_ACCESS_TOKEN+LINE_USER_ID (or TELEGRAM_*)")
    if missing:
        print(f"❌ 缺少環境變數: {missing}", file=sys.stderr)
        sys.exit(1)


def fmt_price(value: Any) -> str:
    """格式化價格／數值，保留必要小數且空值顯示破折號。"""
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def fmt_winrate(value: Any) -> str:
    """格式化回測勝率（0% 保留為 0%，None／空字串回傳 N/A）。"""
    if value is None or value == "":
        return "N/A"
    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return str(value)


def group_signals_by_action(
    signals: list[dict],
) -> tuple[list[dict], list[dict], list[dict]]:
    """將選股結果依動作分為 (buys, watches, skips)。"""
    buys = [s for s in signals if s.get("action") == "BUY"]
    watches = [s for s in signals if s.get("action") == "WATCH"]
    skips = [s for s in signals if s.get("action") in ("SKIP", "ERROR")]
    return buys, watches, skips


def extract_latest_actionable_batch(
    signals: list[dict],
) -> tuple[str, list[dict], list[dict]]:
    """從 Google Sheet 扁平訊號（最新在最前）取出最近一批 BUY/WATCH。"""
    actionable = [
        s for s in signals
        if str(s.get("action", "")).upper() in ("BUY", "WATCH")
    ]
    if not actionable:
        return "", [], []
    latest_day = str(actionable[0].get("date", ""))
    batch = [s for s in actionable if str(s.get("date", "")) == latest_day]
    buys = [s for s in batch if str(s.get("action", "")).upper() == "BUY"]
    watches = [s for s in batch if str(s.get("action", "")).upper() == "WATCH"]
    return latest_day, buys, watches


def explain_action_reason(s: dict) -> str:
    """解釋為什麼是 BUY / WATCH / SKIP，優先呈現大盤／夜盤降級原因。"""
    c = s.get("components", {})
    reasons: list[str] = []
    for note in s.get("risk_notes", []):
        if "自動降為 WATCH" in note:
            reasons.append(note)
    if not c.get("is_etf") and not c.get("fundamental_pass"):
        reasons.append("基本面未達標(EPS>5,ROE>15)")
    if c.get("tech_score", 0) < 50:
        reasons.append(f"技術分僅{c.get('tech_score', 0)}(<50)")
    if s.get("signal_score", 0) < 65:
        reasons.append(f"綜合分{s.get('signal_score', 0)}(<65)")
    if not reasons:
        return "技術與回測條件皆達標（ETF 免基本面）" if c.get("is_etf") else "所有條件皆達標"
    return " / ".join(reasons)


def focus_highlight_reason(s: dict) -> str:
    """組合重點關注標的的簡短亮點說明。"""
    c = s.get("components", {})
    t = s.get("trend", {})
    parts: list[str] = []
    if c.get("tech_signals"):
        parts.append(f"技術面出現{'/'.join(c['tech_signals'])}")
    if t.get("chg_5d", 0) > 0 and t.get("vol_ratio", 1) > 1.2:
        parts.append("帶量上攻")
    if t.get("above_ma20") and t.get("above_ma60"):
        parts.append("多頭排列")
    if (c.get("backtest_winrate") or 0) >= 0.6:
        parts.append(f"歷史勝率{c['backtest_winrate'] * 100:.0f}%")
    return "，".join(parts) if parts else "綜合分數領先"


def market_sentiment_info(signals: list[dict]) -> tuple[str, str, list[str]]:
    """判斷市場氛圍，回傳 (顯示文字, CSS 狀態類別, 操作方向建議清單)。"""
    valid = [s for s in signals if s.get("trend")]
    if not valid:
        return "無法判斷", "neutral", []
    up = sum(1 for s in valid if s["trend"].get("chg_5d", 0) > 0)
    above_ma20 = sum(1 for s in valid if s["trend"].get("above_ma20"))
    pct_up = up / len(valid) * 100
    pct_ma20 = above_ma20 / len(valid) * 100

    if pct_up > 70 and pct_ma20 > 60:
        return (
            "🟢 偏多 — 多數標的上漲且站穩月線，可積極佈局",
            "bull",
            ["市場偏多，可挑選技術面強勢股分批進場", "優先選回測勝率>60%、站穩月線的標的"],
        )
    if pct_up > 50:
        return (
            "🟡 中性偏多 — 漲多跌少但力道分歧，選股不選市",
            "warn",
            ["市場中性偏多，選股不選市", "等拉回月線支撐再找買點，不追高"],
        )
    if pct_up > 30:
        return (
            "🟠 中性偏空 — 多數標的走弱，保守觀望為主",
            "caution",
            ["市場中性偏空，控制總部位在半倉以下", "只做高勝率、風報比好的機會"],
        )
    return (
        "🔴 偏空 — 普遍下跌，建議空手等待",
        "bear",
        ["市場偏空，建議空手觀望", "等止跌訊號出現再考慮進場"],
    )


def rank_sectors(signals: list[dict], watchlist: list[dict]) -> list[dict]:
    """依類股 5 日均漲由高到低排序，回傳類股摘要清單。"""
    cat_map = {str(w["stock_id"]): w.get("category", "其他") for w in watchlist}
    sectors: dict[str, dict[str, Any]] = {}
    for s in signals:
        cat = cat_map.get(str(s.get("stock_id", "")), "其他")
        entry = sectors.setdefault(
            cat, {"category": cat, "count": 0, "chg_5d": [], "buy": 0, "watch": 0}
        )
        entry["count"] += 1
        t = s.get("trend", {})
        if t.get("chg_5d") is not None:
            entry["chg_5d"].append(float(t["chg_5d"]))
        act = s.get("action")
        if act == "BUY":
            entry["buy"] += 1
        elif act == "WATCH":
            entry["watch"] += 1

    ranked = []
    for data in sectors.values():
        chg_list = data["chg_5d"]
        avg = sum(chg_list) / len(chg_list) if chg_list else 0.0
        ranked.append({
            "category": data["category"],
            "count": data["count"],
            "avg_chg_5d": avg,
            "buy": data["buy"],
            "watch": data["watch"],
        })
    ranked.sort(key=lambda item: item["avg_chg_5d"], reverse=True)
    return ranked

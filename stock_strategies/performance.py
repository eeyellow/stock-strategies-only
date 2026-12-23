"""訊號效度追蹤（成績單）

每天系統發 BUY 後，追蹤該訊號在 T+5 / T+10 / T+20 個交易日的實際表現，
累積一段時間後就能知道系統到底準不準。

追蹤欄位：
- signal_date: 訊號產生日（T）
- entry_close: T 日收盤（參考價）
- entry_open:  T+1 日開盤（實際進場價）
- t5_/t10_/t20_ret: 以 entry_open 為基準的實際漲跌幅（%）
- hit_target/hit_stop: 持有期內是否觸及 +10% / -8%
- status: 追蹤中 / 完成
"""

from datetime import datetime

import pandas as pd

from .config import CONFIG
from .data import get_price_history


CHECKPOINTS = (5, 10, 20)


def _parse_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _needed_years(recs: list[dict]) -> int:
    """依最早未結算訊號日與最大持有交易日動態決定抓幾年歷史價（1~5 年）。"""
    today = pd.Timestamp.now().normalize()
    max_years = 1
    for r in recs:
        sd = str(r.get("signal_date", "")).strip()
        if sd:
            dt = pd.to_datetime(sd, errors="coerce")
            if pd.notna(dt):
                age_days = max(0, (today - dt.normalize()).days)
                max_years = max(max_years, int(age_days // 365) + 1)
        hd = _parse_float(r.get("hold_days"))
        if hd and hd > 120:
            max_years = max(max_years, 2)
    return min(5, max_years)


def _detect_first_barrier(
    window: pd.DataFrame,
    entry_open: float,
    target_ratio: float,
    stop_ratio: float,
    hold_days: int,
) -> dict:
    """逐日掃描持有視窗，判斷最先觸及的障礙（保守同日平手先判 SL）。

    回傳 dict: first_barrier ('TP'/'SL'/'TIMEOUT'/''), first_barrier_date,
              first_barrier_day (1-indexed), first_barrier_ret (%)。
    """
    tp_price = entry_open * (1 + target_ratio)
    sl_price = entry_open * (1 - stop_ratio)
    for offset in range(len(window)):
        bar = window.iloc[offset]
        lo = _parse_float(bar.get("low"))
        hi = _parse_float(bar.get("high"))
        if lo is not None and lo <= sl_price:
            return {
                "first_barrier": "SL",
                "first_barrier_date": str(bar.get("date_str", "")),
                "first_barrier_day": offset + 1,
                "first_barrier_ret": round(-stop_ratio * 100, 2),
            }
        if hi is not None and hi >= tp_price:
            return {
                "first_barrier": "TP",
                "first_barrier_date": str(bar.get("date_str", "")),
                "first_barrier_day": offset + 1,
                "first_barrier_ret": round(target_ratio * 100, 2),
            }
    if len(window) >= hold_days:
        last_bar = window.iloc[hold_days - 1]
        last_close = _parse_float(last_bar.get("close"))
        ret = round((last_close / entry_open - 1) * 100, 2) if (last_close and last_close > 0) else ""
        return {
            "first_barrier": "TIMEOUT",
            "first_barrier_date": str(last_bar.get("date_str", "")),
            "first_barrier_day": hold_days,
            "first_barrier_ret": ret,
        }
    return {}


def update_performance(
    existing: list[dict],
    today_signals: list[dict],
) -> list[dict]:
    """補齊舊訊號的 T+1/T+5/T+10/T+20 與三重障礙標籤，再附上今日新 BUY。

    回傳要寫回 Google Sheet 的完整紀錄清單。
    """
    records = [dict(r) for r in existing]  # 拷貝一份避免 side effect

    # 1. 依 stock_id 分組，對每檔只抓一次歷史價（依未結算紀錄動態決定回溯年數）
    unfinished_by_stock: dict[str, list[dict]] = {}
    for r in records:
        if str(r.get("status", "")).strip() == "完成":
            continue
        sid = str(r.get("stock_id", "")).strip()
        if sid:
            unfinished_by_stock.setdefault(sid, []).append(r)

    for sid, recs in unfinished_by_stock.items():
        try:
            px = get_price_history(sid, years=_needed_years(recs))
        except Exception:
            continue
        if px.empty:
            continue
        px = px.sort_values("date").reset_index(drop=True)
        px["date_str"] = pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d")
        date_to_iloc = {d: i for i, d in enumerate(px["date_str"].tolist())}

        for r in recs:
            sd = str(r.get("signal_date", "")).strip()
            entry_day_iloc = date_to_iloc.get(sd)
            if entry_day_iloc is None:
                continue  # 還沒抓到訊號日（可能資料還沒更新）

            # 每筆訊號依各自策略快照的停利% / 停損% / 持有交易日結算（舊資料退回 CONFIG）
            rec_tp_pct = _parse_float(r.get("target_pct"))
            rec_sl_pct = _parse_float(r.get("stop_loss_pct"))
            rec_hold = _parse_float(r.get("hold_days"))
            target_ratio = (rec_tp_pct / 100.0) if (rec_tp_pct is not None and rec_tp_pct > 0) else CONFIG["target_return"]
            stop_ratio = (rec_sl_pct / 100.0) if (rec_sl_pct is not None and rec_sl_pct > 0) else CONFIG["stop_loss"]
            hold_days = int(round(rec_hold)) if (rec_hold is not None and rec_hold > 0) else int(CONFIG["hold_days"])

            # --- T+1 開盤（實際進場價）---
            if not r.get("entry_open"):
                if entry_day_iloc + 1 < len(px):
                    t1_open = px.iloc[entry_day_iloc + 1].get("open")
                    if t1_open is not None and not pd.isna(t1_open):
                        r["entry_open"] = round(float(t1_open), 2)

            entry_open = _parse_float(r.get("entry_open"))
            if not entry_open or entry_open <= 0:
                continue

            # --- 固定檢查點 T+5 / T+10 / T+20 收盤 & 報酬率 ---
            for n in CHECKPOINTS:
                col_date = f"t{n}_date"
                col_close = f"t{n}_close"
                col_ret = f"t{n}_ret"
                if _parse_float(r.get(col_ret)) is not None:
                    continue
                target_iloc = entry_day_iloc + 1 + n  # T+1 進場，再過 N 天
                if target_iloc >= len(px):
                    continue
                row = px.iloc[target_iloc]
                r[col_date] = row["date_str"]
                r[col_close] = round(float(row["close"]), 2)
                r[col_ret] = round((float(row["close"]) / entry_open - 1) * 100, 2)

            # --- 依該筆策略持有交易日的到期結算 ---
            if _parse_float(r.get("exit_ret")) is None:
                exit_iloc = entry_day_iloc + 1 + hold_days
                if exit_iloc < len(px):
                    exit_row = px.iloc[exit_iloc]
                    r["exit_date"] = exit_row["date_str"]
                    r["exit_close"] = round(float(exit_row["close"]), 2)
                    r["exit_ret"] = round((float(exit_row["close"]) / entry_open - 1) * 100, 2)

            # --- 是否觸及停利/停損（該筆策略持有期內）+ 三重障礙首觸紀錄 ---
            window_start = entry_day_iloc + 1
            window_end = min(entry_day_iloc + 1 + hold_days, len(px))
            window = px.iloc[window_start:window_end]
            if len(window) > 0:
                hi = float(window["high"].max())
                lo = float(window["low"].min())
                if not r.get("hit_target"):
                    r["hit_target"] = "Y" if hi >= entry_open * (1 + target_ratio) else ""
                if not r.get("hit_stop"):
                    r["hit_stop"] = "Y" if lo <= entry_open * (1 - stop_ratio) else ""
                if not r.get("first_barrier"):
                    barrier = _detect_first_barrier(window, entry_open, target_ratio, stop_ratio, hold_days)
                    if barrier:
                        r.update(barrier)
                if len(window) >= hold_days:
                    if r.get("hit_target") != "Y":
                        r["hit_target"] = "N"
                    if r.get("hit_stop") != "Y":
                        r["hit_stop"] = "N"

            # 到期結算填入即標記完成
            if _parse_float(r.get("exit_ret")) is not None:
                r["status"] = "完成"

    # 2. 把今日新 BUY 加入追蹤清單
    today = datetime.now().strftime("%Y-%m-%d")
    existing_keys = {
        (str(r.get("signal_date", "")), str(r.get("stock_id", "")))
        for r in records
    }
    for s in today_signals:
        if s.get("action") != "BUY":
            continue
        sig_date = str(s.get("date", today))
        sid = str(s.get("stock_id", ""))
        if (sig_date, sid) in existing_keys:
            continue
        records.append({
            "signal_date": sig_date,
            "stock_id": sid,
            "name": s.get("name", ""),
            "entry_close": s.get("entry_price", ""),
            "entry_open": "",
            "t5_date": "", "t5_close": "", "t5_ret": "",
            "t10_date": "", "t10_close": "", "t10_ret": "",
            "t20_date": "", "t20_close": "", "t20_ret": "",
            "hit_target": "", "hit_stop": "",
            "status": "追蹤中",
            "strategy_name": s.get("strategy_name", ""),
            "target_pct": s.get("target_pct", round(CONFIG["target_return"] * 100, 1)),
            "stop_loss_pct": s.get("stop_loss_pct", round(CONFIG["stop_loss"] * 100, 1)),
            "hold_days": s.get("hold_days", int(CONFIG["hold_days"])),
            "exit_date": "", "exit_close": "", "exit_ret": "",
            "first_barrier": "", "first_barrier_date": "", "first_barrier_day": "", "first_barrier_ret": "",
        })

    return records


def summary(records: list[dict]) -> dict:
    """統計已完成的訊號表現（優先用個別策略到期報酬 exit_ret，舊紀錄退回 t20_ret）。"""
    finished = [r for r in records if str(r.get("status", "")).strip() == "完成"]
    if not finished:
        return {
            "count": 0,
            "winrate_t20": None,
            "avg_t20": None,
            "hit_target": 0,
            "hit_stop": 0,
            "first_tp": 0,
            "first_sl": 0,
            "first_timeout": 0,
        }
    rets = []
    for r in finished:
        ret = _parse_float(r.get("exit_ret"))
        if ret is None:
            ret = _parse_float(r.get("t20_ret"))
        if ret is not None:
            rets.append(ret)
    wins = sum(1 for x in rets if x > 0)
    hit_t = sum(1 for r in finished if str(r.get("hit_target", "")).upper() == "Y")
    hit_s = sum(1 for r in finished if str(r.get("hit_stop", "")).upper() == "Y")
    first_tp = sum(1 for r in finished if str(r.get("first_barrier", "")).upper() == "TP")
    first_sl = sum(1 for r in finished if str(r.get("first_barrier", "")).upper() == "SL")
    first_to = sum(1 for r in finished if str(r.get("first_barrier", "")).upper() == "TIMEOUT")
    return {
        "count": len(finished),
        "winrate_t20": round(wins / len(rets) * 100, 1) if rets else None,
        "avg_t20": round(sum(rets) / len(rets), 2) if rets else None,
        "hit_target": hit_t,
        "hit_stop": hit_s,
        "first_tp": first_tp,
        "first_sl": first_sl,
        "first_timeout": first_to,
    }

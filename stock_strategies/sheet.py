"""Google Sheet 讀寫模組（正體中文分頁與欄位名稱，內部統一回傳英文 key）。

分頁名稱：
- 觀察清單（舊：Watchlist）
- 每日訊號（舊：Signals）
- 績效追蹤（舊：Performance）
- 持股監控（舊：Holdings）

下拉選單資料來源分頁（前方加 _）：
- _類股清單、_啟用狀態、_持股狀態、_訊號類型、_追蹤狀態、_是否選項
"""

import json
import os
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

# ── 分頁名稱（中文 → 舊英文相容名）──
SHEET_WATCHLIST = "觀察清單"
SHEET_SIGNALS = "每日訊號"
SHEET_PERFORMANCE = "績效追蹤"
SHEET_HOLDINGS = "持股監控"
SHEET_NIGHT_VALIDATION = "盤前驗證"

LEGACY_SHEET_NAMES = {
    SHEET_WATCHLIST: "Watchlist",
    SHEET_SIGNALS: "Signals",
    SHEET_PERFORMANCE: "Performance",
    SHEET_HOLDINGS: "Holdings",
}

# ── 下拉選單資料來源分頁 ──
LOOKUP_STOCKS = "_台股清單"
LOOKUP_CATEGORIES = "_類股清單"
LOOKUP_STRATEGIES = "_策略清單"
LOOKUP_ENABLED = "_啟用狀態"
LOOKUP_HOLDING_STATUS = "_持股狀態"
LOOKUP_SIGNAL_ACTIONS = "_訊號類型"
LOOKUP_PERF_STATUS = "_追蹤狀態"
LOOKUP_YES_NO = "_是否選項"

ENABLED_TRUE = "啟用"
ENABLED_FALSE = "停用"
HOLDING_OPEN = "持有中"
HOLDING_CLOSED = "已出場"

_ENABLED_TRUE_VALUES = {ENABLED_TRUE, "TRUE", "1", "YES"}
_ENABLED_FALSE_VALUES = {ENABLED_FALSE, "FALSE", "0", "NO"}
_CLOSED_STATUSES = {
    HOLDING_CLOSED, "CLOSED", "CLOSE", "SOLD", "SELL", "FALSE", "0", "NO", "已賣出",
}

# ── 各分頁欄位定義（內部 key → 正體中文欄名）──
WATCHLIST_HEADER_MAP: dict[str, str] = {
    "stock_label": "股票",
    "stock_id": "股票代號",
    "name": "股票名稱",
    "category": "類股分類",
    "enabled": "啟用狀態",
    "strategy": "採用策略",
}

SIGNALS_HEADER_MAP: dict[str, str] = {
    "date": "日期",
    "stock_id": "股票代號",
    "name": "股票名稱",
    "action": "訊號",
    "signal_score": "綜合分數",
    "entry_price": "參考進場價",
    "stop_loss_price": "停損價",
    "target_price": "目標價",
    "rr_ratio": "風報比",
    "position_pct": "建議部位%",
    "winrate": "回測勝率",
    "samples": "回測樣本數",
    "tech_signals": "觸發訊號",
    "risk_notes": "風險註記",
    "strategy_id": "策略ID",
    "pe": "PE",
    "pb": "PB",
    "dividend_yield": "殖利率%",
    "revenue_yoy": "月營收YoY%",
    "inst_5d_net": "三大法人5日淨額",
    "short_margin_ratio": "券資比%",
    "foreign_ratio": "外資持股%",
    "vol_small_pct": "波動小門檻%",
    "vol_big_pct": "波動大門檻%",
    "atr_pct": "ATR14%",
    "confidence_prob": "信心機率%",
}

PERFORMANCE_HEADER_MAP: dict[str, str] = {
    "signal_date": "訊號日期",
    "stock_id": "股票代號",
    "name": "股票名稱",
    "entry_close": "訊號日收盤",
    "entry_open": "實際進場價",
    "t5_date": "T+5日期",
    "t5_close": "T+5收盤",
    "t5_ret": "T+5報酬%",
    "t10_date": "T+10日期",
    "t10_close": "T+10收盤",
    "t10_ret": "T+10報酬%",
    "t20_date": "T+20日期",
    "t20_close": "T+20收盤",
    "t20_ret": "T+20報酬%",
    "hit_target": "觸及停利",
    "hit_stop": "觸及停損",
    "status": "追蹤狀態",
    "strategy_name": "採用策略",
    "target_pct": "停利%",
    "stop_loss_pct": "停損%",
    "hold_days": "持有交易日",
    "exit_date": "到期日期",
    "exit_close": "到期收盤",
    "exit_ret": "到期報酬%",
    "first_barrier": "先觸及障礙",
    "first_barrier_date": "首觸日期",
    "first_barrier_day": "首觸交易日",
    "first_barrier_ret": "首觸報酬%",
}

HOLDINGS_HEADER_MAP: dict[str, str] = {
    "stock_label": "股票",
    "stock_id": "股票代號",
    "name": "股票名稱",
    "entry_date": "買進日期",
    "entry_price": "買入均價",
    "shares": "股數",
    "stop_loss_pct": "停損%",
    "target_pct": "停利%",
    "max_hold_days": "最大持有交易日",
    "status": "持股狀態",
    "note": "備註",
}

NIGHT_VALIDATION_HEADER_MAP: dict[str, str] = {
    "date": "交易日期",
    "contract": "合約月份",
    "night_pct": "夜盤漲跌%",
    "night_spread": "夜盤點數",
    "night_close": "夜盤收盤",
    "night_volume": "夜盤量",
    "small_threshold": "預判門檻小%",
    "big_threshold": "預判門檻大%",
    "predicted_label": "預判分類",
    "predicted_bias": "預判偏向",
    "taiex_prev_close": "加權昨收",
    "taiex_open": "加權開盤",
    "taiex_close": "加權收盤",
    "actual_open_gap_pct": "實際開盤跳空%",
    "actual_close_ret_pct": "實際收盤漲跌%",
    "intraday_ret_pct": "盤中走勢%",
    "open_hit": "開盤命中",
    "close_hit": "收盤命中",
    "pattern": "開盤走勢",
}

WATCHLIST_HEADERS = list(WATCHLIST_HEADER_MAP.values())
SIGNALS_HEADERS = list(SIGNALS_HEADER_MAP.values())
PERFORMANCE_HEADERS = list(PERFORMANCE_HEADER_MAP.values())
HOLDINGS_HEADERS = list(HOLDINGS_HEADER_MAP.values())
NIGHT_VALIDATION_HEADERS = list(NIGHT_VALIDATION_HEADER_MAP.values())
NIGHT_VALIDATION_KEYS = list(NIGHT_VALIDATION_HEADER_MAP.keys())

# 保留英文 key 供外部測試／舊參考使用
PERFORMANCE_KEYS = list(PERFORMANCE_HEADER_MAP.keys())

_REVERSE_MAPS = {
    SHEET_WATCHLIST: {v: k for k, v in WATCHLIST_HEADER_MAP.items()},
    SHEET_SIGNALS: {v: k for k, v in SIGNALS_HEADER_MAP.items()},
    SHEET_PERFORMANCE: {v: k for k, v in PERFORMANCE_HEADER_MAP.items()},
    SHEET_HOLDINGS: {v: k for k, v in HOLDINGS_HEADER_MAP.items()},
    SHEET_NIGHT_VALIDATION: {v: k for k, v in NIGHT_VALIDATION_HEADER_MAP.items()},
}


def get_gsheet():
    creds_json = os.environ["GOOGLE_CREDS_JSON"]
    creds_dict = json.loads(creds_json)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    gc = gspread.authorize(creds)
    return gc.open_by_key(os.environ["GOOGLE_SHEET_ID"])


def _get_worksheet(sh, zh_name: str):
    """優先讀正體中文分頁，找不到時退回舊英文分頁名以確保遷移期間不中斷。"""
    try:
        return sh.worksheet(zh_name)
    except gspread.WorksheetNotFound:
        legacy = LEGACY_SHEET_NAMES.get(zh_name)
        if legacy:
            return sh.worksheet(legacy)
        raise


def _fill_from_stock_label(row: dict[str, Any]) -> dict[str, Any]:
    """若 stock_id 為空但有『股票』組合欄（如 '2330 台積電'），自動拆出代號與名稱作為後備。"""
    label = str(row.get("stock_label", "") or "").strip()
    if label and not str(row.get("stock_id", "") or "").strip():
        parts = label.split(None, 1)
        row["stock_id"] = parts[0]
        if len(parts) > 1 and not str(row.get("name", "") or "").strip():
            row["name"] = parts[1]
    return row


def _normalize_row(row: dict[str, Any], zh_sheet_name: str) -> dict[str, Any]:
    """將中文欄名 dict 轉換回內部英文 key（已是英文 key 則原樣保留）。"""
    rev = _REVERSE_MAPS.get(zh_sheet_name, {})
    normalized = {rev.get(str(k).strip(), str(k).strip()): v for k, v in row.items()}
    return _fill_from_stock_label(normalized)


def _is_enabled_value(value: Any) -> bool:
    return str(value).strip().upper() in _ENABLED_TRUE_VALUES


def _find_header_index(headers: list[str], zh_name: str, en_name: str) -> int | None:
    if zh_name in headers:
        return headers.index(zh_name)
    if en_name in headers:
        return headers.index(en_name)
    return None


def _ensure_watchlist_headers(ws) -> list[str]:
    """讀第一列 headers；若為空白則寫入正體中文預設表頭。"""
    values = ws.get_all_values()
    if not values:
        ws.append_row(WATCHLIST_HEADERS)
        return list(WATCHLIST_HEADERS)
    return [h.strip() for h in values[0]]


def read_watchlist() -> list[dict]:
    """從『觀察清單』分頁讀取啟用中的股票清單（回傳英文 key dict）。"""
    sh = get_gsheet()
    ws = _get_worksheet(sh, SHEET_WATCHLIST)
    rows = [_normalize_row(r, SHEET_WATCHLIST) for r in ws.get_all_records()]
    return [r for r in rows if _is_enabled_value(r.get("enabled", ""))]


def append_signals(signals: list[dict]):
    """把選股結果（含估值／籌碼／波動快照）寫回『每日訊號』分頁。"""
    if not signals:
        return
    sh = get_gsheet()
    try:
        ws = _get_worksheet(sh, SHEET_SIGNALS)
        existing_headers = [h.strip() for h in (ws.row_values(1) if hasattr(ws, "row_values") else (ws.get_all_values()[:1] or [[]])[0])]
        if len(existing_headers) < len(SIGNALS_HEADERS):
            if ws.col_count < len(SIGNALS_HEADERS):
                ws.resize(rows=ws.row_count, cols=len(SIGNALS_HEADERS))
            # 非破壞性補齊尾部新表頭，不動既有歷史列
            end_col = chr(ord("A") + len(SIGNALS_HEADERS) - 1) if len(SIGNALS_HEADERS) <= 26 else ""
            if end_col:
                ws.update([SIGNALS_HEADERS], range_name=f"A1:{end_col}1")
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SHEET_SIGNALS, rows=1000, cols=max(26, len(SIGNALS_HEADERS)))
        ws.append_row(SIGNALS_HEADERS)

    rows = []
    for s in signals:
        c = s.get("components", {})
        vol = c.get("volatility") or {}
        rows.append([
            s.get("date", ""),
            s.get("stock_id", ""),
            s.get("name", ""),
            s.get("action", ""),
            s.get("signal_score", ""),
            s.get("entry_price", ""),
            s.get("stop_loss_price", ""),
            s.get("target_price", ""),
            s.get("risk_reward_ratio", ""),
            s.get("position_size_pct", ""),
            c.get("backtest_winrate", ""),
            c.get("backtest_samples", ""),
            ", ".join(c.get("tech_signals", [])),
            " / ".join(s.get("risk_notes", [])),
            s.get("strategy_id", ""),
            c.get("pe", "") if c.get("pe") is not None else "",
            c.get("pb", "") if c.get("pb") is not None else "",
            c.get("dividend_yield", "") if c.get("dividend_yield") is not None else "",
            c.get("revenue_yoy", "") if c.get("revenue_yoy") is not None else "",
            c.get("inst_5d_net", "") if c.get("inst_5d_net") is not None else "",
            c.get("short_margin_ratio", "") if c.get("short_margin_ratio") is not None else "",
            c.get("foreign_ratio", "") if c.get("foreign_ratio") is not None else "",
            vol.get("small_pct", "") if vol.get("small_pct") is not None else "",
            vol.get("big_pct", "") if vol.get("big_pct") is not None else "",
            vol.get("atr_pct", "") if vol.get("atr_pct") is not None else "",
            s.get("confidence_prob", "") if s.get("confidence_prob") is not None else "",
        ])
    ws.append_rows(rows)


def add_to_watchlist(stock_id: str, name: str = "", category: str = "", strategy: str = "") -> dict:
    """新增一檔股票到『觀察清單』（相容中英文表頭與狀態值）。"""
    sh = get_gsheet()
    ws = _get_worksheet(sh, SHEET_WATCHLIST)
    headers = _ensure_watchlist_headers(ws)

    label_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["stock_label"], "stock_label")
    sid_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["stock_id"], "stock_id")
    name_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["name"], "name")
    cat_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["category"], "category")
    en_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["enabled"], "enabled")
    strat_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["strategy"], "strategy")
    if (sid_idx is None and label_idx is None) or en_idx is None:
        return {"status": "invalid_headers"}

    rows = [_normalize_row(r, SHEET_WATCHLIST) for r in ws.get_all_records()]
    for i, r in enumerate(rows, start=2):
        if str(r.get("stock_id", "")).strip() == str(stock_id).strip():
            if _is_enabled_value(r.get("enabled", "")):
                return {
                    "status": "exists",
                    "stock_id": stock_id,
                    "name": r.get("name", name),
                }
            ws.update_cell(i, en_idx + 1, ENABLED_TRUE)
            return {
                "status": "reenabled",
                "stock_id": stock_id,
                "name": r.get("name", name),
            }

    new_row = [""] * len(headers)
    if label_idx is not None:
        # 已有『股票』組合欄時，只寫入該欄，讓代號／名稱／官方類股由 ARRAYFORMULA 自動帶出
        new_row[label_idx] = f"{stock_id} {name}".strip()
    else:
        if sid_idx is not None:
            new_row[sid_idx] = str(stock_id)
        if name_idx is not None:
            new_row[name_idx] = name
        if cat_idx is not None:
            new_row[cat_idx] = category
    new_row[en_idx] = ENABLED_TRUE
    if strat_idx is not None and strategy:
        new_row[strat_idx] = strategy
    ws.append_row(new_row)
    return {"status": "added", "stock_id": stock_id, "name": name}


def remove_from_watchlist(stock_id: str) -> dict:
    """把『觀察清單』該股票的啟用狀態改為「停用」（軟刪除，保留歷史）。"""
    sh = get_gsheet()
    ws = _get_worksheet(sh, SHEET_WATCHLIST)
    headers = _ensure_watchlist_headers(ws)
    en_idx = _find_header_index(headers, WATCHLIST_HEADER_MAP["enabled"], "enabled")
    if en_idx is None:
        return {"status": "no_enabled_column"}

    rows = [_normalize_row(r, SHEET_WATCHLIST) for r in ws.get_all_records()]
    for i, r in enumerate(rows, start=2):
        if str(r.get("stock_id", "")).strip() == str(stock_id).strip():
            ws.update_cell(i, en_idx + 1, ENABLED_FALSE)
            return {"status": "disabled", "stock_id": stock_id}
    return {"status": "not_found", "stock_id": stock_id}


def read_latest_signals(limit: int = 50) -> list[dict]:
    """從『每日訊號』分頁讀最近 N 筆紀錄（最新的在最前，回傳英文 key dict）。"""
    sh = get_gsheet()
    try:
        ws = _get_worksheet(sh, SHEET_SIGNALS)
    except gspread.WorksheetNotFound:
        return []
    rows = [_normalize_row(r, SHEET_SIGNALS) for r in ws.get_all_records()]
    if not rows:
        return []
    return rows[-limit:][::-1]


def read_performance() -> list[dict]:
    """讀取『績效追蹤』分頁的所有追蹤紀錄（回傳英文 key dict）。"""
    sh = get_gsheet()
    try:
        ws = _get_worksheet(sh, SHEET_PERFORMANCE)
    except gspread.WorksheetNotFound:
        return []
    return [_normalize_row(r, SHEET_PERFORMANCE) for r in ws.get_all_records()]


def write_performance(records: list[dict]):
    """整張『績效追蹤』分頁清空重寫（使用正體中文表頭）。"""
    sh = get_gsheet()
    try:
        ws = _get_worksheet(sh, SHEET_PERFORMANCE)
        ws.clear()
        if ws.col_count < len(PERFORMANCE_HEADERS):
            ws.resize(rows=max(ws.row_count, len(records) + 100), cols=len(PERFORMANCE_HEADERS))
    except gspread.WorksheetNotFound:
        rows_alloc = max(2000, len(records) + 100)
        ws = sh.add_worksheet(
            title=SHEET_PERFORMANCE, rows=rows_alloc, cols=len(PERFORMANCE_HEADERS)
        )

    ws.append_row(PERFORMANCE_HEADERS)
    if not records:
        return

    rows = [[r.get(k, "") for k in PERFORMANCE_KEYS] for r in records]
    ws.append_rows(rows)


def read_holdings() -> list[dict]:
    """讀取『持股監控』分頁中持有中的真實部位（若分頁不存在則自動建立中文表頭）。"""
    sh = get_gsheet()
    try:
        ws = _get_worksheet(sh, SHEET_HOLDINGS)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SHEET_HOLDINGS, rows=500, cols=len(HOLDINGS_HEADERS))
        ws.append_row(HOLDINGS_HEADERS)
        return []

    rows = [_normalize_row(r, SHEET_HOLDINGS) for r in ws.get_all_records()]
    open_holdings = []
    for r in rows:
        sid = str(r.get("stock_id", "")).strip()
        if not sid:
            continue
        status = str(r.get("status", "")).strip().upper()
        if status in _CLOSED_STATUSES:
            continue
        open_holdings.append(r)
    return open_holdings


def read_night_validation() -> list[dict]:
    """讀取『盤前驗證』分頁的所有歷史紀錄（回傳英文 key dict）。"""
    sh = get_gsheet()
    try:
        ws = sh.worksheet(SHEET_NIGHT_VALIDATION)
    except gspread.WorksheetNotFound:
        return []
    return [_normalize_row(r, SHEET_NIGHT_VALIDATION) for r in ws.get_all_records()]


def write_night_validation(records: list[dict]) -> None:
    """整張『盤前驗證』分頁寫入（供回補與依日期去重更新使用）。"""
    sh = get_gsheet()
    needed_rows = max(600, len(records) + 100)
    try:
        ws = sh.worksheet(SHEET_NIGHT_VALIDATION)
        ws.clear()
        if ws.row_count < needed_rows or ws.col_count < len(NIGHT_VALIDATION_HEADERS):
            ws.resize(rows=needed_rows, cols=max(ws.col_count, len(NIGHT_VALIDATION_HEADERS)))
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(
            title=SHEET_NIGHT_VALIDATION,
            rows=needed_rows,
            cols=len(NIGHT_VALIDATION_HEADERS),
        )

    ws.append_row(NIGHT_VALIDATION_HEADERS)
    if not records:
        return
    rows = [[r.get(k, "") for k in NIGHT_VALIDATION_KEYS] for r in records]
    ws.append_rows(rows)


def upsert_night_validation(record: dict) -> list[dict]:
    """新增或更新單一交易日的『盤前驗證』紀錄（依 date 去重），回傳最新完整清單。"""
    target_date = str(record.get("date", "")).strip()
    existing = read_night_validation()
    by_date = {str(r.get("date", "")).strip(): r for r in existing if str(r.get("date", "")).strip()}
    if target_date:
        by_date[target_date] = record
    merged = [by_date[d] for d in sorted(by_date.keys())]
    write_night_validation(merged)
    return merged

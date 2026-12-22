"""一次性／可重複執行的 Google Sheet 正體中文遷移與下拉選單設定腳本。

執行內容（保留全部既有資料，支援重複執行）：
1. 分頁改名：
   Watchlist -> 觀察清單
   Signals -> 每日訊號
   Performance -> 績效追蹤
   Holdings -> 持股監控
2. 第一列英文欄位名稱改為正體中文（未知的自訂欄位原樣保留）
3. 正規化既有狀態值：
   觀察清單「啟用狀態」: TRUE/1/YES -> 啟用、FALSE/0/NO -> 停用
   持股監控「持股狀態」: OPEN -> 持有中、CLOSED/已賣出 -> 已出場
4. 建立前方加 `_` 的下拉選單資料來源分頁：
   _類股清單（自動保留既有觀察清單內所有類股）、_啟用狀態、_持股狀態、
   _訊號類型、_追蹤狀態、_是否選項
5. 透過 Google Sheets batchUpdate 套用 ONE_OF_RANGE 資料驗證下拉選單

執行: uv run python scripts/migrate_sheet_zh.py
"""

from __future__ import annotations

import os
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import gspread

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stock_strategies.sheet import (
    ENABLED_FALSE,
    ENABLED_TRUE,
    HOLDINGS_HEADER_MAP,
    HOLDINGS_HEADERS,
    HOLDING_CLOSED,
    HOLDING_OPEN,
    LOOKUP_CATEGORIES,
    LOOKUP_ENABLED,
    LOOKUP_HOLDING_STATUS,
    LOOKUP_PERF_STATUS,
    LOOKUP_SIGNAL_ACTIONS,
    LOOKUP_YES_NO,
    PERFORMANCE_HEADER_MAP,
    PERFORMANCE_HEADERS,
    SHEET_HOLDINGS,
    SHEET_PERFORMANCE,
    SHEET_SIGNALS,
    SHEET_WATCHLIST,
    SIGNALS_HEADER_MAP,
    SIGNALS_HEADERS,
    WATCHLIST_HEADER_MAP,
    WATCHLIST_HEADERS,
    get_gsheet,
)

TAB_CONFIGS = [
    ("Watchlist", SHEET_WATCHLIST, WATCHLIST_HEADER_MAP, WATCHLIST_HEADERS),
    ("Signals", SHEET_SIGNALS, SIGNALS_HEADER_MAP, SIGNALS_HEADERS),
    ("Performance", SHEET_PERFORMANCE, PERFORMANCE_HEADER_MAP, PERFORMANCE_HEADERS),
    ("Holdings", SHEET_HOLDINGS, HOLDINGS_HEADER_MAP, HOLDINGS_HEADERS),
]

DEFAULT_CATEGORIES = ["AI", "電子", "ETF", "金融", "機械", "鋼鐵", "其他"]

_ENABLED_TRUE_SET = {"TRUE", "1", "YES", ENABLED_TRUE}
_ENABLED_FALSE_SET = {"FALSE", "0", "NO", ENABLED_FALSE}
_CLOSED_SET = {"CLOSED", "CLOSE", "SOLD", "SELL", "FALSE", "0", "NO", "已賣出", HOLDING_CLOSED}
_OPEN_SET = {"OPEN", "TRUE", "1", "YES", HOLDING_OPEN}


def _col_letter(index_0: int) -> str:
    n = index_0 + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _rename_or_create_tab(sh, old_name: str, zh_name: str, default_headers: list[str]):
    """若已有中文分頁直接沿用；若有舊英文分頁則改名；都沒有則新建。"""
    titles = {ws.title: ws for ws in sh.worksheets()}
    if zh_name in titles:
        print(f"  ✓ 分頁已存在：{zh_name}")
        return titles[zh_name]
    if old_name in titles:
        ws = titles[old_name]
        sh.batch_update({
            "requests": [{
                "updateSheetProperties": {
                    "properties": {"sheetId": ws.id, "title": zh_name},
                    "fields": "title",
                }
            }]
        })
        print(f"  ↻ 分頁改名：{old_name} → {zh_name}")
        return sh.worksheet(zh_name)
    ws = sh.add_worksheet(title=zh_name, rows=1000, cols=max(20, len(default_headers)))
    ws.append_row(default_headers)
    print(f"  + 新建分頁：{zh_name}")
    return ws


def _migrate_headers(ws, header_map: dict[str, str], default_headers: list[str]) -> list[str]:
    """把第一列英文欄名轉成正體中文（未知欄位原樣保留）。"""
    values = ws.get_all_values()
    if not values:
        ws.append_row(default_headers)
        print(f"    + 寫入表頭：{default_headers}")
        return list(default_headers)

    old_headers = [h.strip() for h in values[0]]
    new_headers = [header_map.get(h, h) for h in old_headers]
    if new_headers != old_headers:
        end_col = _col_letter(len(new_headers) - 1)
        ws.update(values=[new_headers], range_name=f"A1:{end_col}1")
        print(f"    ↻ 表頭更新：{old_headers} → {new_headers}")
    return new_headers


def _normalize_column(ws, headers: list[str], col_name: str, mapper) -> list[str]:
    """正規化指定欄位的既有值，回傳更新後的非空值清單。"""
    if col_name not in headers:
        return []
    col_idx = headers.index(col_name) + 1  # 1-based
    col_vals = ws.col_values(col_idx)
    if len(col_vals) <= 1:
        return []

    data_vals = col_vals[1:]
    new_vals = [mapper(v) for v in data_vals]
    if new_vals != data_vals:
        col_let = _col_letter(col_idx - 1)
        ws.update(
            values=[[v] for v in new_vals],
            range_name=f"{col_let}2:{col_let}{len(new_vals) + 1}",
        )
        changed = sum(1 for a, b in zip(data_vals, new_vals) if a != b)
        print(f"    ↻ 欄位「{col_name}」已正規化 {changed} 筆資料")
    return [v for v in new_vals if str(v).strip()]


def _map_enabled(val: str) -> str:
    upper = str(val).strip().upper()
    if upper in _ENABLED_TRUE_SET:
        return ENABLED_TRUE
    if upper in _ENABLED_FALSE_SET:
        return ENABLED_FALSE
    return str(val).strip()


def _map_holding_status(val: str) -> str:
    text = str(val).strip()
    if not text:
        return ""
    upper = text.upper()
    if upper in _CLOSED_SET:
        return HOLDING_CLOSED
    if upper in _OPEN_SET:
        return HOLDING_OPEN
    return text


def _ensure_lookup_tab(sh, title: str, header: str, values: list[str]):
    """建立 `_` 開頭的下拉選單資料來源分頁；若已存在僅補入缺漏的項目。"""
    # 去重並維持順序
    deduped: list[str] = []
    for v in values:
        s = str(v).strip()
        if s and s not in deduped:
            deduped.append(s)

    try:
        ws = sh.worksheet(title)
        existing_rows = ws.get_all_values()
        if not existing_rows:
            ws.update(values=[[header]] + [[v] for v in deduped], range_name=f"A1:A{len(deduped) + 1}")
            print(f"  + 初始化選單分頁：{title} ({len(deduped)} 項)")
            return ws
        existing_vals = [r[0].strip() for r in existing_rows[1:] if r and r[0].strip()]
        to_add = [v for v in deduped if v not in existing_vals]
        if to_add:
            start_row = len(existing_rows) + 1
            ws.update(values=[[v] for v in to_add], range_name=f"A{start_row}:A{start_row + len(to_add) - 1}")
            print(f"  ↻ 選單分頁 {title} 補入：{to_add}")
        else:
            print(f"  ✓ 選單分頁已存在：{title} ({len(existing_vals)} 項)")
        return ws
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=max(50, len(deduped) + 20), cols=2)
        ws.update(values=[[header]] + [[v] for v in deduped], range_name=f"A1:A{len(deduped) + 1}")
        print(f"  + 新建選單分頁：{title} ({len(deduped)} 項)")
        return ws


def _validation_request(sheet_id: int, col_idx_0: int, row_end: int, range_formula: str) -> dict:
    return {
        "setDataValidation": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,  # 從第 2 列開始（跳過表頭）
                "endRowIndex": row_end,
                "startColumnIndex": col_idx_0,
                "endColumnIndex": col_idx_0 + 1,
            },
            "rule": {
                "condition": {
                    "type": "ONE_OF_RANGE",
                    "values": [{"userEnteredValue": f"={range_formula}"}],
                },
                "showCustomUi": True,
                "strict": True,
            },
        }
    }


def _apply_dropdowns(sh, sheet_headers: dict[str, tuple[object, list[str]]]):
    """對各主分頁欄位套用 ONE_OF_RANGE 下拉選單。"""
    rules = [
        (SHEET_WATCHLIST, "類股分類", f"'{LOOKUP_CATEGORIES}'!$A$2:$A$200"),
        (SHEET_WATCHLIST, "啟用狀態", f"'{LOOKUP_ENABLED}'!$A$2:$A$10"),
        (SHEET_HOLDINGS, "持股狀態", f"'{LOOKUP_HOLDING_STATUS}'!$A$2:$A$10"),
        (SHEET_SIGNALS, "訊號", f"'{LOOKUP_SIGNAL_ACTIONS}'!$A$2:$A$10"),
        (SHEET_PERFORMANCE, "追蹤狀態", f"'{LOOKUP_PERF_STATUS}'!$A$2:$A$10"),
        (SHEET_PERFORMANCE, "觸及停利", f"'{LOOKUP_YES_NO}'!$A$2:$A$10"),
        (SHEET_PERFORMANCE, "觸及停損", f"'{LOOKUP_YES_NO}'!$A$2:$A$10"),
    ]
    requests = []
    for tab_name, col_name, formula in rules:
        ws, headers = sheet_headers[tab_name]
        if col_name not in headers:
            print(f"  ⚠️ 略過下拉驗證：{tab_name} 找不到欄位「{col_name}」")
            continue
        col_idx = headers.index(col_name)
        row_end = max(ws.row_count, 500)
        requests.append(_validation_request(ws.id, col_idx, row_end, formula))
        print(f"  ✓ 設定下拉選單：{tab_name}.{col_name} ← {formula}")

    if requests:
        sh.batch_update({"requests": requests})


def migrate() -> None:
    sh = get_gsheet()
    print(f"開始遷移 Google Sheet：{sh.title}")

    # 1. 分頁改名 / 建立 & 表頭轉中文
    print("\n[1/4] 遷移主分頁與欄位名稱...")
    sheet_headers: dict[str, tuple[object, list[str]]] = {}
    for old_name, zh_name, hmap, default_headers in TAB_CONFIGS:
        ws = _rename_or_create_tab(sh, old_name, zh_name, default_headers)
        headers = _migrate_headers(ws, hmap, default_headers)
        sheet_headers[zh_name] = (ws, headers)

    # 2. 正規化既有狀態值 & 收集觀察清單既有類股
    print("\n[2/4] 正規化既有欄位值...")
    wl_ws, wl_headers = sheet_headers[SHEET_WATCHLIST]
    _normalize_column(wl_ws, wl_headers, "啟用狀態", _map_enabled)
    existing_categories = _normalize_column(
        wl_ws, wl_headers, "類股分類", lambda v: str(v).strip()
    )

    h_ws, h_headers = sheet_headers[SHEET_HOLDINGS]
    _normalize_column(h_ws, h_headers, "持股狀態", _map_holding_status)

    # 3. 建立 `_` 下拉選單資料來源分頁
    print("\n[3/4] 建立下拉選單資料來源分頁...")
    _ensure_lookup_tab(sh, LOOKUP_CATEGORIES, "類股分類", existing_categories + DEFAULT_CATEGORIES)
    _ensure_lookup_tab(sh, LOOKUP_ENABLED, "啟用狀態", [ENABLED_TRUE, ENABLED_FALSE])
    _ensure_lookup_tab(sh, LOOKUP_HOLDING_STATUS, "持股狀態", [HOLDING_OPEN, HOLDING_CLOSED])
    _ensure_lookup_tab(sh, LOOKUP_SIGNAL_ACTIONS, "訊號", ["BUY", "WATCH", "SKIP", "ERROR"])
    _ensure_lookup_tab(sh, LOOKUP_PERF_STATUS, "追蹤狀態", ["追蹤中", "完成"])
    _ensure_lookup_tab(sh, LOOKUP_YES_NO, "是否", ["Y", "N"])

    # 4. 套用資料驗證下拉選單
    print("\n[4/4] 套用下拉選單資料驗證...")
    _apply_dropdowns(sh, sheet_headers)

    print("\n✅ Google Sheet 正體中文遷移完成！")


if __name__ == "__main__":
    migrate()

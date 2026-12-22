"""同步 `strategies/*.json` 至 Google Sheet `_策略清單`，並在『觀察清單』加上『採用策略』下拉選單。

功能（可重複執行）：
1. 讀取 `strategies/*.json` 中所有有效策略（排除格式錯誤的檔案）
2. 寫入 `_策略清單`：策略名稱、策略ID、來源、說明、停損%、停利%、持有交易日
3. 確認『觀察清單』有『採用策略』欄（若沒有則自動新增於最後一欄，不影響既有 A–E 欄與公式）
4. 將『觀察清單』既有資料列中空白的『採用策略』預填為預設策略名稱
5. 套用嚴格 ONE_OF_RANGE 下拉驗證（來源：'_策略清單'!$A$2:$A...）

執行: uv run python scripts/sync_strategies.py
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

from stock_strategies.loader import list_strategies
from stock_strategies.sheet import (
    LOOKUP_STRATEGIES,
    SHEET_WATCHLIST,
    get_gsheet,
)

STRATEGY_CATALOG_HEADERS = [
    "策略名稱", "策略ID", "來源", "說明", "停損%", "停利%", "持有交易日",
]


def _col_letter(index_0: int) -> str:
    n = index_0 + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def build_strategy_rows(strategies: list[dict]) -> list[list]:
    """將有效策略 dict 清單整理為 `_策略清單` 資料列（default 排最前）。"""
    valid = [s for s in strategies if "error" not in s and "params" in s]
    valid.sort(key=lambda s: (0 if s.get("id") == "default" else 1, s.get("source") != "default", s.get("id", "")))
    rows = []
    for s in valid:
        p = s["params"]
        rows.append([
            s.get("name", s["id"]),
            s["id"],
            s.get("source", ""),
            s.get("description", ""),
            round(float(p.get("stop_loss", 0.08)) * 100, 1),
            round(float(p.get("target_return", 0.10)) * 100, 1),
            int(p.get("hold_days", 20)),
        ])
    return rows


def _ensure_strategy_lookup_tab(sh, rows: list[list]):
    total_rows = max(len(rows) + 20, 50)
    try:
        ws = sh.worksheet(LOOKUP_STRATEGIES)
        ws.clear()
        if ws.row_count < total_rows or ws.col_count < len(STRATEGY_CATALOG_HEADERS):
            ws.resize(rows=total_rows, cols=max(ws.col_count, len(STRATEGY_CATALOG_HEADERS)))
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(
            title=LOOKUP_STRATEGIES, rows=total_rows, cols=len(STRATEGY_CATALOG_HEADERS)
        )

    all_values = [STRATEGY_CATALOG_HEADERS] + rows
    ws.update(
        values=all_values,
        range_name=f"A1:{_col_letter(len(STRATEGY_CATALOG_HEADERS) - 1)}{len(all_values)}",
        value_input_option="RAW",
    )
    print(f"  ✓ 已更新 {LOOKUP_STRATEGIES}：{len(rows)} 組策略")
    return ws


def _ensure_watchlist_strategy_column(sh, wl_ws, default_strategy_name: str, lookup_end_row: int):
    values = wl_ws.get_all_values()
    if not values:
        return
    headers = [h.strip() for h in values[0]]
    if "採用策略" in headers:
        col_idx = headers.index("採用策略")
    else:
        col_idx = len(headers)
        if wl_ws.col_count <= col_idx:
            wl_ws.resize(rows=wl_ws.row_count, cols=col_idx + 1)
        col_let = _col_letter(col_idx)
        wl_ws.update(values=[["採用策略"]], range_name=f"{col_let}1", value_input_option="RAW")
        print(f"  + {wl_ws.title} 新增欄位「採用策略」({col_let} 欄)")

    col_let = _col_letter(col_idx)
    if len(values) > 1 and default_strategy_name:
        updates: list[list[str]] = []
        filled = 0
        for row in values[1:]:
            has_stock = any(str(c).strip() for c in row[:2])
            cur = row[col_idx].strip() if col_idx < len(row) else ""
            if has_stock and not cur:
                updates.append([default_strategy_name])
                filled += 1
            else:
                updates.append([cur])
        if filled > 0:
            wl_ws.update(
                values=updates,
                range_name=f"{col_let}2:{col_let}{len(updates) + 1}",
                value_input_option="RAW",
            )
            print(f"  ↻ {wl_ws.title} 已為 {filled} 筆既有股票預填預設策略：{default_strategy_name}")

    row_end = max(wl_ws.row_count, 500)
    sh.batch_update({
        "requests": [{
            "setDataValidation": {
                "range": {
                    "sheetId": wl_ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": row_end,
                    "startColumnIndex": col_idx,
                    "endColumnIndex": col_idx + 1,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_RANGE",
                        "values": [{
                            "userEnteredValue": f"='{LOOKUP_STRATEGIES}'!$A$2:$A${lookup_end_row}",
                        }],
                    },
                    "showCustomUi": True,
                    "strict": True,
                },
            }
        }]
    })
    print(f"  ✓ {wl_ws.title}.採用策略 ({col_let} 欄) 已套用下拉選單 ← '{LOOKUP_STRATEGIES}'!$A$2:$A${lookup_end_row}")


def sync() -> None:
    strategies = list_strategies()
    rows = build_strategy_rows(strategies)
    if not rows:
        raise RuntimeError("strategies/ 目錄下找不到任何有效策略檔")

    default_name = rows[0][0]
    for r in rows:
        if r[1] == "default":
            default_name = r[0]
            break

    sh = get_gsheet()
    print(f"開始同步策略清單至 Google Sheet：{sh.title}")
    lookup_ws = _ensure_strategy_lookup_tab(sh, rows)
    wl_ws = sh.worksheet(SHEET_WATCHLIST)
    _ensure_watchlist_strategy_column(sh, wl_ws, default_name, max(lookup_ws.row_count, len(rows) + 20))

    print("\n驗證『觀察清單』目前內容：")
    for row in wl_ws.get("A1:F20"):
        print("  ", row)
    print("\n✅ 完成！")


if __name__ == "__main__":
    sync()

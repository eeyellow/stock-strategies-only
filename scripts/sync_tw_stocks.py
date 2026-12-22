"""同步全市場台股／ETF 清單至 `_台股清單`，並設定方案 2 組合下拉與自動帶出。

功能（可重複執行）：
1. 透過 FinMind `TaiwanStockInfo` 取得上市／上櫃／興櫃股票與 ETF（排除指數與權證）
2. 保留既有『觀察清單』與『持股監控』中可能尚未出現在 API 的代號（避免嚴格下拉驗證報錯）
3. 寫入 `_台股清單`：搜尋標籤（如 `2330 台積電`）、股票代號（純文字）、股票名稱、市場別、產業別
4. 在『觀察清單』與『持股監控』加入第一欄『股票』下拉選單（來源 `_台股清單!A2:A...`）
   - 支援直接輸入代號或中文名稱模糊搜尋
   - 『股票代號』(B 欄) 與『股票名稱』(C 欄) 自動以 ARRAYFORMULA + VLOOKUP 帶出

執行: uv run python scripts/sync_tw_stocks.py
"""

from __future__ import annotations

import os
import sys
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import gspread
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stock_strategies.datasources import get_stock_info
from stock_strategies.sheet import (
    HOLDINGS_HEADERS,
    LOOKUP_CATEGORIES,
    LOOKUP_STOCKS,
    SHEET_HOLDINGS,
    SHEET_WATCHLIST,
    WATCHLIST_HEADERS,
    get_gsheet,
)

CATALOG_HEADERS = ["搜尋標籤", "股票代號", "股票名稱", "市場別", "產業別"]
_MARKET_LABELS = {"twse": "上市", "tpex": "上櫃", "emerging": "興櫃"}
_MARKET_PRIORITY = {"twse": 0, "tpex": 1, "emerging": 2}
_EXCLUDED_INDUSTRIES = {"Index", "大盤", "指數"}


def _is_valid_equity_or_etf(stock_id: str, industry: str) -> bool:
    sid = stock_id.strip().upper()
    if not sid:
        return False
    if industry.strip() in _EXCLUDED_INDUSTRIES:
        return False
    # 排除權證／大量衍生商品（保留所有 00 開頭 ETF 與一般 4 碼股票／5 碼特別股）
    if len(sid) >= 6 and not sid.startswith("00"):
        return False
    return True


def _normalize_industry(stock_id: str, industry: str) -> str:
    clean = industry.strip()
    if clean:
        return clean
    return "ETF" if stock_id.strip().upper().startswith("00") else "其他"


def build_stock_catalog(
    info_df: pd.DataFrame,
    existing_items: list[tuple[str, str]] | None = None,
) -> list[list[str]]:
    """將 FinMind TaiwanStockInfo 整理成 `_台股清單` 資料列（去重、排序、保留既有項目）。"""
    best_by_id: dict[str, tuple[int, list[str]]] = {}

    if info_df is not None and not info_df.empty:
        for rec in info_df.to_dict(orient="records"):
            sid = str(rec.get("stock_id", "") or "").strip()
            name = str(rec.get("stock_name", "") or "").strip()
            market_raw = str(rec.get("type", "") or "").strip().lower()
            industry = str(rec.get("industry_category", "") or "").strip()
            if not name or not _is_valid_equity_or_etf(sid, industry):
                continue
            prio = _MARKET_PRIORITY.get(market_raw, 9)
            market_label = _MARKET_LABELS.get(market_raw, market_raw)
            industry_label = _normalize_industry(sid, industry)
            label = f"{sid} {name}"
            row = [label, sid, name, market_label, industry_label]
            if sid not in best_by_id or prio < best_by_id[sid][0]:
                best_by_id[sid] = (prio, row)

    # 確保觀察清單／持股監控既有股票一定存在於清單中，避免嚴格下拉驗證出現警告
    for sid, name in (existing_items or []):
        sid_clean = str(sid or "").strip()
        name_clean = str(name or "").strip()
        if not sid_clean or sid_clean in best_by_id:
            continue
        label = f"{sid_clean} {name_clean}".strip()
        best_by_id[sid_clean] = (10, [label, sid_clean, name_clean, "", _normalize_industry(sid_clean, "")])

    sorted_rows = [best_by_id[sid][1] for sid in sorted(best_by_id.keys())]

    # 若有極少數不同代號卻撞到完全相同 label 的情況，確保唯一
    seen_labels: set[str] = set()
    unique_rows: list[list[str]] = []
    for row in sorted_rows:
        label, sid, name, market, industry = row
        if label in seen_labels:
            label = f"{sid} {name} ({market})" if market else f"{sid} {name}#{sid}"
        seen_labels.add(label)
        unique_rows.append([label, sid, name, market, industry])
    return unique_rows


def _collect_existing_stocks(ws) -> list[tuple[str, str]]:
    values = ws.get_all_values()
    if len(values) <= 1:
        return []
    headers = [h.strip() for h in values[0]]
    sid_idx = headers.index("股票代號") if "股票代號" in headers else None
    name_idx = headers.index("股票名稱") if "股票名稱" in headers else None
    if sid_idx is None:
        return []
    items: list[tuple[str, str]] = []
    for row in values[1:]:
        sid = row[sid_idx].strip() if sid_idx < len(row) else ""
        name = row[name_idx].strip() if (name_idx is not None and name_idx < len(row)) else ""
        if sid:
            items.append((sid, name))
    return items


def _ensure_catalog_tab(sh, rows: list[list[str]]):
    total_rows = max(len(rows) + 50, 200)
    try:
        ws = sh.worksheet(LOOKUP_STOCKS)
        ws.clear()
        if ws.row_count < total_rows or ws.col_count < len(CATALOG_HEADERS):
            ws.resize(rows=total_rows, cols=max(ws.col_count, len(CATALOG_HEADERS)))
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=LOOKUP_STOCKS, rows=total_rows, cols=len(CATALOG_HEADERS))

    # 以 RAW 寫入，避免 0050 等代號被 Google Sheets 轉成數字 50
    all_values = [CATALOG_HEADERS] + rows
    ws.update(values=all_values, range_name=f"A1:E{len(all_values)}", value_input_option="RAW")

    # 將『股票代號』(B 欄) 格式設為純文字
    sh.batch_update({
        "requests": [{
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": ws.row_count,
                    "startColumnIndex": 1,
                    "endColumnIndex": 2,
                },
                "cell": {
                    "userEnteredFormat": {
                        "numberFormat": {"type": "TEXT"},
                    }
                },
                "fields": "userEnteredFormat.numberFormat",
            }
        }]
    })
    print(f"  ✓ 已更新 {LOOKUP_STOCKS}：{len(rows)} 檔台股／ETF")
    return ws


def _upgrade_target_sheet(
    sh,
    ws,
    default_headers: list[str],
    label_by_id: dict[str, str],
    dropdown_end_row: int,
):
    values = ws.get_all_values()
    if not values:
        ws.append_row(default_headers)
        values = [default_headers]

    headers = [h.strip() for h in values[0]]
    if "股票" not in headers:
        # 在最左側插入新的『股票』欄（既有欄位與資料驗證自動往右移一格）
        sh.batch_update({
            "requests": [{
                "insertDimension": {
                    "range": {
                        "sheetId": ws.id,
                        "dimension": "COLUMNS",
                        "startIndex": 0,
                        "endIndex": 1,
                    },
                    "inheritFromBefore": False,
                }
            }]
        })
        ws.update(values=[["股票"]], range_name="A1", value_input_option="RAW")
        print(f"  + {ws.title} 新增第一欄「股票」")
        values = ws.get_all_values()
        headers = [h.strip() for h in values[0]]

    label_idx = headers.index("股票")
    sid_idx = headers.index("股票代號")
    name_idx = headers.index("股票名稱")

    # 將既有資料列填入對應的『搜尋標籤』
    if len(values) > 1:
        labels_to_write: list[list[str]] = []
        changed = False
        for row in values[1:]:
            cur_label = row[label_idx].strip() if label_idx < len(row) else ""
            sid = row[sid_idx].strip() if sid_idx < len(row) else ""
            name = row[name_idx].strip() if name_idx < len(row) else ""
            if sid and sid in label_by_id:
                target_label = label_by_id[sid]
            elif sid:
                target_label = f"{sid} {name}".strip()
            else:
                target_label = cur_label
            if target_label != cur_label:
                changed = True
            labels_to_write.append([target_label])

        if changed and labels_to_write:
            ws.update(
                values=labels_to_write,
                range_name=f"A2:A{len(labels_to_write) + 1}",
                value_input_option="RAW",
            )
            print(f"  ↻ {ws.title} 已回填 {sum(1 for r in labels_to_write if r[0])} 筆股票標籤")

    # 清空 B2:C{end}，避免舊文字擋住 ARRAYFORMULA 展開（#REF!）
    row_end = max(ws.row_count, 500)
    ws.batch_clear([f"B2:C{ws.row_count}"])

    # 在 B2（股票代號）與 C2（股票名稱）寫入 ARRAYFORMULA + VLOOKUP
    formula_id = f'=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,\'{LOOKUP_STOCKS}\'!$A:$C,2,FALSE),"")))'
    formula_name = f'=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,\'{LOOKUP_STOCKS}\'!$A:$C,3,FALSE),"")))'
    ws.update(
        values=[[formula_id, formula_name]],
        range_name="B2:C2",
        value_input_option="USER_ENTERED",
    )

    # 清除舊文字格式/設代號為純文字，並對 A 欄套用嚴格下拉選單（支援模糊搜尋）
    sh.batch_update({
        "requests": [
            {
                "repeatCell": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": 1,
                        "endRowIndex": row_end,
                        "startColumnIndex": sid_idx,
                        "endColumnIndex": sid_idx + 1,
                    },
                    "cell": {
                        "userEnteredFormat": {"numberFormat": {"type": "TEXT"}},
                    },
                    "fields": "userEnteredFormat.numberFormat",
                }
            },
            {
                "setDataValidation": {
                    "range": {
                        "sheetId": ws.id,
                        "startRowIndex": 1,
                        "endRowIndex": row_end,
                        "startColumnIndex": label_idx,
                        "endColumnIndex": label_idx + 1,
                    },
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_RANGE",
                            "values": [{
                                "userEnteredValue": f"='{LOOKUP_STOCKS}'!$A$2:$A${dropdown_end_row}",
                            }],
                        },
                        "showCustomUi": True,
                        "strict": True,
                    },
                }
            },
        ]
    })
    print(f"  ✓ {ws.title} 已設定「股票」下拉選單與代號／名稱自動帶出公式")


def _sync_category_lookup_tab(sh, catalog_rows: list[list[str]]) -> list[str]:
    """將 `_台股清單` 中所有官方產業別去重排序後更新至 `_類股清單`。"""
    categories = sorted({row[4].strip() for row in catalog_rows if row[4].strip()})
    total_rows = max(len(categories) + 20, 50)
    try:
        ws = sh.worksheet(LOOKUP_CATEGORIES)
        ws.clear()
        if ws.row_count < total_rows:
            ws.resize(rows=total_rows, cols=max(ws.col_count, 2))
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=LOOKUP_CATEGORIES, rows=total_rows, cols=2)

    all_values = [["類股分類"]] + [[c] for c in categories]
    ws.update(values=all_values, range_name=f"A1:A{len(all_values)}", value_input_option="RAW")
    print(f"  ✓ 已更新 {LOOKUP_CATEGORIES}：{len(categories)} 項官方產業分類")
    return categories


def _apply_auto_category_formula(sh, wl_ws) -> None:
    """在『觀察清單』的『類股分類』欄設定 ARRAYFORMULA 自動帶出官方產業別。"""
    headers = [h.strip() for h in wl_ws.get_all_values()[0]]
    if "股票" not in headers or "類股分類" not in headers:
        return
    cat_idx = headers.index("類股分類")
    cat_col_letter = chr(65 + cat_idx)
    row_end = max(wl_ws.row_count, 500)

    # 先清空舊有手動文字，避免阻擋 ARRAYFORMULA 展開
    wl_ws.batch_clear([f"{cat_col_letter}2:{cat_col_letter}{wl_ws.row_count}"])

    # 移除嚴格下拉驗證（此欄已改由公式自動帶出）
    sh.batch_update({
        "requests": [{
            "setDataValidation": {
                "range": {
                    "sheetId": wl_ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": row_end,
                    "startColumnIndex": cat_idx,
                    "endColumnIndex": cat_idx + 1,
                },
                "rule": None,
            }
        }]
    })

    formula_cat = f'=ARRAYFORMULA(IF(A2:A="","",IFERROR(VLOOKUP(A2:A,\'{LOOKUP_STOCKS}\'!$A:$E,5,FALSE),"")))'
    wl_ws.update(
        values=[[formula_cat]],
        range_name=f"{cat_col_letter}2",
        value_input_option="USER_ENTERED",
    )
    print(f"  ✓ {wl_ws.title}「類股分類」({cat_col_letter} 欄) 已改由官方產業別自動帶出")


def sync() -> None:
    if not os.environ.get("FINMIND_TOKEN"):
        print("❌ 缺少環境變數 FINMIND_TOKEN", file=sys.stderr)
        sys.exit(1)

    sh = get_gsheet()
    print(f"開始同步台股清單至 Google Sheet：{sh.title}")

    wl_ws = sh.worksheet(SHEET_WATCHLIST)
    h_ws = sh.worksheet(SHEET_HOLDINGS)
    existing_items = _collect_existing_stocks(wl_ws) + _collect_existing_stocks(h_ws)

    print("從 FinMind 取得 TaiwanStockInfo...")
    info_df = get_stock_info(refresh=True)
    catalog_rows = build_stock_catalog(info_df, existing_items=existing_items)
    if not catalog_rows:
        raise RuntimeError("無法取得有效台股清單（TaiwanStockInfo 為空）")

    label_by_id = {row[1]: row[0] for row in catalog_rows}
    catalog_ws = _ensure_catalog_tab(sh, catalog_rows)
    _sync_category_lookup_tab(sh, catalog_rows)
    dropdown_end_row = max(catalog_ws.row_count, len(catalog_rows) + 50)

    _upgrade_target_sheet(sh, wl_ws, WATCHLIST_HEADERS, label_by_id, dropdown_end_row)
    _apply_auto_category_formula(sh, wl_ws)
    _upgrade_target_sheet(sh, h_ws, HOLDINGS_HEADERS, label_by_id, dropdown_end_row)

    # 讀回觀察清單全部啟用列驗證 B/C/D ARRAYFORMULA 皆正常展開（無 #REF! / #N/A / #ERROR!）
    preview = wl_ws.get("A1:E20")
    print("\n驗證『觀察清單』目前內容：")
    for row in preview:
        print("  ", row)
    bad = [
        cell
        for row in preview[1:]
        for cell in row[:4]
        if str(cell).startswith("#")
    ]
    if bad:
        raise RuntimeError(f"偵測到公式錯誤：{bad}")

    print(f"\n✅ 完成！已同步 {len(catalog_rows)} 檔台股／ETF，並啟用股票代號／名稱／官方類股三欄全自動帶出。")


if __name__ == "__main__":
    sync()

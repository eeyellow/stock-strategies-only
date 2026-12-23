import gspread

from stock_strategies import sheet
from scripts import migrate_sheet_zh as mig


class _FakeWs:
    def __init__(self, title, values=None, sheet_id=1, row_count=500, col_count=30):
        self.title = title
        self.id = sheet_id
        self.row_count = row_count
        self.col_count = col_count
        self._values = [list(r) for r in (values or [])]
        self.updated = []

    def resize(self, rows=None, cols=None):
        if rows is not None:
            self.row_count = rows
        if cols is not None:
            self.col_count = cols

    def get_all_values(self):
        return [list(r) for r in self._values]

    def get_all_records(self):
        if not self._values:
            return []
        headers = self._values[0]
        records = []
        for row in self._values[1:]:
            rec = {}
            for i, h in enumerate(headers):
                rec[h] = row[i] if i < len(row) else ""
            records.append(rec)
        return records

    def col_values(self, col_idx):
        return [r[col_idx - 1] if col_idx - 1 < len(r) else "" for r in self._values]

    def append_row(self, row):
        self._values.append(list(row))

    def append_rows(self, rows):
        self._values.extend(list(r) for r in rows)

    def clear(self):
        self._values = []

    def update_cell(self, row, col, val):
        self._values[row - 1][col - 1] = val

    def update(self, values, range_name):
        self.updated.append((range_name, values))
        if range_name.startswith("A1:") and range_name.endswith("1"):
            self._values[0] = list(values[0])


class _FakeSpreadsheet:
    def __init__(self, worksheets):
        self.title = "Test Sheet"
        self._ws = {ws.title: ws for ws in worksheets}
        self.batch_requests = []

    def worksheets(self):
        return list(self._ws.values())

    def worksheet(self, title):
        if title not in self._ws:
            raise gspread.WorksheetNotFound(title)
        return self._ws[title]

    def add_worksheet(self, title, rows, cols):
        ws = _FakeWs(title, sheet_id=len(self._ws) + 10, row_count=rows)
        self._ws[title] = ws
        return ws

    def batch_update(self, body):
        reqs = body.get("requests", [])
        self.batch_requests.extend(reqs)
        for req in reqs:
            if "updateSheetProperties" in req:
                props = req["updateSheetProperties"]["properties"]
                sid = props["sheetId"]
                new_title = props["title"]
                for old_title, ws in list(self._ws.items()):
                    if ws.id == sid:
                        del self._ws[old_title]
                        ws.title = new_title
                        self._ws[new_title] = ws
                        break


def test_read_watchlist_supports_zh_headers_and_values(monkeypatch):
    ws = _FakeWs(
        sheet.SHEET_WATCHLIST,
        [
            sheet.WATCHLIST_HEADERS,
            ["2330 台積電", "2330", "台積電", "AI", "啟用"],
            ["2855 統一證", "2855", "統一證", "金融", "停用"],
            ["00981A 主動統一台股增長", "", "", "ETF", "TRUE"],
        ],
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([ws]))
    rows = sheet.read_watchlist()
    assert [r["stock_id"] for r in rows] == ["2330", "00981A"]
    assert rows[0]["name"] == "台積電"
    assert rows[0]["category"] == "AI"
    # 即使代號／名稱欄暫空，仍可由『股票』組合欄拆出後備值
    assert rows[1]["name"] == "主動統一台股增長"


def test_read_watchlist_falls_back_to_legacy_english_tab(monkeypatch):
    ws = _FakeWs(
        "Watchlist",
        [
            ["stock_id", "name", "category", "enabled"],
            ["2330", "台積電", "AI", "TRUE"],
        ],
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([ws]))
    rows = sheet.read_watchlist()
    assert rows == [{"stock_id": "2330", "name": "台積電", "category": "AI", "enabled": "TRUE"}]


def test_read_latest_signals_and_performance_zh_mapping(monkeypatch):
    sig_ws = _FakeWs(
        sheet.SHEET_SIGNALS,
        [
            sheet.SIGNALS_HEADERS,
            ["2026-12-22", "2330", "台積電", "WATCH", 77.8, 2195, 2019.4, 2414.5, 1.25, 20, 0.73, 211, "KD黃金交叉", "大盤跌破月線"],
        ],
    )
    perf_ws = _FakeWs(
        sheet.SHEET_PERFORMANCE,
        [
            sheet.PERFORMANCE_HEADERS,
            ["2026-12-01", "2330", "台積電", 2100, 2110, "", "", "", "", "", "", "", "", "", "Y", "N", "追蹤中"],
        ],
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([sig_ws, perf_ws]))

    sigs = sheet.read_latest_signals(limit=10)
    assert sigs[0]["stock_id"] == "2330"
    assert sigs[0]["action"] == "WATCH"
    assert sigs[0]["winrate"] == 0.73

    perf = sheet.read_performance()
    assert perf[0]["signal_date"] == "2026-12-01"
    assert perf[0]["hit_target"] == "Y"
    assert perf[0]["status"] == "追蹤中"


def test_read_holdings_supports_zh_headers_and_status(monkeypatch):
    ws = _FakeWs(
        sheet.SHEET_HOLDINGS,
        [
            sheet.HOLDINGS_HEADERS,
            ["2330 台積電", "2330", "台積電", "2026-12-20", 2150, 100, 8, 10, 20, "持有中", ""],
            ["2855 統一證", "2855", "統一證", "2026-12-10", 45, 1000, "", "", "", "已出場", ""],
            ["0050 元大台灣50", "", "", "2026-12-15", 190, 500, "", "", "", "", ""],
        ],
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([ws]))
    rows = sheet.read_holdings()
    assert [r["stock_id"] for r in rows] == ["2330", "0050"]
    assert rows[0]["entry_price"] == 2150
    assert rows[0]["shares"] == 100
    assert rows[1]["name"] == "元大台灣50"


def test_write_performance_uses_zh_headers(monkeypatch):
    ss = _FakeSpreadsheet([])
    monkeypatch.setattr(sheet, "get_gsheet", lambda: ss)
    sheet.write_performance([{"signal_date": "2026-12-22", "stock_id": "2330", "name": "台積電", "status": "追蹤中"}])
    ws = ss.worksheet(sheet.SHEET_PERFORMANCE)
    assert ws._values[0] == sheet.PERFORMANCE_HEADERS
    assert ws._values[1][0] == "2026-12-22"
    status_idx = sheet.PERFORMANCE_HEADERS.index("追蹤狀態")
    assert ws._values[1][status_idx] == "追蹤中"


def test_migrate_sheet_zh_renames_creates_lookups_and_sets_dropdowns(monkeypatch):
    wl = _FakeWs(
        "Watchlist",
        [
            ["stock_id", "name", "category", "enabled"],
            ["2330", "台積電", "半導體", "TRUE"],
            ["00981A", "主動統一台股增長", "ETF", "FALSE"],
        ],
        sheet_id=1,
    )
    sig = _FakeWs("Signals", [["date", "stock_id", "action"]], sheet_id=2)
    perf = _FakeWs("Performance", [["signal_date", "stock_id", "hit_target", "hit_stop", "status"]], sheet_id=3)
    hold = _FakeWs("Holdings", [["stock_id", "entry_price", "status"], ["2330", 2150, "OPEN"]], sheet_id=4)
    ss = _FakeSpreadsheet([wl, sig, perf, hold])

    monkeypatch.setattr(mig, "get_gsheet", lambda: ss)
    mig.migrate()

    titles = {ws.title for ws in ss.worksheets()}
    assert {
        sheet.SHEET_WATCHLIST,
        sheet.SHEET_SIGNALS,
        sheet.SHEET_PERFORMANCE,
        sheet.SHEET_HOLDINGS,
        sheet.LOOKUP_CATEGORIES,
        sheet.LOOKUP_ENABLED,
        sheet.LOOKUP_HOLDING_STATUS,
        sheet.LOOKUP_SIGNAL_ACTIONS,
        sheet.LOOKUP_PERF_STATUS,
        sheet.LOOKUP_YES_NO,
    }.issubset(titles)

    assert ss.worksheet(sheet.SHEET_WATCHLIST)._values[0] == ["股票代號", "股票名稱", "類股分類", "啟用狀態"]
    assert ss.worksheet(sheet.SHEET_HOLDINGS)._values[0] == ["股票代號", "買入均價", "持股狀態"]

    # _類股清單保留既有「半導體」與「ETF」並補入預設分類
    cat_ws = ss.worksheet(sheet.LOOKUP_CATEGORIES)
    assert cat_ws.updated[0][1][0] == ["類股分類"]
    cat_vals = [r[0] for r in cat_ws.updated[0][1][1:]]
    assert "半導體" in cat_vals and "ETF" in cat_vals and "AI" in cat_vals

    # 驗證有套用 7 條 ONE_OF_RANGE 下拉驗證規則
    dv_reqs = [r for r in ss.batch_requests if "setDataValidation" in r]
    assert len(dv_reqs) == 7
    formulas = [r["setDataValidation"]["rule"]["condition"]["values"][0]["userEnteredValue"] for r in dv_reqs]
    assert f"='{sheet.LOOKUP_CATEGORIES}'!$A$2:$A$200" in formulas
    assert f"='{sheet.LOOKUP_ENABLED}'!$A$2:$A$10" in formulas
    assert f"='{sheet.LOOKUP_HOLDING_STATUS}'!$A$2:$A$10" in formulas


def test_build_stock_catalog_filters_warrants_dedupes_and_preserves_existing():
    import pandas as pd
    from scripts.sync_tw_stocks import build_stock_catalog

    df = pd.DataFrame([
        {"stock_id": "2330", "stock_name": "台積電", "type": "tpex", "industry_category": "半導體業"},
        {"stock_id": "2330", "stock_name": "台積電", "type": "twse", "industry_category": "半導體業"},
        {"stock_id": "0050", "stock_name": "元大台灣50", "type": "twse", "industry_category": "ETF"},
        {"stock_id": "00981A", "stock_name": "主動統一台股增長", "type": "twse", "industry_category": "ETF"},
        {"stock_id": "031234", "stock_name": "某權證", "type": "twse", "industry_category": "權證"},
        {"stock_id": "TAIEX", "stock_name": "加權指數", "type": "twse", "industry_category": "Index"},
    ])
    rows = build_stock_catalog(df, existing_items=[("00988A", "主動統一全球創新")])
    by_id = {r[1]: r for r in rows}
    assert set(by_id.keys()) == {"0050", "00981A", "00988A", "2330"}
    assert by_id["2330"][3] == "上市"  # 優先保留 twse
    assert by_id["2330"][4] == "半導體業"
    assert by_id["00981A"][0] == "00981A 主動統一台股增長"
    assert by_id["00988A"][0] == "00988A 主動統一全球創新"
    assert by_id["00988A"][4] == "ETF"  # 缺產業別的 00 開頭代號補 ETF


def test_add_to_watchlist_writes_stock_label_only_when_combo_column_exists(monkeypatch):
    ws = _FakeWs(
        sheet.SHEET_WATCHLIST,
        [sheet.WATCHLIST_HEADERS],
    )
    monkeypatch.setattr(sheet, "get_gsheet", lambda: _FakeSpreadsheet([ws]))
    res = sheet.add_to_watchlist("2330", "台積電", "AI", strategy="保守型策略 (高門檻 + 嚴停損)")
    assert res["status"] == "added"
    assert ws._values[1] == ["2330 台積電", "", "", "", "啟用", "保守型策略 (高門檻 + 嚴停損)"]


def test_build_strategy_rows_and_per_stock_strategy_display():
    from scripts.sync_strategies import build_strategy_rows
    from stock_strategies import market, notify, report

    strategies = [
        {"id": "broken", "error": "invalid"},
        {
            "id": "conservative",
            "name": "保守型策略",
            "source": "default",
            "description": "strict",
            "params": {"stop_loss": 0.05, "target_return": 0.08, "hold_days": 15},
        },
        {
            "id": "default",
            "name": "預設策略",
            "source": "default",
            "description": "base",
            "params": {"stop_loss": 0.08, "target_return": 0.10, "hold_days": 20},
        },
    ]
    rows = build_strategy_rows(strategies)
    assert [r[1] for r in rows] == ["default", "conservative"]
    assert rows[1][4:] == [5.0, 8.0, 15]

    # market filter skips stocks whose strategy disabled market_filter_enabled
    results = [
        {"stock_id": "2330", "action": "BUY", "market_filter_enabled": True, "risk_notes": []},
        {"stock_id": "2002", "action": "BUY", "market_filter_enabled": False, "risk_notes": []},
    ]
    assert market.apply_market_filter(results, {"bullish": False}) == 1
    assert results[0]["action"] == "WATCH"
    assert results[1]["action"] == "BUY"

    card_stock = {
        "stock_id": "2330",
        "name": "台積電",
        "action": "BUY",
        "signal_score": 78.0,
        "strategy_id": "conservative",
        "strategy_name": "保守型策略",
        "stop_loss_pct": 5.0,
        "target_pct": 8.0,
        "entry_price": 2000,
        "stop_loss_price": 1900,
        "target_price": 2160,
        "risk_reward_ratio": 1.6,
        "position_size_pct": 20.0,
        "components": {"fundamental_pass": True, "tech_score": 75, "backtest_winrate": 0.7, "backtest_samples": 30},
    }
    msg = notify.format_daily_summary([card_stock], report_date="2026/12/23")
    assert "保守型策略" in msg
    doc = report.render_daily_report_html([card_stock], report_date="2026/12/23")
    assert "策略 保守型策略" in doc
    assert "停損 (-5%)" in doc
    assert "目標 (+8%)" in doc

import gspread
import pandas as pd

from stock_strategies import holdings, notify, report, sheet


def _make_px(rows: list[tuple[str, float, float, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def _steady_px(days: int = 30, base: float = 100.0, last_close: float | None = None, last_high: float | None = None, last_low: float | None = None) -> pd.DataFrame:
    dates = pd.date_range("2026-11-02", periods=days, freq="B").strftime("%Y-%m-%d").tolist()
    rows = []
    for i, d in enumerate(dates):
        c = base if i < days - 1 or last_close is None else last_close
        hi = c + 1 if i < days - 1 or last_high is None else last_high
        lo = c - 1 if i < days - 1 or last_low is None else last_low
        rows.append((d, base, hi, lo, c, 1000))
    return _make_px(rows)


def test_evaluate_holding_triggers_stop_loss():
    px = _steady_px(days=25, base=100.0, last_close=91.0, last_low=90.5)
    entry_date = px.iloc[-5]["date"]
    res = holdings.evaluate_holding(
        {"stock_id": "2330", "name": "台積電", "entry_date": entry_date, "entry_price": 100, "shares": 1000},
        px,
    )
    assert res["action"] == "SELL"
    assert any("停損" in r for r in res["reasons"])
    assert res["pnl_amount"] == -9000
    assert res["ret_pct"] == -9.0


def test_evaluate_holding_triggers_target():
    px = _steady_px(days=25, base=100.0, last_close=111.0, last_high=112.0)
    entry_date = px.iloc[-5]["date"]
    res = holdings.evaluate_holding(
        {"stock_id": "2330", "name": "台積電", "entry_date": entry_date, "entry_price": 100, "shares": 500},
        px,
    )
    assert res["action"] == "SELL"
    assert any("停利" in r for r in res["reasons"])
    assert res["pnl_amount"] == 5500


def test_evaluate_holding_triggers_max_hold_days():
    px = _steady_px(days=25, base=100.0, last_close=101.0)
    entry_date = px.iloc[0]["date"]
    res = holdings.evaluate_holding(
        {"stock_id": "2330", "entry_date": entry_date, "entry_price": 100},
        px,
    )
    assert res["action"] == "SELL"
    assert res["hold_days"] == 24
    assert any("到期" in r for r in res["reasons"])


def test_evaluate_holding_warns_on_trailing_drawdown_and_below_ma20():
    px = _steady_px(days=25, base=100.0, last_close=99.0, last_high=99.5, last_low=98.5)
    # 持有期間前三天曾創高 108 (+8%)，之後拉回至 99 (自高點回撤 -8.3%)
    px.loc[px.index[-3], "high"] = 108.0
    entry_date = px.iloc[-4]["date"]
    res = holdings.evaluate_holding(
        {"stock_id": "2855", "entry_date": entry_date, "entry_price": 100},
        px,
    )
    assert res["action"] == "WARN"
    assert any("回撤" in r for r in res["reasons"])
    assert any("跌破月線" in r for r in res["reasons"])


def test_evaluate_holding_warns_on_volume_distribution(monkeypatch):
    px = _steady_px(days=25, base=100.0, last_close=102.0)
    entry_date = px.iloc[-3]["date"]
    monkeypatch.setattr(holdings, "detect_patterns", lambda _: {"patterns": ["放量滯漲"]})
    res = holdings.evaluate_holding(
        {"stock_id": "2330", "entry_date": entry_date, "entry_price": 100},
        px,
    )
    assert res["action"] == "WARN"
    assert any("放量滯漲" in r for r in res["reasons"])


def test_evaluate_holding_hold_with_intraday_note_and_custom_params():
    # target_pct=8 -> 目標價 108；盤中最高 109（觸及目標），收盤 105（回撤 -3.67%，未達 -5% 警戒）
    px = _steady_px(days=25, base=100.0, last_close=105.0, last_high=109.0, last_low=99.0)
    entry_date = px.iloc[-3]["date"]
    res = holdings.evaluate_holding(
        {
            "stock_id": "2330",
            "entry_date": entry_date,
            "entry_price": 100,
            "stop_loss_pct": 5,
            "target_pct": 8,
            "max_hold_days": 10,
        },
        px,
    )
    assert res["action"] == "HOLD"
    assert res["stop_loss_price"] == 95.0
    assert res["target_price"] == 108.0
    assert res["max_hold_days"] == 10
    assert any("盤中曾達目標價" in w for w in res["warnings"])


def test_evaluate_holding_handles_invalid_price_and_empty_px():
    res1 = holdings.evaluate_holding({"stock_id": "2330", "entry_price": ""}, _steady_px())
    assert res1["action"] == "ERROR"
    res2 = holdings.evaluate_holding({"stock_id": "2330", "entry_price": 100}, pd.DataFrame())
    assert res2["action"] == "ERROR"


def test_read_holdings_creates_sheet_when_missing(monkeypatch):
    created = {}

    class FakeSheet:
        def worksheet(self, title):
            raise gspread.WorksheetNotFound(title)

        def add_worksheet(self, title, rows, cols):
            created["title"] = title
            created["rows"] = rows
            created["cols"] = cols

            class FakeWs:
                def append_row(self, row):
                    created["headers"] = row

            return FakeWs()

    monkeypatch.setattr(sheet, "get_gsheet", lambda: FakeSheet())
    assert sheet.read_holdings() == []
    assert created["title"] == sheet.SHEET_HOLDINGS
    assert created["headers"] == sheet.HOLDINGS_HEADERS


def test_read_holdings_filters_closed_and_blank(monkeypatch):
    class FakeWs:
        def get_all_records(self):
            return [
                {"stock_id": "2330", "entry_price": 1000, "status": "OPEN"},
                {"stock_id": "2855", "entry_price": 45, "status": ""},
                {"stock_id": "1528", "entry_price": 20, "status": "CLOSED"},
                {"stock_id": "0050", "entry_price": 150, "status": "已賣出"},
                {"stock_id": "", "entry_price": 10, "status": "OPEN"},
            ]

    class FakeSheet:
        def worksheet(self, title):
            return FakeWs()

    monkeypatch.setattr(sheet, "get_gsheet", lambda: FakeSheet())
    rows = sheet.read_holdings()
    assert [r["stock_id"] for r in rows] == ["2330", "2855"]


def test_summary_and_html_include_holdings_only_when_present():
    base_msg = notify.format_daily_summary([], report_date="2026/12/23")
    assert "持股監控" not in base_msg
    base_html = report.render_daily_report_html([], report_date="2026/12/23")
    assert "持股監控" not in base_html

    hold_only = [{"stock_id": "2330", "name": "台積電", "action": "HOLD", "ret_pct": 2.5, "pnl_amount": 2500}]
    hold_msg = notify.format_daily_summary([], report_date="2026/12/23", holdings=hold_only)
    assert "全數續抱" in hold_msg

    mixed = [
        {
            "stock_id": "2330",
            "name": "台積電",
            "action": "SELL",
            "entry_date": "2026-12-01",
            "entry_price": 1000,
            "close": 1110,
            "stop_loss_pct": 8,
            "target_pct": 10,
            "stop_loss_price": 920,
            "target_price": 1100,
            "hold_days": 15,
            "max_hold_days": 20,
            "period_high": 1115,
            "drawdown_pct": -0.4,
            "ret_pct": 11.0,
            "pnl_amount": 11000,
            "reasons": ["觸及停利 +10%（1100）"],
            "warnings": [],
            "note": "<script>x</script>",
        },
        {
            "stock_id": "2855",
            "name": "統一證",
            "action": "WARN",
            "ret_pct": -2.0,
            "pnl_amount": -1000,
            "reasons": ["跌破月線（48.50）"],
            "warnings": [],
        },
    ]
    summary = holdings.holdings_summary(mixed)
    assert summary == {"total": 2, "sell": 1, "warn": 1, "hold": 0, "error": 0, "total_pnl": 10000}

    msg = notify.format_daily_summary([], report_date="2026/12/23", holdings=mixed)
    assert "出場 1・警示 1・續抱 0" in msg
    assert "2330 台積電" in msg
    assert "觸及停利 +10%" in msg
    assert "跌破月線" in msg

    doc = report.render_daily_report_html([], report_date="2026/12/23", holdings=mixed)
    assert "持股監控（2 檔）" in doc
    assert "10,000 元" in doc
    assert "<script>x</script>" not in doc
    assert "&lt;script&gt;x&lt;/script&gt;" in doc

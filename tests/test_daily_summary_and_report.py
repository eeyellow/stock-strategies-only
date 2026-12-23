from types import SimpleNamespace

from stock_strategies import notify, report


def _sample_signals():
    return [
        {
            "stock_id": "2330",
            "name": "台積電",
            "action": "WATCH",
            "signal_score": 77.8,
            "entry_price": 2195.0,
            "stop_loss_price": 2019.4,
            "target_price": 2414.5,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": ["大盤跌破月線，自動降為 WATCH"],
            "trend": {
                "chg_5d": 7.1,
                "chg_20d": 8.1,
                "pct_from_high": -15,
                "above_ma20": True,
                "above_ma60": False,
                "vol_ratio": 1.0,
            },
            "components": {
                "fundamental_pass": True,
                "tech_score": 62,
                "tech_signals": ["KD黃金交叉", "MACD多頭"],
                "backtest_winrate": 0.73,
                "backtest_samples": 211,
                "volume_patterns": [],
                "volume_details": {},
                "volume_verdict": "",
            },
        },
        {
            "stock_id": "00981A",
            "name": "主動統一台股增長",
            "action": "WATCH",
            "signal_score": 64.4,
            "entry_price": 21.16,
            "stop_loss_price": 19.47,
            "target_price": 23.28,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": ["基本面未過門檻"],
            "trend": {
                "chg_5d": 5.9,
                "chg_20d": 5.6,
                "pct_from_high": -36,
                "above_ma20": False,
                "above_ma60": False,
                "vol_ratio": 0.5,
            },
            "components": {
                "fundamental_pass": False,
                "tech_score": 73,
                "tech_signals": ["KD黃金交叉", "MACD多頭"],
                "backtest_winrate": 0.76,
                "backtest_samples": 93,
                "volume_patterns": ["縮量柱", "低量柱"],
                "volume_details": {"縮量柱": "連續 3 日量能遞減", "低量柱": "拋壓耗盡"},
                "volume_verdict": "底部極限縮量",
            },
        },
        {
            "stock_id": "2855",
            "name": "統一證",
            "action": "WATCH",
            "signal_score": 53.9,
            "entry_price": 48.85,
            "stop_loss_price": 44.94,
            "target_price": 53.74,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": ["基本面未過門檻"],
            "trend": {"chg_5d": 4.3, "chg_20d": 13.6, "pct_from_high": -19, "above_ma20": True, "above_ma60": True, "vol_ratio": 1.0},
            "components": {"fundamental_pass": False, "tech_score": 62, "backtest_winrate": 0.58, "backtest_samples": 175},
        },
        {
            "stock_id": "00988A",
            "name": "主動統一全球創新",
            "action": "WATCH",
            "signal_score": 51.6,
            "entry_price": 13.72,
            "stop_loss_price": 12.62,
            "target_price": 15.09,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": ["基本面未過門檻"],
            "trend": {"chg_5d": 12.1, "chg_20d": 16.8, "pct_from_high": -42, "above_ma20": True, "above_ma60": False, "vol_ratio": 0.7},
            "components": {"fundamental_pass": False, "tech_score": 70, "backtest_winrate": 0.0, "backtest_samples": 58},
        },
        {
            "stock_id": "1528",
            "name": "恩德",
            "action": "WATCH",
            "signal_score": 51.5,
            "entry_price": 19.9,
            "stop_loss_price": 18.31,
            "target_price": 21.89,
            "risk_reward_ratio": 1.25,
            "position_size_pct": 20.0,
            "risk_notes": ["基本面未過門檻"],
            "trend": {"chg_5d": 6.4, "chg_20d": 4.2, "pct_from_high": -42, "above_ma20": False, "above_ma60": False, "vol_ratio": 1.0},
            "components": {"fundamental_pass": False, "tech_score": 60, "backtest_winrate": None, "backtest_samples": 0},
        },
    ]


def test_explain_why_reports_market_downgrade():
    tsmc = _sample_signals()[0]
    assert notify._explain_why(tsmc) == "大盤跌破月線，自動降為 WATCH"
    assert report.explain_action_reason(tsmc) == "大盤跌破月線，自動降為 WATCH"


def test_explain_why_reports_night_downgrade():
    stock = {
        "signal_score": 72.0,
        "risk_notes": ["昨晚夜盤大跌 -2.1%，自動降為 WATCH"],
        "components": {"fundamental_pass": True, "tech_score": 70},
    }
    assert notify._explain_why(stock) == "昨晚夜盤大跌 -2.1%，自動降為 WATCH"


def test_format_daily_summary_is_concise_and_includes_link():
    msg = notify.format_daily_summary(
        _sample_signals(),
        market={"note": "🔴 加權 38667 跌破 20 日線 (-0.9%)，BUY 全數降為 WATCH"},
        night_note="⚪ 昨晚夜盤 -0.03%（平盤・中性），方向中性",
        report_url="https://stock-cron-trigger.eeyellow.workers.dev/r/2026-12-22",
        report_date="2026/12/22",
        latest_night_val={"predicted_label": "小漲", "night_pct": 0.62, "actual_open_gap_pct": 0.41, "open_hit": "Y"},
        night_stats={"open_hit_rate": 86.1},
        ml_summary={"status": "insufficient_edge", "auc": 0.521, "total_events": 180},
    )
    assert "每日選股摘要* 2026/12/22" in msg
    assert "BUY 0・WATCH 5・SKIP 0" in msg
    assert "今日盤前驗證：小漲(+0.62%) → 開盤 +0.41% ✅｜累積開盤命中 86.1%" in msg
    assert "信心模型：驗證中（AUC 0.521，僅供參考）" in msg
    assert "⏸ *2330 台積電*" in msg
    assert "含 1 檔 ⏸ 降級候補" in msg
    assert "00981A 主動統一台股增長" in msg
    assert "2855 統一證" in msg
    # WATCH 第 4、5 檔只出現在完整報告裡
    assert "00988A" not in msg
    assert "1528" not in msg
    assert "大盤跌破月線降級" in msg
    assert "縮量柱+低量柱" in msg
    assert "https://stock-cron-trigger.eeyellow.workers.dev/r/2026-12-22" in msg
    # 送至 LINE 須完整移除 Markdown 符號
    line_clean = notify._strip_markdown(msg)
    assert "*" not in line_clean and "_" not in line_clean


def test_format_daily_summary_handles_zero_and_missing_winrate():
    signals = [s for s in _sample_signals() if s["stock_id"] in ("00988A", "1528")]
    msg = notify.format_daily_summary(signals, report_url=None)
    assert "勝率 0%" in msg
    assert "勝率 N/A" in msg
    assert "完整報告" not in msg


def test_render_daily_report_html_contains_details_and_escapes_html():
    signals = _sample_signals()
    signals[0]["name"] = "台積電<script>alert(1)</script>"
    watchlist = [{"stock_id": "2330", "category": "AI"}, {"stock_id": "00981A", "category": "ETF"}]
    perf = {"count": 6, "winrate_t20": 66.7, "avg_t20": 4.2, "hit_target": 3, "hit_stop": 1}

    doc = report.render_daily_report_html(
        signals,
        watchlist=watchlist,
        market={"note": "🔴 加權 38667 跌破 20 日線 (-0.9%)，BUY 全數降為 WATCH"},
        night_note="⚪ 昨晚夜盤 -0.03%（平盤・中性），方向中性",
        perf_stats=perf,
        report_date="2026/12/22",
    )
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "大盤跌破月線，自動降為 WATCH" in doc
    assert "量價深度解析" in doc
    assert "類股強弱排名" in doc
    assert "系統成績單" in doc
    assert "00988A" in doc
    assert "1528" in doc
    assert "勝率 0%" in doc
    assert "勝率 N/A" in doc


def test_upload_daily_report_skips_when_unconfigured(monkeypatch):
    monkeypatch.delenv("REPORT_WORKER_URL", raising=False)
    monkeypatch.delenv("REPORT_UPLOAD_TOKEN", raising=False)
    assert report.upload_daily_report("<html></html>", "2026-12-22") is None


def test_upload_daily_report_sends_put_and_returns_url(monkeypatch):
    captured = {}

    def fake_put(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return SimpleNamespace(
            ok=True,
            status_code=200,
            text="{}",
            json=lambda: {"ok": True, "url": "https://example.workers.dev/r/2026-12-22"},
        )

    monkeypatch.setenv("REPORT_WORKER_URL", "https://example.workers.dev/")
    monkeypatch.setenv("REPORT_UPLOAD_TOKEN", "secret-tok")
    monkeypatch.setattr(report.requests, "put", fake_put)

    url = report.upload_daily_report("<h1>Hi</h1>", "2026-12-22")
    assert url == "https://example.workers.dev/r/2026-12-22"
    assert captured["url"] == "https://example.workers.dev/api/reports"
    assert captured["headers"]["Authorization"] == "Bearer secret-tok"
    assert captured["json"] == {"date": "2026-12-22", "html": "<h1>Hi</h1>"}


def test_upload_daily_report_returns_none_on_http_error(monkeypatch):
    def fake_put(*args, **kwargs):
        return SimpleNamespace(ok=False, status_code=401, text="Unauthorized")

    monkeypatch.setenv("REPORT_WORKER_URL", "https://example.workers.dev")
    monkeypatch.setenv("REPORT_UPLOAD_TOKEN", "bad")
    monkeypatch.setattr(report.requests, "put", fake_put)

    assert report.upload_daily_report("<h1>Hi</h1>", "2026-12-22") is None


def test_upload_premarket_report_sends_type_field(monkeypatch):
    captured = {}

    def fake_put(url, headers=None, json=None, timeout=None):
        captured["json"] = json
        return SimpleNamespace(
            ok=True,
            status_code=201,
            text="{}",
            json=lambda: {"ok": True, "url": "https://example.workers.dev/p/2026-12-23"},
        )

    monkeypatch.setenv("REPORT_WORKER_URL", "https://example.workers.dev")
    monkeypatch.setenv("REPORT_UPLOAD_TOKEN", "secret-tok")
    monkeypatch.setattr(report.requests, "put", fake_put)

    url = report.upload_daily_report("<h1>PM</h1>", "2026-12-23", report_type="premarket")
    assert url == "https://example.workers.dev/p/2026-12-23"
    assert captured["json"] == {"date": "2026-12-23", "html": "<h1>PM</h1>", "type": "premarket"}


def test_format_premarket_summary_and_html():
    from datetime import datetime

    night = {
        "date": "2026-12-23",
        "contract": "202701",
        "open": 38600,
        "high": 38900,
        "low": 38450,
        "close": 38820,
        "spread": 220,
        "pct": 0.57,
        "volume": 51234,
        "label": "小漲",
        "emoji": "🟢",
        "bias": "bull",
        "direction": "今日開盤偏多，可留意強勢股表態",
    }
    sheet_signals = [
        {"date": "2026-12-22", "stock_id": "2330", "name": "台積電", "action": "WATCH", "signal_score": 77.8, "entry_price": 2195, "stop_loss_price": 2019.4, "target_price": 2414.5, "rr_ratio": 1.25, "position_pct": 20, "winrate": 0.73, "samples": 211, "tech_signals": "KD黃金交叉", "risk_notes": "大盤跌破月線"},
        {"date": "2026-12-22", "stock_id": "00981A", "name": "主動統一台股增長", "action": "WATCH", "signal_score": 64.4, "entry_price": 21.16, "stop_loss_price": 19.47, "target_price": 23.28, "rr_ratio": 1.25, "position_pct": 20, "winrate": 0, "samples": 93, "tech_signals": "", "risk_notes": ""},
        {"date": "2026-12-22", "stock_id": "2855", "name": "統一證", "action": "WATCH", "signal_score": 53.9, "entry_price": 48.85, "stop_loss_price": 44.94, "target_price": 53.74, "rr_ratio": 1.25, "position_pct": 20, "winrate": "", "samples": 0, "tech_signals": "", "risk_notes": ""},
        {"date": "2026-12-22", "stock_id": "1528", "name": "恩德", "action": "WATCH", "signal_score": 51.5, "entry_price": 19.9, "stop_loss_price": 18.31, "target_price": 21.89, "rr_ratio": 1.25, "position_pct": 20, "winrate": 0.54, "samples": 205, "tech_signals": "", "risk_notes": ""},
    ]
    dt = datetime(2026, 12, 23, 8, 0)
    summary = notify.format_premarket_summary(
        night,
        sheet_signals,
        report_url="https://stock-cron-trigger.eeyellow.workers.dev/p/2026-12-23",
        report_dt=dt,
    )
    assert "盤前快報* 2026/12/23 (週三)" in summary
    assert "+0.57%" in summary
    assert "2330 台積電" in summary
    assert "參考 2195 / 損 2019.4" in summary
    assert "1528" not in summary
    assert "https://stock-cron-trigger.eeyellow.workers.dev/p/2026-12-23" in summary

    # 夜盤偏弱時：提醒持股停損距離 & 昨日 BUY 等開盤止穩
    bear_night = {**night, "pct": -1.85, "spread": -710, "label": "大跌", "emoji": "🔴", "bias": "bear", "direction": "夜盤重挫，謹慎觀望"}
    buy_sigs = [{**sheet_signals[0], "action": "BUY"}, *sheet_signals[1:]]
    bear_msg = notify.format_premarket_summary(
        bear_night,
        buy_sigs,
        report_dt=dt,
        holdings=[{"stock_id": "2330", "name": "台積電", "action": "HOLD", "close": 2150, "stop_loss_price": 2019.4, "ret_pct": 2.1}],
    )
    assert "夜盤偏弱留意開盤跳空" in bear_msg
    assert "停損 2019.4（距 -6.1%）" in bear_msg
    assert "等開盤 15 分鐘止穩再決定" in bear_msg
    bear_clean = notify._strip_markdown(bear_msg)
    assert "*" not in bear_clean and "_" not in bear_clean

    doc = report.render_premarket_report_html(
        night,
        sheet_signals,
        report_dt=dt,
        daily_report_base_url="https://stock-cron-trigger.eeyellow.workers.dev",
    )
    assert "夜盤盤前快報 2026/12/23 (週三)" in doc
    assert "1528 恩德" in doc
    assert "勝率 0%" in doc
    assert "勝率 N/A" in doc
    assert "https://stock-cron-trigger.eeyellow.workers.dev/r/2026-12-22" in doc


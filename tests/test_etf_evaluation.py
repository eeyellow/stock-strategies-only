import pytest

from stock_strategies import evaluate as eval_mod
from stock_strategies import notify, presentation, report
from tests.conftest import make_price_df


@pytest.mark.parametrize(
    "stock_id, expected",
    [
        ("0050", True),
        ("00878", True),
        ("00981A", True),
        ("00988A", True),
        ("00631L", True),
        ("00679B", True),
        ("00981a", True),
        ("2330", False),
        ("2855", False),
        ("1528", False),
        ("001", False),
    ],
)
def test_is_etf_detection(stock_id, expected):
    assert eval_mod.is_etf(stock_id) is expected


def test_evaluate_etf_skips_fundamental_and_reweights_buy(monkeypatch):
    def fail_if_called(_):
        raise AssertionError("ETF 不應呼叫 get_fundamental")

    monkeypatch.setattr(eval_mod, "get_fundamental", fail_if_called)
    monkeypatch.setattr(eval_mod, "get_price_history", lambda *_: make_price_df())
    monkeypatch.setattr(eval_mod, "tech_score_at", lambda *_: {"score": 73, "signals": ["KD黃金交叉"]})
    monkeypatch.setattr(eval_mod, "backtest", lambda *_: {"winrate": 0.76, "samples": 93})

    result = eval_mod.evaluate("00981A", "主動統一台股增長", {"params": {"use_volume_patterns": False}})
    assert result["action"] == "BUY"
    assert result["signal_score"] == round((0.3 * 73 + 0.4 * 76) / 0.7, 1)  # 74.7
    assert result["components"]["is_etf"] is True
    assert result["components"]["fundamental_pass"] is None
    assert "基本面未過門檻" not in result["risk_notes"]


def test_evaluate_etf_watch_when_winrate_low(monkeypatch):
    monkeypatch.setattr(eval_mod, "get_fundamental", lambda _: (_ for _ in ()).throw(AssertionError("should skip")))
    monkeypatch.setattr(eval_mod, "get_price_history", lambda *_: make_price_df())
    monkeypatch.setattr(eval_mod, "tech_score_at", lambda *_: {"score": 70, "signals": ["KD黃金交叉"]})
    monkeypatch.setattr(eval_mod, "backtest", lambda *_: {"winrate": 0.47, "samples": 58})

    result = eval_mod.evaluate("00988A", "主動統一全球創新", {"params": {"use_volume_patterns": False}})
    assert result["action"] == "WATCH"
    assert result["signal_score"] == round((0.3 * 70 + 0.4 * 47) / 0.7, 1)  # 56.9
    assert result["components"]["is_etf"] is True
    assert "基本面未過門檻" not in result["risk_notes"]


def test_evaluate_etf_handles_zero_tech_and_backtest_weights(monkeypatch):
    monkeypatch.setattr(eval_mod, "get_price_history", lambda *_: make_price_df())
    monkeypatch.setattr(eval_mod, "tech_score_at", lambda *_: {"score": 80, "signals": []})
    monkeypatch.setattr(eval_mod, "backtest", lambda *_: {"winrate": 0.60, "samples": 20})

    result = eval_mod.evaluate(
        "0050",
        "元大台灣50",
        {"params": {"weight_fundamental": 1, "weight_technical": 0, "weight_backtest": 0, "use_volume_patterns": False}},
    )
    assert result["signal_score"] == 70.0


def test_etf_display_labels_in_notify_and_html():
    etf_buy = {
        "stock_id": "00981A",
        "name": "主動統一台股增長",
        "action": "BUY",
        "signal_score": 74.7,
        "entry_price": 21.16,
        "stop_loss_price": 19.47,
        "target_price": 23.28,
        "risk_reward_ratio": 1.25,
        "position_size_pct": 20.0,
        "risk_notes": [],
        "components": {
            "is_etf": True,
            "fundamental_pass": None,
            "tech_score": 73,
            "tech_signals": ["KD黃金交叉"],
            "backtest_winrate": 0.76,
            "backtest_samples": 93,
        },
    }
    assert presentation.explain_action_reason(etf_buy) == "技術與回測條件皆達標（ETF 免基本面）"

    summary = notify.format_daily_summary([etf_buy], report_date="2026/12/23")
    assert "ETF・技術回測達標" in summary
    assert "基本面未達標" not in summary

    full_msgs = "\n".join(notify.format_messages([etf_buy]))
    assert "ETF(免基本面)" in full_msgs
    assert "基本面❌" not in full_msgs

    doc = report.render_daily_report_html([etf_buy], report_date="2026/12/23")
    assert "ETF（免基本面）" in doc
    assert "基本面 未達標" not in doc

"""每日選股完整報告 HTML 產生與上傳模組。

將原本分散在 4(+1) 則推播訊息的完整資訊渲染成單一手機友善的
自包含 HTML 頁面，並上傳至 Cloudflare Worker（KV 儲存）取得連結。
"""

from __future__ import annotations

import html
import os
import sys
from datetime import datetime
from typing import Any

import requests

from .config import CONFIG


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fmt_price(value: Any) -> str:
    if value is None or value == "":
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return _esc(value)
    return f"{num:g}"


def _fmt_pct(value: Any, decimals: int = 1, signed: bool = True) -> str:
    if value is None:
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"
    sign = "+" if signed else ""
    return f"{num:{sign}.{decimals}f}%"


def _pct_class(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "muted"
    if num > 0:
        return "up"
    if num < 0:
        return "down"
    return "flat"


def _winrate_text(components: dict) -> str:
    wr = components.get("backtest_winrate")
    return f"{wr * 100:.0f}%" if wr is not None else "N/A"


def _market_sentiment_info(signals: list[dict]) -> tuple[str, str, list[str]]:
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
            ["市場偏多，可挑選技術面強勢股分批進場", "優先選回測勝率 > 60%、站穩月線的標的"],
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


def explain_action_reason(s: dict) -> str:
    """解釋為什麼是 BUY / WATCH / SKIP，優先呈現大盤／夜盤降級原因。"""
    c = s.get("components", {})
    reasons: list[str] = []
    for note in s.get("risk_notes", []):
        if "自動降為 WATCH" in note:
            reasons.append(note)
    if not c.get("fundamental_pass"):
        reasons.append("基本面未達標(EPS>5,ROE>15)")
    if c.get("tech_score", 0) < 50:
        reasons.append(f"技術分僅{c.get('tech_score', 0)}(<50)")
    if s.get("signal_score", 0) < 65:
        reasons.append(f"綜合分{s.get('signal_score', 0)}(<65)")
    if not reasons:
        return "所有條件皆達標"
    return " / ".join(reasons)


def _render_sector_rows(signals: list[dict], watchlist: list[dict]) -> str:
    cat_map = {str(w["stock_id"]): w.get("category", "其他") for w in watchlist}
    sectors: dict[str, dict[str, Any]] = {}
    for s in signals:
        cat = cat_map.get(str(s.get("stock_id", "")), "其他")
        entry = sectors.setdefault(cat, {"count": 0, "chg_5d": [], "buy": 0, "watch": 0})
        entry["count"] += 1
        t = s.get("trend", {})
        if t.get("chg_5d") is not None:
            entry["chg_5d"].append(float(t["chg_5d"]))
        act = s.get("action")
        if act == "BUY":
            entry["buy"] += 1
        elif act == "WATCH":
            entry["watch"] += 1

    if not sectors:
        return '<p class="empty">無類股資料</p>'

    ranked = sorted(
        sectors.items(),
        key=lambda item: (sum(item[1]["chg_5d"]) / len(item[1]["chg_5d"])) if item[1]["chg_5d"] else 0.0,
        reverse=True,
    )
    max_abs = max(
        (abs(sum(d["chg_5d"]) / len(d["chg_5d"])) for _, d in ranked if d["chg_5d"]),
        default=1.0,
    ) or 1.0

    rows = []
    for cat, d in ranked:
        avg = (sum(d["chg_5d"]) / len(d["chg_5d"])) if d["chg_5d"] else 0.0
        width = min(100, max(6, int(abs(avg) / max_abs * 100)))
        bar_cls = "bar-up" if avg >= 0 else "bar-down"
        rows.append(
            f'<div class="sector-row">'
            f'  <div class="sector-head">'
            f'    <span class="sector-name">{_esc(cat)} <span class="muted">({d["count"]}檔)</span></span>'
            f'    <span class="sector-val {_pct_class(avg)}">{_fmt_pct(avg)}</span>'
            f'  </div>'
            f'  <div class="bar-track"><div class="bar-fill {bar_cls}" style="width:{width}%"></div></div>'
            f'  <div class="sector-meta">BUY {d["buy"]} · WATCH {d["watch"]}</div>'
            f'</div>'
        )
    return "\n".join(rows)


def _render_stock_card(s: dict, badge_cls: str, reason_label: str) -> str:
    c = s.get("components", {})
    t = s.get("trend", {})
    fund_ok = bool(c.get("fundamental_pass"))
    fund_text = "通過" if fund_ok else "未達標"
    fund_cls = "chip-ok" if fund_ok else "chip-bad"

    ma_status = "—"
    vol_note = "—"
    trend_html = ""
    if t:
        if t.get("above_ma20") and t.get("above_ma60"):
            ma_status = "站上月季線"
        elif t.get("above_ma20"):
            ma_status = "站上月線"
        else:
            ma_status = "月線下"
        vr = t.get("vol_ratio", 1)
        vol_note = "量能放大" if vr > 1.2 else ("量能縮量" if vr < 0.8 else "量能持平")
        trend_html = (
            f'<div class="kv-grid">'
            f'  <div><span>5日</span><strong class="{_pct_class(t.get("chg_5d"))}">{_fmt_pct(t.get("chg_5d"))}</strong></div>'
            f'  <div><span>20日</span><strong class="{_pct_class(t.get("chg_20d"))}">{_fmt_pct(t.get("chg_20d"))}</strong></div>'
            f'  <div><span>距高點</span><strong>{_fmt_pct(t.get("pct_from_high"), 0, False)}</strong></div>'
            f'  <div><span>均線</span><strong>{_esc(ma_status)}</strong></div>'
            f'  <div><span>量能</span><strong>{_esc(vol_note)}</strong></div>'
            f'</div>'
        )

    signals_html = ""
    if c.get("tech_signals"):
        tags = "".join(f'<span class="tag">{_esc(sig)}</span>' for sig in c["tech_signals"])
        signals_html = f'<div class="tags-row">{tags}</div>'

    risks_html = ""
    if s.get("risk_notes"):
        items = "".join(f"<li>{_esc(n)}</li>" for n in s["risk_notes"])
        risks_html = f'<ul class="risk-list">{items}</ul>'

    sl_pct = int(round(CONFIG["stop_loss"] * 100))
    tp_pct = int(round(CONFIG["target_return"] * 100))

    return (
        f'<article class="stock-card {badge_cls}">'
        f'  <div class="card-top">'
        f'    <div>'
        f'      <span class="action-pill {badge_cls}">{_esc(s.get("action", ""))}</span>'
        f'      <h3>{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))}</h3>'
        f'    </div>'
        f'    <div class="score-box"><span class="score-num">{_esc(s.get("signal_score", "—"))}</span><span class="score-lbl">分</span></div>'
        f'  </div>'
        f'  {trend_html}'
        f'  <div class="plan-box">'
        f'    <div><span>明日開盤參考</span><strong>{_fmt_price(s.get("entry_price"))}</strong></div>'
        f'    <div><span>停損 (-{sl_pct}%)</span><strong class="down">{_fmt_price(s.get("stop_loss_price"))}</strong></div>'
        f'    <div><span>目標 (+{tp_pct}%)</span><strong class="up">{_fmt_price(s.get("target_price"))}</strong></div>'
        f'    <div><span>風報比</span><strong>1:{_esc(s.get("risk_reward_ratio", "—"))}</strong></div>'
        f'    <div><span>建議部位</span><strong>{_esc(s.get("position_size_pct", "—"))}%</strong></div>'
        f'  </div>'
        f'  <div class="metrics-row">'
        f'    <span class="chip {fund_cls}">基本面 {fund_text}</span>'
        f'    <span class="chip">技術分 {_esc(c.get("tech_score", "N/A"))}</span>'
        f'    <span class="chip">勝率 {_winrate_text(c)} ({_esc(c.get("backtest_samples", 0))}次)</span>'
        f'  </div>'
        f'  {signals_html}'
        f'  {risks_html}'
        f'  <div class="reason-line"><strong>{_esc(reason_label)}：</strong>{_esc(explain_action_reason(s))}</div>'
        f'</article>'
    )


def _render_focus_section(buys: list[dict], watches: list[dict], advice_lines: list[str]) -> str:
    focus = (buys + watches)[:3]
    items_html = []
    for s in focus:
        c = s.get("components", {})
        t = s.get("trend", {})
        parts = []
        if c.get("tech_signals"):
            parts.append(f"技術面出現{'/'.join(c['tech_signals'])}")
        if t.get("chg_5d", 0) > 0 and t.get("vol_ratio", 1) > 1.2:
            parts.append("帶量上攻")
        if t.get("above_ma20") and t.get("above_ma60"):
            parts.append("多頭排列")
        if (c.get("backtest_winrate") or 0) >= 0.6:
            parts.append(f"歷史勝率 {c['backtest_winrate'] * 100:.0f}%")
        reason = "，".join(parts) if parts else "綜合分數領先"
        items_html.append(
            f'<div class="focus-item">'
            f'  <div class="focus-title"><strong>{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))}</strong>'
            f'    <span class="muted">{_esc(s.get("action", ""))} · {_esc(s.get("signal_score", "—"))}分</span></div>'
            f'  <p>{_esc(reason)}</p>'
            f'  <p class="focus-plan">參考 {_fmt_price(s.get("entry_price"))} → '
            f'停損 <span class="down">{_fmt_price(s.get("stop_loss_price"))}</span> / '
            f'目標 <span class="up">{_fmt_price(s.get("target_price"))}</span></p>'
            f'</div>'
        )
    focus_block = "\n".join(items_html) if items_html else '<p class="empty">今日無重點觀察標的</p>'
    advice_html = "".join(f"<li>{_esc(line)}</li>" for line in advice_lines)
    return (
        f'{focus_block}'
        f'<div class="advice-box"><h4>操作方向</h4><ul>{advice_html}</ul></div>'
    )


def _render_volume_section(signals: list[dict]) -> str:
    buys = [s for s in signals if s.get("action") == "BUY"]
    watches = [s for s in signals if s.get("action") == "WATCH"]

    has_patterns = lambda s: bool(s.get("components", {}).get("volume_patterns"))
    has_danger = lambda s: "放量滯漲" in s.get("components", {}).get("volume_patterns", [])

    blocks: list[str] = []

    def _vol_card(s: dict, extra_cls: str = "") -> str:
        c = s.get("components", {})
        patterns = c.get("volume_patterns", [])
        details = c.get("volume_details", {})
        verdict = c.get("volume_verdict", "")
        pat_text = " + ".join(patterns) if patterns else "無特殊型態"
        detail_items = "".join(
            f"<li>{_esc(details[p])}</li>" for p in patterns if p in details
        )
        detail_html = f"<ul>{detail_items}</ul>" if detail_items else ""
        verdict_html = f'<p class="vol-verdict">{_esc(verdict)}</p>' if verdict else ""
        return (
            f'<div class="vol-card {extra_cls}">'
            f'  <div class="vol-head"><strong>{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))}</strong>'
            f'    <span class="muted">{_esc(s.get("action", "—"))} · {_esc(s.get("signal_score", "—"))}分</span></div>'
            f'  <div class="vol-patterns">{_esc(pat_text)}</div>'
            f'  {detail_html}'
            f'  {verdict_html}'
            f'</div>'
        )

    if buys:
        blocks.append("<h4>🟢 BUY 深度解析</h4>")
        blocks.extend(_vol_card(s, "vol-buy") for s in buys)

    interesting_watches = [s for s in watches if has_patterns(s)]
    if interesting_watches:
        blocks.append(f"<h4>🟡 WATCH 量價解讀 ({len(interesting_watches)})</h4>")
        blocks.extend(_vol_card(s) for s in interesting_watches[:8])

    danger_stocks = [
        s for s in signals
        if has_danger(s) and not (s.get("action") in ("BUY", "WATCH") and has_patterns(s))
    ]
    if danger_stocks:
        blocks.append("<h4>⚠️ 風險警示 — 放量滯漲</h4>")
        blocks.extend(_vol_card(s, "vol-danger") for s in danger_stocks)

    if not blocks:
        blocks.append('<p class="empty">今日無顯著量價訊號</p>')

    blocks.append(
        '<details class="glossary">'
        '<summary>📖 V3.1 量價字典速查</summary>'
        '<ul>'
        '<li><strong>倍量柱</strong>：今日量 ≥ 昨日 2x（主力點火）</li>'
        '<li><strong>梯量柱</strong>：連續 3 日量能遞增（健康上攻）</li>'
        '<li><strong>縮量柱</strong>：下跌時量能遞減（洗盤，主力未退）</li>'
        '<li><strong>低量柱</strong>：極限窒息量（拋壓耗盡）</li>'
        '<li><strong>放量滯漲</strong>：高檔爆量但 K 收黑（主力倒貨）</li>'
        '</ul></details>'
    )
    return "\n".join(blocks)


def _render_perf_section(stats: dict | None) -> str:
    if not stats or stats.get("count", 0) < 5:
        return ""
    sl_pct = int(round(CONFIG["stop_loss"] * 100))
    tp_pct = int(round(CONFIG["target_return"] * 100))
    return (
        '<section class="panel">'
        '  <h2>📈 系統成績單（累積追蹤）</h2>'
        '  <div class="stat-grid">'
        f'    <div class="stat-card"><span>已完成追蹤</span><strong>{_esc(stats.get("count"))} 筆</strong></div>'
        f'    <div class="stat-card"><span>T+20 勝率</span><strong>{_esc(stats.get("winrate_t20"))}%</strong></div>'
        f'    <div class="stat-card"><span>T+20 平均報酬</span><strong class="{_pct_class(stats.get("avg_t20"))}">{_esc(stats.get("avg_t20"))}%</strong></div>'
        f'    <div class="stat-card"><span>停利 (+{tp_pct}%) / 停損 (-{sl_pct}%)</span><strong>{_esc(stats.get("hit_target"))} / {_esc(stats.get("hit_stop"))}</strong></div>'
        '  </div>'
        '  <p class="muted footnote">完整紀錄見 Google Sheet『Performance』分頁</p>'
        '</section>'
    )


def render_daily_report_html(
    signals: list[dict],
    watchlist: list[dict] | None = None,
    market: dict | None = None,
    night_note: str | None = None,
    perf_stats: dict | None = None,
    report_date: str | None = None,
) -> str:
    """產生手機友善的自包含每日選股完整報告 HTML。"""
    today_display = report_date or datetime.now().strftime("%Y/%m/%d")
    buys = [s for s in signals if s.get("action") == "BUY"]
    watches = [s for s in signals if s.get("action") == "WATCH"]
    skips = [s for s in signals if s.get("action") in ("SKIP", "ERROR")]

    sentiment_text, sentiment_cls, advice_lines = _market_sentiment_info(signals)
    valid = [s for s in signals if s.get("trend")]
    pool_summary = ""
    if valid:
        avg_5d = sum(float(s["trend"].get("chg_5d", 0)) for s in valid) / len(valid)
        up_count = sum(1 for s in valid if s["trend"].get("chg_5d", 0) > 0)
        above_ma20 = sum(1 for s in valid if s["trend"].get("above_ma20"))
        pool_summary = (
            f'<div class="pool-stats">'
            f'池內 5 日均漲 <strong class="{_pct_class(avg_5d)}">{_fmt_pct(avg_5d)}</strong> ｜ '
            f'<strong>{up_count}/{len(valid)}</strong> 檔上漲 ｜ '
            f'<strong>{above_ma20}/{len(valid)}</strong> 檔站上月線'
            f'</div>'
        )

    market_html = (
        f'<div class="filter-row"><span>🎯 大盤濾鏡</span><p>{_esc(market["note"])}</p></div>'
        if market and market.get("note")
        else ""
    )
    night_html = (
        f'<div class="filter-row"><span>🌙 夜盤濾鏡</span><p>{_esc(night_note)}</p></div>'
        if night_note
        else ""
    )

    sector_section = ""
    if watchlist:
        sector_section = (
            '<section class="panel">'
            '  <h2>📡 類股強弱排名</h2>'
            f'  {_render_sector_rows(signals, watchlist)}'
            '</section>'
        )

    if buys:
        buy_html = "\n".join(_render_stock_card(s, "buy", "為何買") for s in buys)
    else:
        buy_html = '<p class="empty">今日無符合全部條件的標的（需基本面 + 技術面 + 回測三關全過，且未受大盤／夜盤濾鏡降級）</p>'

    watch_cards = "\n".join(_render_stock_card(s, "watch", "差在") for s in watches[:8])
    rest_watches = watches[8:]
    rest_html = ""
    if rest_watches:
        pills = "".join(
            f'<span class="tag">{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))} ({_esc(s.get("signal_score", ""))})</span>'
            for s in rest_watches
        )
        rest_html = f'<div class="rest-watches"><h4>其他觀察 ({len(rest_watches)})</h4><div class="tags-row">{pills}</div></div>'

    sl_pct = int(round(CONFIG["stop_loss"] * 100))
    tp_pct = int(round(CONFIG["target_return"] * 100))

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>每日選股報告 {_esc(today_display)}</title>
<style>
  :root {{
    --bg: #f4f6f9;
    --surface: #ffffff;
    --surface-soft: #f8fafc;
    --text: #111827;
    --muted: #64748b;
    --border: #e2e8f0;
    --up: #dc2626;
    --down: #16a34a;
    --buy: #059669;
    --buy-bg: #ecfdf5;
    --watch: #d97706;
    --watch-bg: #fffbeb;
    --danger: #b91c1c;
    --danger-bg: #fef2f2;
    --accent: #2563eb;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-soft: #0f172a;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --border: #334155;
      --up: #f87171;
      --down: #4ade80;
      --buy: #34d399;
      --buy-bg: rgba(16, 185, 129, 0.14);
      --watch: #fbbf24;
      --watch-bg: rgba(245, 158, 11, 0.14);
      --danger: #f87171;
      --danger-bg: rgba(239, 68, 68, 0.15);
      --accent: #60a5fa;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Noto Sans TC", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.55;
  }}
  .wrap {{
    max-width: 720px;
    margin: 0 auto;
    padding: 16px 14px 40px;
  }}
  header {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 18px 16px;
    margin-bottom: 14px;
  }}
  h1 {{
    margin: 0 0 12px;
    font-size: 20px;
    letter-spacing: -0.01em;
  }}
  h2 {{
    margin: 0 0 12px;
    font-size: 16px;
  }}
  h3 {{
    display: inline;
    margin: 0;
    font-size: 16px;
  }}
  h4 {{
    margin: 14px 0 8px;
    font-size: 14px;
    color: var(--muted);
  }}
  .stat-grid {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
  }}
  .stat-card {{
    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px 8px;
    text-align: center;
  }}
  .stat-card span {{
    display: block;
    font-size: 11px;
    color: var(--muted);
  }}
  .stat-card strong {{
    font-size: 17px;
  }}
  .stat-card.s-buy strong {{ color: var(--buy); }}
  .stat-card.s-watch strong {{ color: var(--watch); }}
  .sentiment {{
    margin-top: 12px;
    padding: 10px 12px;
    border-radius: 10px;
    font-size: 14px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--surface-soft);
  }}
  .sentiment.bull {{ background: var(--buy-bg); color: var(--buy); border-color: transparent; }}
  .sentiment.warn {{ background: var(--watch-bg); color: var(--watch); border-color: transparent; }}
  .sentiment.caution, .sentiment.bear {{ background: var(--danger-bg); color: var(--danger); border-color: transparent; }}
  .pool-stats {{
    margin-top: 8px;
    font-size: 13px;
    color: var(--muted);
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    margin-bottom: 14px;
  }}
  .filter-row {{
    padding: 10px 0;
    border-bottom: 1px solid var(--border);
  }}
  .filter-row:last-child {{ border-bottom: none; padding-bottom: 0; }}
  .filter-row:first-child {{ padding-top: 0; }}
  .filter-row span {{
    font-size: 12px;
    font-weight: 700;
    color: var(--muted);
  }}
  .filter-row p {{
    margin: 4px 0 0;
    font-size: 14px;
  }}
  .sector-row {{
    margin-bottom: 12px;
  }}
  .sector-row:last-child {{ margin-bottom: 0; }}
  .sector-head {{
    display: flex;
    justify-content: space-between;
    font-size: 14px;
    font-weight: 600;
  }}
  .bar-track {{
    height: 6px;
    background: var(--surface-soft);
    border-radius: 999px;
    overflow: hidden;
    margin: 5px 0 3px;
  }}
  .bar-fill {{
    height: 100%;
    border-radius: 999px;
  }}
  .bar-up {{ background: var(--up); }}
  .bar-down {{ background: var(--down); }}
  .sector-meta {{ font-size: 12px; color: var(--muted); }}
  .stock-card {{
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px;
    margin-bottom: 12px;
    background: var(--surface-soft);
  }}
  .stock-card:last-child {{ margin-bottom: 0; }}
  .stock-card.buy {{ border-left: 4px solid var(--buy); }}
  .stock-card.watch {{ border-left: 4px solid var(--watch); }}
  .card-top {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    margin-bottom: 10px;
  }}
  .action-pill {{
    display: inline-block;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    margin-right: 6px;
    vertical-align: middle;
  }}
  .action-pill.buy {{ background: var(--buy-bg); color: var(--buy); }}
  .action-pill.watch {{ background: var(--watch-bg); color: var(--watch); }}
  .score-box {{ text-align: right; white-space: nowrap; }}
  .score-num {{ font-size: 22px; font-weight: 800; }}
  .score-lbl {{ font-size: 12px; color: var(--muted); margin-left: 2px; }}
  .kv-grid, .plan-box {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
    gap: 8px;
    margin-bottom: 10px;
    font-size: 13px;
  }}
  .kv-grid > div, .plan-box > div {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 6px 8px;
  }}
  .kv-grid span, .plan-box span {{
    display: block;
    font-size: 11px;
    color: var(--muted);
  }}
  .metrics-row, .tags-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 8px;
  }}
  .chip, .tag {{
    font-size: 12px;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
  }}
  .chip-ok {{ color: var(--buy); background: var(--buy-bg); border-color: transparent; }}
  .chip-bad {{ color: var(--danger); background: var(--danger-bg); border-color: transparent; }}
  .risk-list {{
    margin: 6px 0 8px;
    padding-left: 18px;
    font-size: 13px;
    color: var(--watch);
  }}
  .reason-line {{
    font-size: 13px;
    padding-top: 8px;
    border-top: 1px dashed var(--border);
  }}
  .focus-item {{
    padding: 10px 0;
    border-bottom: 1px solid var(--border);
  }}
  .focus-item:last-of-type {{ border-bottom: none; }}
  .focus-title {{
    display: flex;
    justify-content: space-between;
    gap: 8px;
    font-size: 15px;
  }}
  .focus-item p {{ margin: 4px 0 0; font-size: 13px; }}
  .focus-plan {{ color: var(--muted); }}
  .advice-box {{
    margin-top: 12px;
    padding: 10px 12px;
    background: var(--surface-soft);
    border-radius: 10px;
    border: 1px solid var(--border);
  }}
  .advice-box h4 {{ margin-top: 0; }}
  .advice-box ul {{ margin: 0; padding-left: 18px; font-size: 13px; }}
  .vol-card {{
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 11px 12px;
    margin-bottom: 10px;
    background: var(--surface-soft);
  }}
  .vol-buy {{ border-left: 4px solid var(--buy); }}
  .vol-danger {{ border-left: 4px solid var(--danger); background: var(--danger-bg); }}
  .vol-head {{ display: flex; justify-content: space-between; gap: 8px; font-size: 14px; }}
  .vol-patterns {{ margin-top: 4px; font-size: 13px; font-weight: 600; }}
  .vol-card ul {{ margin: 6px 0 0; padding-left: 18px; font-size: 13px; }}
  .vol-verdict {{ margin: 6px 0 0; font-size: 13px; font-weight: 600; }}
  details {{
    margin-top: 10px;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 12px;
    background: var(--surface-soft);
    font-size: 13px;
  }}
  summary {{ cursor: pointer; font-weight: 600; }}
  details ul {{ margin: 8px 0 2px; padding-left: 18px; }}
  .up {{ color: var(--up); }}
  .down {{ color: var(--down); }}
  .muted {{ color: var(--muted); }}
  .empty {{ margin: 0; font-size: 14px; color: var(--muted); }}
  .footnote {{ font-size: 12px; margin: 10px 0 0; }}
  footer {{
    text-align: center;
    font-size: 12px;
    color: var(--muted);
    margin-top: 18px;
  }}
  @media (max-width: 480px) {{
    .stat-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>📊 每日選股報告 {_esc(today_display)}</h1>
    <div class="stat-grid">
      <div class="stat-card"><span>掃描</span><strong>{len(signals)} 檔</strong></div>
      <div class="stat-card s-buy"><span>BUY</span><strong>{len(buys)}</strong></div>
      <div class="stat-card s-watch"><span>WATCH</span><strong>{len(watches)}</strong></div>
      <div class="stat-card"><span>SKIP</span><strong>{len(skips)}</strong></div>
    </div>
    <div class="sentiment {sentiment_cls}">{_esc(sentiment_text)}</div>
    {pool_summary}
  </header>

  <section class="panel">
    <h2>🎯 濾鏡狀態</h2>
    {market_html}
    {night_html}
  </section>

  {sector_section}

  <section class="panel">
    <h2>🟢 BUY — 建議進場 ({len(buys)})</h2>
    {buy_html}
  </section>

  <section class="panel">
    <h2>🟡 WATCH — 接近訊號 ({len(watches)})</h2>
    {watch_cards if watch_cards else '<p class="empty">今日無 WATCH 標的</p>'}
    {rest_html}
  </section>

  <section class="panel">
    <h2>🧠 今日操作建議</h2>
    {_render_focus_section(buys, watches, advice_lines)}
  </section>

  <section class="panel">
    <h2>🔬 量價深度解析</h2>
    {_render_volume_section(signals)}
  </section>

  {_render_perf_section(perf_stats)}

  <section class="panel">
    <details>
      <summary>📋 策略規則說明</summary>
      <ul>
        <li>基本面（EPS &gt; {CONFIG['eps_threshold']:g}、ROE &gt; {CONFIG['roe_threshold']:g}%）30% + 技術面 30% + {CONFIG['backtest_years']} 年回測 40%</li>
        <li>BUY ≥ {CONFIG['min_total_score_for_buy']}（三關全過，且未受大盤／夜盤濾鏡降級）｜WATCH ≥ 50</li>
        <li>停損 -{sl_pct}% / 停利 +{tp_pct}% / 持有 {CONFIG['hold_days']} 個交易日</li>
      </ul>
    </details>
  </section>

  <footer>以上為系統自動分析，僅供參考，投資決策請自行判斷</footer>
</div>
</body>
</html>
"""


def upload_daily_report(
    html_content: str,
    date_str: str | None = None,
    report_type: str = "daily",
) -> str | None:
    """上傳 HTML 報告至 Cloudflare Worker 並回傳公開檢視連結。

    report_type 可為 "daily"（對應 /r/YYYY-MM-DD）或 "premarket"（對應 /p/YYYY-MM-DD）。
    未設定 REPORT_WORKER_URL 或 REPORT_UPLOAD_TOKEN 時回傳 None（不拋錯）。
    """
    base_url = os.environ.get("REPORT_WORKER_URL", "").strip().rstrip("/")
    token = os.environ.get("REPORT_UPLOAD_TOKEN", "").strip()
    if not base_url or not token:
        return None

    date_key = date_str or datetime.now().strftime("%Y-%m-%d")
    payload: dict[str, Any] = {"date": date_key, "html": html_content}
    if report_type != "daily":
        payload["type"] = report_type
    try:
        resp = requests.put(
            f"{base_url}/api/reports",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=20,
        )
        if not resp.ok:
            print(
                f"⚠️ 報告上傳失敗 ({resp.status_code}): {resp.text[:200]}",
                file=sys.stderr,
            )
            return None
        data = resp.json()
        url = data.get("url")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            print("⚠️ 報告上傳回應缺少有效 url", file=sys.stderr)
            return None
        return url
    except Exception as exc:
        print(f"⚠️ 報告上傳發生錯誤: {exc}", file=sys.stderr)
        return None


def _fmt_sheet_winrate(val: Any) -> str:
    if val is None or val == "":
        return "N/A"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return _esc(val)
    return f"{num * 100:.0f}%"


def render_premarket_report_html(
    night: dict | None,
    signals: list[dict],
    report_dt: datetime | None = None,
    daily_report_base_url: str | None = None,
) -> str:
    """產生手機友善的自包含夜盤盤前快報 HTML。"""
    from .night_session import bias_guidance, tailwind_tag

    now = report_dt or datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    date_display = now.strftime("%Y/%m/%d")
    date_iso = now.strftime("%Y-%m-%d")

    bias = night["bias"] if night else "flat"
    tag = tailwind_tag(bias)
    guidance = bias_guidance(bias)
    big = CONFIG.get("night_gap_big", 1.5)
    small = CONFIG.get("night_gap_small", 0.5)

    # 夜盤總覽區塊
    if night:
        pct = float(night.get("pct", 0.0))
        spread = float(night.get("spread", 0.0))
        pct_cls = "up" if pct > 0 else ("down" if pct < 0 else "flat")
        sent_cls = "bull" if bias == "bull" else ("bear" if bias == "bear" else "neutral")
        date_note = (
            f'<p class="muted footnote">資料時間：{_esc(night.get("date", ""))} 夜盤（合約 {_esc(night.get("contract", "—"))}）</p>'
            if night.get("date") != date_iso
            else f'<p class="muted footnote">合約月份：{_esc(night.get("contract", "—"))}</p>'
        )
        night_html = (
            f'<div class="hero-metric">'
            f'  <div class="hero-pct {pct_cls}">{_esc(night.get("emoji", ""))} {pct:+.2f}%</div>'
            f'  <div class="hero-sub">台指期夜盤 {spread:+.0f} 點・{_esc(night.get("label", ""))}</div>'
            f'</div>'
            f'<div class="stat-grid">'
            f'  <div class="stat-card"><span>開盤</span><strong>{_fmt_price(night.get("open"))}</strong></div>'
            f'  <div class="stat-card"><span>最高</span><strong class="up">{_fmt_price(night.get("high"))}</strong></div>'
            f'  <div class="stat-card"><span>最低</span><strong class="down">{_fmt_price(night.get("low"))}</strong></div>'
            f'  <div class="stat-card"><span>收盤</span><strong>{_fmt_price(night.get("close"))}</strong></div>'
            f'</div>'
            f'<div class="pool-stats">成交量：<strong>{int(night.get("volume") or 0):,}</strong> 口</div>'
            f'<div class="sentiment {sent_cls}">📈 開盤預判：{_esc(night.get("label", ""))} — {_esc(night.get("direction", ""))}</div>'
            f'<p class="guidance">↳ {_esc(guidance)}</p>'
            f'{date_note}'
        )
        label = night.get("label", "")
    else:
        night_html = (
            '<div class="sentiment warn">⚠️ 夜盤資料暫時取不到，今日盤前以個股訊號與開盤量價為主</div>'
            f'<p class="guidance">↳ {_esc(guidance)}</p>'
        )
        label = ""

    # 昨日訊號 × 夜盤對照（完整清單）
    actionable = [
        s for s in signals
        if str(s.get("action", "")).upper() in ("BUY", "WATCH")
    ]
    base_url = (
        daily_report_base_url
        if daily_report_base_url is not None
        else os.environ.get("REPORT_WORKER_URL", "")
    ).strip().rstrip("/")

    if actionable:
        latest_day = str(actionable[0].get("date", ""))
        batch = [s for s in actionable if str(s.get("date", "")) == latest_day]
        buys = [s for s in batch if str(s.get("action", "")).upper() == "BUY"]
        watches = [s for s in batch if str(s.get("action", "")).upper() == "WATCH"]
        cards = []
        for s in buys + watches:
            act = str(s.get("action", "")).upper()
            cls = "buy" if act == "BUY" else "watch"
            tech_sig = str(s.get("tech_signals", "") or "").strip()
            risk_note = str(s.get("risk_notes", "") or "").strip()
            sig_html = (
                f'<div class="tags-row">'
                + "".join(f'<span class="tag">{_esc(x.strip())}</span>' for x in tech_sig.split(",") if x.strip())
                + "</div>"
                if tech_sig
                else ""
            )
            risk_html = f'<div class="risk-note">⚠️ {_esc(risk_note)}</div>' if risk_note else ""
            cards.append(
                f'<article class="stock-card {cls}">'
                f'  <div class="card-top">'
                f'    <div>'
                f'      <span class="action-pill {cls}">{_esc(act)}</span>'
                f'      <h3>{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))}</h3>'
                f'    </div>'
                f'    <div class="score-box"><span class="score-num">{_esc(s.get("signal_score", "—"))}</span><span class="score-lbl">分</span></div>'
                f'  </div>'
                f'  <div class="metrics-row">'
                f'    <span class="chip">{_esc(tag)}</span>'
                f'    <span class="chip">勝率 {_fmt_sheet_winrate(s.get("winrate"))} ({_esc(s.get("samples", 0))}次)</span>'
                f'    <span class="chip">風報比 1:{_esc(s.get("rr_ratio", "—"))}</span>'
                f'  </div>'
                f'  <div class="plan-box">'
                f'    <div><span>參考進場</span><strong>{_fmt_price(s.get("entry_price"))}</strong></div>'
                f'    <div><span>停損價</span><strong class="down">{_fmt_price(s.get("stop_loss_price"))}</strong></div>'
                f'    <div><span>目標價</span><strong class="up">{_fmt_price(s.get("target_price"))}</strong></div>'
                f'    <div><span>建議部位</span><strong>{_esc(s.get("position_pct", "—"))}%</strong></div>'
                f'  </div>'
                f'  {sig_html}'
                f'  {risk_html}'
                f'</article>'
            )
        daily_link_html = ""
        if base_url and len(latest_day) == 10 and latest_day[4] == "-" and latest_day[7] == "-":
            daily_link_html = (
                f'<p class="link-row"><a href="{_esc(base_url)}/r/{_esc(latest_day)}">'
                f'查看 {_esc(latest_day)} 收盤選股完整報告 →</a></p>'
            )
        signals_section = (
            f'<h2>📋 昨日訊號 × 夜盤對照（{_esc(latest_day)}）</h2>'
            f'<p class="muted summary-line">BUY {len(buys)} 檔・WATCH {len(watches)} 檔・全部顯示</p>'
            + "\n".join(cards)
            + daily_link_html
        )
    else:
        signals_section = (
            '<h2>📋 昨日訊號 × 夜盤對照</h2>'
            '<p class="empty">昨日無 BUY/WATCH 訊號（或尚未跑過選股）</p>'
        )

    def _band_cls(name: str) -> str:
        return "band-active" if name == label else ""

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>夜盤盤前快報 {_esc(date_display)}</title>
<style>
  :root {{
    --bg: #f4f6f9;
    --surface: #ffffff;
    --surface-soft: #f8fafc;
    --text: #111827;
    --muted: #64748b;
    --border: #e2e8f0;
    --up: #dc2626;
    --down: #16a34a;
    --buy: #059669;
    --buy-bg: #ecfdf5;
    --watch: #d97706;
    --watch-bg: #fffbeb;
    --danger: #b91c1c;
    --danger-bg: #fef2f2;
    --accent: #2563eb;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-soft: #0f172a;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --border: #334155;
      --up: #f87171;
      --down: #4ade80;
      --buy: #34d399;
      --buy-bg: rgba(16, 185, 129, 0.14);
      --watch: #fbbf24;
      --watch-bg: rgba(245, 158, 11, 0.14);
      --danger: #f87171;
      --danger-bg: rgba(239, 68, 68, 0.15);
      --accent: #60a5fa;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Noto Sans TC", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.55;
  }}
  .wrap {{ max-width: 720px; margin: 0 auto; padding: 16px 14px 40px; }}
  header, .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    margin-bottom: 14px;
  }}
  h1 {{ margin: 0 0 10px; font-size: 20px; }}
  h2 {{ margin: 0 0 10px; font-size: 16px; }}
  h3 {{ display: inline; margin: 0; font-size: 16px; }}
  .hero-metric {{ text-align: center; padding: 8px 0 14px; }}
  .hero-pct {{ font-size: 32px; font-weight: 800; letter-spacing: -0.02em; }}
  .hero-sub {{ font-size: 14px; color: var(--muted); margin-top: 2px; }}
  .stat-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }}
  .stat-card {{
    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 9px 8px;
    text-align: center;
  }}
  .stat-card span {{ display: block; font-size: 11px; color: var(--muted); }}
  .stat-card strong {{ font-size: 16px; }}
  .pool-stats {{ margin-top: 8px; font-size: 13px; color: var(--muted); text-align: center; }}
  .sentiment {{
    margin-top: 12px;
    padding: 10px 12px;
    border-radius: 10px;
    font-size: 14px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--surface-soft);
  }}
  .sentiment.bull {{ background: var(--buy-bg); color: var(--buy); border-color: transparent; }}
  .sentiment.warn {{ background: var(--watch-bg); color: var(--watch); border-color: transparent; }}
  .sentiment.bear {{ background: var(--danger-bg); color: var(--danger); border-color: transparent; }}
  .guidance {{ margin: 8px 0 0; font-size: 13px; font-weight: 500; }}
  .summary-line {{ margin: 0 0 12px; font-size: 13px; }}
  .stock-card {{
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px;
    margin-bottom: 12px;
    background: var(--surface-soft);
  }}
  .stock-card:last-of-type {{ margin-bottom: 0; }}
  .stock-card.buy {{ border-left: 4px solid var(--buy); }}
  .stock-card.watch {{ border-left: 4px solid var(--watch); }}
  .card-top {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 8px; }}
  .action-pill {{
    display: inline-block;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    margin-right: 6px;
    vertical-align: middle;
  }}
  .action-pill.buy {{ background: var(--buy-bg); color: var(--buy); }}
  .action-pill.watch {{ background: var(--watch-bg); color: var(--watch); }}
  .score-box {{ text-align: right; white-space: nowrap; }}
  .score-num {{ font-size: 22px; font-weight: 800; }}
  .score-lbl {{ font-size: 12px; color: var(--muted); margin-left: 2px; }}
  .metrics-row, .tags-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }}
  .chip, .tag {{
    font-size: 12px;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
  }}
  .plan-box {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
    gap: 8px;
    margin-bottom: 8px;
    font-size: 13px;
  }}
  .plan-box > div {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 6px 8px;
  }}
  .plan-box span {{ display: block; font-size: 11px; color: var(--muted); }}
  .risk-note {{ font-size: 13px; color: var(--watch); margin-top: 4px; }}
  .link-row {{ margin: 14px 0 0; text-align: center; }}
  .link-row a {{
    display: inline-block;
    padding: 8px 14px;
    border-radius: 10px;
    background: var(--surface-soft);
    border: 1px solid var(--border);
    color: var(--accent);
    text-decoration: none;
    font-size: 13px;
    font-weight: 600;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 7px 6px; border-bottom: 1px solid var(--border); text-align: left; }}
  tr.band-active {{ background: var(--watch-bg); font-weight: 700; }}
  .up {{ color: var(--up); }}
  .down {{ color: var(--down); }}
  .flat, .muted {{ color: var(--muted); }}
  .empty {{ margin: 0; font-size: 14px; color: var(--muted); }}
  .footnote {{ font-size: 12px; margin: 8px 0 0; }}
  footer {{ text-align: center; font-size: 12px; color: var(--muted); margin-top: 18px; }}
  @media (max-width: 480px) {{ .stat-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>🌙 夜盤盤前快報 {_esc(date_display)} (週{wd})</h1>
    {night_html}
  </header>

  <section class="panel">
    {signals_section}
  </section>

  <section class="panel">
    <details>
      <summary style="cursor:pointer;font-weight:600;font-size:14px">📖 夜盤方向分類門檻</summary>
      <table style="margin-top:8px">
        <thead><tr><th>區間</th><th>分類</th><th>解讀</th></tr></thead>
        <tbody>
          <tr class="{_band_cls('大漲')}"><td>≥ +{big:g}%</td><td>🚀 大漲</td><td>順風，留意開高走低</td></tr>
          <tr class="{_band_cls('小漲')}"><td>+{small:g}% ~ +{big:g}%</td><td>🟢 小漲</td><td>偏多，看強勢股表態</td></tr>
          <tr class="{_band_cls('平盤')}"><td>-{small:g}% ~ +{small:g}%</td><td>⚪ 平盤</td><td>中性，開盤看量價</td></tr>
          <tr class="{_band_cls('小跌')}"><td>-{big:g}% ~ -{small:g}%</td><td>🟠 小跌</td><td>逆風，等止穩再進</td></tr>
          <tr class="{_band_cls('大跌')}"><td>≤ -{big:g}%</td><td>🔴 大跌</td><td>重挫，嚴設停損觀望</td></tr>
        </tbody>
      </table>
    </details>
  </section>

  <footer>夜盤僅領先參考，開盤後仍以實際量價為準；投資決策請自行判斷</footer>
</div>
</body>
</html>
"""

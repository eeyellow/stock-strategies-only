"""每日選股與夜盤盤前快報的 HTML 產生與上傳模組。

將完整資訊渲染成單一手機友善的自包含 HTML 頁面，
並上傳至 Cloudflare Worker（KV 儲存）取得 /r/YYYY-MM-DD 與 /p/YYYY-MM-DD 連結。
"""

from __future__ import annotations

import html
import os
import sys
from datetime import datetime
from typing import Any

import requests

from .config import CONFIG
from .presentation import (
    VOLUME_GLOSSARY,
    explain_action_reason,
    extract_latest_actionable_batch,
    fmt_price,
    fmt_winrate,
    focus_highlight_reason,
    group_signals_by_action,
    market_sentiment_info,
    rank_sectors,
    tw_now,
)

__all__ = [
    "explain_action_reason",
    "render_daily_report_html",
    "render_premarket_report_html",
    "upload_daily_report",
]

_REPORT_CSS = """
  :root {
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
  }
  @media (prefers-color-scheme: dark) {
    :root {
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
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", "Noto Sans TC", sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.55;
  }
  .wrap { max-width: 720px; margin: 0 auto; padding: 16px 14px 40px; }
  header, .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    margin-bottom: 14px;
  }
  header { padding: 18px 16px; }
  h1 { margin: 0 0 12px; font-size: 20px; letter-spacing: -0.01em; }
  h2 { margin: 0 0 12px; font-size: 16px; }
  h3 { display: inline; margin: 0; font-size: 16px; }
  h4 { margin: 14px 0 8px; font-size: 14px; color: var(--muted); }
  .hero-metric { text-align: center; padding: 8px 0 14px; }
  .hero-pct { font-size: 32px; font-weight: 800; letter-spacing: -0.02em; }
  .hero-sub { font-size: 14px; color: var(--muted); margin-top: 2px; }
  .stat-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
  .stat-card {
    background: var(--surface-soft);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px 8px;
    text-align: center;
  }
  .stat-card span { display: block; font-size: 11px; color: var(--muted); }
  .stat-card strong { font-size: 17px; }
  .stat-card.s-buy strong { color: var(--buy); }
  .stat-card.s-watch strong { color: var(--watch); }
  .sentiment {
    margin-top: 12px;
    padding: 10px 12px;
    border-radius: 10px;
    font-size: 14px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--surface-soft);
  }
  .sentiment.bull { background: var(--buy-bg); color: var(--buy); border-color: transparent; }
  .sentiment.warn { background: var(--watch-bg); color: var(--watch); border-color: transparent; }
  .sentiment.caution, .sentiment.bear { background: var(--danger-bg); color: var(--danger); border-color: transparent; }
  .pool-stats { margin-top: 8px; font-size: 13px; color: var(--muted); }
  .pool-stats.center { text-align: center; }
  .guidance { margin: 8px 0 0; font-size: 13px; font-weight: 500; }
  .summary-line { margin: 0 0 12px; font-size: 13px; }
  .filter-row { padding: 10px 0; border-bottom: 1px solid var(--border); }
  .filter-row:last-child { border-bottom: none; padding-bottom: 0; }
  .filter-row:first-child { padding-top: 0; }
  .filter-row span { font-size: 12px; font-weight: 700; color: var(--muted); }
  .filter-row p { margin: 4px 0 0; font-size: 14px; }
  .sector-row { margin-bottom: 12px; }
  .sector-row:last-child { margin-bottom: 0; }
  .sector-head { display: flex; justify-content: space-between; font-size: 14px; font-weight: 600; }
  .bar-track { height: 6px; background: var(--surface-soft); border-radius: 999px; overflow: hidden; margin: 5px 0 3px; }
  .bar-fill { height: 100%; border-radius: 999px; }
  .bar-up { background: var(--up); }
  .bar-down { background: var(--down); }
  .sector-meta { font-size: 12px; color: var(--muted); }
  .stock-card {
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px;
    margin-bottom: 12px;
    background: var(--surface-soft);
  }
  .stock-card:last-of-type { margin-bottom: 0; }
  .stock-card.buy { border-left: 4px solid var(--buy); }
  .stock-card.watch { border-left: 4px solid var(--watch); }
  .stock-card.sell { border-left: 4px solid var(--danger); }
  .stock-card.hold { border-left: 4px solid var(--accent); }
  .card-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
  .action-pill {
    display: inline-block;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 999px;
    margin-right: 6px;
    vertical-align: middle;
  }
  .action-pill.buy { background: var(--buy-bg); color: var(--buy); }
  .action-pill.watch { background: var(--watch-bg); color: var(--watch); }
  .action-pill.sell { background: var(--danger-bg); color: var(--danger); }
  .action-pill.hold { background: var(--surface); color: var(--accent); border: 1px solid var(--border); }
  .score-box { text-align: right; white-space: nowrap; }
  .score-num { font-size: 22px; font-weight: 800; }
  .score-lbl { font-size: 12px; color: var(--muted); margin-left: 2px; }
  .kv-grid, .plan-box {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
    gap: 8px;
    margin-bottom: 10px;
    font-size: 13px;
  }
  .kv-grid > div, .plan-box > div {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 6px 8px;
  }
  .kv-grid span, .plan-box span { display: block; font-size: 11px; color: var(--muted); }
  .metrics-row, .tags-row { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
  .chip, .tag {
    font-size: 12px;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
  }
  .chip-ok { color: var(--buy); background: var(--buy-bg); border-color: transparent; }
  .chip-bad { color: var(--danger); background: var(--danger-bg); border-color: transparent; }
  .risk-list { margin: 6px 0 8px; padding-left: 18px; font-size: 13px; color: var(--watch); }
  .risk-note { font-size: 13px; color: var(--watch); margin-top: 4px; }
  .reason-line { font-size: 13px; padding-top: 8px; border-top: 1px dashed var(--border); }
  .focus-item { padding: 10px 0; border-bottom: 1px solid var(--border); }
  .focus-item:last-of-type { border-bottom: none; }
  .focus-title { display: flex; justify-content: space-between; gap: 8px; font-size: 15px; }
  .focus-item p { margin: 4px 0 0; font-size: 13px; }
  .focus-plan { color: var(--muted); }
  .advice-box {
    margin-top: 12px;
    padding: 10px 12px;
    background: var(--surface-soft);
    border-radius: 10px;
    border: 1px solid var(--border);
  }
  .advice-box h4 { margin-top: 0; }
  .advice-box ul { margin: 0; padding-left: 18px; font-size: 13px; }
  .vol-card {
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 11px 12px;
    margin-bottom: 10px;
    background: var(--surface-soft);
  }
  .vol-buy { border-left: 4px solid var(--buy); }
  .vol-danger { border-left: 4px solid var(--danger); background: var(--danger-bg); }
  .vol-head { display: flex; justify-content: space-between; gap: 8px; font-size: 14px; }
  .vol-patterns { margin-top: 4px; font-size: 13px; font-weight: 600; }
  .vol-card ul { margin: 6px 0 0; padding-left: 18px; font-size: 13px; }
  .vol-verdict { margin: 6px 0 0; font-size: 13px; font-weight: 600; }
  .link-row { margin: 14px 0 0; text-align: center; }
  .link-row a {
    display: inline-block;
    padding: 8px 14px;
    border-radius: 10px;
    background: var(--surface-soft);
    border: 1px solid var(--border);
    color: var(--accent);
    text-decoration: none;
    font-size: 13px;
    font-weight: 600;
  }
  details {
    margin-top: 10px;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 12px;
    background: var(--surface-soft);
    font-size: 13px;
  }
  summary { cursor: pointer; font-weight: 600; }
  details ul { margin: 8px 0 2px; padding-left: 18px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
  th, td { padding: 7px 6px; border-bottom: 1px solid var(--border); text-align: left; }
  tr.band-active { background: var(--watch-bg); font-weight: 700; }
  .up { color: var(--up); }
  .down { color: var(--down); }
  .flat, .muted { color: var(--muted); }
  .empty { margin: 0; font-size: 14px; color: var(--muted); }
  .footnote { font-size: 12px; margin: 10px 0 0; }
  footer { text-align: center; font-size: 12px; color: var(--muted); margin-top: 18px; }
  @media (max-width: 480px) { .stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _esc_price(value: Any) -> str:
    return _esc(fmt_price(value))


def _esc_winrate(value: Any) -> str:
    return _esc(fmt_winrate(value))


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


def _wrap_html_page(title: str, body_html: str, footer_text: str) -> str:
    return (
        f'<!DOCTYPE html>\n<html lang="zh-Hant">\n<head>\n'
        f'<meta charset="utf-8">\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta name="robots" content="noindex, nofollow">\n'
        f'<title>{_esc(title)}</title>\n'
        f'<style>{_REPORT_CSS}</style>\n'
        f'</head>\n<body>\n<div class="wrap">\n'
        f'{body_html}\n'
        f'<footer>{_esc(footer_text)}</footer>\n'
        f'</div>\n</body>\n</html>\n'
    )


def _render_sector_rows(signals: list[dict], watchlist: list[dict]) -> str:
    ranked = rank_sectors(signals, watchlist)
    if not ranked:
        return '<p class="empty">無類股資料</p>'
    max_abs = max((abs(d["avg_chg_5d"]) for d in ranked), default=1.0) or 1.0
    rows = []
    for d in ranked:
        avg = d["avg_chg_5d"]
        width = min(100, max(6, int(abs(avg) / max_abs * 100)))
        bar_cls = "bar-up" if avg >= 0 else "bar-down"
        rows.append(
            f'<div class="sector-row">'
            f'  <div class="sector-head">'
            f'    <span class="sector-name">{_esc(d["category"])} <span class="muted">({d["count"]}檔)</span></span>'
            f'    <span class="sector-val {_pct_class(avg)}">{_fmt_pct(avg)}</span>'
            f'  </div>'
            f'  <div class="bar-track"><div class="bar-fill {bar_cls}" style="width:{width}%"></div></div>'
            f'  <div class="sector-meta">BUY {d["buy"]} · WATCH {d["watch"]}</div>'
            f'</div>'
        )
    return "\n".join(rows)


def _render_daily_stock_card(s: dict, badge_cls: str, reason_label: str) -> str:
    c = s.get("components", {})
    t = s.get("trend", {})
    if c.get("is_etf"):
        fund_chip = '<span class="chip">ETF（免基本面）</span>'
    else:
        fund_ok = bool(c.get("fundamental_pass"))
        fund_text = "通過" if fund_ok else "未達標"
        fund_cls = "chip-ok" if fund_ok else "chip-bad"
        fund_chip = f'<span class="chip {fund_cls}">基本面 {fund_text}</span>'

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

    sl_pct = _esc_price(s.get("stop_loss_pct") if s.get("stop_loss_pct") is not None else round(CONFIG["stop_loss"] * 100))
    tp_pct = _esc_price(s.get("target_pct") if s.get("target_pct") is not None else round(CONFIG["target_return"] * 100))
    strategy_chip = (
        f'<span class="chip">策略 {_esc(s["strategy_name"])}</span>'
        if s.get("strategy_name") else ""
    )

    extra_chips = []
    if c.get("pe") is not None:
        extra_chips.append(f'<span class="chip">PE {_esc_price(c["pe"])}</span>')
    if c.get("pb") is not None:
        extra_chips.append(f'<span class="chip">PB {_esc_price(c["pb"])}</span>')
    if c.get("dividend_yield") is not None:
        extra_chips.append(f'<span class="chip">殖利率 {_esc_price(c["dividend_yield"])}%</span>')
    if c.get("revenue_yoy") is not None:
        period_lbl = f" ({_esc(c['revenue_period'])})" if c.get("revenue_period") else ""
        extra_chips.append(
            f'<span class="chip">營收YoY <strong class="{_pct_class(c["revenue_yoy"])}">{c["revenue_yoy"]:+.1f}%</strong>{period_lbl}</span>'
        )
    if c.get("inst_5d_net") is not None:
        inst_lots = c["inst_5d_net"] / 1000.0
        extra_chips.append(
            f'<span class="chip">法人5日 <strong class="{_pct_class(inst_lots)}">{inst_lots:+,.0f}張</strong></span>'
        )
    if c.get("short_margin_ratio") is not None:
        extra_chips.append(f'<span class="chip">券資比 {_esc_price(c["short_margin_ratio"])}%</span>')
    if c.get("foreign_ratio") is not None:
        extra_chips.append(f'<span class="chip">外資持股 {_esc_price(c["foreign_ratio"])}%</span>')
    if s.get("confidence_prob") is not None:
        if s.get("confidence_status") == "active":
            c_cls = "chip-ok" if s["confidence_prob"] >= 55 else "chip"
            extra_chips.append(f'<span class="chip {c_cls}">信心機率 {_esc_price(s["confidence_prob"])}%</span>')
        else:
            extra_chips.append(f'<span class="chip">信心 {_esc_price(s["confidence_prob"])}% (驗證中)</span>')
    vol = c.get("volatility") or {}
    if vol.get("big_pct") is not None:
        atr_part = f"｜ATR {_esc_price(vol['atr_pct'])}%" if vol.get("atr_pct") is not None else ""
        extra_chips.append(
            f'<span class="chip">{_esc(vol.get("regime", "波動"))} ±{_esc_price(vol.get("small_pct"))}%/±{_esc_price(vol.get("big_pct"))}%{atr_part}</span>'
        )
    extra_chips_html = "".join(extra_chips)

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
        f'    <div><span>明日開盤參考</span><strong>{_esc_price(s.get("entry_price"))}</strong></div>'
        f'    <div><span>停損 (-{sl_pct}%)</span><strong class="down">{_esc_price(s.get("stop_loss_price"))}</strong></div>'
        f'    <div><span>目標 (+{tp_pct}%)</span><strong class="up">{_esc_price(s.get("target_price"))}</strong></div>'
        f'    <div><span>風報比</span><strong>1:{_esc(s.get("risk_reward_ratio", "—"))}</strong></div>'
        f'    <div><span>建議部位</span><strong>{_esc(s.get("position_size_pct", "—"))}%</strong></div>'
        f'  </div>'
        f'  <div class="metrics-row">'
        f'    {fund_chip}'
        f'    <span class="chip">技術分 {_esc(c.get("tech_score", "N/A"))}</span>'
        f'    <span class="chip">勝率 {_esc_winrate(c.get("backtest_winrate"))} ({_esc(c.get("backtest_samples", 0))}次)</span>'
        f'    {strategy_chip}'
        f'    {extra_chips_html}'
        f'  </div>'
        f'  {signals_html}'
        f'  {risks_html}'
        f'  <div class="reason-line"><strong>{_esc(reason_label)}：</strong>{_esc(explain_action_reason(s))}</div>'
        f'</article>'
    )


def _render_focus_section(buys: list[dict], watches: list[dict], advice_lines: list[str]) -> str:
    focus = (buys + watches)[:3]
    items_html = [
        f'<div class="focus-item">'
        f'  <div class="focus-title"><strong>{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))}</strong>'
        f'    <span class="muted">{_esc(s.get("action", ""))} · {_esc(s.get("signal_score", "—"))}分</span></div>'
        f'  <p>{_esc(focus_highlight_reason(s))}</p>'
        f'  <p class="focus-plan">參考 {_esc_price(s.get("entry_price"))} → '
        f'停損 <span class="down">{_esc_price(s.get("stop_loss_price"))}</span> / '
        f'目標 <span class="up">{_esc_price(s.get("target_price"))}</span></p>'
        f'</div>'
        for s in focus
    ]
    focus_block = "\n".join(items_html) if items_html else '<p class="empty">今日無重點觀察標的</p>'
    advice_html = "".join(f"<li>{_esc(line)}</li>" for line in advice_lines)
    return f'{focus_block}<div class="advice-box"><h4>操作方向</h4><ul>{advice_html}</ul></div>'


def _render_volume_section(signals: list[dict]) -> str:
    buys, watches, _ = group_signals_by_action(signals)
    has_patterns = lambda s: bool(s.get("components", {}).get("volume_patterns"))
    has_danger = lambda s: "放量滯漲" in s.get("components", {}).get("volume_patterns", [])

    def _vol_card(s: dict, extra_cls: str = "") -> str:
        c = s.get("components", {})
        patterns = c.get("volume_patterns", [])
        details = c.get("volume_details", {})
        verdict = c.get("volume_verdict", "")
        pat_text = " + ".join(patterns) if patterns else "無特殊型態"
        detail_items = "".join(f"<li>{_esc(details[p])}</li>" for p in patterns if p in details)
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

    blocks: list[str] = []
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

    glossary_items = "".join(
        f"<li><strong>{_esc(term)}</strong>：{_esc(desc)}</li>"
        for term, desc in VOLUME_GLOSSARY
    )
    blocks.append(
        f'<details class="glossary"><summary>📖 V3.1 量價字典速查</summary><ul>{glossary_items}</ul></details>'
    )
    return "\n".join(blocks)


def _render_perf_section(stats: dict | None) -> str:
    if not stats or stats.get("count", 0) < 5:
        return ""
    sl_pct = int(round(CONFIG["stop_loss"] * 100))
    tp_pct = int(round(CONFIG["target_return"] * 100))
    barrier_note = ""
    if stats.get("first_tp") or stats.get("first_sl") or stats.get("first_timeout"):
        barrier_note = (
            f'  <p class="muted footnote">首觸障礙：先停利 {stats.get("first_tp", 0)} 筆 / '
            f'先停損 {stats.get("first_sl", 0)} 筆 / 到期 {stats.get("first_timeout", 0)} 筆</p>'
        )
    return (
        '<section class="panel">'
        '  <h2>📈 系統成績單（累積追蹤）</h2>'
        '  <div class="stat-grid">'
        f'    <div class="stat-card"><span>已完成追蹤</span><strong>{_esc(stats.get("count"))} 筆</strong></div>'
        f'    <div class="stat-card"><span>T+20 勝率</span><strong>{_esc(stats.get("winrate_t20"))}%</strong></div>'
        f'    <div class="stat-card"><span>T+20 平均報酬</span><strong class="{_pct_class(stats.get("avg_t20"))}">{_esc(stats.get("avg_t20"))}%</strong></div>'
        f'    <div class="stat-card"><span>停利 (+{tp_pct}%) / 停損 (-{sl_pct}%)</span><strong>{_esc(stats.get("hit_target"))} / {_esc(stats.get("hit_stop"))}</strong></div>'
        '  </div>'
        f'{barrier_note}'
        '  <p class="muted footnote">完整紀錄見 Google Sheet『績效追蹤』分頁</p>'
        '</section>'
    )


def _render_holdings_section(holdings: list[dict] | None) -> str:
    if not holdings:
        return ""
    sell_count = sum(1 for h in holdings if h.get("action") == "SELL")
    warn_count = sum(1 for h in holdings if h.get("action") == "WARN")
    hold_count = sum(1 for h in holdings if h.get("action") == "HOLD")
    pnls = [h["pnl_amount"] for h in holdings if h.get("pnl_amount") is not None]
    total_pnl_html = ""
    if pnls:
        total_pnl = sum(pnls)
        total_pnl_html = (
            f'<p class="muted summary-line">預估總未實現損益：'
            f'<strong class="{_pct_class(total_pnl)}">{total_pnl:+,.0f} 元</strong></p>'
        )

    cards = []
    for h in holdings:
        act = str(h.get("action", "HOLD")).upper()
        cls_map = {"SELL": "sell", "WARN": "watch", "HOLD": "hold", "ERROR": "sell"}
        label_map = {"SELL": "SELL 出場", "WARN": "WARN 警示", "HOLD": "HOLD 續抱", "ERROR": "ERROR"}
        badge_cls = cls_map.get(act, "hold")
        label = label_map.get(act, act)
        ret = h.get("ret_pct")
        ret_html = (
            f'<div class="score-box"><span class="score-num {_pct_class(ret)}">{ret:+.1f}%</span></div>'
            if ret is not None else '<div class="score-box"><span class="score-lbl">—</span></div>'
        )
        pnl = h.get("pnl_amount")
        pnl_cell = (
            f'<div><span>未實現損益</span><strong class="{_pct_class(pnl)}">{pnl:+,.0f}</strong></div>'
            if pnl is not None else ""
        )
        plan_html = ""
        if h.get("close") is not None:
            plan_html = (
                f'<div class="plan-box">'
                f'  <div><span>進場均價</span><strong>{_esc_price(h.get("entry_price"))}</strong></div>'
                f'  <div><span>目前收盤</span><strong>{_esc_price(h.get("close"))}</strong></div>'
                f'  <div><span>停損 (-{_esc_price(h.get("stop_loss_pct"))}%)</span><strong class="down">{_esc_price(h.get("stop_loss_price"))}</strong></div>'
                f'  <div><span>停利 (+{_esc_price(h.get("target_pct"))}%)</span><strong class="up">{_esc_price(h.get("target_price"))}</strong></div>'
                f'  <div><span>持有天數</span><strong>{_esc(h.get("hold_days", 0))} / {_esc(h.get("max_hold_days", 20))} 日</strong></div>'
                f'  {pnl_cell}'
                f'</div>'
            )
        reason_items = list(h.get("reasons", [])) + list(h.get("warnings", []))
        reasons_html = (
            '<ul class="risk-list">' + "".join(f"<li>{_esc(x)}</li>" for x in reason_items) + "</ul>"
            if reason_items else ""
        )
        meta_parts = []
        if h.get("entry_date"):
            meta_parts.append(f"進場日 {h['entry_date']}")
        if h.get("period_high") is not None:
            meta_parts.append(f"期間高點 {fmt_price(h['period_high'])}（回撤 {h.get('drawdown_pct', 0):+.1f}%）")
        h_vol = h.get("volatility") or {}
        if h_vol.get("big_pct") is not None:
            atr_txt = f" / ATR {fmt_price(h_vol['atr_pct'])}%" if h_vol.get("atr_pct") is not None else ""
            meta_parts.append(f"動態波動 {h_vol.get('regime', '')} ±{fmt_price(h_vol.get('small_pct'))}%/±{fmt_price(h_vol.get('big_pct'))}%{atr_txt}")
        if h.get("strategy_name"):
            meta_parts.append(f"策略 {h['strategy_name']}")
        if h.get("note"):
            meta_parts.append(str(h["note"]))
        meta_html = f'<div class="reason-line muted">{_esc(" ｜ ".join(meta_parts))}</div>' if meta_parts else ""
        cards.append(
            f'<article class="stock-card {badge_cls}">'
            f'  <div class="card-top">'
            f'    <div><span class="action-pill {badge_cls}">{_esc(label)}</span>'
            f'      <h3>{_esc(h.get("stock_id", ""))} {_esc(h.get("name", ""))}</h3></div>'
            f'    {ret_html}'
            f'  </div>'
            f'  {plan_html}'
            f'  {reasons_html}'
            f'  {meta_html}'
            f'</article>'
        )

    return (
        '<section class="panel">'
        f'  <h2>💼 持股監控（{len(holdings)} 檔）</h2>'
        f'  <div class="stat-grid" style="margin-bottom:10px">'
        f'    <div class="stat-card"><span>持有中</span><strong>{len(holdings)}</strong></div>'
        f'    <div class="stat-card"><span>建議出場</span><strong class="down">{sell_count}</strong></div>'
        f'    <div class="stat-card s-watch"><span>警示</span><strong>{warn_count}</strong></div>'
        f'    <div class="stat-card"><span>續抱</span><strong>{hold_count}</strong></div>'
        f'  </div>'
        f'  {total_pnl_html}'
        + "\n".join(cards)
        + '</section>'
    )


def _render_strategy_rules_section(signals: list[dict]) -> str:
    """依今日實際套用的策略產生規則總覽表（無 strategy_params 時退回預設說明）。"""
    seen: dict[str, dict] = {}
    for s in signals:
        sp = s.get("strategy_params")
        sid = str(s.get("strategy_id") or "")
        if sp and sid and sid not in seen:
            seen[sid] = {"name": s.get("strategy_name", sid), **sp}

    if not seen:
        sl_pct = int(round(CONFIG["stop_loss"] * 100))
        tp_pct = int(round(CONFIG["target_return"] * 100))
        return (
            '<section class="panel"><details><summary>📋 策略規則說明</summary><ul>'
            f'<li>基本面（EPS &gt; {CONFIG["eps_threshold"]:g}、ROE &gt; {CONFIG["roe_threshold"]:g}%）30% + 技術面 30% + {CONFIG["backtest_years"]} 年回測 40%</li>'
            f'<li>BUY ≥ {CONFIG["min_total_score_for_buy"]}（三關全過，且未受大盤／夜盤濾鏡降級）｜WATCH ≥ 50</li>'
            f'<li>停損 -{sl_pct}% / 停利 +{tp_pct}% / 持有 {CONFIG["hold_days"]} 個交易日</li>'
            '</ul></details></section>'
        )

    rows = []
    for sp in seen.values():
        wsum = (sp["weight_fundamental"] + sp["weight_technical"] + sp["weight_backtest"]) or 1.0
        wf = round(sp["weight_fundamental"] / wsum * 100)
        wt = round(sp["weight_technical"] / wsum * 100)
        wb = round(sp["weight_backtest"] / wsum * 100)
        mf = f'{sp["market_filter_ma_period"]}日線' if sp["market_filter_enabled"] else "關閉"
        rows.append(
            f'<tr>'
            f'<td><strong>{_esc(sp["name"])}</strong></td>'
            f'<td>EPS&gt;{sp["eps_threshold"]:g} / ROE&gt;{sp["roe_threshold"]:g}%</td>'
            f'<td>{wf}/{wt}/{wb}%</td>'
            f'<td>≥{sp["min_total_score_for_buy"]}</td>'
            f'<td>-{sp["stop_loss_pct"]:g}% / +{sp["target_pct"]:g}%</td>'
            f'<td>{sp["hold_days"]}日</td>'
            f'<td>{mf}</td>'
            f'</tr>'
        )
    return (
        '<section class="panel"><details>'
        f'<summary>📋 今日採用策略規則總覽（{len(seen)} 組）</summary>'
        '<div style="overflow-x:auto"><table>'
        '<thead><tr><th>策略</th><th>基本面</th><th>權重(基/技/回)</th><th>BUY門檻</th><th>停損/停利</th><th>持有期</th><th>大盤濾鏡</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody>'
        '</table></div>'
        '<p class="muted footnote">ETF（00 開頭）自動略過基本面門檻，並依技術：回測原比例重新加權。</p>'
        '</details></section>'
    )


def _render_night_validation_section(night_stats: dict | None) -> str:
    if not night_stats or night_stats.get("count", 0) == 0:
        return ""
    th = night_stats.get("latest_thresholds") or {}
    rows = []
    for b in night_stats.get("by_label", []):
        fade_txt = f"{_esc(b['fade_label'])} {_esc(b['fade_rate'])}%" if b.get("fade_label") else "—"
        gap_txt = f"{b['avg_open_gap_pct']:+.2f}%" if b.get("avg_open_gap_pct") is not None else "—"
        rows.append(
            f'<tr>'
            f'<td><strong>{_esc(b["label"])}</strong></td>'
            f'<td>{_esc(b["count"])}日</td>'
            f'<td class="{_pct_class(b.get("avg_open_gap_pct"))}">{gap_txt}</td>'
            f'<td>{_esc(b["open_hit_rate"])}%</td>'
            f'<td>{_esc(b["close_hit_rate"])}%</td>'
            f'<td>{fade_txt}</td>'
            f'</tr>'
        )
    table_html = (
        '<details><summary>查看五級區間命中率與開高走低／開低走高明細</summary>'
        '<div style="overflow-x:auto"><table>'
        '<thead><tr><th>預判</th><th>樣本</th><th>均開盤跳空</th><th>開盤命中</th><th>收盤命中</th><th>反轉比例</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></details>'
        if rows else ""
    )
    corr = night_stats.get("corr_open")
    corr_txt = f"{corr:.3f}" if corr is not None else "—"
    return (
        '<section class="panel">'
        '  <h2>🌙 盤前夜盤驗證統計</h2>'
        '  <div class="stat-grid">'
        f'    <div class="stat-card"><span>累積樣本</span><strong>{_esc(night_stats["count"])} 日</strong></div>'
        f'    <div class="stat-card"><span>開盤命中率</span><strong>{_esc(night_stats.get("open_hit_rate"))}%</strong></div>'
        f'    <div class="stat-card"><span>收盤命中率</span><strong>{_esc(night_stats.get("close_hit_rate"))}%</strong></div>'
        f'    <div class="stat-card"><span>開盤相關係數</span><strong>{corr_txt}</strong></div>'
        '  </div>'
        f'  <p class="muted footnote">最新動態門檻（{_esc(th.get("mode", "固定預設"))}）：小 ±{_esc_price(th.get("small"))}% / 大 ±{_esc_price(th.get("big"))}%（詳見 Google Sheet『盤前驗證』分頁）</p>'
        f'  {table_html}'
        '</section>'
    )


def _render_ml_confidence_section(ml_summary: dict | None) -> str:
    if not ml_summary:
        return ""
    status = ml_summary.get("status", "collecting")
    badge_map = {
        "active": ("chip-ok", "已通過驗證（啟用中）"),
        "insufficient_edge": ("chip-bad", "尚未勝過基準（僅供參考）"),
        "collecting": ("chip", "資料累積中"),
    }
    badge_cls, badge_lbl = badge_map.get(status, ("chip", status))
    f_ret = ml_summary.get("filtered_avg_net_ret")
    f_ret_html = f"{f_ret:+.2f}%" if f_ret is not None else "—"
    b_ret = ml_summary.get("base_avg_net_ret")
    b_ret_html = f"{b_ret:+.2f}%" if b_ret is not None else "—"
    auc = ml_summary.get("auc")
    auc_html = f"{auc:.3f}" if auc is not None else "—"
    return (
        '<section class="panel">'
        '  <h2>🤖 訊號信心機率（Purged Walk-Forward 驗證）</h2>'
        f'  <p class="summary-line"><span class="chip {badge_cls}">{_esc(badge_lbl)}</span> {_esc(ml_summary.get("reason", ""))}</p>'
        '  <div class="stat-grid">'
        f'    <div class="stat-card"><span>OOS 驗證事件</span><strong>{_esc(ml_summary.get("oos_samples", 0))} 筆</strong></div>'
        f'    <div class="stat-card"><span>ROC-AUC</span><strong>{_esc(auc_html)}</strong></div>'
        f'    <div class="stat-card"><span>未篩選淨報酬</span><strong class="{_pct_class(b_ret)}">{_esc(b_ret_html)}</strong></div>'
        f'    <div class="stat-card"><span>高信心淨報酬</span><strong class="{_pct_class(f_ret)}">{_esc(f_ret_html)}</strong></div>'
        '  </div>'
        f'  <p class="muted footnote">模型：L2 邏輯迴歸（純 NumPy）｜已扣台股來回交易成本 {_esc(ml_summary.get("round_trip_cost_pct", 0.5))}%｜歷史事件共 {_esc(ml_summary.get("total_events", 0))} 筆</p>'
        '</section>'
    )


def render_daily_report_html(
    signals: list[dict],
    watchlist: list[dict] | None = None,
    market: dict | None = None,
    night_note: str | None = None,
    perf_stats: dict | None = None,
    report_date: str | None = None,
    holdings: list[dict] | None = None,
    night_stats: dict | None = None,
    ml_summary: dict | None = None,
) -> str:
    """產生手機友善的自包含每日選股完整報告 HTML。"""
    today_display = report_date or tw_now().strftime("%Y/%m/%d")
    buys, watches, skips = group_signals_by_action(signals)
    sentiment_text, sentiment_cls, advice_lines = market_sentiment_info(signals)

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

    extra_market_html = "".join(
        f'<div class="filter-row"><span>🎯 策略大盤濾鏡</span><p>{_esc(n)}</p></div>'
        for n in (market or {}).get("extra_notes", [])
    )
    market_html = (
        f'<div class="filter-row"><span>🎯 大盤濾鏡</span><p>{_esc(market["note"])}</p></div>{extra_market_html}'
        if market and market.get("note") else extra_market_html
    )
    night_html = (
        f'<div class="filter-row"><span>🌙 夜盤濾鏡</span><p>{_esc(night_note)}</p></div>'
        if night_note else ""
    )
    sector_section = (
        f'<section class="panel"><h2>📡 類股強弱排名</h2>{_render_sector_rows(signals, watchlist)}</section>'
        if watchlist else ""
    )
    buy_html = (
        "\n".join(_render_daily_stock_card(s, "buy", "為何買") for s in buys)
        if buys else
        '<p class="empty">今日無符合全部條件的標的（需基本面 + 技術面 + 回測三關全過，且未受大盤／夜盤濾鏡降級）</p>'
    )
    watch_cards = "\n".join(_render_daily_stock_card(s, "watch", "差在") for s in watches[:8])
    rest_watches = watches[8:]
    rest_html = ""
    if rest_watches:
        pills = "".join(
            f'<span class="tag">{_esc(s.get("stock_id", ""))} {_esc(s.get("name", ""))} ({_esc(s.get("signal_score", ""))})</span>'
            for s in rest_watches
        )
        rest_html = f'<div class="rest-watches"><h4>其他觀察 ({len(rest_watches)})</h4><div class="tags-row">{pills}</div></div>'

    body = f"""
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

  {_render_holdings_section(holdings)}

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

  {_render_ml_confidence_section(ml_summary)}

  {_render_night_validation_section(night_stats)}

  {_render_strategy_rules_section(signals)}"""

    return _wrap_html_page(
        f"每日選股報告 {today_display}",
        body,
        "以上為系統自動分析，僅供參考，投資決策請自行判斷",
    )


def render_premarket_report_html(
    night: dict | None,
    signals: list[dict],
    report_dt: datetime | None = None,
    daily_report_base_url: str | None = None,
) -> str:
    """產生手機友善的自包含夜盤盤前快報 HTML。"""
    from .night_session import bias_guidance, tailwind_tag

    now = report_dt or tw_now()
    wd = "一二三四五六日"[now.weekday()]
    date_display = now.strftime("%Y/%m/%d")
    date_iso = now.strftime("%Y-%m-%d")

    bias = night["bias"] if night else "flat"
    tag = tailwind_tag(bias)
    guidance = bias_guidance(bias)
    big = float((night or {}).get("big_threshold", CONFIG.get("night_gap_big", 1.5)))
    small = float((night or {}).get("small_threshold", CONFIG.get("night_gap_small", 0.5)))
    th_mode = (night or {}).get("threshold_mode", "固定預設")

    if night:
        pct = float(night.get("pct", 0.0))
        spread = float(night.get("spread", 0.0))
        sent_cls = "bull" if bias == "bull" else ("bear" if bias == "bear" else "neutral")
        date_note = (
            f'<p class="muted footnote">資料時間：{_esc(night.get("date", ""))} 夜盤（合約 {_esc(night.get("contract", "—"))}）</p>'
            if night.get("date") != date_iso
            else f'<p class="muted footnote">合約月份：{_esc(night.get("contract", "—"))}</p>'
        )
        night_html = (
            f'<div class="hero-metric">'
            f'  <div class="hero-pct {_pct_class(pct)}">{_esc(night.get("emoji", ""))} {pct:+.2f}%</div>'
            f'  <div class="hero-sub">台指期夜盤 {spread:+.0f} 點・{_esc(night.get("label", ""))}</div>'
            f'</div>'
            f'<div class="stat-grid">'
            f'  <div class="stat-card"><span>開盤</span><strong>{_esc_price(night.get("open"))}</strong></div>'
            f'  <div class="stat-card"><span>最高</span><strong class="up">{_esc_price(night.get("high"))}</strong></div>'
            f'  <div class="stat-card"><span>最低</span><strong class="down">{_esc_price(night.get("low"))}</strong></div>'
            f'  <div class="stat-card"><span>收盤</span><strong>{_esc_price(night.get("close"))}</strong></div>'
            f'</div>'
            f'<div class="pool-stats center">成交量：<strong>{int(night.get("volume") or 0):,}</strong> 口</div>'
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

    latest_day, buys, watches = extract_latest_actionable_batch(signals)
    base_url = (
        daily_report_base_url
        if daily_report_base_url is not None
        else os.environ.get("REPORT_WORKER_URL", "")
    ).strip().rstrip("/")

    if latest_day or buys or watches:
        cards = []
        for s in buys + watches:
            act = str(s.get("action", "")).upper()
            cls = "buy" if act == "BUY" else "watch"
            tech_sig = str(s.get("tech_signals", "") or "").strip()
            risk_note = str(s.get("risk_notes", "") or "").strip()
            sig_html = (
                '<div class="tags-row">'
                + "".join(f'<span class="tag">{_esc(x.strip())}</span>' for x in tech_sig.split(",") if x.strip())
                + "</div>"
                if tech_sig else ""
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
                f'    <span class="chip">勝率 {_esc_winrate(s.get("winrate"))} ({_esc(s.get("samples", 0))}次)</span>'
                f'    <span class="chip">風報比 1:{_esc(s.get("rr_ratio", "—"))}</span>'
                f'  </div>'
                f'  <div class="plan-box">'
                f'    <div><span>參考進場</span><strong>{_esc_price(s.get("entry_price"))}</strong></div>'
                f'    <div><span>停損價</span><strong class="down">{_esc_price(s.get("stop_loss_price"))}</strong></div>'
                f'    <div><span>目標價</span><strong class="up">{_esc_price(s.get("target_price"))}</strong></div>'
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

    body = f"""
  <header>
    <h1>🌙 夜盤盤前快報 {_esc(date_display)} (週{wd})</h1>
    {night_html}
  </header>

  <section class="panel">
    {signals_section}
  </section>

  <section class="panel">
    <details>
      <summary>📖 夜盤方向分類門檻（{_esc(th_mode)}：±{small:g}% / ±{big:g}%）</summary>
      <table>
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
  </section>"""

    return _wrap_html_page(
        f"夜盤盤前快報 {date_display}",
        body,
        "夜盤僅領先參考，開盤後仍以實際量價為準；投資決策請自行判斷",
    )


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

    date_key = date_str or tw_now().strftime("%Y-%m-%d")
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

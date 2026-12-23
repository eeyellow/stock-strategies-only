import os
import re
import sys
from datetime import datetime

import requests

from .config import CONFIG, LINE_PUSH_API, TELEGRAM_API
from .presentation import (
    VOLUME_GLOSSARY,
    explain_action_reason as _explain_why,
    extract_latest_actionable_batch,
    fmt_price as _fmt_num,
    fmt_winrate,
    focus_highlight_reason,
    group_signals_by_action,
    market_sentiment_info,
    rank_sectors,
    tw_now,
)

LINE_MAX_TEXT_LEN = 4500
LINE_MAX_BATCH = 5


def _strip_markdown(text: str) -> str:
    """移除 Telegram Markdown 標記，避免 LINE 顯示多餘的 * 或 _。"""
    cleaned = re.sub(r"\*([^*\n]+)\*", r"\1", text)
    cleaned = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", cleaned)
    return cleaned


def _split_text(text: str, max_len: int = LINE_MAX_TEXT_LEN) -> list[str]:
    """依換行切分過長訊息，符合 LINE 單則 5000 字元限制。"""
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines():
        line_len = len(line) + 1
        if current and current_len + line_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += line_len
    if current:
        chunks.append("\n".join(current))
    return chunks


def send_telegram(text: str):
    url = TELEGRAM_API.format(token=os.environ["TELEGRAM_BOT_TOKEN"])
    payload = {
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": text,
        "parse_mode": "Markdown",
    }
    r = requests.post(url, json=payload, timeout=10)
    if not r.ok:
        print(f"Telegram 送失敗: {r.text}", file=sys.stderr)


def send_line_messages(texts: list[str]):
    """透過 LINE Messaging API Push 一次發送多則純文字訊息。"""
    token = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
    user_id = os.environ["LINE_USER_ID"]

    chunks: list[str] = []
    for text in texts:
        cleaned = _strip_markdown(text).strip()
        if cleaned:
            chunks.extend(_split_text(cleaned))

    if not chunks:
        return

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    for i in range(0, len(chunks), LINE_MAX_BATCH):
        batch = chunks[i : i + LINE_MAX_BATCH]
        payload = {
            "to": user_id,
            "messages": [{"type": "text", "text": msg} for msg in batch],
        }
        r = requests.post(LINE_PUSH_API, headers=headers, json=payload, timeout=15)
        if not r.ok:
            print(f"LINE 送失敗 ({r.status_code}): {r.text}", file=sys.stderr)


def send_line(text: str):
    """透過 LINE Messaging API Push 發送單則訊息。"""
    send_line_messages([text])


def has_line_config() -> bool:
    return bool(
        os.environ.get("LINE_CHANNEL_ACCESS_TOKEN") and os.environ.get("LINE_USER_ID")
    )


def has_telegram_config() -> bool:
    return bool(
        os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")
    )


def send_notifications(texts: list[str]):
    """依已設定的環境變數發送推播（支援 LINE 與 Telegram）。"""
    sent = False
    if has_line_config():
        send_line_messages(texts)
        sent = True
    if has_telegram_config():
        for msg in texts:
            send_telegram(msg)
        sent = True
    if not sent:
        raise RuntimeError(
            "未設定推播環境變數（請設定 LINE_CHANNEL_ACCESS_TOKEN + LINE_USER_ID，"
            "或 TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID）"
        )


def _trend_emoji(chg: float) -> str:
    if chg > 3:
        return "🔥"
    elif chg > 0:
        return "📈"
    elif chg > -3:
        return "📉"
    return "💥"


def _format_stock_detail(s: dict, show_trend: bool = True) -> list[str]:
    """格式化單檔股票的詳細資訊。"""
    c = s.get("components", {})
    t = s.get("trend", {})
    lines = []
    wr = fmt_winrate(c.get("backtest_winrate"))
    fund_text = "ETF(免基本面)" if c.get("is_etf") else f"基本面{'✅' if c.get('fundamental_pass') else '❌'}"

    lines.append(f"*{s['stock_id']} {s['name']}*  綜合 {s['signal_score']} 分")
    if show_trend and t:
        if t.get("above_ma20") and t.get("above_ma60"):
            ma_status = "站上月季線"
        elif t.get("above_ma20"):
            ma_status = "站上月線"
        else:
            ma_status = "月線下"
        vol_note = f"量能{'放大' if t.get('vol_ratio', 1) > 1.2 else '縮量' if t.get('vol_ratio', 1) < 0.8 else '持平'}"
        lines.append(
            f"{_trend_emoji(t.get('chg_5d', 0))} 5日{t.get('chg_5d', 0):+.1f}% | 20日{t.get('chg_20d', 0):+.1f}% | "
            f"距高點{t.get('pct_from_high', 0):.0f}% | {ma_status} | {vol_note}"
        )
    lines.append(f"📌 *明日開盤進場* | 參考價 {s['entry_price']}")
    lines.append(
        f"停損 {s['stop_loss_price']} (-{CONFIG['stop_loss']*100:.0f}%) / "
        f"目標 {s['target_price']} (+{CONFIG['target_return']*100:.0f}%)"
    )
    lines.append(
        f"風報比 1:{s['risk_reward_ratio']} | 建議部位 {s['position_size_pct']}%"
    )
    lines.append(
        f"{fund_text} | 技術分 {c.get('tech_score', 'N/A')} | 勝率 {wr} ({c.get('backtest_samples', 0)}次)"
    )
    if c.get("tech_signals"):
        lines.append(f"觸發: {', '.join(c['tech_signals'])}")
    if s.get("risk_notes"):
        lines.append(f"⚠️ {' / '.join(s['risk_notes'])}")
    return lines


def _compact_one_liner(s: dict) -> str:
    """組合單檔股票的一句摘要（原因/降級 + 勝率 + 量價重點）。"""
    c = s.get("components", {})
    parts = []
    downgrade_notes = [n for n in s.get("risk_notes", []) if "自動降為 WATCH" in n]
    if downgrade_notes:
        note = downgrade_notes[0]
        if "大盤跌破" in note:
            parts.append(note.replace("，自動降為 WATCH", "降級"))
        elif "昨晚夜盤大跌" in note:
            parts.append("夜盤大跌降級")
        else:
            parts.append(note)
    elif s.get("action") == "WATCH" and not c.get("is_etf") and not c.get("fundamental_pass"):
        parts.append("基本面未達標")
    elif s.get("action") == "WATCH" and c.get("tech_score", 0) < 50:
        parts.append(f"技術分{c.get('tech_score', 0)}")
    elif s.get("action") == "WATCH" and s.get("signal_score", 0) < 65:
        parts.append(f"分數{s.get('signal_score', 0)}(<65)")
    elif s.get("action") == "BUY":
        parts.append("ETF・技術回測達標" if c.get("is_etf") else "三關全過")
    elif c.get("is_etf"):
        parts.append("ETF")

    parts.append(f"勝率 {fmt_winrate(c.get('backtest_winrate'))}")
    patterns = c.get("volume_patterns") or []
    if patterns:
        parts.append("+".join(patterns[:2]))
    if s.get("confidence_status") == "active" and s.get("confidence_prob") is not None:
        parts.append(f"信心{s['confidence_prob']:.0f}%")
    if s.get("strategy_id") not in (None, "", "default") and s.get("strategy_name"):
        parts.append(s["strategy_name"])
    return "｜".join(parts)


def _is_downgraded_watch(s: dict) -> bool:
    return (
        str(s.get("action", "")).upper() == "WATCH"
        and any("自動降為 WATCH" in n for n in s.get("risk_notes", []))
    )


def _format_summary_stock_lines(s: dict) -> list[str]:
    bullet = "⏸" if _is_downgraded_watch(s) else "•"
    return [
        f"{bullet} *{s['stock_id']} {s['name']}* ({s['signal_score']}分)",
        f"  參考 {_fmt_num(s.get('entry_price'))} → "
        f"損 {_fmt_num(s.get('stop_loss_price'))} / 標 {_fmt_num(s.get('target_price'))}",
        f"  {_compact_one_liner(s)}",
    ]


def _format_holdings_summary_lines(holdings: list[dict]) -> list[str]:
    """產生單則精簡推播內的『持股監控』區塊。"""
    if not holdings:
        return []
    sell_items = [h for h in holdings if h.get("action") == "SELL"]
    warn_items = [h for h in holdings if h.get("action") == "WARN"]
    hold_count = sum(1 for h in holdings if h.get("action") == "HOLD")

    if not sell_items and not warn_items:
        return [f"💼 *持股監控*（共 {len(holdings)} 檔）：全數續抱（{hold_count} 檔）"]

    lines = [
        f"💼 *持股監控*（{len(holdings)} 檔｜出場 {len(sell_items)}・警示 {len(warn_items)}・續抱 {hold_count}）"
    ]
    max_reasons = 1 if len(sell_items) + len(warn_items) >= 3 else 2
    for h in (sell_items + warn_items)[:5]:
        act = h.get("action")
        label = "出場" if act == "SELL" else "警示"
        icon = "🔴" if act == "SELL" else "🟠"
        ret = h.get("ret_pct")
        ret_str = f" {ret:+.1f}%" if ret is not None else ""
        pnl = h.get("pnl_amount")
        pnl_str = f" ({pnl:+,.0f})" if pnl is not None else ""
        raw_reasons = list(h.get("reasons", [])) or list(h.get("warnings", []))
        reason = "／".join(raw_reasons[:max_reasons]) or "—"
        name = f" {h['name']}" if h.get("name") else ""
        lines.append(f"{icon} *{h['stock_id']}{name}*{ret_str}{pnl_str} → {label}：{reason}")
    return lines


def _format_ml_status_line(ml_summary: dict | None) -> str:
    if not ml_summary:
        return ""
    status = ml_summary.get("status", "collecting")
    auc = ml_summary.get("auc")
    auc_txt = f"AUC {auc:.3f}" if auc is not None else "AUC —"
    if status == "active":
        f_ret = ml_summary.get("filtered_avg_net_ret")
        ret_txt = f"・高信心淨報酬 {f_ret:+.2f}%" if f_ret is not None else ""
        return f"🤖 信心模型：啟用中（{auc_txt}{ret_txt}）"
    if status == "insufficient_edge":
        return f"🤖 信心模型：驗證中（{auc_txt}，僅供參考）"
    return f"🤖 信心模型：資料累積中（{ml_summary.get('total_events', 0)} 筆事件）"


def _format_daily_night_line(
    night_note: str | None,
    latest_night_val: dict | None,
    night_stats: dict | None,
) -> str:
    if latest_night_val:
        label = latest_night_val.get("predicted_label", "")
        n_pct = latest_night_val.get("night_pct")
        gap = latest_night_val.get("actual_open_gap_pct")
        hit = str(latest_night_val.get("open_hit", "")).upper()
        hit_icon = "✅" if hit == "Y" else ("❌" if hit == "N" else "➖")
        n_txt = f"{float(n_pct):+.2f}%" if n_pct is not None else ""
        gap_txt = f"{float(gap):+.2f}%" if gap is not None else "—"
        acc_txt = ""
        if night_stats and night_stats.get("open_hit_rate") is not None:
            acc_txt = f"｜累積開盤命中 {night_stats['open_hit_rate']}%"
        dg_txt = "（夜盤大跌已降級）" if (night_note and "降為 WATCH" in night_note) else ""
        return f"🌙 今日盤前驗證：{label}({n_txt}) → 開盤 {gap_txt} {hit_icon}{acc_txt}{dg_txt}"
    return f"🌙 {night_note}" if night_note else ""


def format_daily_summary(
    signals: list[dict],
    market: dict | None = None,
    night_note: str | None = None,
    report_url: str | None = None,
    report_date: str | None = None,
    holdings: list[dict] | None = None,
    latest_night_val: dict | None = None,
    night_stats: dict | None = None,
    ml_summary: dict | None = None,
) -> str:
    """產生單則精簡版 14:30 每日選股摘要（附完整 HTML 報告連結）。"""
    buys, watches, skips = group_signals_by_action(signals)
    today = report_date or tw_now().strftime("%Y/%m/%d")

    lines = [
        f"📊 *每日選股摘要* {today}",
        f"掃描 {len(signals)} 檔｜BUY {len(buys)}・WATCH {len(watches)}・SKIP {len(skips)}",
        "",
    ]

    meta_lines: list[str] = []
    if market and market.get("note"):
        meta_lines.append(f"🎯 {market['note']}")
    for extra in (market or {}).get("extra_notes", []):
        meta_lines.append(f"🎯 {extra}")
    night_line = _format_daily_night_line(night_note, latest_night_val, night_stats)
    if night_line:
        meta_lines.append(night_line)
    ml_line = _format_ml_status_line(ml_summary)
    if ml_line:
        meta_lines.append(ml_line)
    if meta_lines:
        lines.extend(meta_lines)
        lines.append("")

    holding_lines = _format_holdings_summary_lines(holdings or [])
    if holding_lines:
        lines.extend(holding_lines)
        lines.append("")

    if buys:
        lines.append(f"🟢 *BUY ({len(buys)})*")
        for s in buys:
            lines.extend(_format_summary_stock_lines(s))
    else:
        lines.append("🟢 *BUY*：無符合全部條件的標的")

    lines.append("")

    if watches:
        top_watches = watches[:3]
        dg_count = sum(1 for s in top_watches if _is_downgraded_watch(s))
        hint = f"（含 {dg_count} 檔 ⏸ 降級候補）" if dg_count else ""
        lines.append(f"🟡 *WATCH TOP {len(top_watches)}*（共 {len(watches)} 檔）{hint}")
        for s in top_watches:
            lines.extend(_format_summary_stock_lines(s))
    else:
        lines.append("🟡 *WATCH*：無")

    if report_url:
        lines.append("")
        lines.append("📄 完整報告（類股排名／操作建議／量價解析）：")
        lines.append(report_url)

    return "\n".join(lines)


def _sector_summary(signals: list[dict], watchlist: list[dict]) -> list[str]:
    """類股強弱分析。"""
    return [
        f"{_trend_emoji(d['avg_chg_5d'])} *{d['category']}* ({d['count']}檔) "
        f"5日均漲{d['avg_chg_5d']:+.1f}% | BUY {d['buy']} WATCH {d['watch']}"
        for d in rank_sectors(signals, watchlist)
    ]


def _market_sentiment(signals: list[dict]) -> str:
    """判斷市場氛圍。"""
    return market_sentiment_info(signals)[0]


def format_messages(
    signals: list[dict],
    watchlist: list[dict] = None,
    market: dict = None,
    night_note: str = None,
) -> list[str]:
    """產生完整 4 則訊息（保留向後相容）。"""
    buys, watches, skips = group_signals_by_action(signals)
    today = tw_now().strftime("%Y/%m/%d")
    sentiment_text, _, advice_lines = market_sentiment_info(signals)
    messages = []

    # === 第一則：市場總覽 + 類股強弱 ===
    msg1 = [
        f"📊 *V3.0 每日選股報告* {today}",
        f"掃描 {len(signals)} 檔 | BUY {len(buys)} | WATCH {len(watches)} | SKIP {len(skips)}",
        "",
    ]
    if market and market.get("note"):
        msg1.extend(["🎯 *大盤濾鏡*", market["note"], ""])
    if night_note:
        msg1.extend(["🌙 *夜盤濾鏡*", night_note, ""])

    msg1.extend(["🌡️ *市場氛圍*", sentiment_text])
    valid = [s for s in signals if s.get("trend")]
    if valid:
        avg_5d = sum(float(s["trend"]["chg_5d"]) for s in valid) / len(valid)
        up_count = sum(1 for s in valid if s["trend"]["chg_5d"] > 0)
        above_ma20 = sum(1 for s in valid if s["trend"]["above_ma20"])
        msg1.append(
            f"池內均漲 {avg_5d:+.1f}% | {up_count}/{len(valid)} 檔上漲 | "
            f"{above_ma20}/{len(valid)} 檔站上月線"
        )
    msg1.append("")

    if watchlist:
        msg1.append("📡 *類股強弱排名*")
        msg1.extend(_sector_summary(signals, watchlist))
        msg1.append("")

    msg1.append("📋 *策略規則*")
    msg1.append(
        "基本面(EPS>5,ROE>15) + 技術面(均線/布林/KD/MACD) + 3年回測\n"
        f"綜合 = 基本面30% + 技術30% + 回測40%\n"
        f"BUY≥65(三關全過) | WATCH≥50\n"
        f"停損{CONFIG['stop_loss']*100:.0f}% / 停利{CONFIG['target_return']*100:.0f}% / 持有{CONFIG['hold_days']}日"
    )
    messages.append("\n".join(msg1))

    # === 第二則：BUY 詳細 + WATCH ===
    msg2 = []
    if buys:
        msg2.extend([f"🟢 *BUY — 建議進場 ({len(buys)})*", ""])
        for s in buys:
            msg2.extend(_format_stock_detail(s))
            msg2.extend([f"💡 為何買: {_explain_why(s)}", ""])
    else:
        msg2.extend([
            "🟢 *BUY: 今日無符合全部條件的標的*",
            "（需基本面+技術面+回測三關全過）",
            "",
        ])

    if watches:
        top_watches = watches[:8]
        rest_watches = watches[8:]
        msg2.extend([f"🟡 *WATCH — 接近訊號 TOP {len(top_watches)}*", ""])
        for s in top_watches:
            msg2.extend(_format_stock_detail(s))
            msg2.extend([f"❓ 差在: {_explain_why(s)}", ""])
        if rest_watches:
            rest_line = ", ".join(
                f"{s['stock_id']}{s['name']}({s['signal_score']})" for s in rest_watches
            )
            msg2.extend([f"📎 *其他觀察 ({len(rest_watches)})*", rest_line, ""])
    messages.append("\n".join(msg2))

    # === 第三則：操作建議總結 ===
    msg3 = ["🧠 *今日操作建議*", ""]
    focus = (buys + watches)[:3]
    if focus:
        msg3.append("🔑 *最值得關注*")
        for s in focus:
            msg3.append(f"• *{s['stock_id']} {s['name']}* ({s['action']}, {s['signal_score']}分)")
            msg3.append(f"  {focus_highlight_reason(s)}")
            msg3.append(
                f"  明日開盤進場（參考 {s['entry_price']}）→ "
                f"損 {s['stop_loss_price']} / 標 {s['target_price']}"
            )
            msg3.append("")

    msg3.append("📌 *操作方向*")
    for line in advice_lines:
        msg3.append(f"• {line}")
    msg3.extend(["", "_以上為系統自動分析，僅供參考，投資決策請自行判斷_"])
    messages.append("\n".join(msg3))

    # === 第四則：量價深度解析 (V3.1) ===
    messages.append(_format_deep_analysis(signals, today))
    return messages


def _format_deep_analysis(signals: list[dict], today: str) -> str:
    """量價陣列深度解析（V3.1）。"""
    lines = [f"🔬 *量價深度解析* {today}", ""]
    buys, watches, _ = group_signals_by_action(signals)

    has_patterns = lambda s: bool(s.get("components", {}).get("volume_patterns"))
    has_danger = lambda s: "放量滯漲" in s.get("components", {}).get("volume_patterns", [])
    danger_stocks = [s for s in signals if has_danger(s)]

    if buys:
        lines.extend(["🟢 *BUY 深度解析*", ""])
        for s in buys:
            lines.extend(_format_volume_block(s))
            lines.append("")

    interesting_watches = [s for s in watches if has_patterns(s)]
    if interesting_watches:
        lines.extend([f"🟡 *WATCH 量價解讀 ({len(interesting_watches)})*", ""])
        for s in interesting_watches[:8]:
            lines.extend(_format_volume_block(s))
            lines.append("")

    if danger_stocks:
        lines.extend(["⚠️ *風險警示 — 放量滯漲*", ""])
        for s in danger_stocks:
            if s.get("action") in ("BUY", "WATCH") and has_patterns(s):
                continue
            lines.append(f"• *{s['stock_id']} {s['name']}* ({s.get('action', '—')})")
            c = s.get("components", {})
            details = c.get("volume_details", {})
            if "放量滯漲" in details:
                lines.append(f"  ↳ {details['放量滯漲']}")
            lines.extend([f"  {c.get('volume_verdict', '')}", ""])

    if not buys and not interesting_watches and not danger_stocks:
        lines.extend(["_今日無顯著量價訊號_", ""])

    lines.append("📖 *V3.1 量價字典速查*")
    for term, desc in VOLUME_GLOSSARY:
        lines.append(f"• {term} = {desc}")
    return "\n".join(lines)


def _format_volume_block(s: dict) -> list[str]:
    """格式化單檔股票的量價區塊。"""
    c = s.get("components", {})
    patterns = c.get("volume_patterns", [])
    details = c.get("volume_details", {})
    verdict = c.get("volume_verdict", "")

    lines = [f"• *{s['stock_id']} {s['name']}* ({s.get('action')}, {s['signal_score']}分)"]
    if patterns:
        lines.append(f"  量能陣列: {' + '.join(patterns)}")
        for p in patterns:
            if p in details:
                lines.append(f"  ↳ {details[p]}")
    else:
        lines.append("  量能陣列: 無特殊型態")
    if verdict:
        lines.append(f"  結論: {verdict}")
    return lines


def format_premarket(night: dict | None, signals: list[dict]) -> str:
    """夜盤盤前快報完整文字版（保留向後相容）。"""
    from .night_session import bias_guidance, tailwind_tag

    today = tw_now()
    wd = "一二三四五六日"[today.weekday()]
    lines = [f"🌙 *夜盤盤前快報* {today.strftime('%Y/%m/%d')} (週{wd})", ""]

    if night:
        lines.append(
            f"{night['emoji']} *台指期夜盤 {night['pct']:+.2f}% "
            f"({night['spread']:+.0f} 點)*"
        )
        lines.append(f"近月收 {night['close']:.0f} | 量 {night['volume']:,}")
        if night["date"] != today.strftime("%Y-%m-%d"):
            lines.append(f"_（資料時間：{night['date']} 夜盤）_")
        lines.append(f"📈 開盤方向預判：*{night['label']}* → {night['direction']}")
    else:
        lines.append("⚠️ 夜盤資料暫時取不到，今日盤前以個股訊號為主")
    lines.append("")

    bias = night["bias"] if night else "flat"
    tag = tailwind_tag(bias)
    latest_day, buys, watches = extract_latest_actionable_batch(signals)
    if latest_day or buys or watches:
        lines.append(f"📋 *昨日訊號 × 夜盤對照* ({latest_day})")
        for s in (buys + watches)[:12]:
            act = str(s["action"]).upper()
            dot = "🟢" if act == "BUY" else "🟡"
            lines.append(
                f"{dot} {act} {s.get('stock_id', '')} {s.get('name', '')} "
                f"{s.get('signal_score', '')}分 · {tag}"
            )
        lines.append(f"↳ _{bias_guidance(bias)}_")
    else:
        lines.append("📋 昨日無 BUY/WATCH 訊號（或尚未跑過選股）")
    lines.extend(["", "💡 _夜盤僅領先參考，開盤後仍以實際量價為準_"])
    return "\n".join(lines)


def _format_premarket_holdings_lines(holdings: list[dict], bias: str) -> list[str]:
    if not holdings:
        return []
    if bias == "bear":
        lines = [f"💼 持股提醒（共 {len(holdings)} 檔｜夜盤偏弱留意開盤跳空）"]
        for h in holdings[:3]:
            sid = h.get("stock_id", "")
            name = f" {h['name']}" if h.get("name") else ""
            close = h.get("close")
            stop = h.get("stop_loss_price")
            ret = h.get("ret_pct")
            ret_txt = f" {ret:+.1f}%" if ret is not None else ""
            if close and stop and float(close) > 0:
                gap_pct = (float(stop) / float(close) - 1) * 100
                lines.append(f"⚠️ {sid}{name}{ret_txt}｜停損 {_fmt_num(stop)}（距 {gap_pct:+.1f}%）")
            else:
                lines.append(f"⚠️ {sid}{name}{ret_txt}")
        return lines

    sell_n = sum(1 for h in holdings if h.get("action") == "SELL")
    warn_n = sum(1 for h in holdings if h.get("action") == "WARN")
    if sell_n or warn_n:
        return [f"💼 持股監控（{len(holdings)} 檔｜出場 {sell_n}・警示 {warn_n}，留意開盤量價）"]
    return [f"💼 持股監控：持有 {len(holdings)} 檔（目前皆續抱）"]


def format_premarket_summary(
    night: dict | None,
    signals: list[dict],
    report_url: str | None = None,
    report_dt: datetime | None = None,
    holdings: list[dict] | None = None,
) -> str:
    """產生單則精簡版 08:00 夜盤盤前快報（附完整 HTML 報告連結）。"""
    from .night_session import tailwind_tag

    today = report_dt or tw_now()
    wd = "一二三四五六日"[today.weekday()]
    lines = [f"🌙 *盤前快報* {today.strftime('%Y/%m/%d')} (週{wd})"]

    if night:
        th_hint = ""
        if str(night.get("threshold_mode", "")).startswith("動態"):
            th_hint = f"｜門檻 ±{night['small_threshold']:g}%/±{night['big_threshold']:g}%"
        lines.append(
            f"{night['emoji']} 台指期夜盤 *{night['pct']:+.2f}%*"
            f"（{night['spread']:+.0f} 點・{night['label']}{th_hint}）"
        )
        lines.append(f"預判：{night['direction']}")
        if night.get("date") != today.strftime("%Y-%m-%d"):
            lines.append(f"_（資料：{night['date']} 夜盤）_")
    else:
        lines.append("⚠️ 夜盤資料暫時取不到，請留意開盤量價")

    bias = night["bias"] if night else "flat"
    hold_lines = _format_premarket_holdings_lines(holdings or [], bias)
    if hold_lines:
        lines.append("")
        lines.extend(hold_lines)

    tag = tailwind_tag(bias).replace("夜盤", "")
    latest_day, buys, watches = extract_latest_actionable_batch(signals)
    lines.append("")
    if latest_day or buys or watches:
        lines.append(f"📋 昨日訊號：BUY {len(buys)}・WATCH {len(watches)}（{latest_day}）")
        preview = buys + watches[:3] if buys else watches[:3]
        for s in preview:
            act = str(s["action"]).upper()
            dot = "🟢" if act == "BUY" else ("⏸" if "自動降為 WATCH" in str(s.get("risk_notes", "")) else "🟡")
            lines.append(
                f"{dot} {s.get('stock_id', '')} {s.get('name', '')} "
                f"({s.get('signal_score', '')}分) · {tag}"
            )
            ep = s.get("entry_price")
            sl = s.get("stop_loss_price")
            if ep not in (None, "") or sl not in (None, ""):
                lines.append(f"   參考 {_fmt_num(ep)} / 損 {_fmt_num(sl)}")
        if buys and bias == "bear":
            lines.append("↳ 夜盤偏弱，昨日 BUY 建議等開盤 15 分鐘止穩再決定")
    else:
        lines.append("📋 昨日無 BUY/WATCH 訊號")

    if report_url:
        lines.append("")
        lines.append("📄 詳細盤前報告（開盤劇本／完整清單）：")
        lines.append(report_url)

    return "\n".join(lines)


def format_message(signals: list[dict]) -> str:
    """向後相容。"""
    return format_messages(signals)[0]

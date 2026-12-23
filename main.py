"""
V3.2 每日選股訊號系統

新增：
- 回測以「訊號日隔天開盤價」為進場（符合真實可執行）
- 大盤濾鏡：加權指數跌破月線時，BUY 自動降為 WATCH
- 夜盤情緒濾鏡：昨晚台指期夜盤大跌時，BUY 進一步降為 WATCH（風控）
- 成績單：自動追蹤每個 BUY 在 T+1/T+5/T+10/T+20 的實際表現

執行: uv run python main.py
"""

import sys
import time

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from stock_strategies.sheet import (
    read_watchlist,
    read_holdings,
    append_signals,
    read_performance,
    write_performance,
    read_night_validation,
    upsert_night_validation,
)
from stock_strategies.datasources import get_index_history
from stock_strategies.evaluate import evaluate
from stock_strategies.loader import list_strategies
from stock_strategies.holdings import evaluate_holdings, holdings_summary
from stock_strategies.ml_confidence import score_signals_daily
from stock_strategies.night_validation import (
    build_night_validation_records,
    summarize_night_validation,
)
from stock_strategies.notify import (
    format_daily_summary,
    has_line_config,
    has_telegram_config,
    send_notifications,
)
from stock_strategies.presentation import tw_now, validate_runtime_env
from stock_strategies.report import render_daily_report_html, upload_daily_report
from stock_strategies.market import get_market_state, apply_market_filter
from stock_strategies.night_session import (
    fetch_futures,
    get_night_session,
    apply_night_filter,
    night_filter_note,
)
from stock_strategies.performance import update_performance, summary as perf_summary


def main():
    validate_runtime_env(has_line_config() or has_telegram_config())

    # 1. 讀取 watchlist
    print(f"[{tw_now()}] 讀取 watchlist...")
    watchlist = read_watchlist()
    print(f"  → {len(watchlist)} 檔啟用中")

    # 2. 取得大盤狀態（濾鏡）
    print("取得大盤狀態...")
    market = get_market_state()
    print(f"  → {market['note']}")

    # 2b. 取得昨晚夜盤（情緒風控濾鏡）
    print("取得昨晚夜盤...")
    night = get_night_session()
    night_note = night_filter_note(night)
    print(f"  → {night_note}")

    # 2c. 載入策略庫（供觀察清單逐檔指定採用策略，並預先計算所有需要的均線大盤濾鏡）
    valid_strategies = [s for s in list_strategies() if "error" not in s and "params" in s]
    strat_by_id = {s["id"]: s for s in valid_strategies}
    strat_by_name = {s["name"]: s for s in valid_strategies}
    default_strategy = strat_by_id.get("default")
    print(f"已載入 {len(valid_strategies)} 組策略")

    strategy_by_stock_id: dict[str, dict | None] = {}
    required_ma_periods: set[int] = {20}
    for row in watchlist:
        sid = str(row["stock_id"])
        raw_strategy = str(row.get("strategy", "") or "").strip()
        selected = (
            strat_by_name.get(raw_strategy)
            or strat_by_id.get(raw_strategy)
            or default_strategy
        )
        if raw_strategy and selected is default_strategy and raw_strategy not in ("default", (default_strategy or {}).get("name")):
            print(f"  ⚠️ {sid} 找不到策略「{raw_strategy}」，改用預設策略", file=sys.stderr)
        strategy_by_stock_id[sid] = selected
        if selected and selected.get("params", {}).get("market_filter_enabled", True):
            required_ma_periods.add(int(selected["params"].get("market_filter_ma_period") or 20))

    market_states: dict[int, dict] = {20: market}
    extra_market_notes: list[str] = []
    for period in sorted(required_ma_periods):
        if period == 20:
            continue
        state = get_market_state(ma_period=period)
        market_states[period] = state
        extra_market_notes.append(state["note"])
        print(f"  → [策略濾鏡 {period} 日線] {state['note']}")

    # 3. 個股評分
    results = []
    for i, row in enumerate(watchlist, 1):
        sid = str(row["stock_id"])
        name = row.get("name", "")
        selected_strategy = strategy_by_stock_id.get(sid)
        strat_label = (selected_strategy or {}).get("name", "預設策略")
        print(f"[{i}/{len(watchlist)}] {sid} {name} [{strat_label}]")
        r = evaluate(sid, name, strategy=selected_strategy)
        if r:
            results.append(r)
        time.sleep(0.6)

    # 4. 套用大盤濾鏡（依各策略自己的 market_filter_enabled 與 market_filter_ma_period）
    downgraded = apply_market_filter(results, market, market_states=market_states)
    if downgraded:
        print(f"⚠️ 大盤濾鏡觸發，{downgraded} 檔 BUY 已自動降為 WATCH")

    # 4b. 套用夜盤情緒濾鏡：昨晚夜盤大跌時 BUY 進一步降為 WATCH
    night_downgraded = apply_night_filter(results, night)
    if night_downgraded:
        print(f"🌙 昨晚夜盤大跌，{night_downgraded} 檔 BUY 已自動降為 WATCH")

    order = {"BUY": 0, "WATCH": 1, "SKIP": 2, "ERROR": 3}
    results.sort(key=lambda x: (order.get(x.get("action"), 4), -x.get("signal_score", 0)))

    buy_count = sum(1 for r in results if r["action"] == "BUY")
    watch_count = sum(1 for r in results if r["action"] == "WATCH")
    print(f"\n{buy_count} BUY, {watch_count} WATCH")

    # 5. 寫回 Signals 分頁
    print("寫回 Google Sheet (Signals)...")
    append_signals(results)

    # 6. 更新 Performance 成績單（追蹤舊 BUY + 附上今日新 BUY）
    print("更新 Performance 成績單...")
    try:
        existing_perf = read_performance()
        updated_perf = update_performance(existing_perf, results)
        write_performance(updated_perf)
        stats = perf_summary(updated_perf)
        if stats["count"] > 0:
            print(
                f"  → 已完成追蹤 {stats['count']} 筆 | "
                f"T+20 勝率 {stats['winrate_t20']}% | "
                f"平均報酬 {stats['avg_t20']}% | "
                f"觸及停利 {stats['hit_target']} 次 / 停損 {stats['hit_stop']} 次"
            )
        else:
            print("  → 尚未有完成追蹤的訊號（需累積 20 交易日）")
    except Exception as e:
        print(f"⚠️ Performance 追蹤失敗: {e}", file=sys.stderr)
        stats = None

    # 6b. 檢查 Holdings 真實持股出場條件（分頁不存在時自動建立表頭）
    print("檢查 Holdings 持股監控...")
    holding_results = []
    try:
        open_holdings = read_holdings()
        if open_holdings:
            holding_results = evaluate_holdings(
                open_holdings,
                strategy_by_stock_id=strategy_by_stock_id,
            )
            h_stats = holdings_summary(holding_results)
            print(
                f"  → 持有 {h_stats['total']} 檔 | "
                f"出場 {h_stats['sell']} | 警示 {h_stats['warn']} | 續抱 {h_stats['hold']}"
            )
        else:
            print("  → 目前無持有中部位")
    except Exception as e:
        print(f"⚠️ Holdings 檢查失敗: {e}", file=sys.stderr)

    # 6c. 自動追加更新『盤前驗證』分頁（夜盤預判 vs 今日加權開／收盤）
    print("更新盤前驗證統計...")
    night_stats = None
    latest_nv = None
    try:
        night_df = fetch_futures(days=420)
        taiex_df = get_index_history("TAIEX")
        built = build_night_validation_records(night_df, taiex_df)
        if built:
            latest_nv = built[-1]
            all_nv = upsert_night_validation(latest_nv)
            night_stats = summarize_night_validation(all_nv)
            print(
                f"  → {latest_nv['date']} 夜盤 {latest_nv['night_pct']:+.2f}% "
                f"({latest_nv['predicted_label']}) | 開盤 {latest_nv['actual_open_gap_pct']:+.2f}%({latest_nv['open_hit']}) | "
                f"累積 {night_stats['count']} 日 開盤命中率 {night_stats['open_hit_rate']}%"
            )
        else:
            all_nv = read_night_validation()
            if all_nv:
                night_stats = summarize_night_validation(all_nv)
            print("  → 今日尚無可對齊的夜盤驗證資料")
    except Exception as e:
        print(f"⚠️ 盤前驗證更新失敗: {e}", file=sys.stderr)

    # 6d. 每日自動重訓與推論：階段二訊號信心機率（重用 parquet 快取，失敗安全降級）
    print("執行訊號信心機率模型（Purged Walk-Forward）...")
    ml_summary = None
    try:
        ml_summary = score_signals_daily(results, strategy_by_stock_id=strategy_by_stock_id)
        print(
            f"  → 狀態 {ml_summary['status']} | 歷史事件 {ml_summary['total_events']} 筆 | "
            f"OOS {ml_summary['oos_samples']} 筆 | AUC {ml_summary['auc']} | "
            f"{ml_summary['reason']}"
        )
    except Exception as e:
        print(f"⚠️ 信心機率模型執行失敗（不影響選股結果）: {e}", file=sys.stderr)

    # 7. 產生完整 HTML 報告並上傳取得連結（失敗或未設定時略過連結，不影響推播）
    now = tw_now()
    market_for_report = dict(market)
    if extra_market_notes:
        market_for_report["extra_notes"] = extra_market_notes
    report_html = render_daily_report_html(
        results,
        watchlist=watchlist,
        market=market_for_report,
        night_note=night_note,
        perf_stats=stats,
        report_date=now.strftime("%Y/%m/%d"),
        holdings=holding_results,
        night_stats=night_stats,
        ml_summary=ml_summary,
    )
    report_url = upload_daily_report(report_html, date_str=now.strftime("%Y-%m-%d"))
    if report_url:
        print(f"  → 完整報告已上傳: {report_url}")

    # 8. 發送單則精簡推播（LINE / Telegram）
    print("發送推播通知...")
    summary_msg = format_daily_summary(
        results,
        market=market_for_report,
        night_note=night_note,
        report_url=report_url,
        report_date=now.strftime("%Y/%m/%d"),
        holdings=holding_results,
        latest_night_val=latest_nv,
        night_stats=night_stats,
        ml_summary=ml_summary,
    )
    send_notifications([summary_msg])

    print("✅ 完成")


if __name__ == "__main__":
    main()

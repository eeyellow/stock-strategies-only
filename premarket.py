"""夜盤盤前快報

早上排程（台灣 08:00，夜盤 05:00 收完、開盤 09:00 前）讀昨晚台指期夜盤
+ 昨日選股訊號，推播今日開盤方向預判與個股順風/逆風對照。

執行: uv run python premarket.py
"""

import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from stock_strategies.night_session import get_night_session
from stock_strategies.holdings import evaluate_holdings
from stock_strategies.sheet import read_holdings, read_latest_signals
from stock_strategies.notify import (
    format_premarket_summary,
    has_line_config,
    has_telegram_config,
    send_notifications,
)
from stock_strategies.presentation import tw_now, validate_runtime_env
from stock_strategies.report import (
    render_premarket_report_html,
    upload_daily_report,
)


def main():
    validate_runtime_env(has_line_config() or has_telegram_config())

    # 1. 取得台指期夜盤
    now_tw = tw_now()
    print(f"[{now_tw}] 取得台指期夜盤...")
    night = get_night_session()
    if night:
        print(f"  → {night['date']} 夜盤 {night['pct']:+.2f}% ({night['label']})")
    else:
        print("  → 夜盤資料暫時取不到")

    # 2. 讀昨日訊號（沿用 14:30 排程寫進 Signals 分頁的結果）
    #    讀 300 筆以涵蓋多日（單日掃描可能就數十筆 SKIP），
    #    format_premarket 會自動挑「最近一批有 BUY/WATCH」的日期。
    print("讀取昨日訊號...")
    try:
        signals = read_latest_signals(limit=300)
    except Exception as e:
        print(f"⚠️ 讀取訊號失敗: {e}", file=sys.stderr)
        signals = []
    print(f"  → {len(signals)} 筆")

    # 2b. 讀取持有中部位（夜盤逆風時於盤前提醒停損距離，失敗不阻斷推播）
    holding_results = []
    try:
        open_holdings = read_holdings()
        if open_holdings:
            holding_results = evaluate_holdings(open_holdings)
            print(f"  → 持股監控 {len(holding_results)} 檔")
    except Exception as e:
        print(f"⚠️ 盤前持股讀取失敗: {e}", file=sys.stderr)

    # 3. 產生完整 HTML 報告並上傳取得連結（失敗或未設定時略過連結，不影響推播）
    report_html = render_premarket_report_html(night, signals, report_dt=now_tw)
    report_url = upload_daily_report(
        report_html,
        date_str=now_tw.strftime("%Y-%m-%d"),
        report_type="premarket",
    )
    if report_url:
        print(f"  → 完整盤前報告已上傳: {report_url}")

    # 4. 發送精簡盤前快報（LINE / Telegram）
    print("發送盤前快報...")
    summary = format_premarket_summary(
        night,
        signals,
        report_url=report_url,
        report_dt=now_tw,
        holdings=holding_results,
    )
    send_notifications([summary])
    print("✅ 完成")


if __name__ == "__main__":
    main()

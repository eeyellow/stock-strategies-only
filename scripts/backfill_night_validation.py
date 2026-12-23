"""回補近 2 年（預設 ~760 曆日）台指期夜盤 vs 加權指數開／收盤至『盤前驗證』分頁。

執行方式：
  uv run python scripts/backfill_night_validation.py
  # 可透過 BACKFILL_DAYS 調整回補曆日（預設 1100，確保前 250 日暖機後仍有完整近 2 年動態門檻資料）
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stock_strategies.datasources import get_index_history
from stock_strategies.night_session import fetch_futures
from stock_strategies.night_validation import (
    build_night_validation_records,
    check_date_alignment_correlation,
    summarize_night_validation,
)
from stock_strategies.sheet import write_night_validation


def backfill(days: int = 1100, keep_recent_days: int = 735) -> None:
    if not os.environ.get("FINMIND_TOKEN"):
        print("❌ 缺少環境變數 FINMIND_TOKEN", file=sys.stderr)
        sys.exit(1)

    start_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    cutoff_date = (datetime.now() - timedelta(days=keep_recent_days)).strftime("%Y-%m-%d")
    print(f"抓取台指期夜盤（近 {days} 曆日，起算 {start_date}）...")
    night_df = fetch_futures(days=days)
    print(f"  → TaiwanFuturesDaily 原始筆數：{len(night_df)}")

    print("抓取加權指數 TAIEX 歷史日 K...")
    taiex_df = get_index_history("TAIEX", start=start_date)
    print(f"  → TAIEX 筆數：{len(taiex_df)}")

    align = check_date_alignment_correlation(night_df, taiex_df)
    print(
        f"日期對齊相關係數驗證：lag=0 (同日) = {align['lag_0_corr']} | "
        f"lag=+1 (次日) = {align['lag_1_corr']}"
    )

    all_records = build_night_validation_records(night_df, taiex_df)
    # 僅保留近 2 年（前面多抓的 1 年用來暖機計算動態波動門檻，無冷啟動偏差）
    records = [r for r in all_records if r["date"] >= cutoff_date]
    print(f"對齊完成：全部 {len(all_records)} 筆，保留近 2 年（≥ {cutoff_date}）共 {len(records)} 筆")
    if not records:
        raise RuntimeError("回補結果為空，請檢查 FinMind API 回應或日期對齊")

    print("抽樣檢查（最新 3 筆）：")
    for r in records[-3:]:
        print(
            f"  {r['date']} | 夜盤 {r['night_pct']:+.2f}% ({r['predicted_label']}, "
            f"門檻±{r['small_threshold']}/±{r['big_threshold']}) | "
            f"開盤跳空 {r['actual_open_gap_pct']:+.2f}%({r['open_hit']}) | "
            f"收盤 {r['actual_close_ret_pct']:+.2f}%({r['close_hit']}) | {r['pattern']}"
        )

    print("寫入 Google Sheet『盤前驗證』分頁...")
    write_night_validation(records)

    stats = summarize_night_validation(records)
    print("\n📊 近 2 年盤前驗證統計摘要：")
    print(
        f"  總樣本 {stats['count']} 日 | 開盤命中率 {stats['open_hit_rate']}% | "
        f"收盤命中率 {stats['close_hit_rate']}% | 夜盤↔開盤相關係數 {stats['corr_open']}"
    )
    th = stats["latest_thresholds"]
    print(f"  最新動態門檻 ({th['mode']})：小 ±{th['small']}% / 大 ±{th['big']}%")
    print("  五級區間明細：")
    for b in stats["by_label"]:
        fade_str = f" | {b['fade_label']} {b['fade_rate']}%" if b["fade_label"] else ""
        print(
            f"    {b['label']} ({b['count']:3d}日) | 均開盤跳空 {b['avg_open_gap_pct']:+.2f}% | "
            f"開盤命中 {b['open_hit_rate']:5.1f}% | 收盤命中 {b['close_hit_rate']:5.1f}%{fade_str}"
        )
    print("\n✅ 回補完成！")


if __name__ == "__main__":
    raw_days = os.environ.get("BACKFILL_DAYS", "1100").strip()
    backfill(days=int(raw_days) if raw_days.isdigit() else 1100)

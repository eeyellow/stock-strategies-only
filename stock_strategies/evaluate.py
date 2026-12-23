import os
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from .config import CONFIG
from .data import get_fundamental, get_price_history
from .datasources import (
    get_institutional,
    get_margin,
    get_month_revenue,
    get_shareholding,
    get_valuation,
)
from .indicators import add_indicators, tech_score_at
from .backtest import backtest
from .volume import detect_patterns, verdict as volume_verdict
from .loader import merge_params
from .night_validation import compute_stock_volatility_thresholds


def _fetch_supplementary_metrics(
    stock_id: str,
    as_of: str | None = None,
    *,
    is_etf_flag: bool = False,
) -> dict:
    """抓取補充用基本面／估值／籌碼快照（point-in-time，不影響 V3.2 規則評分公式）。

    未設定 FINMIND_TOKEN（如離線單元測試）或 API 異常時安全回傳空 dict。
    - 非 ETF：PE / PB / 殖利率、月營收 YoY（以 avail_date <= as_of 過濾）
    - 全體個股與 ETF：近 5 日三大法人買賣超、券資比、外資持股比例
    """
    if not os.environ.get("FINMIND_TOKEN"):
        return {}
    metrics: dict = {}
    ref_dt = pd.to_datetime(as_of) if as_of else datetime.now()

    if not is_etf_flag:
        try:
            val_start = (ref_dt - timedelta(days=90)).strftime("%Y-%m-%d")
            val_df = get_valuation(stock_id, val_start, as_of=as_of)
            if not val_df.empty:
                last = val_df.iloc[-1]
                if pd.notna(last.get("per")):
                    metrics["pe"] = round(float(last["per"]), 2)
                if pd.notna(last.get("pbr")):
                    metrics["pb"] = round(float(last["pbr"]), 2)
                if pd.notna(last.get("dividend_yield")):
                    metrics["dividend_yield"] = round(float(last["dividend_yield"]), 2)
        except Exception:
            pass

        try:
            rev_start = (ref_dt - timedelta(days=540)).strftime("%Y-%m-%d")
            rev_df = get_month_revenue(stock_id, rev_start, as_of=as_of)
            if not rev_df.empty:
                last = rev_df.iloc[-1]
                if pd.notna(last.get("yoy")):
                    metrics["revenue_yoy"] = round(float(last["yoy"]) * 100, 1)
                    metrics["revenue_period"] = (
                        f"{int(last['revenue_year'])}/{int(last['revenue_month']):02d}"
                    )
        except Exception:
            pass

    try:
        inst_start = (ref_dt - timedelta(days=30)).strftime("%Y-%m-%d")
        inst_df = get_institutional(stock_id, inst_start, as_of=as_of)
        if not inst_df.empty:
            tail5 = inst_df.tail(5)
            metrics["inst_5d_net"] = int(round(float(pd.to_numeric(tail5["total_net"], errors="coerce").fillna(0).sum())))
            metrics["foreign_5d_net"] = int(round(float(pd.to_numeric(tail5["foreign_net"], errors="coerce").fillna(0).sum())))
            metrics["trust_5d_net"] = int(round(float(pd.to_numeric(tail5["trust_net"], errors="coerce").fillna(0).sum())))
    except Exception:
        pass

    try:
        m_start = (ref_dt - timedelta(days=30)).strftime("%Y-%m-%d")
        m_df = get_margin(stock_id, m_start, as_of=as_of)
        if not m_df.empty:
            ratio = m_df.iloc[-1].get("short_margin_ratio")
            if pd.notna(ratio):
                metrics["short_margin_ratio"] = round(float(ratio) * 100, 2)
    except Exception:
        pass

    try:
        sh_start = (ref_dt - timedelta(days=60)).strftime("%Y-%m-%d")
        sh_df = get_shareholding(stock_id, sh_start, as_of=as_of)
        if not sh_df.empty:
            fr = sh_df.iloc[-1].get("foreign_ratio")
            if pd.notna(fr):
                metrics["foreign_ratio"] = round(float(fr), 2)
    except Exception:
        pass

    return metrics


def is_etf(stock_id: str) -> bool:
    """台股 ETF 代號慣例以 00 開頭（如 0050、00878、00981A、00988A、00631L）。"""
    sid = str(stock_id).strip().upper()
    return sid.startswith("00") and len(sid) >= 4


def evaluate(stock_id: str, name: str, strategy: dict | None = None) -> Optional[dict]:
    """評估一檔股票。strategy 為策略 dict（含 params），不給就用預設值。"""
    params = merge_params(strategy)
    etf = is_etf(stock_id)

    result = {
        "stock_id": stock_id,
        "name": name,
        "date": datetime.now().strftime("%Y-%m-%d"),
        "strategy_id": (strategy or {}).get("id", "default"),
        "strategy_name": (strategy or {}).get("name", "預設策略"),
        "stop_loss_pct": round(params["stop_loss"] * 100, 1),
        "target_pct": round(params["target_return"] * 100, 1),
        "hold_days": int(params["hold_days"]),
        "market_filter_enabled": bool(params.get("market_filter_enabled", True)),
        "market_filter_ma_period": int(params.get("market_filter_ma_period", 20)),
        "strategy_params": {
            "eps_threshold": params["eps_threshold"],
            "roe_threshold": params["roe_threshold"],
            "backtest_years": int(params["backtest_years"]),
            "hold_days": int(params["hold_days"]),
            "stop_loss_pct": round(params["stop_loss"] * 100, 1),
            "target_pct": round(params["target_return"] * 100, 1),
            "min_total_score_for_buy": params["min_total_score_for_buy"],
            "weight_fundamental": params["weight_fundamental"],
            "weight_technical": params["weight_technical"],
            "weight_backtest": params["weight_backtest"],
            "market_filter_enabled": bool(params.get("market_filter_enabled", True)),
            "market_filter_ma_period": int(params.get("market_filter_ma_period", 20)),
        },
        "risk_notes": [],
    }

    try:
        if etf:
            eps_vals: list[float] = []
            roe_vals: list[float] = []
            fund_pass: Optional[bool] = None
        else:
            fund = get_fundamental(stock_id)
            eps_vals = list(fund["eps"].values())
            roe_vals = list(fund["roe"].values())
            fund_pass = (
                len(eps_vals) >= 2
                and len(roe_vals) >= 2
                and min(eps_vals) > params["eps_threshold"]
                and min(roe_vals) > params["roe_threshold"]
            )

        px = get_price_history(stock_id, params["backtest_years"])
        if len(px) < 100:
            result["action"] = "SKIP"
            result["risk_notes"].append("價格資料不足")
            return result

        px = add_indicators(px)
        latest = px.iloc[-1]
        ts = tech_score_at(latest, params)
        bt = backtest(px, params)

        if params["use_volume_patterns"]:
            vp = detect_patterns(px)
        else:
            vp = {"patterns": [], "bonus": 0, "details": {}}

        fund_score = 100 if fund_pass else 40
        tech_score = max(0, min(100, ts["score"] + vp["bonus"]))
        winrate = bt.get("winrate")
        bt_score = (winrate if winrate is not None else 0.5) * 100

        if etf:
            wf = 0.0
            wt = params["weight_technical"]
            wb = params["weight_backtest"]
            wsum = wt + wb
            if wsum > 0:
                wt, wb = wt / wsum, wb / wsum
            else:
                wt, wb = 0.5, 0.5
        else:
            wf = params["weight_fundamental"]
            wt = params["weight_technical"]
            wb = params["weight_backtest"]
            wsum = wf + wt + wb
            if wsum > 0:
                wf, wt, wb = wf / wsum, wt / wsum, wb / wsum

        signal_score = round(wf * fund_score + wt * tech_score + wb * bt_score, 1)

        fund_gate = etf or (not params["fundamental_pass_required"]) or bool(fund_pass)
        if (
            signal_score >= params["min_total_score_for_buy"]
            and fund_gate
            and tech_score >= params["min_tech_score_for_buy"]
        ):
            action = "BUY"
        elif signal_score >= 50:
            action = "WATCH"
        else:
            action = "SKIP"

        entry = float(latest["close"])
        stop_price = round(entry * (1 - params["stop_loss"]), 2)
        target_price = round(entry * (1 + params["target_return"]), 2)
        rr = round(params["target_return"] / params["stop_loss"], 2)
        position_pct = min(2.0 / (params["stop_loss"] * 100) * 100, 20.0)
        entry_rule = (
            f"明日以開盤價進場，停損 -{params['stop_loss']*100:.0f}% / "
            f"停利 +{params['target_return']*100:.0f}%（下方參考價為今日收盤）"
        )

        if bt.get("samples", 0) < 8:
            result["risk_notes"].append(f"回測樣本僅 {bt.get('samples', 0)} 次，統計弱")
        if not etf and not fund_pass:
            result["risk_notes"].append("基本面未過門檻")
        if winrate is not None and winrate < 0.5:
            result["risk_notes"].append(f"歷史勝率 {winrate*100:.0f}% 低於五成")
        if pd.notna(latest.get("bb_upper")) and latest["close"] > latest["bb_upper"]:
            result["risk_notes"].append("已突破布林上軌，追高風險")
        if "放量滯漲" in vp["patterns"]:
            result["risk_notes"].append("偵測到放量滯漲，高檔爆量疑似出貨")

        chg_5d = (latest["close"] / px.iloc[-6]["close"] - 1) * 100 if len(px) >= 6 else 0
        chg_20d = (latest["close"] / px.iloc[-21]["close"] - 1) * 100 if len(px) >= 21 else 0
        vol_5 = px["volume"].iloc[-5:].mean()
        vol_20 = px["volume"].iloc[-20:].mean()
        vol_ratio = vol_5 / vol_20 if vol_20 > 0 else 1
        high_252 = px["high"].iloc[-252:].max() if len(px) >= 252 else px["high"].max()
        low_252 = px["low"].iloc[-252:].min() if len(px) >= 252 else px["low"].min()
        pct_from_high = (latest["close"] / high_252 - 1) * 100
        above_ma20 = latest["close"] > latest["ma20"] if pd.notna(latest["ma20"]) else False
        above_ma60 = latest["close"] > latest["ma60"] if pd.notna(latest["ma60"]) else False

        as_of_str = result["date"]
        supplementary = _fetch_supplementary_metrics(stock_id, as_of=as_of_str, is_etf_flag=etf)
        volatility = compute_stock_volatility_thresholds(px)
        data_quality = {
            "price_rows": int(len(px)),
            "has_fundamental": True if etf else bool(len(eps_vals) >= 2 and len(roe_vals) >= 2),
            "has_valuation": supplementary.get("pe") is not None or supplementary.get("pb") is not None,
            "has_revenue": supplementary.get("revenue_yoy") is not None,
            "has_inst": supplementary.get("inst_5d_net") is not None,
            "has_margin": supplementary.get("short_margin_ratio") is not None,
            "has_shareholding": supplementary.get("foreign_ratio") is not None,
        }

        result.update({
            "action": action,
            "signal_score": signal_score,
            "components": {
                "is_etf": etf,
                "fundamental_pass": fund_pass,
                "eps_min": min(eps_vals) if eps_vals else None,
                "roe_min": min(roe_vals) if roe_vals else None,
                **supplementary,
                "volatility": volatility,
                "data_quality": data_quality,
                "tech_score": tech_score,
                "tech_signals": ts["signals"],
                "backtest_winrate": winrate,
                "backtest_samples": bt.get("samples", 0),
                "volume_patterns": vp["patterns"],
                "volume_details": vp["details"],
                "volume_bonus": vp["bonus"],
                "volume_verdict": volume_verdict(vp["patterns"]),
            },
            "trend": {
                "chg_5d": round(chg_5d, 2),
                "chg_20d": round(chg_20d, 2),
                "vol_ratio": round(vol_ratio, 2),
                "pct_from_high": round(pct_from_high, 1),
                "above_ma20": bool(above_ma20),
                "above_ma60": bool(above_ma60),
            },
            "entry_price": entry,
            "stop_loss_price": stop_price,
            "target_price": target_price,
            "risk_reward_ratio": rr,
            "position_size_pct": round(position_pct, 1),
            "entry_rule": entry_rule,
        })
        return result

    except Exception as e:
        result["action"] = "ERROR"
        result["risk_notes"].append(f"錯誤: {str(e)[:80]}")
        return result

"""V4 metrics: per-config aggregates, impulse attribution, exit shares,
MAE/MFE, cost sensitivity inputs. Evaluation-only use of future data is
isolated in impulse attribution functions (never used for decisions).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from common import msk, IMPULSE_PCT, IMPULSE_WINDOW_MIN

EXIT_STOPS = ("INITIAL_BST_SL", "BREAKEVEN_STOP", "TRAILING_STOP")
BE_ACTIVATION_PCT = 0.005  # fixed V3 config


def _iso(dt_s: str) -> datetime:
    dt = datetime.fromisoformat(dt_s)
    if dt.tzinfo is None:
        from datetime import timezone, timedelta as _td
        dt = dt.replace(tzinfo=timezone(_td(hours=3)))  # MSK naive -> aware
    return dt


def trade_rows_for_csv(trades: List[Dict]) -> List[Dict]:
    rows = []
    for t in trades:
        rows.append({
            "sample": t.get("sample"), "day": t["day"],
            "config_id": t["config_id"], "family": t["family"],
            "indicator_mode": t.get("indicator_mode"),
            "signal_time": t["signal_time"], "entry_time": t["entry_time"],
            "entry_price": round(t["entry_price"], 5),
            "initial_stop": round(t["initial_stop_bst"], 5),
            "exit_time": t.get("exit_time"), "exit_price": t.get("exit_price"),
            "exit_reason": t.get("exit_reason"),
            "net_pnl_per_share": t.get("net_pnl_per_share"),
            "mae_pct": t.get("mae_pct"), "mfe_pct": t.get("mfe_pct"),
            "risk_pct": round(t["risk_pct"], 4) if t.get("risk_pct") is not None else None,
            "trigger": (t.get("entry_context") or {}).get("trigger"),
            "mst_dir": (t.get("entry_context") or {}).get("mst_dir"),
            "bst_dir": (t.get("entry_context") or {}).get("bst_dir"),
            "macd_bull": _bull(t),
            "rsi": (t.get("entry_context") or {}).get("rsi"),
            "adx": (t.get("entry_context") or {}).get("adx"),
            "vwap_dist_pct": (t.get("entry_context") or {}).get("vwap_dist_pct"),
            "closed_candle_idx": (t.get("entry_context") or {}).get("closed_candle_idx"),
        })
    return rows


def _bull(t):
    ec = t.get("entry_context") or {}
    line, sig = ec.get("macd_line"), ec.get("macd_signal")
    if line is None or sig is None:
        return None
    return int(line > sig)


def config_metrics(config_id: str, family: str, mode: str, sample: str,
                   trades: List[Dict]) -> Dict:
    closed = [t for t in trades if t.get("exit_price") is not None]
    wins = [t for t in closed if t["net_pnl_per_share"] > 0]
    losses = [t for t in closed if t["net_pnl_per_share"] <= 0]
    gross_win = sum(t["net_pnl_per_share"] for t in wins)
    gross_loss = sum(-t["net_pnl_per_share"] for t in losses)
    net = gross_win - gross_loss
    commission = sum(t["entry_commission"] for t in closed) + \
        sum(t.get("exit_commission") or 0 for t in closed)
    # slippage = sum over fills of |fill - tick_price| (entry + exit)
    slip = 0.0
    for t in closed:
        if t.get("exit_price") and t.get("entry_price"):
            slip += abs(t["entry_price"] - t["entry_tick_price"])
            # exit slippage: reference price not stored per trade; approximate
            # with exit fill vs pre-slippage price implied by reason-free data
            # -> recomputed exactly in daily/validity layers when needed
    # drawdown on cumulative net
    cum = peak = dd = 0.0
    streak = worst_streak = 0
    for t in closed:
        cum += t["net_pnl_per_share"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        if t["net_pnl_per_share"] <= 0:
            streak += 1
            worst_streak = max(worst_streak, streak)
        else:
            streak = 0
    hold_secs = []
    for t in closed:
        try:
            hold_secs.append((_iso(t["exit_time"]) - _iso(t["entry_time"])).total_seconds())
        except Exception:
            pass
    exits = defaultdict(int)
    for t in closed:
        exits[t["exit_reason"]] += 1
    mae = [t.get("mae_pct") for t in closed if t.get("mae_pct") is not None]
    mfe = [t.get("mfe_pct") for t in closed if t.get("mfe_pct") is not None]
    days = sorted({t["day"] for t in closed})
    daily_net = defaultdict(float)
    for t in closed:
        daily_net[t["day"]] += t["net_pnl_per_share"]
    pos_days = sum(1 for v in daily_net.values() if v > 0)
    # dependence on one trade
    best_trade = max((t["net_pnl_per_share"] for t in closed), default=0.0)
    by_hour = defaultdict(float)
    for t in closed:
        h = msk(_iso(t["entry_time"])).strftime("%H")
        by_hour[h] += t["net_pnl_per_share"]

    n = len(closed)
    # gross (pre-cost) estimate: net + commissions + slippage (per-side rates)
    # entry slip = entry_price * slip_b/(1+slip_b); exit slip = exit_price * slip_s/(1-slip_s)
    sb, ss = 0.0002, 0.0002
    slip_total = 0.0
    for t in closed:
        if t.get("entry_price"):
            slip_total += t["entry_price"] * sb / (1 + sb)
        if t.get("exit_price"):
            slip_total += t["exit_price"] * ss / (1 - ss)
    gross_pnl = net + commission + slip_total
    return {
        "config_id": config_id, "family": family, "indicator_mode": mode,
        "sample": sample,
        "trades_entered": len(trades), "trades_closed": n,
        "wins": len(wins), "losses": len(losses),
        "winrate": round(len(wins) / n, 4) if n else None,
        "net_pnl": round(net, 4), "gross_win": round(gross_win, 4),
        "gross_loss": round(gross_loss, 4),
        "gross_pnl_before_costs": round(gross_pnl, 4),
        "costs_total": round(commission + slip_total, 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "expectancy": round(net / n, 4) if n else None,
        "avg_win": round(gross_win / len(wins), 4) if wins else None,
        "avg_loss": round(gross_loss / len(losses), 4) if losses else None,
        "commission_total": round(commission, 4),
        "max_drawdown": round(dd, 4),
        "max_loss_streak": worst_streak,
        "avg_hold_sec": round(sum(hold_secs) / len(hold_secs), 1) if hold_secs else None,
        "avg_mae_pct": round(100 * sum(mae) / len(mae), 4) if mae else None,
        "avg_mfe_pct": round(100 * sum(mfe) / len(mfe), 4) if mfe else None,
        "exit_sl": exits.get("INITIAL_BST_SL", 0),
        "exit_be": exits.get("BREAKEVEN_STOP", 0),
        "exit_ts": exits.get("TRAILING_STOP", 0),
        "exit_session_end": exits.get("SESSION_END", 0),
        "exit_unfilled": exits.get("SESSION_END_UNFILLED", 0),
        "days_traded": len(days),
        "days_positive": pos_days,
        "days_negative": len(daily_net) - pos_days,
        "best_trade": round(best_trade, 4),
        "best_trade_share": round(best_trade / gross_win, 4) if gross_win > 0 and best_trade > 0 else None,
        "net_by_hour": {k: round(v, 3) for k, v in sorted(by_hour.items())},
    }


# ---------------------------------------------------------------------------
# impulse attribution (future data used ONLY for quality evaluation)
# ---------------------------------------------------------------------------

def impulse_metrics_for_config(config_id: str, sample: str, trades: List[Dict],
                               impulses_by_day: Dict[str, List[Dict]]) -> List[Dict]:
    """One row per impulse x config: caught/missed + entry delay + move share."""
    out = []
    entries_by_day: Dict[str, List[Dict]] = defaultdict(list)
    for t in trades:
        if t.get("exit_price") is None:
            continue
        entries_by_day[t["day"]].append(t)
    for day, impulses in impulses_by_day.items():
        trades_d = entries_by_day.get(day, [])
        for imp in impulses:
            lo = imp["start_minute"]                      # naive MSK
            hi = lo + timedelta(minutes=IMPULSE_WINDOW_MIN)
            span = imp["target_high"] - imp["start_close"]
            best = None
            for t in trades_d:
                ent = msk(_iso(t["entry_time"])).replace(second=0, microsecond=0,
                                                         tzinfo=None)
                if lo <= ent <= hi:
                    delay_min = (ent - lo).total_seconds() / 60.0
                    share = None
                    if span and span > 0:
                        share = (t["entry_price"] - imp["start_close"]) / span
                    if best is None or t["entry_time"] < best["entry_time"]:
                        best = {
                            "sample": sample, "config_id": config_id, "day": day,
                            "impulse_start": lo.strftime("%H:%M"),
                            "impulse_target": imp["target_minute"].strftime("%H:%M"),
                            "impulse_start_close": round(imp["start_close"], 3),
                            "caught": 1, "entry_time": t["entry_time"],
                            "entry_price": round(t["entry_price"], 4),
                            "delay_min": round(delay_min, 2),
                            "move_share_at_entry": round(share, 4) if share is not None else None,
                            "net_pnl_per_share": round(t["net_pnl_per_share"], 4),
                        }
            if best is None:
                out.append({
                    "sample": sample, "config_id": config_id, "day": day,
                    "impulse_start": lo.strftime("%H:%M"),
                    "impulse_target": imp["target_minute"].strftime("%H:%M"),
                    "impulse_start_close": round(imp["start_close"], 3),
                    "caught": 0, "entry_time": "", "entry_price": None,
                    "delay_min": None, "move_share_at_entry": None,
                    "net_pnl_per_share": None,
                })
            else:
                out.append(best)
    return out


def false_entry_flags(trades: List[Dict]) -> List[Dict]:
    """Formal per-trade flags used by the false-entry classifier (stage 10)."""
    rows = []
    by_cfg_day: Dict[tuple, List[Dict]] = defaultdict(list)
    for t in sorted(trades, key=lambda x: x["entry_time"]):
        by_cfg_day[(t["config_id"], t["day"])].append(t)
    for (cid, day), ts_list in by_cfg_day.items():
        prev_sl_exit = None
        for t in ts_list:
            ec = t.get("entry_context") or {}
            flags = {}
            flags["reentry_after_stop"] = int(
                prev_sl_exit is not None
                and (_iso(t["entry_time"]) - prev_sl_exit).total_seconds() <= 1800)
            if t.get("exit_reason") == "INITIAL_BST_SL":
                prev_sl_exit = _iso(t["exit_time"]) if t.get("exit_time") else prev_sl_exit
            flags["false_breakout"] = int(
                t.get("exit_reason") == "INITIAL_BST_SL"
                and (t.get("mfe_pct") or 0) < BE_ACTIVATION_PCT)
            flags["no_continuation"] = int(
                t.get("exit_reason") in ("INITIAL_BST_SL", "BREAKEVEN_STOP")
                and (t.get("mfe_pct") or 0) < 0.003)
            flags["sharp_reversal"] = int((t.get("mae_pct") or 0) <= -0.005)
            flags["wide_stop"] = int((t.get("risk_pct") or 0) > 1.2)
            flags["low_volume"] = int(
                ec.get("vol_ma20") and ec.get("minute_vol", 0) < 0.5 * ec["vol_ma20"])
            flags["chop_low_adx"] = int((ec.get("adx") is not None and ec["adx"] < 15))
            w20 = ec.get("w20_pct")
            flags["range_compression"] = int(w20 is not None and w20 < 0.25)
            flags["against_local"] = int(
                ec.get("mst_dir") != 1 and (ec.get("vwap_dist_pct") or 0) < 0)
            rows.append({
                "config_id": cid, "day": day, "entry_time": t["entry_time"],
                "exit_reason": t.get("exit_reason"),
                "net_pnl_per_share": t.get("net_pnl_per_share"),
                "mfe_pct": t.get("mfe_pct"), "mae_pct": t.get("mae_pct"),
                **flags,
            })
    return rows

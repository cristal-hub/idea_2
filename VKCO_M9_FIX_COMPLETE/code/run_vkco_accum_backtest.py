"""Backtest of signal-accumulation architectures A-E over the exact V3 stream.

Diagnostic sample: 8 user-marked trading days (2026-12-01..2026-12-10).
Independent sample: all other full trading days with tick data (untouched by
the diagnostics; used once, no tuning).

The trade-day runs use the V3 configuration as-is (per-day warmup of 150
tick-built minutes, session window, pullback execution mode D, BST stop,
BE/TS as configured). Variant A is verified to equal D/NONE exactly.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, build_plain_candles, continuous_days,
    AccumulationReplay, make_context, record_corrected_stream, DIAG_DAYS,
)
from vkco_strategy_tester_v3 import load_config  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"

# research configurations: variant x reset mode
ACC_CONFIGS = [
    ("A", "R1"), ("B", "R1"), ("C", "R1"), ("D", "R1"), ("E", "R1"),
    ("B", "R2"), ("C", "R2"), ("D", "R2"), ("E", "R2"),
]

MOVEMENTS = [
    ("M1", "2026-12-01", "07:16", "07:32", 218.40),
    ("M2", "2026-12-01", "13:09", "16:03", 215.50),
    ("M3", "2026-12-02", "09:05", "09:19", 217.60),
    ("M4", "2026-12-02", "10:07", "11:29", 219.90),
    ("M5", "2026-12-02", "15:59", "18:03", 224.85),
    ("M6", "2026-12-03", "16:31", "17:23", 218.65),
    ("M7", "2026-12-08", "10:31", "10:42", 209.30),
    ("M8", "2026-12-08", "21:18", "22:23", 207.50),
    ("M9", "2026-12-09", "19:54", "20:50", 218.00),
    ("M10", "2026-12-10", "10:35", "11:09", 218.80),
]

# fixed a-priori definition of a "strong move" (no tuning):
# from the close of minute b, price reaches +0.60% before -0.60% within 30 min
STRONG_MOVE_PCT = 0.006
STRONG_MOVE_WINDOW_MIN = 30


def full_days() -> List[str]:
    """Days with enough exchange trades to be a complete session."""
    out = []
    for d in continuous_days():
        rows = load_day_rows(d)
        if len(rows) >= 5000:
            out.append(d)
    return out


def independent_days(all_full: List[str]) -> List[str]:
    """Days outside the user-marked Dec 1-10 window."""
    lo, hi = "2026-12-01", "2026-12-10"
    return [d for d in all_full if not (lo <= d <= hi)]


def day_metrics(res: Dict) -> Dict:
    closed = [t for t in res["trades"] if t.get("exit_price") is not None]
    wins = [t for t in closed if t["net_pnl_per_share"] > 0]
    losses = [t for t in closed if t["net_pnl_per_share"] <= 0]
    gross_win = sum(t["net_pnl_per_share"] for t in wins)
    gross_loss = sum(-t["net_pnl_per_share"] for t in losses)
    net = gross_win - gross_loss
    # max drawdown on cumulative per-share pnl
    cum = 0.0
    peak = 0.0
    dd = 0.0
    for t in closed:
        cum += t["net_pnl_per_share"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    waits = []
    for t in res["trades"]:
        try:
            sig = datetime.fromisoformat(t["signal_time"])
            ent = datetime.fromisoformat(t["entry_time"])
            waits.append((ent - sig).total_seconds())
        except Exception:
            pass
    reasons: Dict[str, int] = defaultdict(int)
    for t in closed:
        reasons[t["exit_reason"]] += 1
    return {
        "signals": res["signals"],
        "entries": len(res["trades"]),
        "closed": len(closed),
        "open_at_end": len(res["trades"]) - len(closed) - sum(
            1 for t in closed if t.get("exit_reason") == "SESSION_END_UNFILLED"),
        "wins": len(wins),
        "losses": len(losses),
        "winrate": round(len(wins) / len(closed), 4) if closed else None,
        "net": round(net, 4),
        "gross_win": round(gross_win, 4),
        "gross_loss": round(gross_loss, 4),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "max_drawdown": round(dd, 4),
        "avg_win": round(gross_win / len(wins), 4) if wins else None,
        "avg_loss": round(gross_loss / len(losses), 4) if losses else None,
        "avg_wait_sec": round(sum(waits) / len(waits), 1) if waits else None,
        "exits": json.dumps(dict(reasons), ensure_ascii=False),
        "be_count": reasons.get("BREAKEVEN_STOP", 0),
        "ts_count": reasons.get("TRAILING_STOP", 0),
        "sl_count": reasons.get("INITIAL_BST_SL", 0),
        "session_end_count": reasons.get("SESSION_END", 0) + reasons.get("SESSION_END_UNFILLED", 0),
        "reject_counts": json.dumps(res["reject_counts"], ensure_ascii=False),
    }


def strong_moves_for_day(candles: List[dict]) -> List[dict]:
    """Fixed a-priori definition; no tuning."""
    out = []
    n = len(candles)
    up = 1 + STRONG_MOVE_PCT
    dn = 1 - STRONG_MOVE_PCT
    for i in range(n):
        b = candles[i]
        end = min(n, i + 1 + STRONG_MOVE_WINDOW_MIN)
        hit_up = hit_dn = None
        for j in range(i + 1, end):
            c = candles[j]
            if hit_up is None and c["high"] >= b["close"] * up:
                hit_up = j
            if hit_dn is None and c["low"] <= b["close"] * dn:
                hit_dn = j
            if hit_up is not None and hit_dn is not None:
                break
        if hit_up is not None and (hit_dn is None or hit_up < hit_dn):
            out.append({"start_minute": b["minute"], "target_minute": candles[hit_up]["minute"],
                        "start_close": b["close"]})
    return out


def run_config_on_stream(ctx, variant, reset_mode, stream, date) -> Dict:
    rep = AccumulationReplay(ctx, variant=variant, reset_mode=reset_mode, date=date)
    return rep.run(stream)


def run_backtest_stage(out_dir: Path) -> None:
    cfg = load_config(ROOT / "vkco_tester_v3_config.json")
    ctx = make_context()
    all_full = full_days()
    indep = independent_days(all_full)
    diag = [d for d in all_full if d in DIAG_DAYS]
    print(f"  diagnostic days: {len(diag)}  independent days: {len(indep)}")

    daily_rows: List[dict] = []
    trade_rows: List[dict] = []
    movement_rows: List[dict] = []
    missed_rows: List[dict] = []
    streams: Dict[str, Tuple] = {}

    def get_day(day: str):
        if day not in streams:
            ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
            rec = record_corrected_stream(ticks, cfg)
            candles = build_plain_candles(load_day_rows(day))
            streams[day] = (rec.stream, candles)
        return streams[day]

    for sample_name, days in (("diagnostic", diag), ("independent", indep)):
        for day in days:
            stream, candles = get_day(day)
            strong = strong_moves_for_day(candles)
            sm_starts = [s["start_minute"] for s in strong]
            for variant, reset_mode in ACC_CONFIGS:
                res = run_config_on_stream(ctx, variant, reset_mode, stream, day)
                met = day_metrics(res)
                daily_rows.append({"sample": sample_name, "date": day,
                                   "variant": variant, "reset_mode": reset_mode, **met})
                for t in res["trades"]:
                    trade_rows.append({"sample": sample_name, "date": day,
                                       "variant": variant, "reset_mode": reset_mode,
                                       "signal_time": t["signal_time"], "entry_time": t["entry_time"],
                                       "entry_price": round(t["entry_price"], 4),
                                       "initial_stop": round(t["initial_stop_bst"], 4),
                                       "exit_time": t.get("exit_time"),
                                       "exit_price": t.get("exit_price"),
                                       "exit_reason": t.get("exit_reason"),
                                       "net_pnl_per_share": t.get("net_pnl_per_share")})
                # missed strong moves: no entry of this config within the window
                entry_mins = []
                for t in res["trades"]:
                    try:
                        entry_mins.append(msk(datetime.fromisoformat(t["entry_time"])).replace(second=0, microsecond=0))
                    except Exception:
                        pass
                missed = 0
                caught = 0
                for s in strong:
                    lo = s["start_minute"]
                    hi = lo + timedelta(minutes=STRONG_MOVE_WINDOW_MIN)
                    if any(lo <= e <= hi for e in entry_mins):
                        caught += 1
                    else:
                        missed += 1
                missed_rows.append({"sample": sample_name, "date": day,
                                    "variant": variant, "reset_mode": reset_mode,
                                    "strong_moves": len(strong), "caught": caught,
                                    "missed": missed})
            # movement x variant matrix (diagnostic days only)
            if sample_name == "diagnostic":
                moves = [m for m in MOVEMENTS if m[1] == day]
                for mv_id, mday, et, xt, ep in moves:
                    lo = datetime.fromisoformat(f"{mday}T{et}").replace(tzinfo=MSK) - timedelta(minutes=15)
                    hi = datetime.fromisoformat(f"{mday}T{xt}").replace(tzinfo=MSK)
                    for variant, reset_mode in ACC_CONFIGS:
                        res = run_config_on_stream(ctx, variant, reset_mode, stream, day)
                        armed_in = [a for a in res["armed"] if lo <= msk(a[0]) <= hi]
                        fills_in = [t for t in res["trades"]
                                    if lo <= msk(datetime.fromisoformat(t["entry_time"])) <= hi]
                        arm_s = "; ".join(f"{msk(a[0]).strftime('%H:%M:%S')}({a[1]})" for a in armed_in[:6])
                        fill_s = "; ".join(
                            f"{msk(datetime.fromisoformat(t['entry_time'])).strftime('%H:%M:%S')}@"
                            f"{t['entry_price']:.2f}" for t in fills_in[:4])
                        movement_rows.append({
                            "movement_id": mv_id, "date": mday, "manual_entry": et,
                            "manual_price": ep, "variant": variant, "reset_mode": reset_mode,
                            "armed_in_window": len(armed_in),
                            "armed_times": arm_s,
                            "filled_in_window": len(fills_in),
                            "fill_times_prices": fill_s,
                            "first_fill_price": round(fills_in[0]["entry_price"], 2) if fills_in else "",
                            "fill_vs_manual": round(fills_in[0]["entry_price"] - ep, 2) if fills_in else "",
                        })

    # movement matrix needs the diagnostic-day streams again; done above

    out_dir.mkdir(parents=True, exist_ok=True)

    def write_csv(name: str, rows: List[dict]):
        if not rows:
            return
        with (out_dir / name).open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    write_csv("accumulation_daily_results.csv", daily_rows)
    write_csv("accumulation_trades.csv", trade_rows)
    write_csv("movement_variant_matrix.csv", movement_rows)
    write_csv("missed_moves_by_day.csv", missed_rows)

    # config-level summaries per sample
    agg = defaultdict(list)
    for r in daily_rows:
        agg[(r["sample"], r["variant"], r["reset_mode"])].append(r)
    summary_rows = []
    for (sample, variant, reset_mode), rows in sorted(agg.items()):
        net = sum(r["net"] for r in rows)
        trades = sum(r["closed"] for r in rows)
        wins = sum(r["wins"] for r in rows)
        gw = sum(r["gross_win"] for r in rows)
        gl = sum(r["gross_loss"] for r in rows)
        signals = sum(r["signals"] for r in rows)
        entries = sum(r["entries"] for r in rows)
        days_with_trades = sum(1 for r in rows if r["closed"] > 0)
        # cumulative max drawdown across days in chronological order
        rows_sorted = sorted(rows, key=lambda r: r["date"])
        cum = peak = cdd = 0.0
        for r in rows_sorted:
            cum += r["net"]
            peak = max(peak, cum)
            cdd = max(cdd, peak - cum)
        sm = sum(r["strong_moves"] for r in (missed_rows))
        sm_caught = sum(rr["caught"] for rr in missed_rows
                        if rr["sample"] == sample and rr["variant"] == variant
                        and rr["reset_mode"] == reset_mode)
        sm_total = sum(rr["strong_moves"] for rr in missed_rows if rr["sample"] == sample)
        summary_rows.append({
            "sample": sample, "variant": variant, "reset_mode": reset_mode,
            "days": len(rows), "days_with_trades": days_with_trades,
            "signals": signals, "entries": entries, "trades_closed": trades,
            "wins": wins, "losses": trades - wins,
            "winrate": round(wins / trades, 4) if trades else None,
            "net_pnl": round(net, 4),
            "profit_factor": round(gw / gl, 4) if gl > 0 else None,
            "max_drawdown": round(cdd, 4),
            "avg_net_per_trade": round(net / trades, 4) if trades else None,
            "strong_moves_total": sm_total,
            "strong_moves_caught": sm_caught,
            "strong_moves_caught_pct": round(sm_caught / sm_total, 4) if sm_total else None,
        })
    write_csv("signal_accumulation_comparison.csv", summary_rows)
    print(f"  written: {len(daily_rows)} day-rows, {len(trade_rows)} trades, "
          f"{len(movement_rows)} movement-variant rows, {len(summary_rows)} summary rows")


if __name__ == "__main__":
    run_backtest_stage(OUT)

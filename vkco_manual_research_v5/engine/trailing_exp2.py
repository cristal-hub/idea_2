"""EXP2: sequential robot (variant A entries, re-entries, one position) under
different trailing policies on the full dev/val/OOS period.

Reuses V5Engine entry logic but swaps the exit management to the trailing
variant. This isolates the trailing effect inside a realistic trade flow.

Outputs appended to trailing_research/: trailing_exp2_comparison.csv,
trailing_exp2_trades.csv
"""
from __future__ import annotations

import csv
import sys
import time as time_mod
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, BarBuilder, MACD, SuperTrend, load_ticks  # noqa: E402
from engine.v5_engine import default_params, warm_with_candles  # noqa: E402
from engine.trailing_research import (TrailManager, offset_for_schedule,  # noqa: E402
                                      T2_SCHEDULE, T5_SCHEDULE, trailing_variants)
import engine.stage2_reconstruct as s2  # noqa: E402
import engine.stage45_backtest as s45  # noqa: E402

SESSION_END = dtime(22, 59)


def run_day_trailing(day, warm_days, trailing_kind, cfg):
    """One day, variant A entries, trailing `kind` exits, re-entries allowed."""
    p = default_params()
    p["variant"] = "A"
    p.update(cfg)
    mst, bst, macd = SuperTrend(20, 4.0), SuperTrend(10, 3.0), MACD(12, 26, 9)
    warm_with_candles(warm_days, mst, bst, macd)
    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
    bb = BarBuilder()
    trades = []
    pos = None
    mgr = None
    completed_lows = []
    cur_min = None
    cur_low = None
    last_committed_bst = bst.direction
    mst_up_state = mst.direction == 1
    macd_bull_state = None
    trade_seq = 0
    i, n = 0, len(ticks)
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        batch = ticks[i:j]
        for t in batch:
            m = t.msk.replace(second=0, microsecond=0, tzinfo=None)
            if cur_min is None or m != cur_min:
                if cur_min is not None:
                    completed_lows.append(cur_low)
                cur_min, cur_low = m, t.price
                bb.add_tick(t)
            else:
                cur_low = min(cur_low, t.price)
                bb.add_tick(t)
        bar = bb.current
        last = batch[-1]
        ts, price = last.ts, last.price
        loc = ts.astimezone(MSK)

        # session end close
        if pos is not None and loc.time().replace(tzinfo=None) >= SESSION_END:
            fill = price * (1 - p["slippage_rate"])
            gross = fill - pos["entry"]
            net = gross - pos["entry_comm"] - fill * p["commission_rate"]
            trades.append({"entry_time": pos["entry_ts"], "entry_price": pos["entry"],
                           "exit_time": ts.isoformat(), "exit_price": round(fill, 4),
                           "exit_reason": "SESSION_END", "net": round(net, 5),
                           "mfe_pct": round(pos["mfe"] * 100, 4),
                           "mae_pct": round(pos["mae"] * 100, 4),
                           "final_stop": round(mgr.stop, 4) if mgr else None})
            pos = None
            mgr = None

        ms = mst.preview(bar.high, bar.low, bar.close)
        bs = bst.preview(bar.high, bar.low, bar.close)
        mc = macd.preview(bar.close)
        mst_dir, bst_dir = ms["direction"], bs["direction"]
        if mst_dir is not None:
            mst_up_state = mst_dir == 1
        macd_bull = (mc["macd"] > mc["signal"]) if macd.signal_ema is not None else None
        if macd_bull is not None:
            macd_bull_state = macd_bull

        warmed = mst.atr is not None and macd.signal_ema is not None
        in_session = loc.time().replace(tzinfo=None) < SESSION_END

        # position management first (stop may exit)
        if pos is not None:
            swing_low = min(completed_lows[-5:]) if len(completed_lows) >= 5 else None
            hit = mgr.on_tick(price, atr=bs["atr"], structural_low=swing_low)
            up = (price - pos["entry"]) / pos["entry"]
            pos["mfe"] = max(pos.get("mfe", 0.0), up)
            pos["mae"] = min(pos.get("mae", 0.0), up)
            if hit is not None:
                gross = hit - pos["entry"]
                net = gross - pos["entry_comm"] - hit * p["commission_rate"]
                trades.append({"entry_time": pos["entry_ts"],
                               "entry_price": pos["entry"],
                               "exit_time": ts.isoformat(), "exit_price": round(hit, 4),
                               "exit_reason": "TRAIL_STOP", "net": round(net, 5),
                               "mfe_pct": round(pos["mfe"] * 100, 4),
                               "mae_pct": round(pos["mae"] * 100, 4),
                               "final_stop": round(mgr.stop, 4)})
                pos = None
                mgr = None
        # entry (only when flat)
        if pos is None and warmed and in_session:
            bst_flip_up = last_committed_bst == -1 and bst_dir == 1
            mid_now = (bar.high + bar.low) / 2.0
            if bst_flip_up and mst_up_state and macd_bull_state and price > mid_now:
                if bs["line"] is not None and bs["line"] < price * (1 + p["slippage_rate"]):
                    fill = price * (1 + p["slippage_rate"])
                    trade_seq += 1
                    pos = {"entry_ts": ts.isoformat(), "entry": fill,
                           "entry_comm": fill * p["commission_rate"],
                           "mfe": 0.0, "mae": 0.0}
                    mgr = TrailManager(trailing_kind, p, bs["line"], fill)

        # commit bar on minute change
        if j < n:
            nxt_min = ticks[j].msk.replace(second=0, microsecond=0, tzinfo=None)
            if nxt_min != cur_min:
                ms2s = mst.preview(bar.high, bar.low, bar.close)
                bs2s = bst.preview(bar.high, bar.low, bar.close)
                mst.commit(bar.close, ms2s)
                bst.commit(bar.close, bs2s)
                macd.commit(bar.close)
                last_committed_bst = bs2s["direction"]
        i = j
    # end of data
    if pos is not None:
        fill = ticks[-1].price * (1 - p["slippage_rate"])
        gross = fill - pos["entry"]
        net = gross - pos["entry_comm"] - fill * p["commission_rate"]
        trades.append({"entry_time": pos["entry_ts"], "entry_price": pos["entry"],
                       "exit_time": ticks[-1].ts.isoformat(),
                       "exit_price": round(fill, 4), "exit_reason": "DATA_END",
                       "net": round(net, 5),
                       "mfe_pct": round(pos["mfe"] * 100, 4),
                       "mae_pct": round(pos["mae"] * 100, 4),
                       "final_stop": round(mgr.stop, 4) if mgr else None})
    return trades


def main():
    outdir = V5 / "trailing_research"
    t0 = time_mod.time()
    # reuse split from stage45
    import json
    split = json.loads((V5 / "reports" / "period_split.json").read_text())
    dev, val, oos = split["dev"], split["validation"], split["oos"]
    all_rows = []
    comp = []
    for vid, kind, cfg in trailing_variants():
        nets_by_split = {}
        trades_by_split = {}
        for split_name, days in (("dev", dev), ("validation", val), ("oos", oos)):
            trades = []
            for day in days:
                warm = s2.prior_trading_days(day, k=10)
                trs = run_day_trailing(day, warm, kind, cfg)
                for t in trs:
                    t["split"] = split_name
                    t["variant"] = vid
                    t["date"] = day
                trades += trs
            nets_by_split[split_name] = round(sum(t["net"] for t in trades), 4)
            trades_by_split[split_name] = trades
            all_rows += trades
        wins = [t for t in trades_by_split["dev"] if t["net"] > 0]
        losses = [t for t in trades_by_split["dev"] if t["net"] <= 0]
        comp.append({"variant": vid, "kind": kind,
                     "dev_net": nets_by_split["dev"],
                     "val_net": nets_by_split["validation"],
                     "oos_net": nets_by_split["oos"],
                     "dev_trades": len(trades_by_split["dev"]),
                     "val_trades": len(trades_by_split["validation"]),
                     "oos_trades": len(trades_by_split["oos"]),
                     "dev_wr": round(len(wins) / max(1, len(trades_by_split["dev"])), 4),
                     "dev_pf": round(sum(t["net"] for t in wins) / abs(sum(t["net"] for t in losses)), 4) if losses else None})
        print(f"{vid}: dev={nets_by_split['dev']} val={nets_by_split['validation']} oos={nets_by_split['oos']} ({time_mod.time()-t0:.0f}s)")
    with (outdir / "trailing_exp2_comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(comp[0].keys()))
        w.writeheader()
        w.writerows(comp)
    with (outdir / "trailing_exp2_trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        if all_rows:
            w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
            w.writeheader()
            w.writerows(all_rows)
    print("rows:", len(all_rows))


if __name__ == "__main__":
    main()

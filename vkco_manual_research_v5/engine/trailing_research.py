"""Trailing research (ТЗ §11): T0..T5 on identical entry sets.

EXP1 — fixed entries: the 10 manual entries; each trailing variant sees the
identical entry time/price/initial SL and data; only exit management differs.
EXP2 — sequential variant-A robot with re-entries under each trailing variant
(implemented in the engine runner, separate experiment).

Trailing variants:
  T0  V3 control: BE +0.50%->+0.14%; TS act +0.50%, step 1.00%, offset 0.40%
      (stepped ratchet; stop moves only when price advances a full step)
  T1  continuous fixed trail: offset {0.4,0.6,0.8,1.0,1.3,1.5}% from running peak
  T2  expanding trail by peak-profit schedule
  T3  ATR trail: offset = k * BST-ATR(10) at decision time, k in {1,1.5,2,2.5,3}
  T4  structural: follow last completed local low (min of last 5 completed bars),
      never below previous stop; BE lock as V3
  T5  hybrid: 0.4% until peak +0.9%, then expanding schedule

Absolute rule: stop never decreases (new_stop = max(prev, candidate)).
Stops are tested against the stop active BEFORE the current tick's update.
Gap/overshoot: exit at tick price*(1-slippage), not at the stop price.

Outputs (trailing_research/):
  trailing_comparison.csv
  trailing_trade_details.csv
  impulse_retention_analysis.csv
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, BarBuilder, MACD, SuperTrend, load_ticks  # noqa: E402
from engine.v5_engine import default_params, warm_with_candles  # noqa: E402
import engine.stage2_reconstruct as s2  # noqa: E402

MOVES = s2.MOVES
SESSION_END = dtime(22, 59)

T2_SCHEDULE = [(0.005, 0.010, 0.004), (0.010, 0.015, 0.006),
               (0.015, 0.020, 0.009), (0.020, 0.030, 0.013),
               (0.030, 10.0, 0.015)]
T5_SCHEDULE = [(0.005, 0.009, 0.004), (0.009, 0.015, 0.006),
               (0.015, 0.020, 0.009), (0.020, 0.030, 0.013),
               (0.030, 10.0, 0.015)]


def offset_for_schedule(peak_pct, schedule):
    for lo, hi, off in schedule:
        if lo <= peak_pct < hi:
            return off
    return schedule[-1][2]


def trailing_variants():
    """List of (variant_id, kind, extra_cfg)."""
    out = [("T0_v3", "T0", {})]
    for off in (0.004, 0.006, 0.008, 0.010, 0.013, 0.015):
        out.append((f"T1_{off*100:.1f}pp", "T1", {"offset": off}))
    out.append(("T2_expand", "T2", {}))
    for k in (1.0, 1.5, 2.0, 2.5, 3.0):
        out.append((f"T3_atr{k}", "T3", {"k_atr": k}))
    out.append(("T4_struct5", "T4", {"lookback": 5}))
    out.append(("T5_hybrid", "T5", {}))
    return out


class TrailManager:
    def __init__(self, kind, p, initial_stop, entry):
        self.kind = kind
        self.p = p
        self.stop = initial_stop
        self.entry = entry
        self.be_active = False
        self.ts_active = False
        self.peak = entry
        self.offset = p.get("offset", 0.004)
        self.k_atr = p.get("k_atr", 1.0)
        self.lookback = p.get("lookback", 5)
        self.step_anchor = None
        self.next_step = None

    def on_tick(self, price, atr=None, structural_low=None):
        """Test stop (active before updates); then evolve stop. Returns fill or None."""
        if price <= self.stop:
            return price * (1 - self.p["slippage_rate"])
        p = self.p
        if price > self.peak:
            self.peak = price
        peak_pct = (self.peak - self.entry) / self.entry
        if not self.be_active and peak_pct >= p["be_activation_pct"]:
            be = self.entry * (1 + p["be_stop_level_pct"])
            if be > self.stop:
                self.stop = be
            self.be_active = True
        kind = self.kind
        if kind == "T0":
            if not self.ts_active and peak_pct >= p["trail_activation_pct"]:
                self.ts_active = True
                self.step_anchor = self.peak
                self.next_step = self.peak * (1 + p["trail_step_pct"])
                cand = self.peak * (1 - p["trail_offset_pct"])
                if cand > self.stop:
                    self.stop = cand
            elif self.ts_active and price >= self.next_step:
                cand = self.peak * (1 - p["trail_offset_pct"])
                if cand > self.stop:
                    self.stop = cand
                self.step_anchor = self.peak
                self.next_step = self.step_anchor * (1 + p["trail_step_pct"])
        elif kind == "T1":
            if not self.ts_active and peak_pct >= p["trail_activation_pct"]:
                self.ts_active = True
            if self.ts_active:
                cand = self.peak * (1 - self.offset)
                if cand > self.stop:
                    self.stop = cand
        elif kind in ("T2", "T5"):
            if not self.ts_active and peak_pct >= p["trail_activation_pct"]:
                self.ts_active = True
            if self.ts_active:
                off = offset_for_schedule(peak_pct,
                                          T2_SCHEDULE if kind == "T2" else T5_SCHEDULE)
                cand = self.peak * (1 - off)
                if cand > self.stop:
                    self.stop = cand
        elif kind == "T3":
            if not self.ts_active and peak_pct >= p["trail_activation_pct"]:
                self.ts_active = True
            if self.ts_active and atr:
                cand = self.peak - self.k_atr * atr
                if cand > self.stop:
                    self.stop = cand
        elif kind == "T4":
            if structural_low is not None:
                cand = structural_low * (1 - 0.001)  # small buffer under swing low
                # only use structural stop once BE activated (else keep initial)
                if self.be_active and cand > self.stop:
                    self.stop = cand
        return None


def simulate_entry(ticks, entry_ts, kind, cfg, initial_stop, entry_price,
                   warm_days, manual_exit_ts=None):
    """Run trailing management from entry_ts on manual/raw entry price.

    entry_price: raw decision price; fill = price*(1+slip); commission on both sides.
    Returns dict with exit info + MFE/MAE + after-move metrics.
    """
    p = default_params()
    p.update(cfg)
    # indicator state for ATR: warm with candles then process ticks up to entry
    mst, bst, macd = SuperTrend(20, 4.0), SuperTrend(10, 3.0), MACD(12, 26, 9)
    warm_with_candles(warm_days, mst, bst, macd)
    bb = BarBuilder()
    fill = entry_price * (1 + p["slippage_rate"])
    mgr = TrailManager(kind, p, initial_stop, fill)
    started = False
    completed_lows = []
    mfe = mae = 0.0
    exit_ts = exit_fill = reason = None
    post_exit = []
    i, n = 0, len(ticks)
    cur_min = None
    cur_low = None
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        batch = ticks[i:j]
        last = batch[-1]
        ts, price = last.ts, last.price
        loc = ts.astimezone(MSK)
        # bar update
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
        if not started:
            if ts < entry_ts:
                i = j
                continue
            started = True
        # session end
        if loc.time().replace(tzinfo=None) >= SESSION_END:
            exit_ts, exit_fill, reason = ts, price * (1 - p["slippage_rate"]), "SESSION_END"
            break
        # current ATR (BST) on provisional bar
        bar = bb.current
        bs_prev = bst.preview(bar.high, bar.low, bar.close)
        atr_now = bs_prev["atr"]
        swing_low = min(completed_lows[-mgr.lookback:]) if len(completed_lows) >= mgr.lookback else None
        hit = mgr.on_tick(price, atr=atr_now, structural_low=swing_low)
        up = (price - fill) / fill
        mfe = max(mfe, up)
        mae = min(mae, up)
        if hit is not None:
            exit_ts, exit_fill, reason = ts, hit, "TRAIL_STOP"
            break
        # commit bar on minute change (handled at next batch); commit before break
        if j < n:
            nxt_min = ticks[j].msk.replace(second=0, microsecond=0, tzinfo=None)
            if nxt_min != cur_min:
                ms2 = mst.preview(bar.high, bar.low, bar.close)
                bs2 = bst.preview(bar.high, bar.low, bar.close)
                mst.commit(bar.close, ms2)
                bst.commit(bar.close, bs2)
                macd.commit(bar.close)
        i = j
    if exit_ts is None:
        # data ended with position open -> close at last price
        exit_ts = ticks[-1].ts
        exit_fill = ticks[-1].price * (1 - p["slippage_rate"])
        reason = "DATA_END"
    gross = exit_fill - fill
    net = gross - fill * p["commission_rate"] - exit_fill * p["commission_rate"]
    # after-exit movement (up to 60 min after exit)
    after = []
    for t in ticks:
        if t.ts > exit_ts:
            after.append(t.price)
        if t.ts > exit_ts + timedelta(minutes=60):
            break
    after_max = max(after) if after else None
    after_min = min(after) if after else None
    final_stop = mgr.stop
    return {
        "entry_fill": round(fill, 4), "exit_time": exit_ts.isoformat(),
        "exit_price": round(exit_fill, 4), "exit_reason": reason,
        "net": round(net, 5), "gross": round(gross, 5),
        "mfe_pct": round(mfe * 100, 4), "mae_pct": round(mae * 100, 4),
        "final_stop": round(final_stop, 4),
        "giveback_pct": round((mgr.peak - exit_fill) / mgr.peak * 100, 4) if mgr.peak else None,
        "capture_pct_of_mfe": round(((exit_fill - fill) / (mgr.peak - fill)) * 100, 2) if mgr.peak > fill else None,
        "after_exit_max_pct": round((after_max / exit_fill - 1) * 100, 4) if after_max else None,
        "after_exit_min_pct": round((after_min / exit_fill - 1) * 100, 4) if after_min else None,
        "peak_price": round(mgr.peak, 4),
    }


def main():
    outdir = V5 / "trailing_research"
    outdir.mkdir(parents=True, exist_ok=True)
    details = []
    comparison = []
    impulse_rows = []
    for mid_, (day, t_entry, px_entry, t_exit, px_exit) in MOVES.items():
        warm_days = s2.prior_trading_days(day, k=10)
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        entry_ts = datetime.fromisoformat(f"{day} {t_entry}").replace(tzinfo=MSK)
        # initial stop: BST line at entry instant from parity replay
        _, snaps = s2.replay_with_snapshots(day, warm_days)
        s_entry = None
        for s in snaps:
            if s["ts_msk"] <= entry_ts:
                s_entry = s
            else:
                break
        # initial stop for the manual-entry experiment:
        # if BST is UP at entry -> its line (below price);
        # if BST is DOWN (trader entered in the candle where BST flips later) ->
        # the BST line that becomes active at the flip (first BST-UP line at or
        # after entry within 30 min), else a 1% safety stop below entry.
        initial_stop = None
        flip_line = None
        if s_entry and s_entry["bst_dir"] == 1 and s_entry["bst_line"] \
                and s_entry["bst_line"] < px_entry:
            initial_stop = s_entry["bst_line"]
        else:
            for x in snaps:
                if x["ts_msk"] < entry_ts:
                    continue
                if x["ts_msk"] > entry_ts + timedelta(minutes=30):
                    break
                if x["bst_dir"] == 1 and x["bst_line"] and x["bst_line"] < px_entry:
                    flip_line = x["bst_line"]
                    break
            initial_stop = flip_line if flip_line else px_entry * 0.99
        stop_source = ("bst_at_entry" if (s_entry and s_entry["bst_dir"] == 1
                                          and s_entry["bst_line"] and s_entry["bst_line"] < px_entry)
                       else ("bst_first_up_after_entry" if flip_line else "fallback_1pct"))
        for vid, kind, cfg in trailing_variants():
            p_all = dict(cfg)
            res = simulate_entry(ticks, entry_ts, kind, p_all, initial_stop,
                                 px_entry, warm_days)
            row = {"movement_id": mid_, "date": day,
                   "entry_time_manual": t_entry, "variant": vid,
                   "initial_stop": round(initial_stop, 4), "initial_stop_source": stop_source,
                   **res}
            details.append(row)
            impulse_rows.append({
                "movement_id": mid_, "variant": vid,
                "entry": res["entry_fill"], "peak": res["peak_price"],
                "mfe_pct": res["mfe_pct"], "realized_net_pct": round(res["net"] / res["entry_fill"] * 100, 4),
                "exit_reason": res["exit_reason"],
                "giveback_pct": res["giveback_pct"],
                "capture_of_mfe_pct": res["capture_pct_of_mfe"],
                "after_exit_max_pct": res["after_exit_max_pct"],
                "after_exit_min_pct": res["after_exit_min_pct"],
            })
        print(mid_, "done")
    # aggregate comparison
    from collections import defaultdict
    agg = defaultdict(list)
    for d in details:
        agg[d["variant"]].append(d)
    for vid, rows in agg.items():
        nets = [r["net"] for r in rows]
        wins = [x for x in nets if x > 0]
        losses = [x for x in nets if x <= 0]
        comparison.append({
            "variant": vid, "trades": len(rows),
            "net_sum": round(sum(nets), 4),
            "wins": len(wins), "losses": len(losses),
            "winrate": round(len(wins) / len(rows), 4) if rows else None,
            "avg_net": round(sum(nets) / len(nets), 4) if nets else None,
            "avg_giveback_pct": round(sum(r["giveback_pct"] or 0 for r in rows) / len(rows), 4),
            "avg_capture_mfe": round(sum(r["capture_pct_of_mfe"] or 0 for r in rows) / len(rows), 2),
            "avg_after_exit_max_pct": round(sum(r["after_exit_max_pct"] or 0 for r in rows) / len(rows), 4),
            "mfe_kept_in_strong_moves": None,
        })
    with (outdir / "trailing_trade_details.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(details[0].keys()))
        w.writeheader()
        w.writerows(details)
    with (outdir / "trailing_comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(comparison[0].keys()))
        w.writeheader()
        w.writerows(comparison)
    with (outdir / "impulse_retention_analysis.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(impulse_rows[0].keys()))
        w.writeheader()
        w.writerows(impulse_rows)
    print("variants:", len(comparison), "detail rows:", len(details))


if __name__ == "__main__":
    main()

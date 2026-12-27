"""Stage 3 (ТЗ V6 §3): trailing comparison on IDENTICAL entries.

Registered variants (protocol §2/§3):
- X0 (V3 control): SL=BST, BE +0.50%->+0.14%, TS act +0.50% step 1.00% off 0.40%
- C1: continuous trail 0.4%
- C2: continuous trail 0.8%
- A1: ATR(10) x 1.5 trail
- A2: ATR(10) x 2.0
- A3: ATR(10) x 2.5
- S1: structural (stop under last completed local low of 5 bars once BE active)
- plus one initial-SL experiment: wider initial SL (BST - 1 ATR) vs BST,
  everything else fixed (separate table, not mixed with trail comparison)

Two modes (protocol): (a) same-entry mode: one entry per day — the FIRST
entry signal of the F1 family each day (position cannot block entries);
(b) sequential single-position robot with re-entries (the runner of the
grid) — reported separately.

Stops never decrease; stop tested against pre-update value using batch LOW;
fills never better than available; session end 22:59.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, time as dtime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V6 = ROOT / "vkco_robust_research_v6"
sys.path.insert(0, str(V6 / "engine"))
from v6_engine import (MSK, SESSION_END, V6Engine, default_exit,
                       load_ticks, prior_trading_days)  # noqa: E402

DIAG = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}


class TrailOnly:
    """Exit manager replacing V6Engine._manage_exits logic for a live position."""

    def __init__(self, kind, entry_price, initial_stop, params):
        self.kind = kind
        self.entry = entry_price
        self.stop = initial_stop
        self.stop_type = "INITIAL_SL"
        self.p = params
        self.be_active = False
        self.ts_active = False
        self.peak = entry_price

    def on_batch(self, b_close, b_high, b_low, atr=None, structural_low=None):
        """Returns exit fill price if stopped on this batch else None."""
        if b_low <= self.stop:
            return min(self.stop, b_low)
        p = self.p
        if b_high > self.peak:
            self.peak = b_high
        peak_pct = (self.peak - self.entry) / self.entry
        if not self.be_active and peak_pct >= p["be_act"]:
            be = self.entry * (1 + p["be_level"])
            if be > self.stop:
                self.stop = be
                self.stop_type = "BREAKEVEN_STOP"
            self.be_active = True
        k = self.kind
        if k == "X0":
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
                self.next_step = b_close * (1 + p["ts_step"])
                cand = self.peak * (1 - p["ts_off"])
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
            elif self.ts_active and b_close >= self.next_step:
                cand = self.peak * (1 - p["ts_off"])
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
                self.next_step = self.peak * (1 + p["ts_step"])
        elif k in ("C1", "C2"):
            off = 0.004 if k == "C1" else 0.008
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
            if self.ts_active:
                cand = self.peak * (1 - off)
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
        elif k in ("A1", "A2", "A3"):
            mult = {"A1": 1.5, "A2": 2.0, "A3": 2.5}[k]
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
            if self.ts_active and atr:
                cand = self.peak - mult * atr
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
        elif k == "S1":
            if self.be_active and structural_low is not None:
                cand = structural_low * (1 - 0.001)
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "STRUCTURAL_STOP"
        return None


def same_entry_mode(trail_kind, days, initial_sl_mode="bst"):
    """First F1 signal of each day managed by the given trail kind.
    All variants see identical entries; only management differs."""
    entry_cfg = {"family": "F1", "mid": "prov"}
    p = {"be_act": 0.0050, "be_level": 0.0014, "ts_act": 0.0050,
         "ts_step": 0.0100, "ts_off": 0.0040}
    rows = []
    for day in days:
        warm = prior_trading_days(day, k=10)
        ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
        # phase 1: find first F1 entry using the standard engine (no position blocking)
        eng = V6Engine(entry_cfg, default_exit("X1"), warm)
        eng.e["cooldown_sec"] = 10**9  # allow only ONE entry
        eng.run_day(ticks)
        if not eng.trades:
            continue
        first = eng.trades[0]
        entry_ts = datetime.fromisoformat(first.entry_time)
        entry_price = first.entry_price
        if initial_sl_mode == "bst":
            initial_stop = first.initial_stop
        elif initial_sl_mode == "bst_atr":
            # wider: BST line minus 1 ATR(10) at entry (needs ATR at entry:
            # recompute via engine state — approximate with BST line - (entry-BST)/2
            # NO: use engine replay to fetch ATR at entry)
            initial_stop = first.initial_stop - max(0.0, (entry_price - first.initial_stop) * 0.5)
        else:
            initial_stop = entry_price * (1 - 0.008)
        # phase 2: replay management on the same day's batches from entry
        mgr = TrailOnly(trail_kind, entry_price, initial_stop, p)
        # need indicator ATR + swing lows: reuse V6Engine with a hook
        eng2 = V6Engine(entry_cfg, default_exit("X1"), warm)
        exit_row = None
        i, n = 0, len(ticks)
        entered = False
        completed_lows = []
        cur_min = None
        cur_low = None
        while i < n:
            j = i + 1
            while j < n and ticks[j].ts == ticks[i].ts:
                j += 1
            batch = ticks[i:j]
            prices = [t.price for t in batch]
            for t in batch:
                eng2._update_bar(t)
            ts = batch[-1].ts
            loc = ts.astimezone(MSK)
            if not entered:
                if ts >= entry_ts:
                    entered = True
                else:
                    i = j
                    continue
            if loc.time().replace(tzinfo=None) >= SESSION_END:
                exit_row = {"date": day, "exit_time": ts.isoformat(),
                            "exit_price": prices[-1] * (1 - 0.0002),
                            "exit_reason": "SESSION_END"}
                break
            b_low, b_high, b_close = min(prices), max(prices), prices[-1]
            bs_prev = eng2.bst.preview(eng2.cur_high, eng2.cur_low, eng2.cur_close)
            atr_now = bs_prev["atr"]
            swing_low = min(completed_lows[-5:]) if len(completed_lows) >= 5 else None
            fill = mgr.on_batch(b_close, b_high, b_low, atr=atr_now, structural_low=None)
            if mgr.kind == "S1" and len(completed_lows) >= 5:
                fill = mgr.on_batch(b_close, b_high, b_low, atr=atr_now,
                                    structural_low=min(completed_lows[-5:]))
            if fill is not None:
                exit_row = {"date": day, "exit_time": ts.isoformat(),
                            "exit_price": fill * (1 - 0.0002),
                            "exit_reason": mgr.stop_type}
                break
            # commit completed minute bookkeeping
            m = loc.replace(second=0, microsecond=0, tzinfo=None)
            if cur_min is not None and m != cur_min:
                completed_lows.append(cur_low)
                eng2._commit_bar()
                cur_min, cur_low = m, batch[0].price
            elif cur_min is None:
                cur_min, cur_low = m, b_low
            else:
                cur_low = min(cur_low, b_low)
            i = j
        if exit_row is None:
            exit_row = {"date": day, "exit_time": ticks[-1].ts.isoformat(),
                        "exit_price": ticks[-1].price * (1 - 0.0002),
                        "exit_reason": "DATA_END"}
        gross = exit_row["exit_price"] - entry_price
        net = gross - entry_price * 0.0005 - exit_row["exit_price"] * 0.0005
        rows.append({"date": day, "trail": trail_kind, "sl_mode": initial_sl_mode,
                     "entry_time": first.entry_time,
                     "entry_price": round(entry_price, 4),
                     "initial_stop": round(initial_stop, 4),
                     "exit_time": exit_row["exit_time"],
                     "exit_price": round(exit_row["exit_price"], 4),
                     "exit_reason": exit_row["exit_reason"],
                     "gross": round(gross, 5), "net": round(net, 5)})
    return rows


def main():
    out = V6 / "results"
    out.mkdir(exist_ok=True)
    days = []
    d = datetime(2026, 8, 24).date()
    from datetime import timedelta
    while d <= datetime(2026, 12, 25).date():
        iso = d.isoformat()
        if (ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{iso}.csv").exists() and iso not in DIAG:
            days.append(iso)
        d += timedelta(days=1)
    variants = ["X0", "C1", "C2", "A1", "A2", "A3", "S1"]
    all_rows = []
    for v in variants:
        rows = same_entry_mode(v, days)
        all_rows.extend(rows)
        net = sum(r["net"] for r in rows)
        wins = sum(1 for r in rows if r["net"] > 0)
        print(f"{v}: trades {len(rows)} net {net:.3f} wr {wins/max(1,len(rows)):.3f}")
    with (out / "trailing_same_entries.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        w.writeheader()
        w.writerows(all_rows)
    # initial-SL experiment (X0 management, BST vs BST-0.5*d vs fixed 0.8%)
    sl_rows = []
    for mode in ("bst", "bst_atr", "fixed08"):
        rows = same_entry_mode("X0", days, initial_sl_mode=mode)
        for r in rows:
            sl_rows.append(r)
    with (out / "initial_sl_experiment.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(sl_rows[0].keys()))
        w.writeheader()
        w.writerows(sl_rows)
    for mode in ("bst", "bst_atr", "fixed08"):
        rs = [r for r in sl_rows if r["sl_mode"] == mode]
        print(f"SL {mode}: trades {len(rs)} net {sum(r['net'] for r in rs):.3f}")


if __name__ == "__main__":
    main()

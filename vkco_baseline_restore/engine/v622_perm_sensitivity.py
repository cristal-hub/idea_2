"""V6.2.2 §6: permutation sensitivity on the FIXED engine (§6 of the ТЗ).

The V6.2 perm study inherited the REVERSE-ordered warmup (defect #1 of the
V6.2.1 audit) and was NOT re-run for V6.2.1.  Here it is fully recomputed
with:

  * the corrected engine (chronological warmup),
  * permutations applied ONLY to ticks that share one timestamp (batch) —
    the exchange provides no sequence ID, so within-batch file order is NOT
    guaranteed market order; every permutation is a LEGAL alternative
    reading of the same tape,
  * batch boundaries, batch LOW/HIGH unchanged; only the CLOSE of a batch
    (last tick in the current order) can move,
  * fixed, reproducible seeds: rng = random.Random(f"{day}|{scenario}") —
    stable across processes; scenarios = base, reversed, rand1..rand20.

Honesty note (ТЗ §6): these are artificial orderings bounded by ambiguity,
NOT the true market order; results quantify the sensitivity band, they do
not reconstruct the real tape.

Outputs:
  results/permutation/permutation_runs.csv     per (config, scenario)
  results/permutation/permutation_summary.csv  per config
"""
from __future__ import annotations

import csv
import random
import sys
from pathlib import Path

import numpy as np

ENG = Path(__file__).resolve().parent
sys.path.insert(0, str(ENG))

from data_io import get_day, full_session_days
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
from metrics import metrics_from_trades

CONFIGS = [
    ("F4_n60_x1", "BST", "X1"),
    ("F4_n60_x1", "BST_ATR", "X1"),
    ("F5_a_x1", "FIX08", "X1"),
]
SEEDS = [f"rand{i}" for i in range(1, 21)]
SCENARIOS = ["base", "reversed"] + SEEDS


class PermutedDayView:
    """DayData-compatible view with within-batch tick order permuted.
    Batch boundaries, b_ts, b_low, b_high are untouched; b_close follows
    the current within-batch order (close = last tick in order)."""

    __slots__ = ("day", "ts_us", "price", "qty", "bstart", "bend",
                 "b_low", "b_high", "b_close", "b_close_min", "b_ts",
                 "n_batches", "n_swapped_ticks")

    def __init__(self, dd, scenario: str):
        self.day = dd.day
        self.ts_us = dd.ts_us
        self.bstart = dd.bstart
        self.bend = dd.bend
        self.b_low = dd.b_low
        self.b_high = dd.b_high
        self.b_ts = dd.b_ts
        self.b_close_min = dd.b_close_min
        price = dd.price
        if scenario == "base":
            self.price = price
            self.b_close = dd.b_close
            self.n_swapped_ticks = 0
        else:
            price = price.copy()
            swapped = 0
            for k in range(len(dd.bstart)):
                lo, hi = int(dd.bstart[k]), int(dd.bend[k])
                L = hi - lo
                if L <= 1:
                    continue
                seg = price[lo:hi]
                if scenario == "reversed":
                    idx = list(range(L - 1, -1, -1))
                else:                       # randN — fixed seed per day+scenario
                    rng = random.Random(f"{dd.day}|{scenario}")
                    idx = list(range(L))
                    rng.shuffle(idx)
                price[lo:hi] = seg[idx]
                swapped += L
            self.price = price
            self.b_close = price[dd.bend - 1]
            self.n_swapped_ticks = swapped
        self.n_batches = len(self.bstart)


def run_one(task):
    (fam, pol, v, scenario, day) = task
    dd = get_day(day)
    view = PermutedDayView(dd, scenario)
    fam_cfg = dict(ENTRY_FAMILIES[fam])
    sim = DaySim(fam_cfg, pol, v,
                 warmup_days=__import__("data_io").prior_trading_days(day, k=10))
    sim.run_day(view)
    return task, trades_to_dicts(sim.trades), sim.rejected_entries


def _keys(trades, *fields):
    """Set of rounded trade keys used to diff entries/exits vs the base."""
    out = set()
    for t in trades:
        out.add(tuple(round(float(t[f]), 4)
                      if isinstance(t[f], (int, float)) else t[f]
                      for f in fields))
    return out


def main():
    days = full_session_days()
    assert len(days) == 81, f"expected 81 session days, got {len(days)}"
    outdir = ENG.parent / "results" / "permutation"
    outdir.mkdir(parents=True, exist_ok=True)

    # day-major loop; per (day) run all scenarios x configs so the DayData
    # cache and the permuted views are built once
    from multiprocessing import Pool
    tasks = [(fam, pol, v, sc, day)
             for day in days
             for sc in SCENARIOS
             for (fam, pol, v) in CONFIGS]
    # aggregate per (config, scenario)
    agg = {}
    base_keys = {}
    with Pool(2) as pool:
        n = 0
        for task, trades, rejects in pool.imap_unordered(run_one, tasks,
                                                         chunksize=1):
            fam, pol, v, sc, day = task
            key = (fam, pol, v, sc)
            a = agg.setdefault(key, {"trades": [], "rejects": 0})
            a["trades"].extend(trades)
            a["rejects"] += len(rejects)
            if sc == "base":
                bk = base_keys.setdefault((fam, pol, v), {})
                bk.setdefault("entries", set()).update(
                    _keys(trades, "entry_ts", "entry_price"))
                bk.setdefault("exits", set()).update(
                    _keys(trades, "exit_ts", "exit_price"))
            n += 1
            if n % 500 == 0:
                print(f"[perm] {n}/{len(tasks)} tasks", flush=True)

    rows = []
    for (fam, pol, v) in CONFIGS:
        for sc in SCENARIOS:
            a = agg[(fam, pol, v, sc)]
            trades = a["trades"]
            m = metrics_from_trades(trades)
            bset = base_keys[(fam, pol, v)]
            sk_e = _keys(trades, "entry_ts", "entry_price")
            sk_x = _keys(trades, "exit_ts", "exit_price")
            rows.append({
                "family": fam, "stop": pol, "variant": v,
                "scenario": sc,
                "trades": m.get("trades", 0),
                "net_pnl": m.get("net_pnl"),
                "pf_str": m.get("pf_str"),
                "max_dd": m.get("max_dd"),
                "winrate": m.get("winrate"),
                "expectancy": m.get("expectancy"),
                "max_losing_streak": m.get("max_losing_streak"),
                "rejected_entries_total": a["rejects"],
                "entries_changed_vs_base": len(sk_e ^ bset["entries"]),
                "exits_changed_vs_base": len(sk_x ^ bset["exits"]),
            })
    fields = list(rows[0].keys())
    with (outdir / "permutation_runs.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # summary per config: base / min / median / max over rand seeds
    summary = []
    for (fam, pol, v) in CONFIGS:
        sel = {r["scenario"]: r for r in rows
               if (r["family"], r["stop"], r["variant"]) == (fam, pol, v)}
        rand = [sel[s] for s in SEEDS]
        nets = sorted(float(r["net_pnl"]) for r in rand)
        base = sel["base"]
        rev = sel["reversed"]
        summary.append({
            "family": fam, "stop": pol, "variant": v,
            "base_net": base["net_pnl"], "base_trades": base["trades"],
            "base_pf": base["pf_str"], "base_max_dd": base["max_dd"],
            "reversed_net": rev["net_pnl"], "reversed_trades": rev["trades"],
            "reversed_entries_changed": rev["entries_changed_vs_base"],
            "reversed_exits_changed": rev["exits_changed_vs_base"],
            "rand_net_min": nets[0], "rand_net_median": nets[len(nets) // 2],
            "rand_net_max": nets[-1],
            "rand_pos_share": round(
                sum(1 for x in nets if x > 0) / len(nets), 4),
            "rand_trades_min": min(int(r["trades"]) for r in rand),
            "rand_trades_max": max(int(r["trades"]) for r in rand),
            "rand_entries_changed_max": max(
                int(r["entries_changed_vs_base"]) for r in rand),
            "rand_exits_changed_max": max(
                int(r["exits_changed_vs_base"]) for r in rand),
        })
    with (outdir / "permutation_summary.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print("[perm] DONE", flush=True)


if __name__ == "__main__":
    main()

"""Supplementary stage: X1 variant (no management — the V6.1 protocol exit
of F4_n60_x1 / F5_a_x1) for the full matrix, run AFTER stages_core.
Appends Mode A replay results and Mode B sequential results, and rebuilds
the summary CSVs including the X1 rows.

Rationale (documented finding): the V6.1 protocol exit for the F4/F5
families was X1 (fixed initial stop, hold to session end). The comparison
of managed variants against this baseline is mandatory for ТЗ §28.
"""
from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path

from multiprocessing import Pool

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data_io import full_session_days, get_day, prior_trading_days, all_days_seg
from sim import ENTRY_FAMILIES, trades_to_dicts
from studies import (FAMILIES, STOP_POLICIES, RESULTS, load_signals_csv,
                     BarContext, replay_signal, run_sequential_day)
from metrics import metrics_from_trades


def _replay_day_x1(args):
    (fam, pol, day, sigs) = args
    dd = get_day(day)
    warm = prior_trading_days(day, k=10)
    ctx = BarContext(dd, warm)
    trades = []
    for s in sigs:
        tr = replay_signal(dd, ctx, s, pol, "X1", {})
        if tr and tr.get("status") == "ok":
            tr["family"] = fam
            tr["stop_policy"] = pol
            tr["variant"] = "X1"
            tr["day"] = day
            tr["mode"] = "A_virtual"
            trades.append(tr)
    return args, trades


def stage_mode_a_x1():
    seg = all_days_seg()
    for fam in FAMILIES:
        sigs = load_signals_csv(fam)
        by_day = {}
        for s in sigs:
            by_day.setdefault(s["day"], []).append(s)
        tasks = [(fam, pol, day, by_day[day])
                 for pol in STOP_POLICIES for day in by_day]
        all_trades = {}
        with Pool(2) as pool:
            for (f_, pol_, day_, sigs_), trades in pool.imap_unordered(
                    _replay_day_x1, tasks, chunksize=16):
                all_trades.setdefault(pol_, []).extend(trades)
        outdir = RESULTS / "modeA"
        summary = []
        # read existing summary rows, then append X1 rows
        p = outdir / f"summary_{fam}.csv"
        if p.exists():
            with open(p, newline="", encoding="utf-8-sig") as f:
                summary = list(csv.DictReader(f))
        for pol in STOP_POLICIES:
            trades = all_trades.get(pol, [])
            for t in trades:
                t["fold"], t["segment"] = seg.get(t["day"], (None, None))
            fields = sorted({k for t in trades for k in t} - {"stop_path"})
            with (outdir / f"trades_{fam}_{pol}_X1.csv").open(
                    "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(trades)
            m = metrics_from_trades(trades)
            summary.append({"family": fam, "stop_policy": pol, "variant": "X1",
                            **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                                      "max_dd", "winrate", "expectancy",
                                                      "avg_mfe_pct", "capture_ratio",
                                                      "net_pnl_pct")}})
            print(f"[modeA-X1] {fam} {pol} X1: trades={m['trades']} "
                  f"net={m['net_pnl']:.2f} pf={m['pf_str']}", flush=True)
        if summary:
            with p.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
                w.writeheader()
                w.writerows(summary)


def _worker_b(task):
    fam, pol, v, params, cm, day = task
    trades, _ = run_sequential_day(fam, pol, v, params, day, cm)
    return task, trades


def stage_mode_b_x1():
    days = full_session_days()
    seg = all_days_seg()
    tasks = []
    for fam in FAMILIES:
        for pol in STOP_POLICIES:
            for day in days:
                tasks.append((fam, pol, "X1", {}, 1.0, day))
    out = {}
    with Pool(2) as pool:
        for task, trades in pool.imap_unordered(_worker_b, tasks, chunksize=8):
            out.setdefault((task[0], task[1]), []).extend(trades)
    outdir = RESULTS / "modeB"
    p = outdir / "summary_modeB.csv"
    summary = []
    if p.exists():
        with open(p, newline="", encoding="utf-8-sig") as f:
            summary = list(csv.DictReader(f))
    for (fam, pol), trades in sorted(out.items()):
        for t in trades:
            t["family"] = fam
            t["stop_policy"] = pol
            t["variant"] = "X1"
            t["fold"], t["segment"] = seg.get(t["entry_ts"][:10], (None, None))
            t["mode"] = "B_sequential"
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        with (outdir / f"trades_{fam}_{pol}_X1.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
        m = metrics_from_trades(trades)
        summary.append({"family": fam, "stop_policy": pol, "variant": "X1",
                        **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                                  "max_dd", "winrate", "expectancy",
                                                  "avg_mfe_pct", "capture_ratio",
                                                  "net_pnl_pct", "total_commission",
                                                  "total_slippage")}})
        print(f"[modeB-X1] {fam} {pol} X1: trades={m['trades']} "
              f"net={m['net_pnl']:.2f} pf={m['pf_str']} dd={m['max_dd']}",
              flush=True)
    if summary:
        with p.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
            w.writeheader()
            w.writerows(summary)


if __name__ == "__main__":
    t0 = time.time()
    stage_mode_a_x1()
    stage_mode_b_x1()
    print(f"[X1 supplement] DONE {time.time()-t0:.0f}s")

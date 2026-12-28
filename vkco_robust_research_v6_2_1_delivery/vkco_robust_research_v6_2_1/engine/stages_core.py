"""V6.2 stages 1-3: signal freezing, Mode A (independent replay),
Mode B (sequential trading). Full matrix: 3 families x 3 stops x 7 variants."""
from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path

from data_io import full_session_days, make_folds, all_days_seg, get_day, prior_trading_days
from exit_manager import VARIANTS
from sim import ENTRY_FAMILIES
from studies import (FAMILIES, STOP_POLICIES, VARIANT_NAMES, RESULTS,
                     freeze_family, save_signals_csv, load_signals_csv,
                     compute_entry, replay_signal, BarContext, run_mode_b_parallel)
from metrics import metrics_from_trades


def stage_freeze():
    days = full_session_days()
    t0 = time.time()
    for fam in FAMILIES:
        sigs = freeze_family(fam, days)
        save_signals_csv(fam, sigs)
        print(f"[freeze] {fam}: {len(sigs)} signals "
              f"({time.time()-t0:.0f}s)", flush=True)
    # per-policy validity summary (rejections)
    rows = []
    for fam in FAMILIES:
        sigs = load_signals_csv(fam)
        for pol in STOP_POLICIES:
            ok = 0
            rej = []
            for s in sigs:
                _, stop, _, valid = compute_entry(s, pol, 1.0)
                if valid:
                    ok += 1
                else:
                    rej.append({"ts": s["ts"], "day": s["day"],
                                "stop": None if stop is None else round(stop, 4)})
            rows.append({"family": fam, "stop_policy": pol, "signals": len(sigs),
                         "valid_entries": ok, "rejected_invalid_stop": len(rej)})
            if rej:
                d = RESULTS / "signals"
                with (d / f"rejections_{fam}_{pol}.csv").open("w", newline="",
                                                              encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=["day", "ts", "stop"])
                    w.writeheader()
                    w.writerows(rej)
    with (RESULTS / "signals" / "validity_summary.csv").open("w", newline="",
                                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("[freeze] validity summary:", rows)


def _replay_day_signals(args):
    (fam, pol, variant_name, params, cost_mult, day, sigs) = args
    dd = get_day(day)
    warm = prior_trading_days(day, k=10)
    ctx = BarContext(dd, warm)
    trades = []
    for s in sigs:
        tr = replay_signal(dd, ctx, s, pol, variant_name, params, cost_mult)
        if tr and tr.get("status") == "ok":
            tr["family"] = fam; tr["stop_policy"] = pol
            tr["variant"] = variant_name; tr["day"] = day
            tr["mode"] = "A_virtual"
            trades.append(tr)
    return args, trades


def stage_mode_a():
    """Full matrix in Mode A (independent virtual positions)."""
    from multiprocessing import Pool
    days = full_session_days()
    seg = all_days_seg()
    for fam in FAMILIES:
        sigs = load_signals_csv(fam)
        by_day = {}
        for s in sigs:
            by_day.setdefault(s["day"], []).append(s)
        # V6.2.1 (performance only, no semantic change): day-major task
        # order so a Pool chunk shares one cached DayData
        tasks = []
        for day, dsigs in by_day.items():
            for pol in STOP_POLICIES:
                for v in VARIANT_NAMES:
                    tasks.append((fam, pol, v, {}, 1.0, day, dsigs))
        outdir = RESULTS / "modeA"
        outdir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        all_trades = {}
        with Pool(2) as pool:
            for (fam_, pol_, v_, par_, cm_, day_, sigs_), trades in \
                    pool.imap_unordered(_replay_day_signals, tasks, chunksize=16):
                key = (pol_, v_)
                all_trades.setdefault(key, []).extend(trades)
        # write CSVs + metrics
        summary = []
        for (pol, v), trades in sorted(all_trades.items()):
            for t in trades:
                t["fold"], t["segment"] = seg.get(t["day"], (None, None))
            fields = sorted({k for t in trades for k in t} - {"stop_path"})
            fn = outdir / f"trades_{fam}_{pol}_{v}.csv"
            with fn.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=[x for x in fields],
                                   extrasaction="ignore")
                w.writeheader()
                w.writerows(trades)
            m = metrics_from_trades(trades)
            summary.append({"family": fam, "stop_policy": pol, "variant": v,
                            **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                                      "max_dd", "winrate", "expectancy",
                                                      "avg_mfe_pct", "capture_ratio",
                                                      "net_pnl_pct")}})
            print(f"[modeA] {fam} {pol} {v}: trades={m['trades']} "
                  f"net={m['net_pnl']:.2f} pf={m['pf_str']}", flush=True)
        with (outdir / f"summary_{fam}.csv").open("w", newline="",
                                                  encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
            w.writeheader()
            w.writerows(summary)
        print(f"[modeA] {fam} done in {time.time()-t0:.0f}s", flush=True)


def stage_mode_b():
    """Full matrix in Mode B (sequential single position)."""
    days = full_session_days()
    seg = all_days_seg()
    # V6.2.1 (performance only, no semantic change): day-major task order
    tasks = []
    for day in days:
        for fam in FAMILIES:
            for pol in STOP_POLICIES:
                for v in VARIANT_NAMES:
                    tasks.append((fam, pol, v, {}, 1.0, day))
    t0 = time.time()
    res = run_mode_b_parallel(tasks, workers=2)
    outdir = RESULTS / "modeB"
    outdir.mkdir(parents=True, exist_ok=True)
    summary = []
    for item in sorted(res, key=lambda r: (r["task"][0], r["task"][1], r["task"][2])):
        fam, pol, v, params, cm, _ = item["task"]
        trades = item["trades"]
        for t in trades:
            t["family"] = fam; t["stop_policy"] = pol; t["variant"] = v
            t["fold"], t["segment"] = seg.get(t["entry_ts"][:10], (None, None))
            t["mode"] = "B_sequential"
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        fn = outdir / f"trades_{fam}_{pol}_{v}.csv"
        with fn.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
        m = metrics_from_trades(trades)
        summary.append({"family": fam, "stop_policy": pol, "variant": v,
                        **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                                  "max_dd", "winrate", "expectancy",
                                                  "avg_mfe_pct", "capture_ratio",
                                                  "net_pnl_pct", "total_commission",
                                                  "total_slippage")}})
        print(f"[modeB] {fam} {pol} {v}: trades={m['trades']} "
              f"net={m['net_pnl']:.2f} pf={m['pf_str']} dd={m['max_dd']}",
              flush=True)
    with (outdir / "summary_modeB.csv").open("w", newline="",
                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print(f"[modeB] DONE in {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    if stage in ("all", "freeze"):
        stage_freeze()
    if stage in ("all", "modeA"):
        stage_mode_a()
    if stage in ("all", "modeB"):
        stage_mode_b()

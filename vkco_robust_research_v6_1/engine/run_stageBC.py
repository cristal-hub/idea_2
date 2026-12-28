"""Stage B/C runner for V6.1: isolated fix-variant reruns on the SAME
grid, dates and folds as V6 (protocol of stageA_reproduce.py).

Variants (exactly per ТЗ §3-Этап B):
  ORIGINAL  — all flags off, engine semantics = V6 (reproduces V6 numbers)
  X1_ONLY   — only x1_fix (+entry_base_fix, part of the X1 stop fix)
  OTHER_ONLY— everything except the X1 fix (peak, mid, warmup-hist, reclaim)
  ALL       — all fixes (V6.1)
Cost stress (Этап C): ALL at cost_mult 1.5 and 2.0.

Speed: tick files are parsed once into a process-local cache; two worker
processes each handle a disjoint half of the (config, fold, segment, day)
work via a simple shard index; outputs merged deterministically.

Usage: python3 run_stageBC.py <variant> <shard 0|1> [cost_mult]
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time as time_mod
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(V61 / "engine"))
from v61_engine import V61Engine, default_exit, load_ticks, prior_trading_days  # noqa: E402

DIAG_DAYS = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}

VARIANT_FLAGS = {
    "ORIGINAL":  dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
                      mid_fix=False, warmup_hist_fix=False, reclaim_fix=False),
    "X1_ONLY":   dict(x1_fix=True, entry_base_fix=True, peak_fix=False,
                      mid_fix=False, warmup_hist_fix=False, reclaim_fix=False),
    "OTHER_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=True,
                       mid_fix=True, warmup_hist_fix=True, reclaim_fix=True),
    "ALL":       dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                      mid_fix=True, warmup_hist_fix=True, reclaim_fix=True),
}

_tick_cache = {}
_warm_cache = {}


def full_session_days():
    from datetime import datetime, timedelta
    days = []
    d = datetime(2026, 8, 24).date()
    end = datetime(2026, 12, 25).date()
    while d <= end:
        iso = d.isoformat()
        tp = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{iso}.csv"
        cp = ROOT / "data" / "candles" / f"VKCO_1m_{iso}.csv"
        if tp.exists() and cp.exists() and iso not in DIAG_DAYS:
            days.append(iso)
        d += timedelta(days=1)
    return days


def make_folds(days):
    folds = []
    start = 0
    min_train, val_len, test_len, step = 30, 15, 16, 16
    while start + min_train + val_len + test_len <= len(days):
        folds.append({
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:start + min_train + val_len + test_len],
        })
        start += step
    if start + min_train + val_len < len(days):
        folds.append({
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:],
        })
    return folds


def get_ticks(day):
    if day not in _tick_cache:
        _tick_cache[day] = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
    return _tick_cache[day]


def get_warm(day):
    if day not in _warm_cache:
        _warm_cache[day] = prior_trading_days(day, k=10)
    return _warm_cache[day]


def run_config_on_days(cfg, days, flags, cost_mult=1.0):
    exit_cfg = default_exit(cfg["exit"])
    trades = []
    for day in days:
        eng = V61Engine(cfg["entry"], exit_cfg, get_warm(day), cost_mult=cost_mult,
                        **flags)
        eng.run_day(get_ticks(day))
        for t in eng.trades_list():
            t["date"] = day
            trades.append(t)
    return trades


def metrics(trades):
    if not trades:
        return {"trades": 0, "net": 0.0, "gross": 0.0, "pf": None,
                "winrate": None, "expectancy": 0.0, "max_dd": 0.0,
                "worst_day": 0.0, "top1_share": None, "top5_share": None,
                "avg_dur": None}
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    by_day = {}
    for t in trades:
        by_day[t["date"]] = by_day.get(t["date"], 0.0) + t["net"]
    day_nets = sorted(by_day.values(), reverse=True)
    eq, peak, dd = 0.0, 0.0, 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    pos_total = sum(x for x in day_nets if x > 0)
    durs = [t["duration_sec"] for t in trades if t["duration_sec"] is not None]
    return {
        "trades": len(nets), "net": round(sum(nets), 4),
        "gross": round(sum(t["gross"] for t in trades), 4),
        "pf": round(gw / gl, 4) if gl > 0 else None,
        "winrate": round(len(wins) / len(nets), 4),
        "expectancy": round(sum(nets) / len(nets), 4),
        "max_dd": round(dd, 4),
        "worst_day": round(min(day_nets), 4) if day_nets else 0.0,
        "top1_share": round(day_nets[0] / pos_total, 4) if pos_total > 0 else None,
        "top5_share": round(sum(day_nets[:5]) / pos_total, 4) if pos_total > 0 else None,
        "avg_dur": round(sum(durs) / len(durs), 1) if durs else None,
    }


def main():
    variant = sys.argv[1]
    shard = int(sys.argv[2])
    cost_mult = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0
    flags = VARIANT_FLAGS[variant]
    tag = variant if cost_mult == 1.0 else f"{variant}_x{cost_mult:g}"
    outdir = V61 / "results" / "stageBC" / tag
    outdir.mkdir(parents=True, exist_ok=True)
    grid = json.load(open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]
    days = full_session_days()
    folds = make_folds(days)
    t0 = time_mod.time()
    fm = []
    all_trades = {}
    # shard by (config index) — each worker does full folds for its configs
    for ci, cfg in enumerate(grid):
        if ci % 2 != shard:
            continue
        for k, fo in enumerate(folds):
            for seg_name, seg in (("val", fo["val"]), ("test", fo["test"])):
                trades = run_config_on_days(cfg, seg, flags, cost_mult)
                m = metrics(trades)
                fm.append({"config": cfg["id"], "fold": k, "segment": seg_name, **m})
                for t in trades:
                    all_trades.setdefault(cfg["id"], []).append(
                        {**t, "fold": k, "segment": seg_name})
        print(f"[{tag} shard{shard}] {cfg['id']} done {time_mod.time()-t0:.0f}s",
              flush=True)
    (outdir / f"fold_metrics_shard{shard}.csv").write_text(
        "", encoding="utf-8")
    if fm:
        with (outdir / f"fold_metrics_shard{shard}.csv").open("w", newline="",
                                                              encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(fm[0].keys()))
            w.writeheader()
            w.writerows(fm)
    for cid, trs in all_trades.items():
        safe = cid.replace("/", "_")
        with (outdir / f"trades_{safe}_shard{shard}.csv").open("w", newline="",
                                                               encoding="utf-8-sig") as f:
            if trs:
                w = csv.DictWriter(f, fieldnames=list(trs[0].keys()))
                w.writeheader()
                w.writerows(trs)
            else:
                f.write("no_trades\n")
    print(f"[{tag} shard{shard}] DONE {time_mod.time()-t0:.0f}s rows={len(fm)}",
          flush=True)


if __name__ == "__main__":
    main()

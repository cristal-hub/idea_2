"""V6.1 checkpointed compute orchestrator (ТЗ §12).

One queue process + one worker process = 2 cores saturated with zero
contention. Workers pull (variant, config, fold, segment) tasks from a
persistent task file; every finished (day-level) result is appended to a
per-task checkpoint file, so a sandbox recycle only loses the day in
flight. Results are deduplicated: each UNIQUE day is simulated once per
variant (51 unique days per variant instead of 71 with overlaps), then
fold metrics are composed from day files.

Layout:
  results/compute/<variant>/day_<config>__<day>.json   one day's trades
  results/compute/<variant>/tasks.done                 finished task ids
  logs/compute_<variant>.log

Usage:
  python3 run_compute.py queue <variant>        # build task list (fast)
  python3 run_compute.py worker <variant>       # process tasks w/ resume
  python3 run_compute.py aggregate <variant>    # fold metrics + trades CSVs
Variants: ORIGINAL | X1_ONLY | OTHER_ONLY | ALL | FIX02_ONLY | FIX03_ONLY |
          FIX04_ONLY | FIX05_ONLY | STRESS_x1.5 | STRESS_x2.0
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
from run_stageBC import make_folds, full_session_days  # noqa: E402

VARIANT_FLAGS = {
    #                x1   base  peak  mid  warm  reclaim   cost_mult
    "ORIGINAL":   dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
                       mid_fix=False, warmup_hist_fix=False, reclaim_fix=False, cost_mult=1.0),
    "X1_ONLY":    dict(x1_fix=True,  entry_base_fix=True,  peak_fix=False,
                       mid_fix=False, warmup_hist_fix=False, reclaim_fix=False, cost_mult=1.0),
    "OTHER_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=True,
                       mid_fix=True, warmup_hist_fix=True, reclaim_fix=True, cost_mult=1.0),
    "ALL":        dict(x1_fix=True,  entry_base_fix=True,  peak_fix=True,
                       mid_fix=True, warmup_hist_fix=True, reclaim_fix=True, cost_mult=1.0),
    "FIX02_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=True,
                       mid_fix=False, warmup_hist_fix=False, reclaim_fix=False, cost_mult=1.0),
    "FIX03_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
                       mid_fix=True, warmup_hist_fix=False, reclaim_fix=False, cost_mult=1.0),
    "FIX04_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
                       mid_fix=False, warmup_hist_fix=False, reclaim_fix=True, cost_mult=1.0),
    "FIX05_ONLY": dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
                       mid_fix=False, warmup_hist_fix=True, reclaim_fix=False, cost_mult=1.0),
    "STRESS_x1.5": dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                        mid_fix=True, warmup_hist_fix=True, reclaim_fix=True, cost_mult=1.5),
    "STRESS_x2.0": dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                        mid_fix=True, warmup_hist_fix=True, reclaim_fix=True, cost_mult=2.0),
}

CONFIG_SUBSET = None  # None = full grid; list of ids for diagnostics


def get_grid(subset=None):
    grid = json.load(open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]
    if subset:
        grid = [c for c in grid if c["id"] in subset]
    return grid


def task_list(variant, subset=None):
    """Unique (config, day) pairs over val+test segments of all folds."""
    grid = get_grid(subset)
    days = full_session_days()
    folds = make_folds(days)
    seg_days = {}
    for k, fo in enumerate(folds):
        for seg in ("val", "test"):
            for d in fo[seg]:
                seg_days.setdefault(d, set()).add((k, seg))
    tasks = []
    for cfg in grid:
        for d in days:
            if d in seg_days:
                tasks.append((cfg["id"], d))
    return tasks, seg_days


def queue(variant, subset=None):
    outdir = V61 / "results" / "compute" / variant
    outdir.mkdir(parents=True, exist_ok=True)
    tasks, seg_days = task_list(variant, subset)
    with (outdir / "tasks.json").open("w") as f:
        json.dump({"tasks": [[c, d] for c, d in tasks],
                   "seg_days": {d: sorted(list(v)) for d, v in seg_days.items()}}, f)
    print(f"queued {len(tasks)} (config,day) tasks for {variant}")


def worker(variant, shard=0, nshards=2):
    outdir = V61 / "results" / "compute" / variant
    if not (outdir / "tasks.json").exists():
        queue(variant, CONFIG_SUBSET)
    spec = json.load(open(outdir / "tasks.json"))
    tasks = [tuple(t) for t in spec["tasks"]]
    flags = {k: v for k, v in VARIANT_FLAGS[variant].items() if k != "cost_mult"}
    cost_mult = VARIANT_FLAGS[variant].get("cost_mult", 1.0)
    done = set()
    if (outdir / "tasks.done").exists():
        done = {tuple(json.loads(l)) for l in (outdir / "tasks.done").read_text().splitlines() if l}
    mine = [t for i, t in enumerate(tasks) if i % nshards == shard]
    grid = {c["id"]: c for c in get_grid(CONFIG_SUBSET)}
    tick_cache = {}
    warm_cache = {}
    t0 = time_mod.time()
    ndone = 0
    for cid, day in mine:
        key = (cid, day)
        if key in done:
            continue
        if day not in tick_cache:
            tick_cache[day] = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
            if len(tick_cache) > 6:
                tick_cache.pop(next(iter(tick_cache)), None)
        if day not in warm_cache:
            warm_cache[day] = prior_trading_days(day, k=10)
        cfg = grid[cid]
        eng = V61Engine(cfg["entry"], default_exit(cfg["exit"]), warm_cache[day],
                        cost_mult=cost_mult, **flags)
        eng.run_day(tick_cache[day])
        trades = eng.trades_list()
        tmp = outdir / f".tmp_{cid}__{day}.json"
        tmp.write_text(json.dumps({"cid": cid, "day": day, "trades": trades}))
        os.replace(tmp, outdir / f"day_{cid}__{day}.json")
        with (outdir / "tasks.done").open("a") as f:
            f.write(json.dumps(key) + "\n")
        ndone += 1
        if ndone % 25 == 0:
            el = time_mod.time() - t0
            print(f"[{variant} w{shard}] {ndone}/{len(mine)} done, {el:.0f}s, "
                  f"eta {el/ndone*(len(mine)-ndone):.0f}s", flush=True)
    print(f"[{variant} w{shard}] WORKER DONE {ndone} new in {time_mod.time()-t0:.0f}s",
          flush=True)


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
    return {"trades": len(nets), "net": round(sum(nets), 4),
            "gross": round(sum(t["gross"] for t in trades), 4),
            "pf": round(gw / gl, 4) if gl > 0 else None,
            "winrate": round(len(wins) / len(nets), 4),
            "expectancy": round(sum(nets) / len(nets), 4),
            "max_dd": round(dd, 4),
            "worst_day": round(min(day_nets), 4) if day_nets else 0.0,
            "top1_share": round(day_nets[0] / pos_total, 4) if pos_total > 0 else None,
            "top5_share": round(sum(day_nets[:5]) / pos_total, 4) if pos_total > 0 else None,
            "avg_dur": round(sum(durs) / len(durs), 1) if durs else None}


def aggregate(variant):
    outdir = V61 / "results" / "compute" / variant
    spec = json.load(open(outdir / "tasks.json"))
    seg_days = {d: [tuple(x) for x in v] for d, v in spec["seg_days"].items()}
    days = full_session_days()
    folds = make_folds(days)
    grid = get_grid()
    fm = []
    all_trades = {}
    missing = []
    for k, fo in enumerate(folds):
        for cfg in grid:
            if not (outdir / f"day_{cfg['id']}__{fo['val'][0]}.json").exists() and \
               CONFIG_SUBSET is None:
                pass
            for seg_name, seg in (("val", fo["val"]), ("test", fo["test"])):
                trades = []
                for d in seg:
                    f = outdir / f"day_{cfg['id']}__{d}.json"
                    if f.exists():
                        for t in json.loads(f.read_text())["trades"]:
                            trades.append({**t, "date": d, "fold": k, "segment": seg_name})
                    elif CONFIG_SUBSET is None or cfg["id"] in (CONFIG_SUBSET or []):
                        missing.append(str(f.name))
                m = metrics(trades)
                fm.append({"config": cfg["id"], "fold": k, "segment": seg_name, **m})
                for t in trades:
                    all_trades.setdefault(cfg["id"], []).append(t)
    res = V61 / "results" / f"stage_{variant}"
    res.mkdir(exist_ok=True)
    with (res / "fold_metrics.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fm[0].keys()))
        w.writeheader()
        w.writerows(fm)
    for cid, trs in all_trades.items():
        safe = cid.replace("/", "_")
        with (res / f"trades_{safe}.csv").open("w", newline="", encoding="utf-8-sig") as f:
            if trs:
                w = csv.DictWriter(f, fieldnames=list(trs[0].keys()))
                w.writeheader()
                w.writerows(trs)
            else:
                f.write("no_trades\n")
    if missing:
        uniq = sorted(set(missing))
        print(f"WARNING {variant}: {len(uniq)} missing day files, e.g. {uniq[:3]}")
    print(f"aggregate {variant}: {len(fm)} rows -> {res}")


if __name__ == "__main__":
    mode = sys.argv[1]
    variant = sys.argv[2] if len(sys.argv) > 2 else "ALL"
    shard = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    if mode == "queue":
        queue(variant)
    elif mode == "worker":
        worker(variant, shard)
    elif mode == "aggregate":
        aggregate(variant)

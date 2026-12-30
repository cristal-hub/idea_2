"""FIXED copy of vkco_robust_research_v6_1/engine/perm_sensitivity.py.
The original file is NOT modified; this copy carries the fixes required by
ТЗ §5 («проверить корректность модулей, исправить обнаруженные ошибки»)
and runs on the full dataset:

FIX-1 (real bug): collect() called eng.trades_list() TWICE — the date tag
      was applied to the dicts of the FIRST call, while out.extend() took
      the dicts of the SECOND (fresh) call -> 'date' was lost in outputs.
      Now: tag once, extend the same list.
FIX-2: the missing grid.json dependency is restored (RECONSTRUCTED file at
      vkco_robust_research_v6/cfg/grid.json, verified trade-by-trade
      against saved V6.1 trades for the 6 configs used here).
FIX-3: fast npz-based tick loader injected (semantics identical to
      v61_engine.load_ticks: file order, EXCHANGE rows, stable ts sort).
FIX-4: optional config sharding (--shard i n) for parallel execution;
      partial outputs merged by merge_perm.py.

Everything else (policies base/reversed/conservative, 20 seeds, configs,
folds, metric formulas) is verbatim from the original.
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(V61 / "engine"))
from v61_engine import V61Engine, Tick, default_exit, prior_trading_days  # noqa: E402
from run_stageBC import make_folds, full_session_days  # noqa: E402

FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)
ORIG = dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
            mid_fix=False, warmup_hist_fix=False, reclaim_fix=False)

GRID = {c["id"]: c for c in json.load(
    open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]}

PICKS_FILE = V61 / "results" / "stageD" / "ALL_fold_picks.csv"

import numpy as np  # FIX-3: fast loader


def fast_load_ticks(path) -> list:
    """Identical semantics to v61_engine.load_ticks, via the npz cache."""
    day = str(path).replace(".csv", "").split("VKCO_ticks_")[-1]
    npz = ROOT / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz"
    if not npz.exists():
        from v61_engine import load_ticks as _lt
        return _lt(Path(path))
    z = np.load(npz)
    ts_us, price = z["ts_us"], z["price"]
    from datetime import datetime, timezone
    out = []
    for us, p in zip(ts_us.tolist(), price.tolist()):
        out.append(Tick(datetime.fromtimestamp(us / 1e6, tz=timezone.utc), p, 1))
    return out


def permute(ticks, policy, seed=None):
    if policy == "base":
        return ticks
    rng = random.Random(seed) if seed is not None else None
    out = list(ticks)
    i, n = 0, len(out)
    while i < n:
        j = i + 1
        while j < n and out[j].ts == out[i].ts:
            j += 1
        seg = out[i:j]
        if policy == "reversed":
            seg = seg[::-1]
        elif policy == "rand":
            rng.shuffle(seg)
        out[i:j] = seg
        i = j
    return out


def collect(cfg_id, days, policy, seed, flags, batch_policy="last"):
    cfg = GRID[cfg_id]
    out = []
    for day in days:
        ticks = fast_load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
        if policy != "base":
            ticks = permute(ticks, policy, seed)
        eng = V61Engine(cfg["entry"], default_exit(cfg["exit"]),
                        prior_trading_days(day, k=10),
                        batch_close_policy=batch_policy, **flags)
        eng.run_day(ticks)
        trades = eng.trades_list()
        for t in trades:                       # FIX-1: tag the SAME list
            t["date"] = day
        out.extend(trades)
    return out


def m_trades(trades):
    nets = [t["net"] for t in trades]
    eq, peak, dd = 0.0, 0.0, 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    wins = sum(1 for x in nets if x > 0)
    gl = abs(sum(x for x in nets if x <= 0))
    gw = sum(x for x in nets if x > 0)
    return {"trades": len(nets), "net": round(sum(nets), 4),
            "pf": round(gw / gl, 4) if gl > 0 else None,
            "max_dd": round(dd, 4)}


def main():
    shard_i = shard_n = 0
    if len(sys.argv) > 3 and sys.argv[1] == "--shard":
        shard_i, shard_n = int(sys.argv[2]), int(sys.argv[3])
    outdir = V61 / "results" / "perm_sensitivity"
    outdir.mkdir(parents=True, exist_ok=True)
    days = full_session_days()
    folds = make_folds(days)
    seg_days = []
    for fo in folds:
        seg_days.extend(fo["val"])
        seg_days.extend(fo["test"])
    seg_days = sorted(set(seg_days))

    configs = ["F4_n60_x1", "F5_a_x1", "V3_baseline_imit_x1"]
    picks = []
    if PICKS_FILE.exists():
        with open(PICKS_FILE, newline="", encoding="utf-8-sig") as f:
            picks = [r["picked_config"] for r in csv.DictReader(f)]
    for p in picks:
        if p not in configs:
            configs.append(p)
    print("configs:", configs)
    if shard_n:
        configs = [c for idx, c in enumerate(configs) if idx % shard_n == shard_i]
        print(f"shard {shard_i}/{shard_n} configs:", configs)

    runs = []
    for cid in configs:
        base_trades = collect(cid, seg_days, "base", None, FIXED)
        base_keys = {(t["entry_time"], t["entry_price"]) for t in base_trades}
        runs.append({"config": cid, "policy": "base", "seed": "",
                     **m_trades(base_trades),
                     "entries_matching_base": len(base_keys),
                     "entries_changed": 0})
        tr = collect(cid, seg_days, "reversed", None, FIXED)
        keys = {(t["entry_time"], t["entry_price"]) for t in tr}
        runs.append({"config": cid, "policy": "reversed", "seed": "",
                     **m_trades(tr),
                     "entries_matching_base": len(keys & base_keys),
                     "entries_changed": len(keys - base_keys)})
        tr = collect(cid, seg_days, "base", None, FIXED,
                     batch_policy="conservative")
        keys = {(t["entry_time"], t["entry_price"]) for t in tr}
        runs.append({"config": cid, "policy": "conservative", "seed": "",
                     **m_trades(tr),
                     "entries_matching_base": len(keys & base_keys),
                     "entries_changed": len(keys - base_keys)})
        for seed in range(1, 21):
            tr = collect(cid, seg_days, "rand", seed, FIXED)
            keys = {(t["entry_time"], t["entry_price"]) for t in tr}
            runs.append({"config": cid, "policy": "rand", "seed": seed,
                         **m_trades(tr),
                         "entries_matching_base": len(keys & base_keys),
                         "entries_changed": len(keys - base_keys)})
            if seed % 5 == 0:
                print(f"{cid}: rand seed {seed} done", flush=True)
    suffix = f"_shard{shard_i}" if shard_n else ""
    with (outdir / f"perm_runs{suffix}.csv").open("w", newline="",
                                                  encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(runs[0].keys()))
        w.writeheader()
        w.writerows(runs)
    print("perm sensitivity done", flush=True)


if __name__ == "__main__":
    main()

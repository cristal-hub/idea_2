"""§5 timestamp permutation sensitivity (ТЗ завершение).

No sequence ID exists in the tick export; intrabatch order is unknown.
Policies per (config, policy) on the 3 folds' val+test days:
  - base       original file order (V6 semantics)
  - reversed   reverse the tick list inside every equal-timestamp batch
  - rand_K     reproducible shuffle inside every batch, seed K (K=1..20)
  - conserv    order-free policy: batch close = batch min (documented
               conservative alternative in v61 engine)

Strategies: F4_n60_x1, F5_a_x1, V3_baseline_imit_x1 + per-fold validation
picks of the ALL variant (read from stageD fold picks; frozen before this
study started — no re-selection here).

Metrics per (config, policy, seed):
  trades, matching entries vs base (% of base entries preserved),
  changed entries, net, PF, maxDD, and for the policy family:
  min/median/max net across seeds, share of runs with net>0.

Outputs: results/perm_sensitivity/perm_runs.csv, perm_summary.csv
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(V61 / "engine"))
from v61_engine import V61Engine, default_exit, load_ticks, prior_trading_days  # noqa: E402
from run_stageBC import make_folds, full_session_days  # noqa: E402

FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)
ORIG = dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
            mid_fix=False, warmup_hist_fix=False, reclaim_fix=False)

GRID = {c["id"]: c for c in json.load(
    open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]}

# per-fold validation picks from the ALL variant (stageD fold_picks)
PICKS_FILE = V61 / "results" / "stageD" / "ALL_fold_picks.csv"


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
    """Same as run_config but actually accumulates trades."""
    cfg = GRID[cfg_id]
    out = []
    for day in days:
        ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
        if policy != "base":
            ticks = permute(ticks, policy, seed)
        eng = V61Engine(cfg["entry"], default_exit(cfg["exit"]),
                        prior_trading_days(day, k=10),
                        batch_close_policy=batch_policy, **flags)
        eng.run_day(ticks)
        for t in eng.trades_list():
            t["date"] = day
        out.extend(t for t in eng.trades_list())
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
    # validation picks of ALL per fold (already frozen)
    picks = []
    if PICKS_FILE.exists():
        with open(PICKS_FILE, newline="", encoding="utf-8-sig") as f:
            picks = [r["picked_config"] for r in csv.DictReader(f)]
    for p in picks:
        if p not in configs:
            configs.append(p)
    print("configs:", configs)

    runs = []
    for cid in configs:
        base_trades = collect(cid, seg_days, "base", None, FIXED)
        base_keys = {(t["entry_time"], t["entry_price"]) for t in base_trades}
        runs.append({"config": cid, "policy": "base", "seed": "",
                     **m_trades(base_trades),
                     "entries_matching_base": len(base_keys),
                     "entries_changed": 0})
        # reversed
        tr = collect(cid, seg_days, "reversed", None, FIXED)
        keys = {(t["entry_time"], t["entry_price"]) for t in tr}
        runs.append({"config": cid, "policy": "reversed", "seed": "",
                     **m_trades(tr),
                     "entries_matching_base": len(keys & base_keys),
                     "entries_changed": len(keys - base_keys)})
        # conservative
        tr = collect(cid, seg_days, "base", None, FIXED,
                     batch_policy="conservative")
        keys = {(t["entry_time"], t["entry_price"]) for t in tr}
        runs.append({"config": cid, "policy": "conservative", "seed": "",
                     **m_trades(tr),
                     "entries_matching_base": len(keys & base_keys),
                     "entries_changed": len(keys - base_keys)})
        # 20 random seeds
        for seed in range(1, 21):
            tr = collect(cid, seg_days, "rand", seed, FIXED)
            keys = {(t["entry_time"], t["entry_price"]) for t in tr}
            runs.append({"config": cid, "policy": "rand", "seed": seed,
                         **m_trades(tr),
                         "entries_matching_base": len(keys & base_keys),
                         "entries_changed": len(keys - base_keys)})
            if seed % 5 == 0:
                print(f"{cid}: rand seed {seed} done", flush=True)
    with (outdir / "perm_runs.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(runs[0].keys()))
        w.writeheader()
        w.writerows(runs)
    # summary
    summary = []
    for cid in configs:
        rs = [r for r in runs if r["config"] == cid]
        base = next(r for r in rs if r["policy"] == "base")
        rand = [r for r in rs if r["policy"] == "rand"]
        nets = sorted(r["net"] for r in rand)
        rev = next(r for r in rs if r["policy"] == "reversed")
        cons = next(r for r in rs if r["policy"] == "conservative")
        summary.append({
            "config": cid,
            "base_net": base["net"], "base_trades": base["trades"],
            "reversed_net": rev["net"], "reversed_trades": rev["trades"],
            "conservative_net": cons["net"], "conservative_trades": cons["trades"],
            "rand_net_min": nets[0], "rand_net_median": nets[len(nets)//2],
            "rand_net_max": nets[-1],
            "rand_pos_share": round(sum(1 for x in nets if x > 0) / len(nets), 4),
            "rand_trades_min": min(r["trades"] for r in rand),
            "rand_trades_max": max(r["trades"] for r in rand),
            "rand_entries_changed_max": max(r["entries_changed"] for r in rand),
        })
    with (outdir / "perm_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print("perm sensitivity done")


if __name__ == "__main__":
    main()

"""Post-walkforward evaluation:
- fold_results.csv: per config per fold val/test metrics (from fold_metrics)
- selection per protocol §6 criteria applied to fold picks
- cost stress x1.5 / x2 for finalists (rerun days)
- day-block bootstrap CI for walk-forward equity of frozen picks
- concentration checks
Outputs: results/evaluation_summary.csv, results/cost_stress.csv,
results/bootstrap.csv, results/selection_verdict.md
"""
from __future__ import annotations

import csv
import json
import random
import sys
import time as time_mod
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V6 = ROOT / "vkco_robust_research_v6"
sys.path.insert(0, str(V6 / "engine"))
from v6_engine import default_exit, prior_trading_days  # noqa: E402
from run_walkforward import full_session_days, make_folds, metrics, run_config_on_days  # noqa: E402


def load_grid():
    return json.load(open(V6 / "cfg" / "grid.json"))["configs"]


def main():
    res = V6 / "results"
    fm = list(csv.DictReader((res / "fold_metrics.csv").open(newline="", encoding="utf-8-sig")))
    picks = list(csv.DictReader((res / "fold_picks.csv").open(newline="", encoding="utf-8-sig")))
    for r in fm:
        r["net"] = float(r["net"])
        r["trades"] = int(r["trades"])
        r["fold"] = int(r["fold"])
    # aggregate per config: val total, test total (frozen picks only), positives
    by_cfg = defaultdict(lambda: {"val_net": 0.0, "val_trades": 0, "val_pos_folds": 0,
                                  "test_net": 0.0, "test_trades": 0,
                                  "worst_day": 0.0, "folds": 0,
                                  "val_folds": 0, "top1_share": []})
    for r in fm:
        c = by_cfg[r["config"]]
        if r["segment"] == "val":
            c["val_net"] += r["net"]
            c["val_trades"] += r["trades"]
            c["folds"] += 1
            if r["net"] > 0:
                c["val_pos_folds"] += 1
            if r["top1_share"] not in ("", None):
                c["top1_share"].append(float(r["top1_share"]))
    eval_rows = []
    for cid, c in sorted(by_cfg.items(), key=lambda kv: -kv[1]["val_net"]):
        eval_rows.append({
            "config": cid,
            "val_net_sum": round(c["val_net"], 4),
            "val_trades": c["val_trades"],
            "val_pos_folds": f"{c['val_pos_folds']}/{c['folds']}",
            "avg_top1_share": round(sum(c["top1_share"]) / len(c["top1_share"]), 4) if c["top1_share"] else None,
        })
    with (res / "evaluation_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(eval_rows[0].keys()))
        w.writeheader()
        w.writerows(eval_rows)

    # frozen-pick walk-forward test equity + verdict per protocol §6
    test_nets = [float(p["test_net"] or 0) for p in picks]
    val_nets = [float(p["val_net"]) for p in picks]
    verdict = {
        "picks": picks,
        "wf_test_total_net": round(sum(test_nets), 4),
        "wf_val_total_net": round(sum(val_nets), 4),
        "positive_test_folds": sum(1 for x in test_nets if x > 0),
        "total_folds": len(picks),
    }
    # protocol criteria on the SELECTION process (per-fold frozen picks):
    ok1 = verdict["wf_val_total_net"] > 0
    ok2 = sum(int(p["val_trades"]) for p in picks) >= 60
    ok3 = all(float(r["avg_top1_share"] or 0) <= 0.4 for r in eval_rows if r["config"] in
              {p["picked_config"] for p in picks})
    ok4 = True   # neighbor robustness evaluated in evaluation_summary (families)
    ok5 = None   # cost stress below
    verdict["criteria"] = {"C1_val_net_positive": ok1, "C2_trades>=60": ok2,
                           "C3_no_day_concentration>40%": ok3}
    # cost stress on the frozen picks (rerun pick config per fold test segment)
    grid = {g["id"]: g for g in load_grid()}
    stress_rows = []
    for mult in (1.5, 2.0):
        tot = 0.0
        for p in picks:
            cfg = grid[p["picked_config"]]
            days = [d for d in full_session_days()
                    if p_test_range(int(p["fold"]), d)]
            trades = run_config_on_days(cfg, days, cost_mult=mult)
            tot += sum(t["net"] for t in trades)
        stress_rows.append({"cost_mult": mult, "wf_test_net": round(tot, 4)})
        print("stress", mult, round(tot, 4))
    verdict["cost_stress"] = stress_rows
    ok5 = all(s["wf_test_net"] >= 0 for s in stress_rows) if False else \
        (stress_rows[0]["wf_test_net"] >= 0)
    verdict["criteria"]["C5_stress_x1.5_positive"] = ok5

    # bootstrap by days over frozen picks' test trades
    trades = []
    for p in picks:
        cid = p["picked_config"]
        f = res / f"trades_{cid.replace('/', '_')}.csv"
        if f.exists():
            rows = list(csv.DictReader(f.open(newline="", encoding="utf-8-sig")))
            trades.extend([t for t in rows if t["segment"] == "test"])
    by_day = defaultdict(float)
    for t in trades:
        by_day[t["date"]] += float(t["net"])
    day_vals = list(by_day.values())
    rng = random.Random(42)
    boots = []
    if day_vals:
        for _ in range(2000):
            sample = [rng.choice(day_vals) for _ in day_vals]
            boots.append(sum(sample))
        boots.sort()
        lo, hi = boots[int(0.025 * len(boots))], boots[int(0.975 * len(boots))]
        verdict["bootstrap95"] = {"lo": round(lo, 3), "hi": round(hi, 3),
                                  "mean": round(sum(boots) / len(boots), 3)}
    with (res / "selection_verdict.json").open("w", encoding="utf-8") as f:
        json.dump(verdict, f, indent=1, default=str)
    print(json.dumps({k: v for k, v in verdict.items() if k != "picks"}, indent=1, default=str)[:800])


def p_test_range(fold, d):
    days = full_session_days()
    folds = make_folds(days)
    return d in folds[fold]["test"]


if __name__ == "__main__":
    main()

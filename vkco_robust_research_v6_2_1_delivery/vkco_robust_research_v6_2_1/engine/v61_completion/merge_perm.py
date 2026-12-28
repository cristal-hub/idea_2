"""Merge perm shard outputs into perm_runs.csv + perm_summary.csv
(reproduces the original main() summary logic over the merged shards)."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V61 = ROOT / "vkco_robust_research_v6_1"
OUT = V61 / "results" / "perm_sensitivity"

CONFIGS = ["F4_n60_x1", "F5_a_x1", "V3_baseline_imit_x1", "F3_macd_x1",
           "F2_nomacd_x1"]


def main():
    runs = []
    for sh in (0, 1):
        p = OUT / f"perm_runs_shard{sh}.csv"
        if not p.exists():
            print(f"missing {p}")
            continue
        with open(p, newline="", encoding="utf-8-sig") as f:
            runs.extend(list(csv.DictReader(f)))
    if not runs:
        print("no runs to merge")
        return
    with (OUT / "perm_runs.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(runs[0].keys()))
        w.writeheader()
        w.writerows(runs)
    summary = []
    for cid in CONFIGS:
        rs = [r for r in runs if r["config"] == cid]
        if not rs:
            continue
        base = next(r for r in rs if r["policy"] == "base")
        rand = [r for r in rs if r["policy"] == "rand"]
        nets = sorted(float(r["net"]) for r in rand)
        rev = next(r for r in rs if r["policy"] == "reversed")
        cons = next(r for r in rs if r["policy"] == "conservative")
        summary.append({
            "config": cid,
            "base_net": base["net"], "base_trades": base["trades"],
            "reversed_net": rev["net"], "reversed_trades": rev["trades"],
            "conservative_net": cons["net"],
            "conservative_trades": cons["trades"],
            "rand_net_min": nets[0],
            "rand_net_median": nets[len(nets) // 2],
            "rand_net_max": nets[-1],
            "rand_pos_share": round(sum(1 for x in nets if x > 0) / len(nets), 4),
            "rand_trades_min": min(int(r["trades"]) for r in rand),
            "rand_trades_max": max(int(r["trades"]) for r in rand),
            "rand_entries_changed_max": max(int(r["entries_changed"]) for r in rand),
        })
    with (OUT / "perm_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print(f"merged {len(runs)} runs; summary rows: {len(summary)}")


if __name__ == "__main__":
    main()

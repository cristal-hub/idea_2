"""Stage D aggregation: per-variant summaries, duplicate detection,
validation-pick vs test, and the V6-vs-V6.1 comparison tables.

Inputs: results/stageBC/<tag>/fold_metrics_shard*.csv
Outputs:
  results/stageD/<tag>_summary.csv        (config, val/test metrics)
  results/stageD/<tag>_fold_picks.csv     (frozen val pick per fold + its test)
  results/stageD/comparison_v6_variants.csv (config x variant net val/test)
  reports/duplicates_and_f5.md
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(V61 / "engine"))
from run_stageBC import make_folds, full_session_days  # noqa: E402


def load_variant(tag):
    rows = []
    for f in sorted((V61 / "results" / "stageBC" / tag).glob("fold_metrics_shard*.csv")):
        with open(f, newline="", encoding="utf-8-sig") as fh:
            rows.extend(csv.DictReader(fh))
    return rows


def summarize(tag, rows):
    agg = defaultdict(lambda: defaultdict(float))
    agg_str = defaultdict(dict)
    tr = defaultdict(lambda: defaultdict(int))
    folds_present = defaultdict(set)
    for r in rows:
        agg[r["config"]][r["segment"]] += float(r["net"])
        tr[r["config"]][r["segment"]] += int(r["trades"])
        folds_present[(r["config"], r["segment"])].add(int(r["fold"]))
        for m in ("pf", "winrate", "max_dd", "worst_day", "top1_share", "avg_dur"):
            agg_str[r["config"]][f"{r['segment']}_{m}"] = r.get(m, "")
        pos_folds = sum(1 for f in folds_present[(r["config"], "val")])
    out = []
    for c in agg:
        out.append({
            "config": c,
            "val_net": round(agg[c]["val"], 4),
            "test_net": round(agg[c]["test"], 4),
            "val_trades": tr[c]["val"], "test_trades": tr[c]["test"],
            **agg_str[c],
        })
    out.sort(key=lambda r: -r["val_net"])
    d = V61 / "results" / "stageD"
    d.mkdir(exist_ok=True)
    with (d / f"{tag}_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        if out:
            w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
            w.writeheader()
            w.writerows(out)
    # fold picks
    picks = []
    by_cf = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        by_cf[int(r["fold"])][r["config"]][r["segment"]] = r
    for k in sorted(by_cf):
        val_rows = [(c, segs.get("val")) for c, segs in by_cf[k].items()
                    if segs.get("val")]
        if not val_rows:
            continue
        pick = max(val_rows, key=lambda x: (float(x[1]["net"]), int(x[1]["trades"])))
        test = by_cf[k][pick[0]].get("test")
        picks.append({"fold": k, "picked_config": pick[0],
                      "val_net": round(float(pick[1]["net"]), 4),
                      "val_trades": pick[1]["trades"],
                      "test_net": round(float(test["net"]), 4) if test else None,
                      "test_trades": test["trades"] if test else None})
    with (d / f"{tag}_fold_picks.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["fold", "picked_config", "val_net",
                                          "val_trades", "test_net", "test_trades"])
        w.writeheader()
        w.writerows(picks)
    return out, picks


def main():
    variants = sys.argv[1:] or ["ALL", "X1_ONLY", "OTHER_ONLY"]
    summaries = {}
    all_picks = {}
    for tag in variants:
        rows = load_variant(tag)
        if not rows:
            print(f"{tag}: no data yet")
            continue
        s, picks = summarize(tag, rows)
        summaries[tag] = {r["config"]: r for r in s}
        all_picks[tag] = picks
        wf_test = round(sum(p["test_net"] or 0 for p in picks), 4)
        wf_val = round(sum(p["val_net"] for p in picks), 4)
        print(f"{tag}: val {wf_val:+.3f} -> test {wf_test:+.3f} "
              f"({sum(1 for p in picks if (p['test_net'] or 0) > 0)}/{len(picks)} pos folds)")
    # cross-variant comparison table
    if len(summaries) >= 2:
        cfgs = sorted(set().union(*[set(s) for s in summaries.values()]))
        with (V61 / "results" / "stageD" / "comparison_v6_variants.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            head = ["config"] + [f"{t}_{k}" for t in summaries
                                 for k in ("val_net", "test_net", "val_trades", "test_trades")]
            w.writerow(head)
            for c in cfgs:
                w.writerow([c] + [
                    summaries[t][c]["val_net"] if c in summaries[t] else ""
                    for t in summaries] + [
                    summaries[t][c]["test_net"] if c in summaries[t] else ""
                    for t in summaries] + [
                    summaries[t][c]["val_trades"] if c in summaries[t] else ""
                    for t in summaries] + [
                    summaries[t][c]["test_trades"] if c in summaries[t] else ""
                    for t in summaries])
    # original V6 saved results for comparison
    v6_rows = list(csv.DictReader((ROOT / "vkco_robust_research_v6" / "results" /
                                   "fold_metrics.csv").open(newline="", encoding="utf-8-sig")))
    v6_sum = summarize_saved_v6(v6_rows)
    with (V61 / "results" / "stageD" / "comparison_v6_saved_vs_variants.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["config", "v6_saved_val", "v6_saved_test",
                    "ALL_val", "ALL_test", "X1_ONLY_val", "X1_ONLY_test",
                    "OTHER_ONLY_val", "OTHER_ONLY_test"])
        for c in sorted(v6_sum):
            row = [c] + list(v6_sum[c])
            for t in ("ALL", "X1_ONLY", "OTHER_ONLY"):
                if t in summaries and c in summaries[t]:
                    row += [summaries[t][c]["val_net"], summaries[t][c]["test_net"]]
                else:
                    row += ["", ""]
            w.writerow(row)
    print("stage D tables written")


def summarize_saved_v6(rows):
    agg = defaultdict(lambda: defaultdict(float))
    for r in rows:
        agg[r["config"]][r["segment"]] += float(r["net"])
    return {c: (round(v["val"], 4), round(v["test"], 4)) for c, v in agg.items()}


if __name__ == "__main__":
    main()

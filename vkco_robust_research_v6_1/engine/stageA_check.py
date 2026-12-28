"""Stage A verification: ORIGINAL (v61 engine, ORIG flags) vs the SAVED V6
results (vkco_robust_research_v6/results/). Numeric diff per config×fold×
segment + trade-journal diff. Any mismatch must be explained.

Outputs:
  results/stageA_check/metrics_diff.csv
  results/stageA_check/trades_diff_summary.csv
  reports/stageA_reproduction.md (text)
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V61 = ROOT / "vkco_robust_research_v6_1"
V6 = ROOT / "vkco_robust_research_v6"


def load_metrics(path):
    rows = list(csv.DictReader(open(path, newline="", encoding="utf-8-sig")))
    return {(r["config"], int(r["fold"]), r["segment"]): r for r in rows}


def main():
    a = load_metrics(V61 / "results" / "stage_ORIGINAL" / "fold_metrics.csv")
    b = load_metrics(V6 / "results" / "fold_metrics.csv")
    keys = sorted(set(a) | set(b))
    mdiff = []
    n_exact = 0
    for k in keys:
        ra, rb = a.get(k), b.get(k)
        if ra is None or rb is None:
            mdiff.append({"config": k[0], "fold": k[1], "segment": k[2],
                          "field": "ROW", "v61": bool(ra), "v6": bool(rb),
                          "delta": ""})
            continue
        for field in ("trades", "net", "gross", "pf", "winrate", "expectancy",
                      "max_dd", "worst_day"):
            va = ra.get(field)
            vb = rb.get(field)
            if va == vb or va in ("", None) and vb in ("", None):
                continue
            try:
                fa, fb = float(va), float(vb)
                if abs(fa - fb) < 5e-5:
                    continue
                delta = round(fa - fb, 6)
            except (TypeError, ValueError):
                delta = f"{va} vs {vb}"
            mdiff.append({"config": k[0], "fold": k[1], "segment": k[2],
                          "field": field, "v61": va, "v6": vb, "delta": delta})
        if all(m.get("config") != k[0] or m.get("fold") != k[1] or
               m.get("segment") != k[2] for m in mdiff):
            n_exact += 1
    outdir = V61 / "results" / "stageA_check"
    outdir.mkdir(parents=True, exist_ok=True)
    with (outdir / "metrics_diff.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["config", "fold", "segment", "field",
                                         "v61", "v6", "delta"])
        w.writeheader()
        w.writerows(mdiff)
    print(f"metric diffs: {len(mdiff)} across {len(keys)} rows; "
          f"exact rows: {n_exact}")

    # trade journals
    tdiff = []
    for cfg in sorted({k[0] for k in keys}):
        fa = V61 / "results" / "stage_ORIGINAL" / f"trades_{cfg}.csv"
        fb = V6 / "results" / f"trades_{cfg}.csv"
        if not fa.exists() and not fb.exists():
            continue
        ta = list(csv.DictReader(open(fa, newline="", encoding="utf-8-sig"))) \
            if fa.exists() else []
        tb = list(csv.DictReader(open(fb, newline="", encoding="utf-8-sig"))) \
            if fb.exists() else []
        ka = {(t["entry_time"], t["entry_price"], t["exit_time"],
               t["exit_price"], t["exit_reason"]) for t in ta}
        kb = {(t["entry_time"], t["entry_price"], t["exit_time"],
               t["exit_price"], t["exit_reason"]) for t in tb}
        both = len(ka & kb)
        tdiff.append({"config": cfg, "v61_trades": len(ta), "v6_trades": len(tb),
                      "identical": both, "only_v61": len(ka - kb),
                      "only_v6": len(kb - ka)})
    with (outdir / "trades_diff_summary.csv").open("w", newline="",
                                                   encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["config", "v61_trades", "v6_trades",
                                          "identical", "only_v61", "only_v6"])
        w.writeheader()
        w.writerows(tdiff)
    bad = [r for r in tdiff if r["only_v61"] or r["only_v6"]
           or r["v61_trades"] != r["v6_trades"]]
    print(f"trade journal configs with diffs: {len(bad)}/{len(tdiff)}")
    for r in bad[:10]:
        print("  ", r)


if __name__ == "__main__":
    main()

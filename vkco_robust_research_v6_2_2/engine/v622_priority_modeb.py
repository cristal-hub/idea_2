"""V6.2.2 §4: Mode B re-run for the three PRIORITY configurations on the
full 81-day period, with strictly the original V6.2.1 parameters.

Configs (identical to V6.2.1 / the audit control table):
  F4_n60_x1 / BST     / X1
  F4_n60_x1 / BST_ATR / X1
  F5_a_x1   / FIX08   / X1

Outputs (this version's own results dir):
  results/modeB/trades_{fam}_{pol}_{v}.csv   (full trade log, V6.2.1 format)
  results/modeB/summary_modeB_priority.csv
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ENG = Path(__file__).resolve().parent
sys.path.insert(0, str(ENG))

from data_io import full_session_days, all_days_seg
from studies import run_mode_b_parallel
from metrics import metrics_from_trades

PRIORITY = [
    ("F4_n60_x1", "BST", "X1"),
    ("F4_n60_x1", "BST_ATR", "X1"),
    ("F5_a_x1", "FIX08", "X1"),
]


def main():
    days = full_session_days()
    assert len(days) == 81, f"expected 81 session days, got {len(days)}"
    seg = all_days_seg()
    outdir = ENG.parent / "results" / "modeB"
    outdir.mkdir(parents=True, exist_ok=True)
    tasks = [(fam, pol, v, {}, 1.0, day) for (fam, pol, v) in PRIORITY
             for day in days]
    res = run_mode_b_parallel(tasks, workers=2)
    summary = []
    for fam, pol, v in PRIORITY:
        trades = []
        for item in res:
            t = item["task"]
            if (t[0], t[1], t[2]) == (fam, pol, v):
                trades = item["trades"]
                break
        for t in trades:
            t["family"] = fam
            t["stop_policy"] = pol
            t["variant"] = v
            t["fold"], t["segment"] = seg.get(t["entry_ts"][:10], (None, None))
            t["mode"] = "B_sequential"
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        with (outdir / f"trades_{fam}_{pol}_{v}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
        m = metrics_from_trades(trades)
        summary.append({"family": fam, "stop_policy": pol, "variant": v,
                        **{k: m.get(k) for k in
                           ("trades", "net_pnl", "pf_str", "max_dd",
                            "winrate", "expectancy", "max_losing_streak",
                            "avg_hold_min", "total_commission",
                            "total_slippage")}})
        print(f"[modeB-priority] {fam}/{pol}/{v}: trades={m['trades']} "
              f"net={m['net_pnl']} pf={m['pf_str']} dd={m['max_dd']}",
              flush=True)
    with (outdir / "summary_modeB_priority.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print("[modeB-priority] DONE", flush=True)


if __name__ == "__main__":
    main()

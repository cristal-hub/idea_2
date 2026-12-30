"""V6.2.2 §9: cost stress for the three priority configurations.

Base costs unchanged from V6.2.1: commission 0.0005/side, slippage
0.0002/side.  Scenarios: exact re-simulation at 1.0x (MANDATORY control ==
Mode B), 1.5x, 2.0x.  Strategy parameters are NEVER changed between
scenarios.  Commission/slippage influence is shown separately:

  * totals recorded at 1.0x from trade logs (commission vs slippage);
  * decomposed analytic scenarios at 1.5x/2.0x on the fixed 1.0x trade
    set: commission-only and slippage-only (documented approximation —
    fills recomputed, trade set frozen).

Output: results/cost_stress/cost_stress.csv
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
sys.path.insert(0, str(ENG))

from data_io import full_session_days
from studies import run_sequential_day, run_mode_b_parallel
from metrics import metrics_from_trades

PRIORITY = [
    ("F4_n60_x1", "BST", "X1"),
    ("F4_n60_x1", "BST_ATR", "X1"),
    ("F5_a_x1", "FIX08", "X1"),
]
MULTS = (1.0, 1.5, 2.0)


def main():
    days = full_session_days()
    outdir = V622 / "results" / "cost_stress"
    outdir.mkdir(parents=True, exist_ok=True)
    tasks = [(fam, pol, v, {}, m, day)
             for (fam, pol, v) in PRIORITY for m in MULTS for day in days]
    res = run_mode_b_parallel(tasks, workers=2)
    agg = {}
    for item in res:
        t = item["task"]
        key = (t[0], t[1], t[2], t[4])
        agg.setdefault(key, []).extend(item["trades"])

    rows = []
    for (fam, pol, v) in PRIORITY:
        base = agg[(fam, pol, v, 1.0)]
        m1 = metrics_from_trades(base)
        # ---- 1.0x control vs the priority Mode B run (same engine, same
        # cost): must be identical
        ref = []
        p = V622 / "results" / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        with open(p, newline="", encoding="utf-8-sig") as f:
            ref = list(csv.DictReader(f))
        ok = (len(ref) == len(base) and
              abs(sum(float(r["net"]) for r in ref) -
                  sum(t["net"] for t in base)) <= 0.01)
        if not ok:
            raise RuntimeError(
                f"[cost 1.0x CONTROL] FAILED for {fam}/{pol}/{v}: "
                f"exact != Mode B")
        comm = sum(t["entry_commission"] + t["exit_commission"] for t in base)
        slip = sum(t["entry_slip"] + t["exit_slip"] for t in base)
        # analytic decomposition on the frozen 1.0x trade set
        def analytic(mult, scale_comm=1.0, scale_slip=1.0):
            c = 0.0005 * mult * scale_comm
            s = 0.0002 * mult * scale_slip
            tot = 0.0
            for t in base:
                dec = float(t["entry_decision_price"])
                raw = float(t["exit_raw_price"])
                fill_in = dec * (1 + s)
                fill_out = raw * (1 - s)
                tot += fill_out - fill_in - fill_in * c - fill_out * c
            return tot
        rows.append({"family": fam, "stop": pol, "variant": v,
                     "mult": 1.0, "trades": m1.get("trades"),
                     "net": m1.get("net_pnl"), "pf": m1.get("pf_str"),
                     "max_dd": m1.get("max_dd"),
                     "gross_pnl": m1.get("gross_pnl"),
                     "total_commission": round(comm, 4),
                     "total_slippage": round(slip, 4),
                     "control_vs_modeB": "IDENTICAL" if ok else "MISMATCH",
                     "analytic_both": round(analytic(1.0), 4),
                     "analytic_comm_only": None,
                     "analytic_slip_only": None})
        for mult in (1.5, 2.0):
            m = metrics_from_trades(agg[(fam, pol, v, mult)])
            rows.append({"family": fam, "stop": pol, "variant": v,
                         "mult": mult, "trades": m.get("trades"),
                         "net": m.get("net_pnl"), "pf": m.get("pf_str"),
                         "max_dd": m.get("max_dd"),
                         "gross_pnl": m.get("gross_pnl"),
                         "total_commission": round(comm * mult, 4),
                         "total_slippage": round(slip * mult, 4),
                         "control_vs_modeB": "",
                         "analytic_both": round(analytic(mult), 4),
                         "analytic_comm_only": round(
                             analytic(mult, scale_slip=0.0), 4),
                         "analytic_slip_only": round(
                             analytic(mult, scale_comm=0.0), 4)})
    with (outdir / "cost_stress.csv").open("w", newline="",
                                           encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("[cost-stress] 1.0x CONTROL passed; rows:", len(rows))


if __name__ == "__main__":
    main()

"""V6.2.2 §8: profit concentration for the three priority configurations.

For each config (Mode B trade logs of this re-run):
  total net; net without best 1/3/5 trades; share of positive profit taken
  by the best 1/3/5 trades; monthly result; walk-forward period result
  (fold/segment labels recorded per trade); max drawdown; max losing
  streak.  Special attention: F4_n60_x1/BST_ATR/X1 (one trade ~+42.18 RUB
  per the V6.2.1 audit).

Output: results/concentration/profit_concentration.csv (+ monthly detail)
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
sys.path.insert(0, str(ENG))

from metrics import max_drawdown

PRIORITY = [
    ("F4_n60_x1", "BST", "X1"),
    ("F4_n60_x1", "BST_ATR", "X1"),
    ("F5_a_x1", "FIX08", "X1"),
]


def iso_week(ts: str) -> str:
    d = datetime.fromisoformat(ts)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def main():
    outdir = V622 / "results" / "concentration"
    outdir.mkdir(parents=True, exist_ok=True)
    rows, monthly_rows, period_rows = [], [], []
    for fam, pol, v in PRIORITY:
        p = V622 / "results" / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        with open(p, newline="", encoding="utf-8-sig") as f:
            trades = list(csv.DictReader(f))
        nets = sorted((float(t["net"]) for t in trades), reverse=True)
        base = sum(nets)
        pos = sum(x for x in nets if x > 0)
        monthly = defaultdict(float)
        period = defaultdict(float)
        for t in trades:
            monthly[t["entry_ts"][:7]] += float(t["net"])
            period[f"{t.get('fold')}/{t.get('segment')}"] += float(t["net"])
        n1, n3, n5 = nets[:1], nets[:3], nets[:5]
        # max losing streak + max drawdown in chronological order
        chron = [float(t["net"]) for t in sorted(trades, key=lambda x: x["entry_ts"])]
        ml = cw = 0
        for x in chron:
            cw = cw + 1 if x <= 0 else 0
            ml = max(ml, cw)
        rows.append({
            "config": f"{fam}/{pol}/{v}",
            "trades": len(trades),
            "net": round(base, 4),
            "net_wo_best1": round(base - sum(n1), 4),
            "net_wo_best3": round(base - sum(n3), 4),
            "net_wo_best5": round(base - sum(n5), 4),
            "best1_share_of_positive": (round(n1[0] / pos, 4) if pos > 0
                                        else None),
            "best3_share_of_positive": (round(sum(n3) / pos, 4) if pos > 0
                                        else None),
            "best5_share_of_positive": (round(sum(n5) / pos, 4) if pos > 0
                                        else None),
            "best_trade_net": round(n1[0], 4),
            "best_trade_entry_ts": max(trades, key=lambda t: float(t["net"]))["entry_ts"],
            "max_dd": round(max_drawdown(chron), 4),
            "max_losing_streak": ml,
            "n_months_positive": sum(1 for x in monthly.values() if x > 0),
            "n_months_total": len(monthly),
        })
        for mth, val in sorted(monthly.items()):
            monthly_rows.append({"config": f"{fam}/{pol}/{v}",
                                 "month": mth, "net": round(val, 4)})
        for per, val in sorted(period.items()):
            period_rows.append({"config": f"{fam}/{pol}/{v}",
                                "fold/segment": per, "net": round(val, 4)})
    with (outdir / "profit_concentration.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with (outdir / "profit_by_month.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(monthly_rows[0].keys()))
        w.writeheader()
        w.writerows(monthly_rows)
    with (outdir / "profit_by_walkforward_period.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(period_rows[0].keys()))
        w.writeheader()
        w.writerows(period_rows)
    print("[concentration] done")
    for r in rows:
        print(f"  {r['config']}: net={r['net']} wo_best1={r['net_wo_best1']} "
              f"best1_share={r['best1_share_of_positive']} "
              f"best_trade={r['best_trade_net']} @ {r['best_trade_entry_ts']}")


if __name__ == "__main__":
    main()

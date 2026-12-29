"""V6.2.2 §4: trade-by-trade reconciliation of the priority Mode B configs
against the V6.2.1 control trade logs.

Compared per matched trade (ordered by entry_ts):
  entry_ts, entry_price, exit_ts, exit_price, exit_reason,
  initial_stop, final_stop, entry_commission, exit_commission,
  entry_slip, exit_slip, gross, net.

Output: results/reconciliation/trade_reconciliation.csv (one row per trade
with per-field match flags + overall status) and a summary printout.
Any mismatch is reported verbatim; nothing is tuned to match.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
sys.path.insert(0, str(ENG))

from data_io import ROOT

PRIORITY = [
    ("F4_n60_x1", "BST", "X1"),
    ("F4_n60_x1", "BST_ATR", "X1"),
    ("F5_a_x1", "FIX08", "X1"),
]
CONTROL_ROOTS = [                      # V6.2.1 trade logs (control)
    ROOT / "vkco_robust_research_v6_2_1" / "results" / "modeB",
    ROOT / "vkco_robust_research_v6_2_1_delivery" /
    "vkco_robust_research_v6_2_1" / "results" / "modeB",
]
FIELDS = ["entry_ts", "entry_price", "exit_ts", "exit_price", "exit_reason",
          "initial_stop", "final_stop", "entry_commission", "exit_commission",
          "entry_slip", "exit_slip", "gross", "net"]
FLOAT_TOL = 1e-6


def _control_path(fam, pol, v):
    for base in CONTROL_ROOTS:
        p = base / f"trades_{fam}_{pol}_{v}.csv"
        if p.exists():
            return p
    return None


def main() -> bool:
    outdir = V622 / "results" / "reconciliation"
    outdir.mkdir(parents=True, exist_ok=True)
    all_ok = True
    total = matched = 0
    for fam, pol, v in PRIORITY:
        new_p = V622 / "results" / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        ctrl_p = _control_path(fam, pol, v)
        with open(new_p, newline="", encoding="utf-8-sig") as f:
            new = list(csv.DictReader(f))
        if ctrl_p is None:
            print(f"[reconcile] {fam}/{pol}/{v}: NO CONTROL FOUND — skipped")
            all_ok = False
            continue
        with open(ctrl_p, newline="", encoding="utf-8-sig") as f:
            ctrl = list(csv.DictReader(f))
        n = min(len(new), len(ctrl))
        rows = []
        cfg_mismatch = 0
        for i in range(max(len(new), len(ctrl))):
            row = {"config": f"{fam}/{pol}/{v}", "trade_idx": i}
            if i >= len(ctrl):
                row.update({"status": "ONLY_IN_V622", "trade_idx": i})
                rows.append(row); cfg_mismatch += 1; continue
            if i >= len(new):
                row.update({"status": "ONLY_IN_CONTROL", "trade_idx": i})
                rows.append(row); cfg_mismatch += 1; continue
            a, b = ctrl[i], new[i]
            diffs = []
            for k in FIELDS:
                va, vb = a.get(k), b.get(k)
                if va is None or vb is None:
                    diffs.append(k); continue
                try:
                    same = abs(float(va) - float(vb)) <= FLOAT_TOL
                except (TypeError, ValueError):
                    same = str(va) == str(vb)
                if not same:
                    diffs.append(k)
            row.update({"status": "MATCH" if not diffs else "MISMATCH",
                        **{f"{k}_ctrl": a.get(k) for k in FIELDS},
                        **{f"{k}_v622": b.get(k) for k in FIELDS},
                        "mismatched_fields": ";".join(diffs)})
            rows.append(row)
            if diffs:
                cfg_mismatch += 1
                print(f"[reconcile] {fam}/{pol}/{v} trade#{i}: "
                      f"mismatched fields: {diffs}")
                for k in diffs:
                    print(f"    {k}: ctrl={a.get(k)}  v622={b.get(k)}")
            else:
                matched += 1
            total += 1
        all_ok = all_ok and cfg_mismatch == 0
        print(f"[reconcile] {fam}/{pol}/{v}: control={len(ctrl)} "
              f"v622={len(new)} matched={len(new) - cfg_mismatch} "
              f"mismatched={cfg_mismatch}")
        with (outdir / f"trade_reconciliation_{fam}_{pol}_{v}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    # combined file (per ТЗ §12: trade_reconciliation.csv)
    combined = []
    for p in sorted(outdir.glob("trade_reconciliation_*.csv")):
        with open(p, newline="", encoding="utf-8-sig") as f:
            combined.extend(list(csv.DictReader(f)))
    if combined:
        fields = list(combined[0].keys())
        with (outdir / "trade_reconciliation.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(combined)
    print(f"[reconcile] TOTAL trades compared={total} matched={matched} "
          f"{'ALL IDENTICAL' if all_ok else 'MISMATCHES PRESENT (see above)'}")
    return all_ok


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 2)

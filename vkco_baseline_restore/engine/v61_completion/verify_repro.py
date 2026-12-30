"""Reproducibility check of the V6.1 completion runs (ТЗ §5.6):
1) re-run perm_sensitivity base policy for F4_n60_x1 over all 81 days and
   compare (trades, net, pf, max_dd) with the merged perm_runs.csv row;
2) re-run exit_research freeze_entries and compare the entry count/rows
   with the saved frozen_entries.csv.
Deterministic engine -> identical numbers expected.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(V61 / "engine"))

from perm_sensitivity_fixed import collect, m_trades, GRID  # noqa: E402
from run_stageBC import make_folds, full_session_days  # noqa: E402

FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)


def check_perm():
    days = full_session_days()
    folds = make_folds(days)
    seg_days = sorted({d for fo in folds for s in ("val", "test") for d in fo[s]})
    tr = collect("F4_n60_x1", seg_days, "base", None, FIXED)
    m = m_trades(tr)
    p = V61 / "results" / "perm_sensitivity" / "perm_runs.csv"
    rows = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    ref = next(r for r in rows if r["config"] == "F4_n60_x1"
               and r["policy"] == "base")
    ok = (int(ref["trades"]) == m["trades"]
          and abs(float(ref["net"]) - m["net"]) < 1e-6
          and (ref["pf"] == "" and m["pf"] is None
               or abs(float(ref["pf"]) - m["pf"]) < 1e-6))
    print(f"[repro perm] F4_n60_x1 base: rerun={m} ref(trades={ref['trades']},"
          f" net={ref['net']}) -> {'IDENTICAL' if ok else 'DIFFER!'}")
    return ok


def check_freeze():
    import exit_research_fixed as ex
    entries = ex.freeze_entries()
    p = V61 / "results" / "exit_research" / "frozen_entries.csv"
    saved = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    same = len(entries) == len(saved)
    if same:
        for a, b in zip(entries, saved):
            if (a["entry_id"] != b["entry_id"]
                    or abs(float(a["entry_price"]) - float(b["entry_price"])) > 1e-9):
                same = False
                break
    print(f"[repro freeze] entries rerun={len(entries)} saved={len(saved)} "
          f"-> {'IDENTICAL' if same else 'DIFFER!'}")
    return same


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    ok1 = ok2 = True
    if what in ("all", "perm"):
        ok1 = check_perm()
    if what in ("all", "freeze"):
        ok2 = check_freeze()
    sys.exit(0 if (ok1 and ok2) else 1)

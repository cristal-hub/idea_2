"""V6.2 execution audit (ТЗ Часть A):
- causal invariant scan over every recorded trade (look-ahead, stop
  monotonicity, cost accounting, session discipline, MFE/MAE post-entry);
- same-timestamp ambiguity statistics (ТЗ §7);
- initial-stop policy checks incl. FIX08 never silently replacing BST.

The audit runs on the Mode B trade logs (full sequential reality).
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from data_io import get_day, full_session_days, sha256_file
from studies import RESULTS
from metrics import metrics_from_trades

UTC = timezone.utc


def _read_csv(path: Path) -> list:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: v for k, v in r.items()} for r in csv.DictReader(f)]


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def audit_trades() -> dict:
    """Invariant scan over all Mode B trade logs."""
    violations = defaultdict(int)
    n_trades = 0
    for p in sorted((RESULTS / "modeB").glob("trades_*.csv")):
        trades = _read_csv(p)
        for t in trades:
            n_trades += 1
            entry = _num(t["entry_price"])
            stop0 = _num(t["initial_stop"])
            exitp = _num(t["exit_price"])
            net = _num(t["net"])
            gross = _num(t["gross"])
            e_comm = _num(t["entry_commission"])
            x_comm = _num(t["exit_commission"])
            if stop0 is None or stop0 >= entry:
                violations["initial_stop_not_below_entry"] += 1
            if t["entry_ts"] > t["exit_ts"]:
                violations["exit_before_entry"] += 1
            if _num(t["final_stop"], 0) < stop0 - 1e-9:
                violations["stop_decreased"] += 1
            if net is not None and abs(net - (gross - e_comm - x_comm)) > 1e-3:
                violations["net_formula"] += 1
            # costs exactly once: entry slip inside entry fill (CSV values are
            # rounded to 4 decimals -> tolerance 2e-4, not 1e-9)
            dec = _num(t["entry_decision_price"])
            if dec is not None and abs(entry - dec * 1.0002) > 2e-4:
                violations["entry_slip_double_or_missing"] += 1
            raw_ex = _num(t["exit_raw_price"])
            if raw_ex is not None and abs(exitp - raw_ex * 0.9998) > 2e-4:
                violations["exit_slip_double_or_missing"] += 1
            if t["mfe_ts"] and t["mfe_ts"] < t["entry_ts"]:
                violations["mfe_before_entry"] += 1
            if t["mae_ts"] and t["mae_ts"] < t["entry_ts"]:
                violations["mae_before_entry"] += 1
            if t["first_stop_activation_ts"] and t["first_stop_activation_ts"] < t["entry_ts"]:
                violations["stop_activation_before_entry"] += 1
            if t["exit_reason"] == "SESSION_END":
                ex_dt = datetime.fromisoformat(t["exit_ts"]).astimezone(
                    __import__("data_io").MSK)
                if ex_dt.time() < __import__("data_io").SESSION_END:
                    violations["session_end_close_too_early"] += 1
            # fill cannot be better than the decision price allows (no fantasy)
            if raw_ex is not None and _num(t["exit_price"]) > raw_ex:
                violations["exit_fill_above_raw"] += 1
    return {"trades_scanned": n_trades,
            "violations": dict(violations) if violations else "NONE"}


def audit_same_timestamps() -> dict:
    """Same-timestamp group statistics over the tick data (ТЗ §7)."""
    stats = []
    for day in full_session_days():
        dd = get_day(day)
        sizes = dd.bend - dd.bstart
        amb = int((sizes > 1).sum())
        stats.append({
            "day": day, "batches": int(dd.n_batches),
            "batches_with_same_ts_ticks": amb,
            "share_ambiguous": round(amb / dd.n_batches, 4),
            "max_ticks_in_batch": int(sizes.max()),
            "ticks": int(len(dd.ts_us)),
        })
    tot_batches = sum(s["batches"] for s in stats)
    tot_amb = sum(s["batches_with_same_ts_ticks"] for s in stats)
    summary = {
        "days": len(stats), "total_batches": tot_batches,
        "ambiguous_batches": tot_amb,
        "ambiguous_share": round(tot_amb / tot_batches, 4),
        "note": ("no sequence ID in the export; the batch CLOSE under the "
                 "'last' policy depends on row order; sensitivity is "
                 "measured by the perm study (V6.1 completion + report)"),
    }
    return {"per_day": stats, "summary": summary}


def audit_stop_policies() -> dict:
    """FIX08 must never silently substitute BST (ТЗ §8): the policies are
    verified to produce distinct stop levels on the frozen signals."""
    from studies import load_signals_csv
    import exit_manager
    out = []
    for fam in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        sigs = load_signals_csv(fam)
        same = 0
        n = 0
        for s in sigs:
            fill = s["signal_price"] * 1.0002
            bst, _ = exit_manager.initial_stop(
                "BST", fill, s["signal_price"], s["bst_line"], s["bst_atr10"])
            fix, _ = exit_manager.initial_stop(
                "FIX08", fill, s["signal_price"], s["bst_line"], s["bst_atr10"])
            if bst is None:
                continue
            n += 1
            if abs(bst - fix) < 1e-9:
                same += 1
        out.append({"family": fam, "signals": n,
                    "bst_equals_fix08": same,
                    "note": ("0 expected on VKCO price levels "
                             "(BST line != fixed 0.8% grid stop)")})
    return {"policy_separation": out}


def run_audit():
    outdir = RESULTS / "audit"
    outdir.mkdir(parents=True, exist_ok=True)
    tr = audit_trades()
    ts = audit_same_timestamps()
    sp = audit_stop_policies()
    with (outdir / "trade_invariants.json").open("w", encoding="utf-8") as f:
        json.dump(tr, f, indent=2, ensure_ascii=False)
    with (outdir / "same_timestamps.json").open("w", encoding="utf-8") as f:
        json.dump(ts, f, indent=2, ensure_ascii=False)
    with (outdir / "stop_policy_separation.json").open("w",
                                                       encoding="utf-8") as f:
        json.dump(sp, f, indent=2, ensure_ascii=False)
    with (outdir / "same_timestamps_per_day.csv").open("w", newline="",
                                                       encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(ts["per_day"][0].keys()))
        w.writeheader()
        w.writerows(ts["per_day"])
    print("[audit]", json.dumps(tr, ensure_ascii=False))
    print("[audit] same-ts summary:", ts["summary"])
    print("[audit] stop policy separation:", sp["policy_separation"])
    return {"trades": tr, "timestamps": ts["summary"], "stops": sp}


if __name__ == "__main__":
    run_audit()

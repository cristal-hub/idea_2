"""BASELINE RESTORE — Stage 1 verification (ТЗ §3): line-by-line comparison.

Compares the FRESH reproduction (vkco_baseline_restore/results/modeB) against
the V6.2.2 reference (vkco_robust_research_v6_2_2/results/modeB) for all 553
priority trades, field by field:
  signal time, entry time, entry price, initial stop, stop changes
  (X1: initial==final, no management), exit time, exit price, exit reason,
  commissions, slippage, final PnL — plus arithmetic invariants of the
journal and independent metric recomputation against the control table.

Exit code 0 = identical; 1 = any mismatch (further stages must stop).
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
sys.path.insert(0, str(RESTORE / "engine"))
from metrics import metrics_from_trades  # noqa: E402

REF = RESTORE.parent / "vkco_robust_research_v6_2_2" / "results" / "modeB"
NEW = RESTORE / "results" / "modeB"
X0_DIR = RESTORE / "results" / "modeB_x0"
OUT = RESTORE / "results" / "restore"

CONFIGS = [("F4_n60_x1", "BST", "X1"),
           ("F4_n60_x1", "BST_ATR", "X1"),
           ("F5_a_x1", "FIX08", "X1")]

# control table from ТЗ §3 (user-provided, independent of the CSVs)
CONTROL = {("F4_n60_x1", "BST", "X1"): (274, 21.7732),
           ("F4_n60_x1", "BST_ATR", "X1"): (237, 22.3869),
           ("F5_a_x1", "FIX08", "X1"): (42, 12.7826)}

NUMERIC = {"commission", "duration_sec", "entry_commission", "entry_price",
           "exit_commission", "exit_price", "exit_raw_price", "final_stop",
           "gross", "initial_stop", "mae_pct", "mfe_pct", "net",
           "entry_slip", "exit_slip"}
TOL = 1e-9


def read_csv(p: Path):
    with p.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def rows_equal(a: dict, b: dict):
    """Compare one trade; returns list of (field, ref, new) mismatches."""
    mis = []
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k, "<absent>"), b.get(k, "<absent>")
        if k in NUMERIC:
            try:
                fa, fb = float(va), float(vb)
                if abs(fa - fb) > TOL * max(1.0, abs(fa), abs(fb)):
                    mis.append((k, va, vb))
            except (TypeError, ValueError):
                if va != vb:
                    mis.append((k, va, vb))
        else:
            if va != vb:
                mis.append((k, va, vb))
    return mis


def invariants(rows, x1: bool):
    """Journal arithmetic + stop-change rules. Tolerances match the journal
    rounding (prices 4dp, commissions/slip/net 5dp): an invariant that is
    exact at full precision may deviate by up to ~1e-4 after rounding.
    Returns (checked, failures)."""
    checked, failures = 0, []
    for i, t in enumerate(rows):
        ep, xp = float(t["entry_price"]), float(t["exit_price"])
        erp, edp = float(t["exit_raw_price"]), float(t["entry_decision_price"])
        ec, xc = float(t["entry_commission"]), float(t["exit_commission"])
        ins, fins = float(t["initial_stop"]), float(t["final_stop"])
        checks = [
            ("entry_commission", abs(ec - ep * 0.0005) > 1e-5),
            ("exit_commission", abs(xc - xp * 0.0005) > 1e-5),
            ("entry_slip", abs((ep - edp) - float(t["entry_slip"])) > 1.2e-4),
            ("exit_slip", abs((erp - xp) - float(t["exit_slip"])) > 1.2e-4),
            ("gross", abs(float(t["gross"]) - (xp - ep)) > 1.2e-4),
            ("net", abs(float(t["net"]) -
                        (float(t["gross"]) - ec - xc)) > 1.3e-4),
            ("stop_below_fill", ins > ep + 1e-4),
        ]
        if x1:
            checks.append(("X1_no_stop_changes", fins != ins))
        else:
            reason = t["exit_reason"]
            managed = reason in ("BREAKEVEN_STOP", "TRAILING_STOP",
                                 "ATR_TRAILING_STOP", "STRUCTURAL_STOP")
            checks.append(("managed_needs_raise",
                           managed and fins <= ins))
        for name, bad in checks:
            checked += 1
            if bad:
                failures.append((i, t["entry_ts"], name))
    return checked, failures


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    verdict, total_mis = "IDENTICAL", 0
    sum_rows, cmp_rows, mis_rows = [], [], []
    for fam, pol, v in CONFIGS:
        cfg = f"{fam}_{pol}_{v}"
        ref = read_csv(REF / f"trades_{cfg}.csv")
        new = read_csv(NEW / f"trades_{cfg}.csv")
        ref_sum = read_csv(REF / "summary_modeB_priority.csv")
        new_sum = read_csv(NEW / "summary_modeB_priority.csv")
        n_mis = 0
        if len(ref) != len(new):
            verdict = "MISMATCH"
            mis_rows.append({"config": cfg, "row": -1, "field": "row_count",
                             "reference": len(ref), "reproduction": len(new)})
        for i, (a, b) in enumerate(zip(ref, new)):
            mis = rows_equal(a, b)
            if mis:
                n_mis += len(mis)
                for f, va, vb in mis:
                    mis_rows.append({"config": cfg, "row": i, "field": f,
                                     "reference": va, "reproduction": vb})
            cmp_rows.append({"config": cfg, "row": i,
                             "entry_ts_reference": a.get("entry_ts"),
                             "entry_ts_reproduction": b.get("entry_ts"),
                             "signal_ts_reference": a.get("signal_ts"),
                             "n_mismatched_fields": len(mis),
                             "status": "MATCH" if not mis else "MISMATCH"})
        total_mis += n_mis

        # --- independent metric recomputation on the fresh journal ---
        for r in new:
            for k in NUMERIC:
                r[k] = float(r[k])
        m = metrics_from_trades(new)
        ref_row = next(r for r in ref_sum if (r["family"], r["stop_policy"],
                                              r["variant"]) == (fam, pol, v))
        ct_tr, ct_net = CONTROL[(fam, pol, v)]
        ok = (m["trades"] == int(ref_row["trades"]) == ct_tr
              and abs(m["net_pnl"] - float(ref_row["net_pnl"])) < 5e-5
              and abs(m["net_pnl"] - ct_net) < 5e-5
              and m["pf_str"] == ref_row["pf_str"])
        if not ok:
            verdict = "MISMATCH"
        sum_rows.append({
            "config": cfg,
            "trades_tz_control": ct_tr, "trades_reference": ref_row["trades"],
            "trades_reproduction": m["trades"],
            "net_tz_control": ct_net, "net_reference": ref_row["net_pnl"],
            "net_reproduction": m["net_pnl"],
            "pf_reference": ref_row["pf_str"], "pf_reproduction": m["pf_str"],
            "max_dd_reproduction": m["max_dd"],
            "winrate_reproduction": m["winrate"],
            "expectancy_reproduction": m["expectancy"],
            "total_commission_reproduction": m["total_commission"],
            "total_slippage_reproduction": m["total_slippage"],
            "verdict": "OK" if ok else "FAIL"})

        # --- journal invariants ---
        chk, fails = invariants(
            [{k: r[k] if k in NUMERIC else r.get(k, "") for k in r}
             for r in read_csv(NEW / f"trades_{cfg}.csv")], x1=(v == "X1"))
        if fails:
            verdict = "MISMATCH"
            for i, ts, name in fails[:20]:
                mis_rows.append({"config": cfg, "row": i, "field": f"INVARIANT:{name}",
                                 "reference": "ok", "reproduction": "violated"})
        print(f"[compare] {cfg}: rows_ref={len(ref)} rows_new={len(new)} "
              f"field_mismatches={n_mis} invariant_checks={chk} "
              f"invariant_failures={len(fails)}", flush=True)

    # --- X0 companion (restored original accompaniment) ---
    x0_rows = []
    for fam, pol, v in [("F4_n60_x1", "BST", "X0"),
                        ("F4_n60_x1", "BST_ATR", "X0"),
                        ("F5_a_x1", "FIX08", "X0")]:
        cfg = f"{fam}_{pol}_{v}"
        p = X0_DIR / f"trades_{cfg}.csv"
        if not p.exists():
            print(f"[compare] X0 {cfg}: MISSING", flush=True)
            continue
        rows = read_csv(p)
        changed = sum(1 for r in rows
                      if abs(float(r["final_stop"]) - float(r["initial_stop"])) > TOL)
        from collections import Counter
        reasons = Counter(r["exit_reason"] for r in rows)
        nets = sum(float(r["net"]) for r in rows)
        x0_rows.append({"config": cfg, "trades": len(rows),
                        "trades_with_stop_changes": changed,
                        "net_pnl": round(nets, 4),
                        "exit_reasons": json_dumps_reasons(reasons)})
        print(f"[compare] X0 {cfg}: trades={len(rows)} stop_changes={changed} "
              f"net={nets:.4f}", flush=True)

    with (OUT / "stage1_trade_comparison.csv").open("w", newline="",
                                                    encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(cmp_rows[0].keys()))
        w.writeheader()
        w.writerows(cmp_rows)
    with (OUT / "stage1_summary_compare.csv").open("w", newline="",
                                                   encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(sum_rows[0].keys()))
        w.writeheader()
        w.writerows(sum_rows)
    with (OUT / "stage1_field_mismatches.csv").open("w", newline="",
                                                    encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["config", "row", "field",
                                          "reference", "reproduction"])
        w.writeheader()
        w.writerows(mis_rows)
    if x0_rows:
        with (OUT / "stage1_x0_restore.csv").open("w", newline="",
                                                  encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(x0_rows[0].keys()))
            w.writeheader()
            w.writerows(x0_rows)

    n_trades = len(cmp_rows)
    print(f"[compare] VERDICT: {verdict}; trades compared={n_trades}; "
          f"field mismatches={total_mis}", flush=True)
    return 0 if verdict == "IDENTICAL" else 1


def json_dumps_reasons(c) -> str:
    return "; ".join(f"{k}={v}" for k, v in sorted(c.items()))


if __name__ == "__main__":
    sys.exit(main())

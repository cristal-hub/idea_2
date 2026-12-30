"""V9 s02 — baseline reproduction on window W (81 tick days) + reconciliation.

Runs the UNMODIFIED engine (V6.2.2) on W for the 3 reference configs
(V622 warmup = full 10-day warmup, arm X1) with a full event journal,
certifies journal parity against the plain engine path, runs the X0
control arm, certifies v622/v71_effective warmup equality on W, and
reconciles trade-by-trade (all fields) against the delivered reference
trades (modeB CSVs) and segment aggregates.
"""
from __future__ import annotations

import json
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIG_LABEL, CONFIGS, DIAG_DAYS, VERIF_DIR,
                       W_DAYS, CSV_DIR, dump_json, log, mfe_mae_from_trades,
                       read_csv, warmup_v622, warmup_v71_engine, write_csv,
                       pf_of, REFERENCE)
from v9_journal import journal_and_trades, plain_trades

PARITY_FIELDS = ["signal_ts", "entry_ts", "entry_price", "entry_decision_price",
                 "initial_stop", "final_stop", "exit_ts", "exit_price",
                 "exit_raw_price", "exit_reason", "first_stop_activation_ts",
                 "be_ts", "trail_ts", "mfe_pct", "mae_pct", "mfe_ts", "mae_ts",
                 "gross", "net", "commission", "entry_commission",
                 "exit_commission", "entry_slip", "exit_slip", "duration_sec"]
REF_FIELDS = PARITY_FIELDS  # same names in the reference CSV


def _norm(v):
    if v == "" or v is None:
        return None
    return v


def _feq(a, b) -> bool:
    a, b = _norm(a), _norm(b)
    if a is None or b is None:
        return a is None and b is None
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return fa == fb or abs(fa - fb) <= 1e-9 * max(1.0, abs(fa), abs(fb))


def _ts_eq(a, b) -> bool:
    a, b = _norm(a), _norm(b)
    if a is None or b is None:
        return a is None and b is None
    return str(a) == str(b)


def _task(job):
    kind, fam, pol, var, day = job
    warm = warmup_v622(day)
    if kind == "journal":
        trades, journal = journal_and_trades(fam, pol, var, day, warm)
        return kind, fam, pol, var, day, trades, journal
    trades = plain_trades(fam, pol, var, day, warm)
    return kind, fam, pol, var, day, trades, None


def main() -> int:
    jobs = ([("journal", fam, pol, "X1", d) for fam, pol in CONFIGS
             for d in W_DAYS]
            + [("plain", fam, pol, "X0", d) for fam, pol in CONFIGS
               for d in W_DAYS])
    log(f"s02: {len(jobs)} day-tasks on W ({len(W_DAYS)} days)")
    results = {}
    with Pool(processes=6) as pool:
        for n, (kind, fam, pol, var, day, trades, journal) in enumerate(
                pool.imap_unordered(_task, jobs, chunksize=4)):
            key = (CONFIG_LABEL[(fam, pol)], var, kind)
            results.setdefault(key, {})[day] = (trades, journal)
            if (n + 1) % 81 == 0:
                log(f"  progress {n + 1}/{len(jobs)}")

    # ---- journal parity vs plain engine (re-run plain X1 for 9 spot days)
    spot = [W_DAYS[0], W_DAYS[40], W_DAYS[-1]]
    parity_bad = []
    for fam, pol in CONFIGS:
        for d in spot:
            plain = plain_trades(fam, pol, "X1", d, warmup_v622(d))
            jour = results[(CONFIG_LABEL[(fam, pol)], "X1", "journal")][d][0]
            if len(plain) != len(jour):
                parity_bad.append((CONFIG_LABEL[(fam, pol)], d, "n_trades"))
                continue
            for pt, jt in zip(plain, jour):
                for f in PARITY_FIELDS:
                    if not (_ts_eq(pt[f], jt[f]) if f.endswith("_ts")
                            else _feq(pt[f], jt[f])):
                        parity_bad.append((CONFIG_LABEL[(fam, pol)], d, f))
                        break
    log(f"journal parity: {'OK' if not parity_bad else parity_bad[:5]}")

    # ---- warmup arm equality on W (v622 vs v71_effective lists)
    warm_eq = all(warmup_v622(d) == warmup_v71_engine(d) for d in W_DAYS)
    # spot-certify with actual v71-equivalent warmup runs
    spot_eq = True
    for fam, pol in CONFIGS:
        d = spot[0]
        t71 = plain_trades(fam, pol, "X1", d, warmup_v71_engine(d))
        t62 = plain_trades(fam, pol, "X1", d, warmup_v622(d))
        spot_eq &= (len(t71) == len(t62)
                    and all(_feq(a["net"], b["net"])
                            for a, b in zip(t62, t71)))

    # ---- merge, compare with reference
    recon_rows = []
    merged_all = {}
    for fam, pol in CONFIGS:
        label = CONFIG_LABEL[(fam, pol)]
        trades_by_day = results[(label, "X1", "journal")]
        trades = []
        for d in W_DAYS:
            for t in trades_by_day[d][0]:
                t = dict(t)
                t.pop("stop_path", None)
                t["day"] = d
                t["config"] = label
                trades.append(t)
        merged_all[label] = trades

        ref_file = (Path(__file__).resolve().parents[2] / "vkco_baseline_restore"
                    / "results" / "modeB" /
                    f"trades_{fam}_{pol}_X1.csv")
        ref = read_csv(ref_file)
        field_bad = {}
        n_cmp = min(len(ref), len(trades))
        for i in range(n_cmp):
            rt, mt = ref[i], trades[i]
            for f in REF_FIELDS:
                a, b = rt.get(f), mt.get(f)
                ok = _ts_eq(a, b) if f.endswith("_ts") else _feq(a, b)
                if not ok:
                    field_bad[f] = field_bad.get(f, 0) + 1
        m = mfe_mae_from_trades([{k: v for k, v in t.items()}
                                 for t in trades])
        ref_nets = [float(r["net"]) for r in ref]
        recon_rows.append({
            "config": label, "window_trades": len(trades),
            "reference_trades": len(ref),
            "trades_match": "OK" if len(trades) == len(ref) else "MISMATCH",
            "field_mismatches": sum(field_bad.values()),
            "field_mismatch_detail": json.dumps(field_bad),
            "net": round(sum(t["net"] for t in trades), 5),
            "reference_net": round(sum(ref_nets), 5),
            "net_match": _feq(sum(t["net"] for t in trades), sum(ref_nets)),
            "pf": round(pf_of([t["net"] for t in trades]), 4),
            "reference_pf": (REFERENCE[label]["w_pf"]),
            "max_dd": m.get("max_dd"), "winrate": m.get("winrate"),
            "total_commission": m.get("total_commission"),
            "total_slippage": m.get("total_slippage"),
            "verdict": ("OK" if (len(trades) == len(ref)
                                 and sum(field_bad.values()) == 0
                                 and _feq(sum(t["net"] for t in trades),
                                          sum(ref_nets)))
                        else "MISMATCH"),
        })

    # ---- X0 control arm summary
    x0_rows = []
    for fam, pol in CONFIGS:
        label = CONFIG_LABEL[(fam, pol)]
        trades = []
        for d in W_DAYS:
            for t in results[(label, "X0", "plain")][d][0]:
                t = dict(t)
                t.pop("stop_path", None)
                t["day"] = d
                t["config"] = label + "_X0"
                trades.append(t)
        merged_all[label + "_X0"] = trades
        m = mfe_mae_from_trades(trades)
        x0_rows.append({"config": label + "_X0", **{
            k: m.get(k) for k in ("trades", "net_pnl", "pf_str", "max_dd",
                                  "winrate", "expectancy")}})

    # ---- persist trades CSVs
    for label, trades in merged_all.items():
        write_csv(CSV_DIR / f"trades_W_{label}.csv", trades)

    dump_json(VERIF_DIR / "baseline_w_summary.json", {
        "reconciliation": recon_rows, "x0_control": x0_rows,
        "journal_parity_bad": parity_bad[:20],
        "journal_parity_ok": not parity_bad,
        "warmup_arm_lists_equal_on_W": warm_eq,
        "warmup_arm_spot_sim_equal": spot_eq,
        "n_w_days": len(W_DAYS),
    })
    write_csv(VERIF_DIR / "baseline_reconciliation.csv", recon_rows)
    write_csv(VERIF_DIR / "x0_control_arm.csv", x0_rows)
    for r in recon_rows:
        log(f"recon {r['config']}: {r['window_trades']}/{r['reference_trades']} "
            f"trades, net {r['net']} vs {r['reference_net']}, "
            f"field_bad={r['field_mismatches']} -> {r['verdict']}")
    ok = all(r["verdict"] == "OK" for r in recon_rows) and not parity_bad
    log(f"s02 {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

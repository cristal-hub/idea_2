"""V9 s12 — robustness (P), walk-forward (P), loss decomposition (S).

Robustness on W-exact trades: drop top-5/10 trades, top-5 days, best hour,
best month, cost stress (analytic, disclosed). Walk-forward: chronological
folds (engine make_folds on W), candidates = arms M1..M4, selection by val
net, evaluation on test. Decomposition: sequential counterfactuals on
F4_BST W (order documented): costs -> initial-stop policy -> management ->
early entry.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIGS, CONFIG_LABEL, CSV_DIR, VERIF_DIR,
                       W_DAYS, dump_json, log, metrics_from_trades, read_csv,
                       write_csv)

V9 = Path(__file__).resolve().parents[1]


def floatify(t: dict) -> dict:
    t = dict(t)
    for k in ("net", "gross", "mfe_pct", "mae_pct", "duration_sec",
              "entry_price", "initial_stop", "commission", "entry_commission",
              "exit_commission", "entry_slip", "exit_slip"):
        if t.get(k) not in ("", None):
            t[k] = float(t[k])
    return t


def load_arm(arm):
    out = []
    for d in W_DAYS:
        p = CHK_DIR / "arms" / arm / f"{d}.json"
        if p.exists():
            for t in json.loads(p.read_text(encoding="utf-8"))["trades"]:
                t["day"] = d
                out.append(t)
    return out


def _run_f4fix08(day):
    cp = CHK_DIR / "arms" / "F4_FIX08_cf" / f"{day}.json"
    if cp.exists():
        return day, "cached"
    from data_io import DayData
    from sim import ENTRY_FAMILIES, DaySim, trades_to_dicts
    from v9_common import warmup_v622
    sim = DaySim(ENTRY_FAMILIES["F4_n60_x1"], "FIX08", "X1",
                 warmup_days=warmup_v622(day))
    sim.run_day(DayData(day))
    trades = trades_to_dicts(sim.trades)
    cp.parent.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"trades": trades}), encoding="utf-8")
    tmp.rename(cp)
    return day, len(trades)


def robustness(cfg, trades):
    trades = [floatify(t) for t in trades]
    rows = []
    nets = [float(t["net"]) for t in trades]
    m0 = metrics_from_trades([dict(t) for t in trades])
    base = m0["net_pnl"]
    rows.append({"config": cfg, "test": "baseline", "n_trades": len(trades),
                 "net": base, "pf": m0["pf_str"]})
    order = sorted(trades, key=lambda t: -float(t["net"]))
    for k in (5, 10):
        sub = [t for t in trades if t not in order[:k]]
        m = metrics_from_trades([dict(t) for t in sub])
        rows.append({"config": cfg, "test": f"drop_top{k}_trades",
                     "n_trades": len(sub), "net": m["net_pnl"],
                     "pf": m["pf_str"]})
    by_day = defaultdict(float)
    for t in trades:
        by_day[t["entry_ts"][:10]] += float(t["net"])
    top_days = sorted(by_day, key=lambda d: -by_day[d])[:5]
    sub = [t for t in trades if t["entry_ts"][:10] not in top_days]
    m = metrics_from_trades([dict(t) for t in sub])
    rows.append({"config": cfg, "test": "drop_top5_days", "n_trades":
                 len(sub), "net": m["net_pnl"], "pf": m["pf_str"]})
    by_hour = defaultdict(float)
    for t in trades:
        by_hour[t["entry_ts"][11:13]] += float(t["net"])
    best_h = max(by_hour, key=lambda h: by_hour[h])
    sub = [t for t in trades if t["entry_ts"][11:13] != best_h]
    m = metrics_from_trades([dict(t) for t in sub])
    rows.append({"config": cfg, "test": f"drop_best_hour_{best_h}msk_utc",
                 "n_trades": len(sub), "net": m["net_pnl"], "pf": m["pf_str"]})
    by_month = defaultdict(float)
    for t in trades:
        by_month[t["entry_ts"][:7]] += float(t["net"])
    best_m = max(by_month, key=lambda x: by_month[x])
    sub = [t for t in trades if t["entry_ts"][:7] != best_m]
    m = metrics_from_trades([dict(t) for t in sub])
    rows.append({"config": cfg, "test": f"drop_best_month_{best_m}",
                 "n_trades": len(sub), "net": m["net_pnl"], "pf": m["pf_str"]})
    # cost stress (analytic, disclosed approximation)
    gross = sum(float(t["gross"]) for t in trades)
    costs = sum(float(t["commission"]) + float(t["entry_slip"])
                + float(t["exit_slip"]) for t in trades)
    for k in (0.5, 1.5, 2.0):
        rows.append({"config": cfg, "test": f"cost_stress_x{k}_analytic",
                     "n_trades": len(trades),
                     "net": round(gross - k * costs, 4),
                     "pf": ""})
    return rows


def walk_forward():
    from v9_common import EVAL_SIM_DAYS
    days = W_DAYS
    folds = []
    start, min_train, val_len, test_len, step = 0, 30, 15, 16, 16
    while start + min_train + val_len + test_len <= len(days):
        folds.append({"train": days[start:start + min_train],
                      "val": days[start + min_train:start + min_train + val_len],
                      "test": days[start + min_train + val_len:
                                   start + min_train + val_len + test_len]})
        start += step
    if start + min_train + val_len < len(days):
        folds.append({"train": days[start:start + min_train],
                      "val": days[start + min_train:start + min_train + val_len],
                      "test": days[start + min_train + val_len:]})
    arms = {a: {t["day"]: t for t in load_arm(a)} for a in
            ("M1", "M2", "M3", "M4")}
    rows = []
    for k, fo in enumerate(folds):
        pick, pick_net = None, -1e18
        for a in ("M1", "M2", "M3", "M4"):
            vn = sum(float(arms[a][d]["net"]) for d in fo["val"] if d in arms[a])
            tn = sum(float(arms[a][d]["net"]) for d in fo["test"] if d in arms[a])
            rows.append({"fold": k, "val_days": f"{fo['val'][0]}..{fo['val'][-1]}",
                         "test_days": f"{fo['test'][0]}..{fo['test'][-1]}",
                         "arm": a, "val_net": round(vn, 4),
                         "test_net": round(tn, 4), "selected": ""})
            if vn > pick_net:
                pick, pick_net = a, vn
        for r in rows:
            if r["fold"] == k and r["arm"] == pick:
                r["selected"] = "SELECTED"
    return rows


def main() -> int:
    rob_rows = []
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades = read_csv(V9 / "csv" / f"trades_W_{cfg}.csv")
        rob_rows.extend(robustness(cfg, trades))
    write_csv(CSV_DIR / "robustness_tests.csv", rob_rows)

    with Pool(6) as pool:
        pool.map(_run_f4fix08, W_DAYS, chunksize=4)
    fix08 = []
    for d in W_DAYS:
        p = CHK_DIR / "arms" / "F4_FIX08_cf" / f"{d}.json"
        fix08.extend(json.loads(p.read_text(encoding="utf-8"))["trades"])
    m_fix = metrics_from_trades([dict(t) for t in fix08])

    wf_rows = walk_forward()
    write_csv(CSV_DIR / "walk_forward_results.csv", wf_rows)

    # ---- S: decomposition waterfall (F4_BST W) ----
    base_trades = [floatify(t) for t in read_csv(
        V9 / "csv" / "trades_W_F4_BST.csv")]
    m_base = metrics_from_trades([dict(t) for t in base_trades])
    costs = sum(float(t["commission"]) + float(t["entry_slip"])
                + float(t["exit_slip"]) for t in base_trades)
    xv = {r["variant"]: r for r in read_csv(
        CSV_DIR / "exit_variants_on_fixed_entries.csv")
        if r["config"] == "F4_BST"}
    arms = {a: sum(float(t["net"]) for t in load_arm(a))
            for a in ("M1", "M2", "M4")}
    decomp_rows = [
        {"step": "0_baseline_F4_BST_W", "net": m_base["net_pnl"],
         "delta": "", "note": "эталонное плечо, X1, окно W"},
        {"step": "1_remove_costs", "delta": round(costs, 4),
         "net": round(m_base["net_pnl"] + costs, 4),
         "note": "комиссия 0.05%+ проскальзывание 0.02% на сторону съедают "
                 "часть результата; без издержек gross = net+costs"},
        {"step": "2_stop_FIX08_instead_BST",
         "delta": round(m_fix["net_pnl"] - m_base["net_pnl"], 4),
         "net": round(m_fix["net_pnl"], 4),
         "note": "контрфактический прогон F4 с фиксированным стопом 0.8% "
                 "(та же логика входа)"},
        {"step": "3_management_X0_on_fixed_entries",
         "delta": round(float(xv["X0"]["net_sum"])
                        - float(xv["X1"]["net_sum"]), 4),
         "net": round(float(xv["X0"]["net_sum"]), 4),
         "note": "добавить BE+TS на тех же входах"},
        {"step": "4_early_entry_M2", "delta":
            round(arms["M2"] - arms["M1"], 4), "net": round(arms["M2"], 4),
         "note": "ранний вход по MST+MACD"},
        {"step": "5_early_entry_M4", "delta":
            round(arms["M4"] - arms["M1"], 4), "net": round(arms["M4"], 4),
         "note": "вход по 2 из 3 условий"},
    ]
    write_csv(CSV_DIR / "loss_decomposition.csv", decomp_rows)

    dump_json(VERIF_DIR / "stagePS_meta.json", {
        "f4_fix08_cf": {k: m_fix.get(k) for k in
                        ("trades", "net_pnl", "pf_str", "max_dd")},
        "walk_forward_folds": len({r["fold"] for r in wf_rows}),
        "n_hypotheses_tested": 8 + len(wf_rows) + 9,
    })
    for r in decomp_rows:
        log(f"  decomp {r['step']}: net={r['net']} delta={r['delta']}")
    log(f"s12 done: robustness {len(rob_rows)} rows, wf {len(wf_rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

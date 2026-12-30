"""Stage 6 — robustness (ТЗ §15-18): splits, walk-forward, cost stress,
SHORT pass, trade-concentration diagnostics.

Splits (chronological, embargo between segments — ТЗ §17):
  TRAIN      2024-12-26 .. 2025-05-31
  VALIDATION 2025-06-06 .. 2025-12-31   (5 cal. days embargo after TRAIN)
  TEST/OOS   2026-01-09 .. 2026-12-25   (8 cal. days embargo after VAL)
Independence limits: the whole 2-year period was already studied by prior
M1 research (v6.x/v7.1); TEST is NOT a fresh independent OOS in that sense
— disclosed in all reports.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (FAMILY_CONFIGS, RESULTS_DIR, TEST_PERIOD, TIMEFRAMES,
                    TRAIN_PERIOD, VALIDATION_PERIOD, WALK_FORWARD_FOLDS,
                    WF_EMBARGO_DAYS)
from metrics import metrics_from_trades
from tf_data import day_list_from_audit
from tf_engine import run_days, trades_to_rows

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "robustness"


def dates_between(dates: list, start: str, end: str) -> list:
    return [d for d in dates if start <= d <= end]


def embargo_trim(dates: list, start: str, end: str, embargo_days: int = 0) -> list:
    """Drop the first `embargo_days` CALENDAR days of the segment (leak guard
    for episodes that started just before the boundary)."""
    seg = dates_between(dates, start, end)
    if embargo_days and seg:
        import datetime as dt
        first = dt.date.fromisoformat(seg[0])
        cutoff = first + dt.timedelta(days=embargo_days)
        seg = [d for d in seg if dt.date.fromisoformat(d) >= cutoff]
    return seg


def run_config(tf: str, dates: list, cfg: dict, cost_mult: float = 1.0,
               side: int = 1, label: str = "") -> pd.DataFrame:
    sim = run_days(tf, dates, cfg, cost_mult=cost_mult, side=side)
    rows = trades_to_rows(sim, tf, cfg.get("_id", label or "cfg"), "SPLIT", cost_mult)
    df = pd.DataFrame(rows)
    if not df.empty:
        df["split"] = label
        df["side"] = side
    return df


def splits_and_costs(tf: str) -> pd.DataFrame:
    """One full-period pass per (config, side, cost); trades assigned to
    chronological splits by ENTRY date (positions never span days, so the
    assignment is unambiguous).  Costs run as exact separate passes (fills
    depend on slippage)."""
    dates_n = day_list_from_audit(AUDIT, "NORMALIZED")
    def split_of(ts: str) -> str:
        d = ts[:10]
        if TRAIN_PERIOD[0] <= d <= TRAIN_PERIOD[1]:
            return "TRAIN"
        if VALIDATION_PERIOD[0] <= d <= VALIDATION_PERIOD[1]:
            return "VALIDATION"
        if TEST_PERIOD[0] <= d <= TEST_PERIOD[1]:
            return "TEST"
        return "EMBARGO"
    rows = []
    plan = []
    for fid, cfg in FAMILY_CONFIGS.items():
        plan.append((fid, cfg, 1, 1.0))
        plan.append((fid, cfg, 1, 1.5))
        plan.append((fid, cfg, 1, 2.0))
        plan.append((fid, cfg, -1, 1.0))          # SHORT, exact mirror run
    for fid, cfg, side, cost in plan:
        t0 = time.time()
        tag = f"{fid}{'_SHORT' if side == -1 else ''}"
        sim = run_days(tf, dates_n, {**cfg, "_id": fid}, cost_mult=cost, side=side)
        tr = pd.DataFrame(trades_to_rows(sim, tf, fid, "NORMALIZED", cost))
        if not tr.empty:
            tr["split"] = tr["entry_ts"].str[:10].map(split_of)
        for seg in ("TRAIN", "VALIDATION", "TEST", "EMBARGO", "FULL"):
            g = tr if seg == "FULL" else (tr[tr["split"] == seg] if not tr.empty else tr)
            m = metrics_from_trades(g) if g is not None and len(g) else {"trades": 0}
            rows.append(dict(
                tf=tf, config=tag, side=side, cost_mult=cost,
                split=seg,
                **{k: m.get(k) for k in
                   ("trades", "wins", "win_rate", "net_pnl", "gross_pnl",
                    "profit_factor", "expectancy", "max_drawdown",
                    "max_loss_streak", "net_wo_best", "net_wo_top3",
                    "avg_duration_min", "total_costs")}))
        print(f"  [{tf}] {tag} x{cost} ({time.time()-t0:.0f}s): "
              f"FULL net={rows[-1]['net_pnl'] if rows else 0}", flush=True)
    return pd.DataFrame(rows)


def walk_forward_f4(tf: str) -> pd.DataFrame:
    """Rolling WF: select F4 params on TRAIN (net), verify on VAL, report TEST.
    Grid kept small and registered (no mass tuning): lookback {20,40,60} x
    stop {FIX08, BST}, exit X1.  Selection criterion: max net on TRAIN.
    """
    dates_n = day_list_from_audit(AUDIT, "NORMALIZED")
    grid = []
    for lb in (20, 40, 60):
        for sp in ("FIX08", "BST"):
            grid.append({"_id": f"F4_lb{lb}_{sp}", "family": "F4",
                         "lookback": lb, "exit_kind": "X1", "stop_policy": sp})
    rows = []
    for (tr0, tr1, va1, te1) in WALK_FORWARD_FOLDS:
        train = dates_between(dates_n, tr0, tr1)
        val = embargo_trim(dates_n, tr1, va1, WF_EMBARGO_DAYS)
        test = embargo_trim(dates_n, va1, te1, WF_EMBARGO_DAYS)
        best, best_net = None, -np.inf
        for cfg in grid:
            df = run_config(tf, train, cfg, label="WF_TRAIN")
            net = float(df["net"].sum()) if not df.empty else 0.0
            n = len(df)
            if net > best_net:
                best, best_net, best_n = cfg, net, n
        dfv = run_config(tf, val, best, label="WF_VAL")
        dft = run_config(tf, test, best, label="WF_TEST")
        mv = metrics_from_trades(dfv) if not dfv.empty else {"trades": 0}
        mt = metrics_from_trades(dft) if not dft.empty else {"trades": 0}
        rows.append(dict(
            tf=tf, train=(tr0, tr1), val=(tr1, va1), test=(va1, te1),
            picked=best["_id"], train_net=best_net, train_trades=best_n,
            val_net=mv.get("net_pnl"), val_trades=mv.get("trades"),
            val_pf=mv.get("profit_factor"),
            test_net=mt.get("net_pnl"), test_trades=mt.get("trades"),
            test_pf=mt.get("profit_factor"),
            test_net_wo_best=mt.get("net_wo_best"),
        ))
        print(f"  [{tf}] WF {tr1}->{va1}->{te1}: picked {best['_id']} "
              f"val={mv.get('net_pnl', 0):+.2f} test={mt.get('net_pnl', 0):+.2f}",
              flush=True)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    ap.add_argument("--skip-wf", action="store_true")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    OUT.mkdir(parents=True, exist_ok=True)
    for tf in tfs:
        print(f"[{tf}] splits/costs/short...", flush=True)
        sc = splits_and_costs(tf)
        sc.to_csv(OUT / f"splits_costs_{tf}.csv", index=False)
        if not args.skip_wf:
            wf = walk_forward_f4(tf)
            wf.to_csv(OUT / f"walk_forward_{tf}.csv", index=False)
    print("STAGE6 DONE", flush=True)


if __name__ == "__main__":
    main()

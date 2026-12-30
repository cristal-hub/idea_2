"""Stage 2 — base experiment (ТЗ §6): V6.1 families transferred to TFs
WITHOUT any parameter re-optimization, LONG only, per dataset class.

Configs (frozen V6.2.2 semantics):
  F4_BST     — F4 lookback 60, initial stop BST line,   exit X1
  F4_BST_ATR — F4 lookback 60, initial stop BST-ATR(10), exit X1
  F5_FIX08   — F5 pullback,    initial stop FIX08,       exit X1
  F1_X0      — control family (BST flip + MST + MACD),   exit X0 protocol

Usage: python3 engine/stage2_base.py [--tf M5] [--dataset NORMALIZED]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import FAMILY_CONFIGS, RESULTS_DIR, TIMEFRAMES
from metrics import metrics_from_trades, monthly_results
from tf_data import day_list_from_audit
from tf_engine import run_days, trades_to_rows

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"


def run_base(tf: str, dataset: str, configs=None) -> pd.DataFrame:
    dates = day_list_from_audit(AUDIT, dataset)
    configs = configs or FAMILY_CONFIGS
    all_rows = []
    for fid, cfg in configs.items():
        t0 = time.time()
        sim = run_days(tf, dates, cfg, cost_mult=1.0, side=1)
        rows = trades_to_rows(sim, tf, fid, dataset, 1.0)
        all_rows.extend(rows)
        n = len(rows)
        net = sum(r["net"] for r in rows)
        print(f"  [{tf}/{dataset}] {fid}: {n} trades, net={net:+.2f} "
              f"({time.time()-t0:.1f}s)", flush=True)
    return pd.DataFrame(all_rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    ap.add_argument("--dataset", default="both")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    datasets = [args.dataset] if args.dataset != "both" else ["NORMALIZED", "STRICT"]
    out_dir = RESULTS_DIR / "base_experiment"
    out_dir.mkdir(parents=True, exist_ok=True)
    for tf in tfs:
        for ds in datasets:
            df = run_base(tf, ds)
            if df.empty:
                continue
            df.to_csv(out_dir / f"trades_{tf}_{ds}.csv", index=False)
            summ = []
            for fid, g in df.groupby("family"):
                m = metrics_from_trades(g)
                m["family"] = fid
                m["tf"] = tf
                m["dataset"] = ds
                summ.append(m)
            pd.DataFrame(summ).to_csv(
                out_dir / f"metrics_{tf}_{ds}.csv", index=False)
            for fid, g in df.groupby("family"):
                monthly_results(g).assign(family=fid).to_csv(
                    out_dir / f"monthly_{tf}_{ds}_{fid}.csv", index=False)
            with open(out_dir / f"metrics_{tf}_{ds}.json", "w") as f:
                json.dump({m["family"]: m for m in summ}, f, indent=1, default=float)
    print("BASE EXPERIMENT DONE", flush=True)


if __name__ == "__main__":
    main()

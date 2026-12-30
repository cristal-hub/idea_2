"""Stage 12 — extra hypothesis (ТЗ §26 q18): senior TF as filter, junior TF
as entry.  Runs ONLY after the four independent TF studies (ТЗ ordering).

Design: LTF entries (M5) with an HTF filter — the HTF (M15/M30/H1) MST
direction must match the trade side at the LTF bar commit.  Filter bars are
built from the SAME tick stream (causal: filter bar committed when its own
bucket changes).  Families: F1_X0 (protocol exit) and F4_BST.
Comparison: same family on M5 without the filter.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import FAMILY_CONFIGS, RESULTS_DIR
from metrics import metrics_from_trades
from tf_data import day_list_from_audit
from tf_engine import run_days, trades_to_rows

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "xtf"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    dates = day_list_from_audit(AUDIT, "NORMALIZED")
    fams = {
        "F1_X0": {"family": "F1", "exit_kind": "X0", "stop_policy": "BST"},
        "F4_BST": {"family": "F4", "lookback": 60, "exit_kind": "X1",
                   "stop_policy": "BST"},
    }
    plan = [("M5", None), ("M5", "M15"), ("M5", "M30"), ("M5", "H1")]
    rows = []
    all_trades = []
    for fid, cfg in fams.items():
        for ltf, htf in plan:
            t0 = time.time()
            sim = run_days(ltf, dates, {**cfg, "_id": fid}, cost_mult=1.0,
                           side=1, filter_tf=htf)
            tr = pd.DataFrame(trades_to_rows(sim, ltf,
                                             f"{fid}+f{htf}" if htf else fid,
                                             "NORMALIZED", 1.0))
            m = metrics_from_trades(tr) if len(tr) else {"trades": 0}
            rows.append(dict(
                family=fid, ltf=ltf, filter_tf=htf or "-",
                **{k: m.get(k) for k in ("trades", "win_rate", "net_pnl",
                                         "profit_factor", "max_drawdown",
                                         "expectancy", "net_wo_best")}))
            if len(tr):
                tr["filter_tf"] = htf or "-"
                all_trades.append(tr)
            print(f"  {fid} M5 filter={htf or '-'}: {m.get('trades')} trades "
                  f"net={m.get('net_pnl', 0):+.2f} ({time.time()-t0:.0f}s)",
                  flush=True)
    pd.DataFrame(rows).to_csv(OUT / "xtf_filter_results.csv", index=False)
    pd.concat(all_trades, ignore_index=True).to_csv(
        OUT / "xtf_trades.csv", index=False) if all_trades else None
    print("XTF DONE", flush=True)


if __name__ == "__main__":
    main()

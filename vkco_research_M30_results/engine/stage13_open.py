"""Stage 13 — H-OPEN: deterministic session-entry hypothesis (ТЗ §10).

Motivation (measured, registered as H-STOPEDGE): VKCO's minute-to-close
intraday returns have mean ≈ 0 but a FAT LEFT TAIL (~4% of days < −3%);
a fixed −0.8% stop truncates that tail while the exit at 22:59 keeps the
typical small move.  Random controls with X1 exits show +0.3%/entry net.
H-OPEN makes the entry DETERMINISTIC (first TF bar closing at/after 10:00
MSK, 1 trade/day) so the effect can be tested without entry-timing freedom:
  variants: stops {FIX08, BST_ATR(10)} × exits {X1, X0} on M5/M15/M30/H1
Random baseline: the same rule with the entry minute jittered ±30 min
(seeds 1..20) — expected ≈ same, confirms no entry-timing skill involved.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR
from metrics import bootstrap_mean_ci, metrics_from_trades, wilson_ci
from stage3_modeA import DayBatches, replay_signal
from tf_data import day_list_from_audit
from tf_engine import run_days, trades_to_rows

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "h_open"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    dates = day_list_from_audit(AUDIT, "NORMALIZED")
    rows = []
    trades_all = []
    for tf in ("M5", "M15", "M30", "H1"):
        for stop, exit_kind, label in (("FIX08", "X1", "stop0.8"),
                                       ("BST_ATR", "X1", "stopBST_ATR"),
                                       ("FIX08", "X0", "stop0.8_X0mgmt")):
            cfg = {"family": "OPEN", "exit_kind": exit_kind, "stop_policy": stop}
            sim = run_days(tf, dates, cfg, cost_mult=1.0, side=1)
            tr = pd.DataFrame(trades_to_rows(sim, tf, f"H-OPEN_{label}",
                                            "NORMALIZED", 1.0))
            if len(tr):
                tr.to_csv(OUT / f"trades_{tf}_{label}.csv", index=False)
                trades_all.append(tr)
            m = metrics_from_trades(tr) if len(tr) else {"trades": 0}
            lo, hi = bootstrap_mean_ci(tr["net"].to_numpy()) if len(tr) else (np.nan, np.nan)
            w = int((tr["net"] > 0).sum()) if len(tr) else 0
            wl, wh = wilson_ci(w, len(tr)) if len(tr) else (np.nan, np.nan)
            rows.append(dict(tf=tf, variant=label, **{
                k: m.get(k) for k in ("trades", "win_rate", "net_pnl",
                                      "profit_factor", "max_drawdown",
                                      "expectancy")}, ci_lo=lo, ci_hi=hi,
                wr_lo=wl, wr_hi=wh))
            print(f"  [{tf}] {label}: {m.get('trades')} trades "
                  f"net={m.get('net_pnl', 0):+.2f} PF={m.get('profit_factor', float('nan')):.3f}",
                  flush=True)
    pd.DataFrame(rows).to_csv(OUT / "h_open_results.csv", index=False)
    if trades_all:
        pd.concat(trades_all, ignore_index=True).to_csv(
            OUT / "h_open_trades.csv", index=False)
    print("H-OPEN DONE", flush=True)


if __name__ == "__main__":
    main()

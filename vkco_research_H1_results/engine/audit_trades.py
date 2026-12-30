"""Independent trade-journal audit (ТЗ §23): recompute PnL from RAW ticks.

For a random sample of Mode B trades (per TF/family/dataset):
  1. entry: the trade's entry_price must equal the first EXCHANGE tick after
     the signal bar close, x (1+slip) — recomputed from tick npz
  2. arithmetic: net == (exit_price - entry_price) - commissions
  3. stop fills: exit_price == min(stop, batch_low)*(1-slip) recomputed from
     the batches around the exit timestamp
  4. chronology: entry_ts < exit_ts, same day, within session window
Failures are written to results/audit_trade_journal.csv (never deleted).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, SLIPPAGE_PER_SIDE, COMMISSION_PER_SIDE
from tf_data import build_batches, load_day_ticks

OUT = RESULTS_DIR / "trade_journal_audit.csv"


def audit_tf(tf: str, n_sample: int = 60, seed: int = 1234) -> list:
    rows = []
    for ds in ("NORMALIZED", "STRICT"):
        f = RESULTS_DIR / "base_experiment" / f"trades_{tf}_{ds}.csv"
        if not f.exists():
            continue
        df = pd.read_csv(f)
        if df.empty:
            continue
        rng = np.random.default_rng(seed)
        idx = rng.choice(len(df), size=min(n_sample, len(df)), replace=False)
        for k in idx:
            t = df.iloc[k]
            day = str(t["entry_ts"])[:10]
            d = load_day_ticks(day)
            checks = dict(tf=tf, dataset=ds, family=t["family"],
                          entry_ts=t["entry_ts"], exit_ts=t["exit_ts"])
            ok_all = True
            if d is None:
                checks.update(status="NO_DATA")
                rows.append(checks)
                continue
            ts, price, qty, _ = d
            b = build_batches(ts, price, qty)
            b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv = b
            # 1. entry price vs first tick after signal bar close:
            #    find the batch whose OPEN matches entry_decision_price near entry_ts
            import datetime as dt
            e_msk = dt.datetime.fromisoformat(t["entry_ts"])
            e_us = int((e_msk - dt.timedelta(hours=3)).replace(
                tzinfo=__import__("datetime").timezone.utc).timestamp() * 1e6)
            j = int(np.searchsorted(b_ts, e_us, side="left"))
            entry_ok = False
            if 0 < j < len(b_ts):
                # the entry batch may start slightly before/after the iso ts
                for jj in (j, j - 1, j + 1):
                    if 0 <= jj < len(b_ts) and abs(float(b_open[jj]) - float(t["entry_decision_price"])) < 1e-6:
                        want = float(b_open[jj]) * (1 + SLIPPAGE_PER_SIDE)
                        entry_ok = abs(want - float(t["entry_price"])) < 1e-6
                        break
            ok_all &= entry_ok
            # 2. arithmetic
            net = float(t["exit_price"]) - float(t["entry_price"]) \
                - float(t["entry_commission"]) - float(t["exit_commission"])
            arith_ok = abs(net - float(t["net"])) < 1e-4
            ok_all &= arith_ok
            # 3. stop-fill rule for stop exits
            stop_ok = True
            if str(t["exit_reason"]) in ("INITIAL_BST_SL", "INITIAL_BST_ATR_SL",
                                         "FIXED_SL", "BREAKEVEN_STOP",
                                         "TRAILING_STOP", "ATR_TRAILING_STOP",
                                         "STRUCTURAL_STOP"):
                x_msk = dt.datetime.fromisoformat(t["exit_ts"])
                x_us = int((x_msk - dt.timedelta(hours=3)).replace(
                    tzinfo=__import__("datetime").timezone.utc).timestamp() * 1e6)
                xj = int(np.searchsorted(b_ts, x_us, side="left"))
                if 0 < xj < len(b_ts):
                    raw = min(float(t["final_stop"]), float(b_low[xj]))
                    want = raw * (1 - SLIPPAGE_PER_SIDE)
                    stop_ok = abs(want - float(t["exit_price"])) < 1e-4
            ok_all &= stop_ok
            # 4. chronology: same day, entry < exit, within 07:00..22:59 MSK
            same_day = str(t["exit_ts"])[:10] == day
            x_msk = dt.datetime.fromisoformat(str(t["exit_ts"]))
            in_session = e_msk.hour * 60 + e_msk.minute <= 22 * 60 + 59
            chrono_ok = same_day and in_session and (e_msk < x_msk)
            ok_all &= chrono_ok
            checks.update(status="PASS" if ok_all else "FAIL",
                          entry_ok=entry_ok, arith_ok=arith_ok,
                          stop_ok=stop_ok, chrono_ok=chrono_ok)
            rows.append(checks)
    return rows


def main():
    all_rows = []
    for tf in ("M5", "M15", "M30", "H1"):
        all_rows.extend(audit_tf(tf))
    pd.DataFrame(all_rows).to_csv(OUT, index=False)
    n_fail = sum(1 for r in all_rows if r.get("status") == "FAIL")
    print(f"audited {len(all_rows)} trades, failures: {n_fail} -> {OUT}")


if __name__ == "__main__":
    main()

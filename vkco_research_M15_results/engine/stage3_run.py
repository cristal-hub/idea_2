"""Stage 3 runner — frozen entries × exit matrix + random controls (ТЗ §12-14).

Per TF and per entry family (F4, F5, F1):
  1. freeze the exit-independent signal stream (one pass; every closed bar
     logged with indicator state)
  2. replay frozen entries under the exit matrix:
       initial stops: BST / BST_ATR / FIX08
       management:    X1 / X0 / C1 / C2 / A1 / A2 / A3 / S1 / T30 / T60 /
                      T120 / TP1 / TP2 / REV (reverse MST-signal exit)
  3. random controls: seeds 1..30, entries matched per DAY and per TIME-OF-DAY
     (±30 min) to the family's frozen entries, same exit rules.

Only historical simulation. Signals frozen with F1/M1-style pass; every
replay is fully causal (entry = first tick of the batch after the signal bar).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TIMEFRAMES
from stage3_modeA import DayBatches, replay_signal
from tf_data import day_list_from_audit
from tf_engine import run_days

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "modeA"

FAMILY_CFGS = {
    "F4": {"family": "F4", "lookback": 60, "exit_kind": "X1", "stop_policy": "FIX08"},
    "F5": {"family": "F5", "exit_kind": "X1", "stop_policy": "FIX08"},
    "F1": {"family": "F1", "exit_kind": "X1", "stop_policy": "FIX08"},
}
STOP_POLICIES = ["BST", "BST_ATR", "FIX08"]
MANAGEMENTS = ["X1", "X0", "C1", "C2", "A1", "A2", "A3", "S1",
               "T30", "T60", "T120", "TP1", "TP2", "REV"]


def freeze(tf: str, fam_key: str) -> pd.DataFrame:
    dates = day_list_from_audit(AUDIT, "NORMALIZED")
    cfg = FAMILY_CFGS[fam_key]
    sim = run_days(tf, dates, cfg, cost_mult=1.0, side=1)
    df = pd.DataFrame(sim.signals)
    out_dir = OUT / tf
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / f"barlog_{tf}_{fam_key}.csv", index=False)
    return df[df["sig"] == 1].copy()


def day_bar_state(daylog: pd.DataFrame) -> dict:
    """Per-day causal ATR/swing/MST-dir lookup arrays for replay."""
    out = {}
    for day, g in daylog.groupby("day"):
        g = g[g["commit_batch_idx"] >= 0].sort_values("commit_batch_idx")
        out[day] = dict(
            commits=g["commit_batch_idx"].to_numpy(np.int64),
            atr10=g["atr10"].to_numpy(float),
            swing5=g["swing5"].to_numpy(float),
            mst_dir=g["mst_dir"].to_numpy(np.int64),
        )
    return out


def replay_matrix(tf: str, fam_key: str, sig_df: pd.DataFrame,
                  states: dict, stops=None, managements=None,
                  side: int = 1, cost_mult: float = 1.0) -> pd.DataFrame:
    stops = stops or STOP_POLICIES
    managements = managements or MANAGEMENTS
    rows = []
    by_day = {k: v for k, v in sig_df.groupby("day")}
    days = sorted(sig_df["day"].unique())
    t0 = time.time()
    for k, day in enumerate(days):
        st = states.get(day, {})
        dd = DayBatches(day, st)
        if not dd.ok:
            continue
        sigs = by_day[day].to_dict("records")
        for sp in stops:
            for mg in managements:
                for s in sigs:
                    r = replay_signal(dd, s, sp, mg, side=side,
                                      cost_mult=cost_mult)
                    if r:
                        r["tf"] = tf
                        r["family"] = fam_key
                        rows.append(r)
        if k % 60 == 0:
            print(f"    [{tf}/{fam_key}] day {k}/{len(days)} "
                  f"({time.time()-t0:.0f}s)", flush=True)
    return pd.DataFrame(rows)


def random_control(tf: str, fam_key: str, sig_df: pd.DataFrame, states: dict,
                   seeds=range(1, 31), stops=("FIX08", "BST"),
                   managements=("X1",), side: int = 1) -> pd.DataFrame:
    """Random entries matched per day and per time-of-day (±30 min window)."""
    rows = []
    seed_rows = {}
    sig_by_day = {k: v for k, v in sig_df.groupby("day")}
    # all candidate bars per day (bar_minute from the family barlog)
    barlog = pd.read_csv(OUT / tf / f"barlog_{tf}_{fam_key}.csv",
                         usecols=["day", "bar_id", "commit_batch_idx",
                                  "signal_price", "ts_iso", "bst_line", "bst_atr"])
    cand_by_day = {k: v for k, v in barlog.groupby("day")}
    days = sorted(barlog["day"].unique())
    for seed in seeds:
        rs = np.random.default_rng(seed)
        seed_rows = {} if False else seed_rows
        samples = []
        for day in days:
            g = sig_by_day.get(day)
            cands = cand_by_day.get(day)
            if g is None or cands is None or len(cands) == 0:
                continue
            bars = cands["bar_id"].to_numpy(np.int64)
            used = set()
            for _, s in g.iterrows():
                m0 = int(s["bar_minute"])
                win = bars[(bars >= m0 - 30) & (bars <= m0 + 30)]
                if len(win) == 0:
                    win = bars
                avail = [b for b in win if b not in used] or list(win)
                pick = int(avail[rs.integers(0, len(avail))])
                used.add(pick)
                row = cands[cands["bar_id"] == pick].iloc[0]
                samples.append(dict(
                    day=day, bar_minute=pick,
                    commit_batch_idx=int(row["commit_batch_idx"]),
                    signal_price=float(row["signal_price"]),
                    ts_iso=str(row["ts_iso"]), sig=1,
                    bst_line=float(row["bst_line"]) if pd.notna(row["bst_line"]) else None,
                    bst_atr=float(row["bst_atr"]) if pd.notna(row["bst_atr"]) else None))
        if not samples:
            continue
        sdf = pd.DataFrame(samples)
        seed_rows[seed] = sdf
    # day-outer loop: one DayBatches load per day, reused across ALL seeds
    # and stop/management combos
    day_sigs = {}
    for seed, sdf in seed_rows.items():
        for day, g in sdf.groupby("day"):
            day_sigs.setdefault(day, []).extend(
                [(seed, rec) for rec in g.to_dict("records")])
    for day, items in day_sigs.items():
        st = states.get(day, {})
        dd = DayBatches(day, st)
        if not dd.ok:
            continue
        for seed, rec in items:
            for sp in stops:
                for mg in managements:
                    r = replay_signal(dd, rec, sp, mg, side=side,
                                      cost_mult=1.0)
                    if r:
                        r["tf"] = tf
                        r["family"] = f"RAND{seed}_{fam_key}"
                        r["seed"] = seed
                        rows.append(r)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    ap.add_argument("--families", default="F4,F5,F1")
    ap.add_argument("--skip-matrix", action="store_true")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    fams = args.families.split(",")
    OUT.mkdir(parents=True, exist_ok=True)
    for tf in tfs:
        for fam_key in fams:
            print(f"[{tf}/{fam_key}] freezing signals...", flush=True)
            sig_df = freeze(tf, fam_key)
            print(f"  frozen entries: {len(sig_df)}", flush=True)
            states = day_bar_state(pd.read_csv(OUT / tf / f"barlog_{tf}_{fam_key}.csv"))
            if not args.skip_matrix:
                mat = replay_matrix(tf, fam_key, sig_df, states)
                mat.to_csv(OUT / tf / f"exit_matrix_{fam_key}.csv", index=False)
                print(f"  exit matrix rows: {len(mat)}", flush=True)
                rc = random_control(tf, fam_key, sig_df, states)
                rc.to_csv(OUT / tf / f"random_control_{fam_key}.csv", index=False)
                print(f"  random control rows: {len(rc)}", flush=True)
    print("STAGE3 DONE", flush=True)


if __name__ == "__main__":
    main()

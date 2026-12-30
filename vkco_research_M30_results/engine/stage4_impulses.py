"""Stage 4 — impulse study (ТЗ §9).

All measurements use ONLY 1m bars built from EXCHANGE ticks (documented;
intra-minute order irrelevant for reach extremes).  The future is used ONLY
for historical labelling/estimation, never for signals (ТЗ §3.5, §9).

Outputs per decision grid (TF bar closes):
  * P(reach +x% within h) / P(reach -x% within h), x in thresholds,
    h in {5m,15m,30m,1h,2h,4h,session_end}
  * first-touch: P(up target before down stop), ties reported separately
Impulse episodes: zigzag pivots on 1m bars, delta in {0.3,0.5,1,2,3}%:
  frequency, duration, max adverse excursion, volume, time-of-day,
  pre-impulse features, continuation probability.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TIMEFRAMES, TF_MINUTES
from tf_data import build_batches, load_day_ticks, day_list_from_audit

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "impulses"

THRESHOLDS = [0.003, 0.005, 0.0075, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05]
HORIZONS_MIN = [5, 15, 30, 60, 120, 240]          # + session end
ZIGZAG_DELTAS = [0.003, 0.005, 0.01, 0.02, 0.03]
SESSION_END_MIN = 22 * 60 + 59
SESSION_START_MIN = 7 * 60


def day_1m_bars(date: str):
    """1m OHLCV from batches of the day (EXCHANGE ticks)."""
    d = load_day_ticks(date)
    if d is None or len(d[0]) == 0:
        return None
    ts, price, qty, _ = d
    b = build_batches(ts, price, qty)
    b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv = b
    m = (b_ts // 1_000_000 // 60 + 180) % 1440
    df = pd.DataFrame({"m": m, "open": b_open, "high": b_high, "low": b_low,
                       "close": b_close, "qty": b_qty, "pv": b_pv})
    g = df.groupby("m").agg(open=("open", "first"), high=("high", "max"),
                            low=("low", "min"), close=("close", "last"),
                            qty=("qty", "sum"), pv=("pv", "sum")).sort_index()
    return g


def forward_extremes(g: pd.DataFrame, horizon_min: int) -> tuple:
    """For each 1m bar i: max high / min low over (i, i+h] minutes (session-
    bounded).  Monotonic deque, O(n)."""
    highs = g["high"].to_numpy(float)
    lows = g["low"].to_numpy(float)
    mins = g.index.to_numpy(np.int64)
    n = len(g)
    fmax = np.full(n, np.nan)
    fmin = np.full(n, np.nan)
    if horizon_min >= 9999:                       # session end
        # suffix extremes
        smax = np.full(n, np.nan); smin = np.full(n, np.nan)
        acc_hi = -np.inf; acc_lo = np.inf
        for k in range(n - 1, -1, -1):
            smax[k] = acc_hi; smin[k] = acc_lo
            acc_hi = max(acc_hi, highs[k]); acc_lo = min(acc_lo, lows[k])
        return smax, smin
    from collections import deque
    dq_max = deque(); dq_min = deque()
    j = 0
    for i in range(n):
        end = mins[i] + horizon_min
        while j < n and mins[j] <= end:
            while dq_max and highs[dq_max[-1]] <= highs[j]:
                dq_max.pop()
            dq_max.append(j)
            while dq_min and lows[dq_min[-1]] >= lows[j]:
                dq_min.pop()
            dq_min.append(j)
            j += 1
        while dq_max and dq_max[0] <= i:
            dq_max.popleft()
        while dq_min and dq_min[0] <= i:
            dq_min.popleft()
        fmax[i] = highs[dq_max[0]] if dq_max else np.nan
        fmin[i] = lows[dq_min[0]] if dq_min else np.nan
    return fmax, fmin


def zigzag_episodes(g: pd.DataFrame, delta: float) -> list:
    """Zigzag on 1m closes: episodes between alternating pivots where the
    counter-move exceeds delta.  Returns one record per completed episode."""
    c = g["close"].to_numpy(float)
    hi = g["high"].to_numpy(float)
    lo = g["low"].to_numpy(float)
    qty = g["qty"].to_numpy(float)
    mins = g.index.to_numpy(np.int64)
    n = len(c)
    if n < 3:
        return []
    episodes = []                                   # (i_pivot, i_end, pivot_price, dir)
    pivot_i = 0
    pivot_p = c[0]
    d = 0                                           # 0 unknown, +1 up leg, -1 down leg
    extreme_i = 0
    extreme_p = c[0]
    # d==0 phase: track BOTH running extremes from the first bar; the first
    # delta-sized move FROM A RUNNING EXTREME starts the first leg
    run_max_i = run_min_i = 0
    run_max = run_min = c[0]
    for i in range(1, n):
        if d == 0:
            if c[i] > run_max:
                run_max, run_max_i = c[i], i
            if c[i] < run_min:
                run_min, run_min_i = c[i], i
            if c[i] >= run_min * (1 + delta):
                d, pivot_i, pivot_p = 1, run_min_i, run_min
                extreme_i, extreme_p = i, c[i]
            elif c[i] <= run_max * (1 - delta):
                d, pivot_i, pivot_p = -1, run_max_i, run_max
                extreme_i, extreme_p = i, c[i]
            continue
        if d == 1:
            if c[i] > extreme_p:
                extreme_p, extreme_i = c[i], i
            elif c[i] <= extreme_p * (1 - delta):
                episodes.append((pivot_i, extreme_i, i, pivot_p, 1))
                d = -1
                pivot_i, pivot_p = i, c[i]
                extreme_i, extreme_p = i, c[i]
        else:
            if c[i] < extreme_p:
                extreme_p, extreme_i = c[i], i
            elif c[i] >= extreme_p * (1 + delta):
                episodes.append((pivot_i, extreme_i, i, pivot_p, -1))
                d = 1
                pivot_i, pivot_p = i, c[i]
                extreme_i, extreme_p = i, c[i]
    out = []
    for i0, i_ext, i1, p0, d0 in episodes:
        ext_p_used = c[i_ext] if i_ext < n else c[-1]
        move = d0 * (ext_p_used / p0 - 1)          # signed move pivot->extreme
        seg_hi = float(hi[i0:i_ext + 1].max())
        seg_lo = float(lo[i0:i_ext + 1].min())
        out.append(dict(
            delta=delta, direction=d0,
            start_min=int(mins[i0]), ext_min=int(mins[i_ext]), end_min=int(mins[i1]),
            start_price=p0, extreme_price=ext_p_used,
            move_pct=abs(move), duration_min=int(mins[i1] - mins[i0]),
            mae_pct=abs(min(seg_lo / p0 - 1, 0.0)) if d0 == 1
                    else abs(max(seg_hi / p0 - 1, 0.0)),
            volume=float(qty[i0:i1].sum()),
        ))
    return out


def run_tf(tf: str, dates: list):
    tfm = TF_MINUTES[tf]
    reach_rows = []
    ft_rows = []
    episode_rows = []
    for di, date in enumerate(dates):
        g = day_1m_bars(date)
        if g is None or len(g) < 30:
            continue
        c = g["close"].to_numpy(float)
        mins = g.index.to_numpy(np.int64)
        # decision grid = TF bar closes (approximated by 1m bars at TF
        # boundaries that traded; documented)
        grid = np.flatnonzero(((mins + 1) % tfm == 0))
        if len(grid) == 0:
            continue
        exts = {}
        for h in HORIZONS_MIN:
            exts[h] = forward_extremes(g, h)
        exts["session"] = forward_extremes(g, 9999)
        for h, (fmax, fmin) in exts.items():
            up = fmax / c - 1.0
            dn = 1.0 - fmin / c
            for x in THRESHOLDS:
                reach_rows.append(dict(
                    tf=tf, day=date, horizon=str(h), thr=x,
                    n_decisions=len(grid),
                    p_up=float(np.nanmean(up[grid] >= x)),
                    p_dn=float(np.nanmean(dn[grid] >= x)),
                ))
        # first-touch on 1m bars (ties counted separately)
        for x in [0.005, 0.01, 0.02]:
            for y in [0.005, 0.008, 0.01, 0.02]:
                fmax, fmin = exts["session"]
                up_hit = fmax >= c * (1 + x)
                dn_hit = fmin <= c * (1 - y)
                fu = np.where(up_hit, mins, 10 ** 9)
                fd = np.where(dn_hit, mins, 10 ** 9)
                su = np.full(len(c) + 1, 10 ** 9)
                sd = np.full(len(c) + 1, 10 ** 9)
                for k in range(len(c) - 1, -1, -1):
                    su[k] = min(su[k + 1], fu[k])
                    sd[k] = min(sd[k + 1], fd[k])
                gu = grid[grid + 1 < len(c)]
                up_first = su[gu + 1]; dn_first = sd[gu + 1]
                tie = (up_first == dn_first)
                nohit = (up_first == 10 ** 9) & (dn_first == 10 ** 9)
                ft_rows.append(dict(
                    tf=tf, day=date, up_thr=x, dn_thr=y,
                    n=len(gu), ties=int(tie.sum()),
                    p_up_first=float(np.mean((up_first < dn_first)[~tie])) if (~tie).any() else np.nan,
                    p_dn_first=float(np.mean((dn_first < up_first)[~tie])) if (~tie).any() else np.nan,
                    p_neither=float(np.mean(nohit)),
                ))
        for delta in ZIGZAG_DELTAS:
            for ep in zigzag_episodes(g, delta):
                ep.update(tf=tf, day=date)
                episode_rows.append(ep)
        if di % 100 == 0:
            print(f"  [{tf}] day {di}/{len(dates)}", flush=True)
    return (pd.DataFrame(reach_rows), pd.DataFrame(ft_rows),
            pd.DataFrame(episode_rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    dates = day_list_from_audit(AUDIT, "NORMALIZED")
    OUT.mkdir(parents=True, exist_ok=True)
    for tf in tfs:
        print(f"[{tf}] impulse study on {len(dates)} days", flush=True)
        reach, ft, eps = run_tf(tf, dates)
        reach.to_csv(OUT / f"impulse_reach_{tf}.csv", index=False)
        ft.to_csv(OUT / f"impulse_first_touch_{tf}.csv", index=False)
        eps.to_csv(OUT / f"impulse_episodes_{tf}.csv", index=False)
        print(f"  reach rows {len(reach)}, episodes {len(eps)}", flush=True)
    print("IMPULSE STUDY DONE", flush=True)


if __name__ == "__main__":
    main()

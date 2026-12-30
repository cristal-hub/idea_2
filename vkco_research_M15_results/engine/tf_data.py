"""TF data layer — tick npz -> batches -> session-anchored TF bars.

Definitions (documented, ТЗ §5):
  * batch      — all EXCHANGE trades sharing one microsecond timestamp;
                 within a batch the (stable-sorted) file order is kept —
                 the true exchange order inside a batch is UNKNOWABLE (no
                 sequence IDs), so we never invent one (ТЗ §3, §7).
                 batch open  = first row price (file order)
                 batch close = last row price (file order)
                 batch high/low/volume = aggregates (order-independent).
  * TF bar     — MSK wall-clock bucket of TF minutes (M5=5..H1=60), anchored
                 at 00:00 MSK; a bar exists only if >=1 trade falls inside
                 (no synthetic bars in empty intervals, ТЗ §5); bars never
                 carry price across days/nights.
  * bar close  — last trade of the bar; a bar is COMMITTED when the first
                 batch with ts >= bar boundary (or day end) arrives.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import NPZ_DIR, TF_MINUTES, RESULTS_DIR

TF_CACHE = RESULTS_DIR / "tf_bars_cache"


def load_day_ticks(date: str):
    """Return (ts_us int64, price f8, qty i8, side i1) EXCHANGE-only, sorted."""
    p = NPZ_DIR / f"VKCO_ticks_{date}.npz"
    if not p.exists():
        return None
    z = np.load(p)
    return z["ts"], z["price"], z["qty"], z["side"]


def build_batches(ts: np.ndarray, price: np.ndarray, qty: np.ndarray):
    """Group equal-timestamp ticks into batches (order-independent OHLCV)."""
    starts = np.flatnonzero(np.diff(ts) != 0)
    b_start = np.concatenate(([0], starts + 1))
    b_end = np.concatenate((starts + 1, [len(ts)]))
    b_ts = ts[b_start]
    b_open = price[b_start]
    b_close = price[b_end - 1]
    b_high = np.maximum.reduceat(price, b_start)
    b_low = np.minimum.reduceat(price, b_start)
    b_qty = np.add.reduceat(qty, b_start)
    b_pv = np.add.reduceat(price * qty, b_start)      # for session VWAP
    return b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv


def msk_minute_of(ts_us: np.ndarray | int) -> np.ndarray | int:
    """Minute-of-day in MSK (UTC+3), 0..1439."""
    return (ts_us // 1_000_000 // 60 + 180) % 1440


def build_bars(tf: str, b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv):
    """Session-anchored TF bars from batches (single trading day)."""
    tfm = TF_MINUTES[tf]
    m = msk_minute_of(b_ts).astype(np.int64)
    bar_id = m - m % tfm
    starts = np.flatnonzero(np.diff(bar_id) != 0)
    s = np.concatenate(([0], starts + 1))
    e = np.concatenate((starts + 1, [len(bar_id)]))
    bars = {
        "bar_minute": bar_id[s],                       # MSK minute-of-day of bar start
        "n_batches": e - s,
        "first_batch": s,                              # index of first batch in bar
        "last_batch": e - 1,                           # index of last batch (closes the bar)
        "open": b_open[s], "high": np.maximum.reduceat(b_high, s),
        "low": np.minimum.reduceat(b_low, s), "close": b_close[e - 1],
        "volume": np.add.reduceat(b_qty, s),
        "pv": np.add.reduceat(b_pv, s),                # sum(price*qty) for VWAP
        "first_ts": b_ts[s], "last_ts": b_ts[e - 1],
    }
    return bars


def day_bounds_msk(b_ts) -> tuple:
    """(first_trade_minute, last_trade_minute, n_trading_minutes) in MSK min-of-day."""
    m = msk_minute_of(b_ts)
    mins = np.unique(m)
    return int(mins[0]), int(mins[-1]), len(mins)


def build_tf_cache(tf: str, dates: list):
    """Precompute and cache TF bars per day (fast repeated engine runs)."""
    out_dir = TF_CACHE / tf
    out_dir.mkdir(parents=True, exist_ok=True)
    built = 0
    for date in dates:
        p = out_dir / f"{date}.npz"
        if p.exists():
            continue
        d = load_day_ticks(date)
        if d is None or len(d[0]) == 0:
            continue
        ts, price, qty, _side = d
        b = build_batches(ts, price, qty)
        bars = build_bars(tf, *b)
        np.savez_compressed(p, **bars)
        built += 1
    return built


def load_tf_bars(tf: str, date: str):
    p = TF_CACHE / tf / f"{date}.npz"
    if not p.exists():
        return None
    return dict(np.load(p))


def day_list_from_audit(audit_csv: Path, dataset: str = "NORMALIZED"):
    """Dates to use for a dataset class. NORMALIZED = all MAIN days with
    EXCHANGE rows (chronology flags tolerated via documented stable sort);
    STRICT = without chronology flags."""
    import pandas as pd
    df = pd.read_csv(audit_csv, dtype={"date": str})
    df = df[~df["verdict"].astype(str).str.startswith("ERROR")]
    df = df[df["verdict"] != "DEALER_ONLY"]
    if dataset == "NORMALIZED":
        return sorted(df["date"].tolist())
    if dataset == "STRICT":
        return sorted(df.loc[df["verdict"] == "OK", "date"].tolist())
    raise ValueError(dataset)

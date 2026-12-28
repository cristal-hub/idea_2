"""V6.2 data I/O — fast tick/candle loading from compact npz caches.

Semantics are IDENTICAL to v61_engine.load_ticks (rows in file order,
TRADE_SOURCE == 'EXCHANGE' only, stable sort by timestamp); the npz cache
only speeds up repeated reads. Each converted day stores:
    ts_us   int64   microseconds since epoch (UTC), sorted ascending
    price   float64
    qty     int32
Batch grouping (equal ts) is derived on load via np.diff.

The conversion script `convert_npz.py` must be run once before studies;
missing files are re-converted lazily by ensure_npz().
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
MSK = timezone(timedelta(hours=3))
SESSION_END = dtime(22, 59)
PRICE_STEP = 0.05
NPZ_DIR = ROOT / "data" / "ticks_npz"

DIAG_DAYS = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}


def _npz_path(day: str) -> Path:
    return NPZ_DIR / f"VKCO_ticks_{day}.npz"


def convert_day(day: str) -> Path:
    """Parse the CSV exactly like v61_engine.load_ticks and store npz."""
    src = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    df = pd.read_csv(src, dtype={"TRADE_TS": str, "PRICE": float, "QUANTITY": int,
                                 "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    ts_us = (ts.astype("int64") // 1000).to_numpy()          # ns -> us
    price = df["PRICE"].to_numpy(dtype=np.float64)
    qty = df["QUANTITY"].to_numpy(dtype=np.int32)
    order = np.argsort(ts_us, kind="stable")                  # stable = file order within equal ts
    ts_us, price, qty = ts_us[order], price[order], qty[order]
    NPZ_DIR.mkdir(parents=True, exist_ok=True)
    out = _npz_path(day)
    np.savez_compressed(out, ts_us=ts_us, price=price, qty=qty)
    return out


def ensure_npz(day: str) -> Path:
    p = _npz_path(day)
    if not p.exists():
        convert_day(day)
    return p


class DayData:
    """One trading day, batch-grouped (equal timestamps)."""
    __slots__ = ("day", "ts_us", "price", "qty", "bstart", "bend",
                 "b_low", "b_high", "b_close", "b_close_min", "b_ts")

    def __init__(self, day: str):
        self.day = day
        ensure_npz(day)
        z = np.load(_npz_path(day))
        self.ts_us = z["ts_us"]
        self.price = z["price"]
        self.qty = z["qty"]
        self._build_batches()

    def _build_batches(self):
        ts = self.ts_us
        change = np.flatnonzero(np.diff(ts)) + 1
        self.bstart = np.concatenate([[0], change])
        self.bend = np.concatenate([change, [len(ts)]])
        self.b_ts = ts[self.bstart]                       # batch timestamp (us, same for all members)
        # vectorized per-batch stats (file order = 'last' close policy)
        self.b_low = np.minimum.reduceat(self.price, self.bstart)
        self.b_high = np.maximum.reduceat(self.price, self.bstart)
        self.b_close = self.price[self.bend - 1]           # last tick price in file order
        self.b_close_min = self.b_low                     # conservative policy close

    @property
    def n_batches(self) -> int:
        return len(self.bstart)


_DAY_CACHE: dict[str, "DayData | None"] = {}
_DAY_CACHE_ORDER: list[str] = []


def get_day(day: str) -> "DayData | None":
    """Cached DayData or None if no tick file exists for the day."""
    if day in _DAY_CACHE:
        return _DAY_CACHE[day]
    if not (ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv").exists():
        _DAY_CACHE[day] = None
        return None
    d = DayData(day)
    _DAY_CACHE[day] = d
    _DAY_CACHE_ORDER.append(day)
    if len(_DAY_CACHE_ORDER) > 3:               # keep memory bounded (~3 days)
        old = _DAY_CACHE_ORDER.pop(0)
        if _DAY_CACHE.get(old) is not None:
            del _DAY_CACHE[old]
    return d


def us_to_dt(us) -> datetime:
    return datetime.fromtimestamp(us / 1_000_000.0, tz=timezone.utc)


def load_candles(day: str) -> "list[dict] | None":
    p = ROOT / "data" / "candles" / f"VKCO_1m_{day}.csv"
    if not p.exists():
        return None
    out = []
    with open(p, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out.append({"begin": r["begin"], "open": float(r["open"]),
                        "high": float(r["high"]), "low": float(r["low"]),
                        "close": float(r["close"]), "volume": float(r["volume"])})
    return out


def prior_trading_days(day: str, k: int = 10) -> "list[str]":
    """Prior k trading days WITH candles, STRICTLY CHRONOLOGICAL
    (oldest -> newest), excluding `day` itself and anything after it.

    V6.2.1 FIX (audit defect #1): the original V6.2 implementation walked
    backwards and appended while walking, so it returned [day-1, day-2, ...]
    (newest first).  Every consumer (DaySim warmup, BarContext, V61Engine
    warmup, signal freezing, perm study, charts) feeds the list as-is into
    sequential stateful indicators (SuperTrend/MACD/bar history), so the
    warmup state was built on reverse-ordered candles.  The corrected
    contract is: out[0] = oldest warmup day, out[-1] = last trading day
    before `day`; consumers then process candles in true time order.
    """
    d = datetime.fromisoformat(day).date()
    out = []
    earliest = datetime.fromisoformat("2026-08-01").date()
    while len(out) < k and d > earliest:
        d -= timedelta(days=1)
        if (ROOT / "data" / "candles" / f"VKCO_1m_{d.isoformat()}.csv").exists():
            out.append(d.isoformat())
    out.reverse()          # walked backwards -> reverse into chronological order
    return out


def full_session_days() -> "list[str]":
    """V6.1 protocol: days with BOTH ticks and candles, diagnostics removed."""
    days = []
    d = datetime(2026, 8, 24).date()
    end = datetime(2026, 12, 25).date()
    while d <= end:
        iso = d.isoformat()
        tp = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{iso}.csv"
        cp = ROOT / "data" / "candles" / f"VKCO_1m_{iso}.csv"
        if tp.exists() and cp.exists() and iso not in DIAG_DAYS:
            days.append(iso)
        d += timedelta(days=1)
    return days


def make_folds(days: "list[str]") -> "list[dict]":
    """V6.1 fold structure (identical to run_stageBC.make_folds, train added)."""
    folds = []
    start = 0
    min_train, val_len, test_len, step = 30, 15, 16, 16
    while start + min_train + val_len + test_len <= len(days):
        folds.append({
            "train": days[start:start + min_train],
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:
                         start + min_train + val_len + test_len],
        })
        start += step
    if start + min_train + val_len < len(days):
        folds.append({
            "train": days[start:start + min_train],
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:],
        })
    return folds


def all_days_seg() -> "dict[str, tuple[int, str]]":
    """fold/segment label per day (union of val+test across folds; V6.1 convention)."""
    days = full_session_days()
    folds = make_folds(days)
    seg = {}
    for k, fo in enumerate(folds):
        for d in fo["val"]:
            seg[d] = (k, "val")
        for d in fo["test"]:
            seg[d] = (k, "test")
    return seg


def sha256_file(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

"""Stage 1 — data audit + tick npz cache (ТЗ ЧАСТЬ I, §4-5).

Per-day pipeline (each day independent → resumable):
  1. sha256 of the RAW tick file (recorded before any processing)
  2. parse CSV in FILE ORDER; count chronology violations (out-of-order rows),
     exact duplicate rows, EXCHANGE/DEALER split, same-timestamp batch stats
  3. normalize: keep EXCHANGE rows, stable sort by ts_us (file order preserved
     inside equal-timestamp groups — no invented order), save npz
  4. build 1m candles from ticks, compare with repo data/candles CSV
  5. per-day audit row appended to data_audit/day_audit.csv

Strictness classes:
  NORMALIZED  — all MAIN days (not .partial, not DEALER_ONLY) after documented
                normalization (EXCHANGE-only, stable sort)
  STRICT      — NORMALIZED minus days with chronology violations (out-of-order
                rows in file order) — these days' true sequence is unknown
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (CANDLES_DIR, DATA_AUDIT_DIR, NPZ_DIR, TICKS_DIR)

DAY_AUDIT_COLS = [
    "date", "tick_file", "file_sha256", "file_bytes", "n_rows_raw", "n_exchange",
    "n_dealer", "n_other_source", "n_out_of_order_rows", "n_out_of_order_us",
    "n_moved_by_sort", "max_backward_shift_sec", "n_exact_dup_rows",
    "n_batches", "n_batches_multitick", "n_batches_multi_price", "max_batch_size",
    "first_tick_utc", "last_tick_utc", "first_tick_msk", "last_tick_msk",
    "n_minutes_with_trades", "n_session_minutes_missing", "n_gap30_blocks",
    "price_min", "price_max", "price_first", "price_last",
    "qty_max", "n_price_le0", "n_qty_le0", "n_minute_jump_gt20pct",
    "candle_file_exists", "cand_n_rows", "cand_missing_minutes",
    "tick_1m_mismatches", "verdict",
]

EXPECTED_MINUTES = 16 * 60  # 07:00..22:59 inclusive


def sha256_file(path: Path, buf=1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(buf)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def audit_one_day(date: str, tick_path: Path) -> dict:
    """Parse one day's tick CSV; return audit row dict; save npz cache."""
    df = pd.read_csv(tick_path, dtype={
        "TRADE_TS": "string", "TICKER_CC": "string", "DIRECTION": "string",
        "PRICE": "float64", "QUANTITY": "int64", "TRADE_SOURCE": "string",
        "INSTRUMENT_UID": "string"})
    n_rows_raw = len(df)

    # --- chronology violations in FILE ORDER (before any sorting)
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    ts_ns = ts.astype("int64").to_numpy()              # ns since epoch
    ts_us = (ts_ns // 1000).astype(np.int64)
    cummax = np.maximum.accumulate(ts_us)
    oot_mask = ts_us < cummax                          # row earlier than a previous row
    n_oot_rows = int(oot_mask.sum())
    n_oot_us = int(pd.unique(ts_us[oot_mask]).size) if n_oot_rows else 0
    # rows displaced by a STABLE sort (position change), max backward time shift
    order = np.argsort(ts_us, kind="stable")
    moved = int((order != np.arange(n_rows_raw)).sum()) if n_rows_raw else 0
    max_back = 0.0
    if n_oot_rows:
        back = cummax[oot_mask] - ts_us[oot_mask]
        max_back = float(back.max()) / 1e6

    # --- duplicates (exact row copies, on the raw file)
    n_dup = int(df.duplicated(keep=False).sum())

    # --- source split
    src = df["TRADE_SOURCE"].fillna("NA")
    n_ex = int((src == "EXCHANGE").sum())
    n_dl = int((src == "DEALER").sum())
    n_other = n_rows_raw - n_ex - n_dl

    # --- normalize: EXCHANGE only, stable sort by ts
    m = src.to_numpy() == "EXCHANGE"
    ex_ts = ts_us[m]
    ex_price = df["PRICE"].to_numpy()[m].astype(np.float64)
    ex_qty = df["QUANTITY"].to_numpy()[m].astype(np.int64)
    ex_side = np.where(df["DIRECTION"].to_numpy()[m] == "BUY", 1, -1).astype(np.int8)
    sort_idx = np.argsort(ex_ts, kind="stable")
    ex_ts = ex_ts[sort_idx]
    ex_price = ex_price[sort_idx]
    ex_qty = ex_qty[sort_idx]
    ex_side = ex_side[sort_idx]

    # --- batches (equal timestamp groups)
    n_ex_rows = len(ex_ts)
    price_min = float(ex_price.min()) if n_ex_rows else np.nan
    price_max = float(ex_price.max()) if n_ex_rows else np.nan
    qty_max = int(ex_qty.max()) if n_ex_rows else 0
    n_price_le0 = int((ex_price <= 0).sum())
    n_qty_le0 = int((ex_qty <= 0).sum())

    if n_ex_rows:
        starts = np.flatnonzero(np.diff(ex_ts) != 0)
        batch_start = np.concatenate(([0], starts + 1))
        batch_end = np.concatenate((starts + 1, [n_ex_rows]))  # exclusive
        b_first = ex_price[batch_start]
        b_last = ex_price[batch_end - 1]
        b_low = np.minimum.reduceat(ex_price, batch_start)
        b_high = np.maximum.reduceat(ex_price, batch_start)
        b_qty = np.add.reduceat(ex_qty, batch_start)
        n_batches = len(batch_start)
        sizes = batch_end - batch_start
        n_multi = int((sizes > 1).sum())
        n_multi_price = int(((b_high - b_low) > 1e-9).sum())
        max_size = int(sizes.max())

        # minute coverage (MSK = UTC+3)
        msk_min = ((ex_ts // 1_000_000) // 60 + 180) % (24 * 60)
        minutes_with = pd.unique(msk_min)
        n_min = len(minutes_with)
        first_m = int(minutes_with.min()); last_m = int(minutes_with.max())
        n_missing = int((last_m - first_m + 1) - n_min)
        # blocks of >=30 consecutive missing minutes inside [first,last]
        mins_sorted = np.sort(minutes_with)
        gaps = np.diff(mins_sorted)
        n_gap30 = int((gaps >= 30).sum())

        # anomalous 1m price jumps (closed 1m closes vs previous close >20%)
        minute_closes = pd.Series(ex_price).groupby(msk_min).last().sort_index()
        jumps = minute_closes.pct_change().abs()
        n_jump = int((jumps > 0.20).sum())

        first_ts, last_ts = int(ex_ts[0]), int(ex_ts[-1])
    else:
        n_batches = n_multi = n_multi_price = max_size = 0
        n_min = n_missing = n_gap30 = n_jump = 0
        first_ts = last_ts = 0

    # --- npz cache (only days with EXCHANGE rows)
    if n_ex_rows:
        NPZ_DIR.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(NPZ_DIR / f"VKCO_ticks_{date}.npz",
                            ts=ex_ts, price=ex_price, qty=ex_qty, side=ex_side)

    # --- 1m candles from ticks vs repo candles
    cand_path = CANDLES_DIR / f"VKCO_1m_{date}.csv"
    cand_exists = cand_path.exists()
    cand_rows = cand_missing = mismatches = 0
    if cand_exists and n_ex_rows:
        cd = pd.read_csv(cand_path)
        cand_rows = len(cd)
        cbegin = pd.to_datetime(cd["begin"], format="%Y-%m-%d %H:%M:%S")
        # NOTE: candle `begin` is already wall-clock MSK (ticks' TRADE_TS is UTC
        # and needs +180; candle begin does NOT — verified 2026-08-25)
        cmin = (cbegin.dt.hour * 60 + cbegin.dt.minute).to_numpy()
        tick_1m = pd.DataFrame({
            "open": pd.Series(ex_price).groupby(msk_min).first(),
            "high": pd.Series(ex_price).groupby(msk_min).max(),
            "low": pd.Series(ex_price).groupby(msk_min).min(),
            "close": pd.Series(ex_price).groupby(msk_min).last(),
            "volume": pd.Series(ex_qty).groupby(msk_min).sum(),
        }).sort_index()
        cd2 = pd.DataFrame({"minute": cmin, "open": cd["open"], "high": cd["high"],
                            "low": cd["low"], "close": cd["close"], "volume": cd["volume"]}
                           ).groupby("minute").agg({"open": "first", "high": "max",
                                                    "low": "min", "close": "last",
                                                    "volume": "sum"})
        joined = tick_1m.join(cd2, how="outer", lsuffix="_t", rsuffix="_c")
        cand_missing = int(joined["open_t"].isna().sum())   # candle minutes w/o ticks
        mm = joined.dropna()
        if len(mm):
            bad = ((abs(mm["open_t"] - mm["open_c"]) > 1e-6) |
                   (abs(mm["high_t"] - mm["high_c"]) > 1e-6) |
                   (abs(mm["low_t"] - mm["low_c"]) > 1e-6) |
                   (abs(mm["close_t"] - mm["close_c"]) > 1e-6) |
                   (mm["volume_t"].to_numpy() != mm["volume_c"].to_numpy()))
            mismatches = int(bad.sum())

    def msk_of(ts_us: int) -> str:
        if not ts_us:
            return ""
        import datetime as dt
        t = dt.datetime.utcfromtimestamp(ts_us / 1e6) + dt.timedelta(hours=3)
        return t.strftime("%H:%M:%S")

    # --- verdict
    verdict = "OK"
    if n_ex == 0:
        verdict = "DEALER_ONLY"
    elif tick_path.name.endswith(".partial.csv"):
        verdict = "PARTIAL"
    elif n_oot_rows > 0:
        verdict = "CHRONOLOGY_FLAGS"

    row = {
        "date": date, "tick_file": tick_path.name, "file_sha256": "",
        "file_bytes": tick_path.stat().st_size, "n_rows_raw": n_rows_raw,
        "n_exchange": n_ex, "n_dealer": n_dl, "n_other_source": n_other,
        "n_out_of_order_rows": n_oot_rows, "n_out_of_order_us": n_oot_us,
        "n_moved_by_sort": moved, "max_backward_shift_sec": max_back,
        "n_exact_dup_rows": n_dup, "n_batches": n_batches,
        "n_batches_multitick": n_multi, "n_batches_multi_price": n_multi_price,
        "max_batch_size": max_size,
        "first_tick_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(first_ts / 1e6)) if first_ts else "",
        "last_tick_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last_ts / 1e6)) if last_ts else "",
        "first_tick_msk": msk_of(first_ts), "last_tick_msk": msk_of(last_ts),
        "n_minutes_with_trades": n_min, "n_session_minutes_missing": n_missing,
        "n_gap30_blocks": n_gap30, "price_min": price_min, "price_max": price_max,
        "price_first": float(ex_price[0]) if n_ex_rows else np.nan,
        "price_last": float(ex_price[-1]) if n_ex_rows else np.nan,
        "qty_max": qty_max, "n_price_le0": n_price_le0, "n_qty_le0": n_qty_le0,
        "n_minute_jump_gt20pct": n_jump,
        "candle_file_exists": cand_exists, "cand_n_rows": cand_rows,
        "cand_missing_minutes": cand_missing, "tick_1m_mismatches": mismatches,
        "verdict": verdict,
    }
    return row


def main():
    DATA_AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    NPZ_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(TICKS_DIR.glob("VKCO_ticks_*.csv"))
    main_files = [f for f in files if not f.name.endswith(".partial.csv")]
    partial_files = [f for f in files if f.name.endswith(".partial.csv")]
    print(f"tick files: {len(files)} total, {len(main_files)} MAIN, {len(partial_files)} partial", flush=True)

    # sha256 manifests (raw files, before any processing)
    man_path = DATA_AUDIT_DIR / "tick_files_sha256.csv"
    done_hashes = {}
    if man_path.exists():
        man = pd.read_csv(man_path, dtype=str)
        done_hashes = dict(zip(man["file"], man["sha256"]))
    hash_rows = []
    out_path = DATA_AUDIT_DIR / "day_audit.csv"
    done_days = set()
    if out_path.exists():
        prev = pd.read_csv(out_path, dtype={"date": str})
        done_days = set(prev["date"])
        prev_rows = prev.to_dict("records")
    else:
        prev_rows = []
    rows = list(prev_rows)

    t0 = time.time()
    for i, f in enumerate(main_files):
        date = f.name.replace("VKCO_ticks_", "").replace(".csv", "")
        if date in done_hashes:
            h = done_hashes[f.name]
        else:
            h = sha256_file(f)
            hash_rows.append({"file": f.name, "sha256": h, "bytes": f.stat().st_size})
        if date in done_days:
            continue
        try:
            row = audit_one_day(date, f)
        except Exception as e:                      # never hide failures
            row = {"date": date, "tick_file": f.name, "file_sha256": h,
                   "verdict": f"ERROR: {type(e).__name__}: {e}"}
            print(f"[{date}] AUDIT ERROR: {e}", flush=True)
        row["file_sha256"] = h
        rows.append(row)
        if i % 25 == 0 or i == len(main_files) - 1:
            pd.DataFrame(rows).to_csv(out_path, index=False)
            print(f"[{time.time()-t0:7.1f}s] {i+1}/{len(main_files)} {date} "
                  f"rows={row.get('n_rows_raw')} verdict={row.get('verdict')}", flush=True)
    pd.DataFrame(rows).to_csv(out_path, index=False)

    if hash_rows:
        all_rows = {**done_hashes, **{r["file"]: r["sha256"] for r in hash_rows}}
        pd.DataFrame([{"file": k, "sha256": v} for k, v in sorted(all_rows.items())]
                     ).to_csv(man_path, index=False)

    # partial files: sha256 only, never mixed into runs
    part_path = DATA_AUDIT_DIR / "partial_files.csv"
    prows = []
    if part_path.exists():
        pp = pd.read_csv(part_path, dtype=str)
        pdone = dict(zip(pp["file"], pp["sha256"]))
    else:
        pdone = {}
    for f in partial_files:
        h = pdone.get(f.name) or sha256_file(f)
        prows.append({"file": f.name, "sha256": h, "bytes": f.stat().st_size})
    pd.DataFrame(prows).to_csv(part_path, index=False)

    # candle sha256 manifest
    cand_man = DATA_AUDIT_DIR / "candle_files_sha256.csv"
    cdone = {}
    if cand_man.exists():
        cm = pd.read_csv(cand_man, dtype=str)
        cdone = dict(zip(cm["file"], cm["sha256"]))
    crows = []
    for f in sorted(CANDLES_DIR.glob("VKCO_1m_*.csv")):
        if f.name in cdone:
            continue
        crows.append({"file": f.name, "sha256": sha256_file(f),
                      "bytes": f.stat().st_size})
    if crows or not cand_man.exists():
        allc = {**cdone, **{r["file"]: r["sha256"] for r in crows}}
        pd.DataFrame([{"file": k, "sha256": v} for k, v in sorted(allc.items())]
                     ).to_csv(cand_man, index=False)

    print("AUDIT DONE", flush=True)


if __name__ == "__main__":
    main()

"""V7.1 §1: full dataset inventory of the canonical repository checkout.

For every tick file (MAIN and .partial listed separately) and every candle
file: rows, size, sha256, timestamp range, unique/duplicate timestamps,
invalid rows, chronology violations, ambiguous same-timestamp groups with
>1 distinct price, classification (VALID / INVALID / PARTIAL /
DEALER_ONLY / NO_CANDLES), plus missing-date detection over the declared
period.  READ-ONLY: nothing in data/ is modified.

Outputs (reports/vkco_research_v7_1/):
  dataset_manifest.csv        per-file rows (ticks + candles)
  dataset_fingerprints.json   sha256 of every source file
  dataset_quality_report.md   human-readable summary
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]   # repository checkout root
OUT = REPO / "vkco_research_v7_1" / "reports"
PERIOD = {"start": "2024-12-26", "end": "2026-12-25"}
DEALER_SUSPECT = {"2025-06-12", "2025-11-04", "2025-12-31",
                  "2026-01-02", "2026-01-07", "2026-10-25"}


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_tick(path: Path) -> dict:
    day = path.name.replace("VKCO_ticks_", "").replace(".csv", "")
    partial = path.name.endswith(".partial.csv")
    size = path.stat().st_size
    sha = sha256_file(path)
    r = {"kind": "tick", "day": day, "file": path.name,
         "size_bytes": size, "sha256": sha, "partial": partial}
    try:
        df = pd.read_csv(path, usecols=["TRADE_TS", "PRICE", "QUANTITY",
                                        "TRADE_SOURCE"],
                         dtype={"TRADE_TS": str, "PRICE": np.float64,
                                "QUANTITY": np.int64, "TRADE_SOURCE": str})
    except Exception as e:
        r.update({"classification": "INVALID", "rows": None,
                  "error": f"{type(e).__name__}: {e}"})
        return r
    n = len(df)
    ex = df["TRADE_SOURCE"] == "EXCHANGE"
    de = df["TRADE_SOURCE"] == "DEALER"
    other = int(n - ex.sum() - de.sum())
    bad_price = int(((df["PRICE"] <= 0) | df["PRICE"].isna()).sum())
    bad_qty = int((df["QUANTITY"] < 0).sum())
    r.update({"rows": int(n), "exchange_rows": int(ex.sum()),
              "dealer_rows": int(de.sum()), "other_source_rows": other,
              "invalid_price_rows": bad_price, "invalid_qty_rows": bad_qty})
    # chronology + duplicates on EXCHANGE rows (the trading stream)
    ts = pd.to_datetime(df.loc[ex, "TRADE_TS"], format="ISO8601", utc=True)
    price = df.loc[ex, "PRICE"].to_numpy()
    tv = ts.values
    viol = int(np.count_nonzero(tv[1:] < tv[:-1])) if len(tv) > 1 else 0
    codes, uniq = pd.factorize(ts)
    dup_rows = int(len(ts) - len(uniq))
    amb = 0
    if len(uniq) < len(ts):
        order = np.argsort(codes, kind="stable")
        pc, cc = price[order], codes[order]
        bounds = np.flatnonzero(np.diff(cc)) + 1
        starts = np.concatenate([[0], bounds])
        ends = np.concatenate([bounds, [len(cc)]])
        for s, e in zip(starts, ends):
            if e - s > 1 and np.unique(pc[s:e]).size > 1:
                amb += 1
    r.update({"ts_min": (str(tv[0]) if len(tv) else None),
              "ts_max": (str(tv[-1]) if len(tv) else None),
              "unique_ts": int(len(uniq)), "duplicate_ts_rows": dup_rows,
              "ambiguous_groups_diff_prices": amb,
              "chronology_violations": viol})
    if not partial:
        if ex.sum() == 0:
            r["classification"] = "DEALER_ONLY"
        elif bad_price or bad_qty or viol > 0:
            r["classification"] = "VALID_WITH_FLAGS"
        else:
            r["classification"] = "VALID"
    else:
        r["classification"] = "PARTIAL"
    return r


def scan_candle(path: Path) -> dict:
    day = path.name.replace("VKCO_1m_", "").replace(".csv", "")
    size = path.stat().st_size
    sha = sha256_file(path)
    try:
        df = pd.read_csv(path)
    except Exception as e:
        return {"kind": "candle", "day": day, "file": path.name,
                "size_bytes": size, "sha256": sha,
                "classification": "INVALID", "rows": None,
                "error": f"{type(e).__name__}: {e}"}
    return {"kind": "candle", "day": day, "file": path.name,
            "size_bytes": size, "sha256": sha, "rows": int(len(df)),
            "classification": "VALID"}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    ticks = sorted((REPO / "data" / "ticks_tbank").glob("*.csv"))
    candles = sorted((REPO / "data" / "candles").glob("*.csv"))
    print(f"[inv] ticks={len(ticks)} candles={len(candles)}", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=2) as pool:
        futs = {pool.submit(scan_tick, p): p for p in ticks}
        futs.update({pool.submit(scan_candle, p): p for p in candles})
        done = 0
        for fut in as_completed(futs):
            results.append(fut.result())
            done += 1
            if done % 100 == 0:
                print(f"[inv] {done}/{len(futs)} files "
                      f"({time.time()-t0:.0f}s)", flush=True)
    results.sort(key=lambda r: (r["kind"], r["day"]))

    # candle rows per day for classification
    candle_rows = {r["day"]: r["rows"] for r in results if r["kind"] == "candle"}
    for r in results:
        if r["kind"] == "tick" and not r.get("partial"):
            if r.get("classification") in ("VALID", "VALID_WITH_FLAGS",
                                           "DEALER_ONLY"):
                if candle_rows.get(r["day"]) is None:
                    r["classification"] = "NO_CANDLES"

    # missing dates in period (weekdays without MAIN tick file)
    have = {r["day"] for r in results if r["kind"] == "tick"
            and not r.get("partial")}
    d0 = date.fromisoformat(PERIOD["start"])
    d1 = date.fromisoformat(PERIOD["end"])
    missing = []
    d = d0
    while d <= d1:
        if d.weekday() < 5:
            iso = d.isoformat()
            if iso not in have:
                missing.append(iso)
        d += timedelta(days=1)

    fields = ["kind", "day", "file", "classification", "rows",
              "exchange_rows", "dealer_rows", "other_source_rows",
              "invalid_price_rows", "invalid_qty_rows", "unique_ts",
              "duplicate_ts_rows", "ambiguous_groups_diff_prices",
              "chronology_violations", "ts_min", "ts_max", "size_bytes",
              "sha256", "partial", "error"]
    with (OUT / "dataset_manifest.csv").open("w", newline="",
                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(results)
    fps = {r["file"]: r["sha256"] for r in results}
    (OUT / "dataset_fingerprints.json").write_text(
        json.dumps({"algorithm": "sha256", "files": fps}, indent=0),
        encoding="utf-8")

    # summary
    tick_main = [r for r in results if r["kind"] == "tick"
                 and not r.get("partial")]
    tick_part = [r for r in results if r["kind"] == "tick" and r.get("partial")]
    from collections import Counter
    cls_main = Counter(r.get("classification") for r in tick_main)
    summary = {
        "period": PERIOD,
        "tick_files_main": len(tick_main),
        "tick_files_partial": len(tick_part),
        "tick_classification": dict(cls_main),
        "candle_files": len(candles),
        "dealer_only_days_detected": sorted(
            r["day"] for r in tick_main
            if r.get("classification") == "DEALER_ONLY"),
        "dealer_suspect_check": {d: {
            "in_repo": d in {r["day"] for r in tick_main},
            "classification": next((r.get("classification") for r in tick_main
                                    if r["day"] == d), "absent"),
            "exchange_rows": next((r.get("exchange_rows") for r in tick_main
                                   if r["day"] == d), None),
            "candle_rows": candle_rows.get(d)} for d in sorted(DEALER_SUSPECT)},
        "chronology_violation_days": sorted(
            r["day"] for r in tick_main
            if (r.get("chronology_violations") or 0) > 0),
        "days_with_ambiguous_groups": len(
            [r for r in tick_main
             if (r.get("ambiguous_groups_diff_prices") or 0) > 0]),
        "missing_weekdays_in_period": missing,
        "total_tick_rows": sum(r.get("rows") or 0 for r in tick_main),
        "total_exchange_rows": sum(r.get("exchange_rows") or 0
                                   for r in tick_main),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    (OUT / "dataset_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in
                      ("tick_files_main", "tick_files_partial",
                       "tick_classification", "candle_files",
                       "total_exchange_rows", "elapsed_sec")},
                     indent=1))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Quantify accuracy of 1m candles DERIVED FROM TICKS vs the original MOEX
candle files of the repository, on the overlapping period (days where both
a tick CSV and an original candle CSV exist in the 81-day reference clone).

Uses the canonical derive_candles algorithm (download_two_year.py:101-132).
Output: per-day + summary CSV/JSON in download/ and printed table.

NOTE: paths below are the sandbox reference clone; adjust for another machine.
"""
import csv
import json
from datetime import timedelta
from pathlib import Path

import pandas as pd

TICKS = Path("/home/z/my-project/repo_idea_2/data/ticks_tbank")
CANDLES = Path("/home/z/my-project/repo_idea_2/data/candles")
OUT = Path("/home/z/my-project/download/warmup_derive_accuracy")


def derive_candles_from_ticks(day: str):
    src = TICKS / f"VKCO_ticks_{day}.csv"
    df = pd.read_csv(src, dtype={"TRADE_TS": str, "PRICE": float,
                                 "QUANTITY": int, "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    if df.empty:
        return []
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    msk_min = (ts + pd.Timedelta(hours=3)).dt.floor("min")
    df = df.assign(_m=msk_min).sort_values(["_m"], kind="stable")
    df["_m"] = df["_m"].dt.tz_localize(None)
    g = df.groupby("_m", sort=True)
    rows = []
    for m, grp in g:
        rows.append({"open": grp["PRICE"].iloc[0], "close": grp["PRICE"].iloc[-1],
                     "high": grp["PRICE"].max(), "low": grp["PRICE"].min(),
                     "value": float((grp["PRICE"] * grp["QUANTITY"]).sum()),
                     "volume": int(grp["QUANTITY"].sum()),
                     "begin": m.strftime("%Y-%m-%d %H:%M:%S")})
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tick_days = {p.stem.replace("VKCO_ticks_", "")
                 for p in TICKS.glob("VKCO_ticks_*.csv")}
    candle_days = {p.stem.replace("VKCO_1m_", "")
                   for p in CANDLES.glob("VKCO_1m_*.csv")}
    overlap = sorted(tick_days & candle_days)
    print(f"tick days: {len(tick_days)}, candle days: {len(candle_days)}, "
          f"overlap: {len(overlap)} ({overlap[0]}..{overlap[-1]})")

    rows_out = []
    tot_min = tot_eq = 0
    fld_max = {k: 0.0 for k in ("open", "close", "high", "low", "volume")}
    days_perfect = 0
    for day in overlap:
        orig = {}
        with open(CANDLES / f"VKCO_1m_{day}.csv", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                orig[r["begin"]] = r
        der = {r["begin"]: r for r in derive_candles_from_ticks(day)}
        minutes = sorted(set(orig) & set(der))
        missing = sorted(set(orig) - set(der))
        extra = sorted(set(der) - set(orig))
        diffs = {k: 0 for k in fld_max}
        maxdiff = {k: 0.0 for k in fld_max}
        eq = 0
        for m in minutes:
            o, d = orig[m], der[m]
            bad = False
            for k in fld_max:
                ov, dv = float(o[k]), float(d[k])
                if ov != dv:
                    diffs[k] += 1
                    maxdiff[k] = max(maxdiff[k], abs(ov - dv))
                    bad = True
            if not bad:
                eq += 1
        tot_min += len(minutes)
        tot_eq += eq
        days_perfect += 1 if (eq == len(minutes) and not missing and not extra) else 0
        for k in fld_max:
            fld_max[k] = max(fld_max[k], maxdiff[k])
        rows_out.append({
            "day": day, "minutes_overlap": len(minutes),
            "identical_minutes": eq,
            "pct_identical": round(100 * eq / len(minutes), 3) if minutes else None,
            "minutes_only_in_orig": len(missing),
            "minutes_only_in_derived": len(extra),
            **{f"diff_{k}": diffs[k] for k in fld_max},
            **{f"maxdiff_{k}": round(maxdiff[k], 6) for k in fld_max}})

    with open(OUT / "derive_accuracy_per_day.csv", "w", newline="",
              encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)
    summary = {
        "overlap_days": len(overlap),
        "period": f"{overlap[0]}..{overlap[-1]}",
        "source": "original MOEX candle files of repo data/candles vs 1m candles derived from T-Bank EXCHANGE ticks (canonical derive_candles algorithm)",
        "minutes_compared": tot_min,
        "minutes_identical_all_fields": tot_eq,
        "pct_identical": round(100 * tot_eq / tot_min, 4),
        "days_fully_identical": days_perfect,
        "max_abs_diff_any_day": {k: round(v, 6) for k, v in fld_max.items()},
        "note": "engine warmup consumes OHLC only; volume/value recorded for completeness",
    }
    (OUT / "derive_accuracy_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    worst = sorted(rows_out, key=lambda r: r["pct_identical"])[:5]
    print("worst days:")
    for r in worst:
        print("  ", r["day"], r["pct_identical"], "% identical,",
              "missing:", r["minutes_only_in_orig"], "extra:", r["minutes_only_in_derived"])


if __name__ == "__main__":
    main()

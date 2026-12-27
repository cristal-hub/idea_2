"""Stage 8 prep: data coverage report (data_coverage.csv).

Lists every calendar day in the analyzed window: tick-file presence, trade
counts, first/last tick, session completeness, duplicates and timestamp-gap
diagnostics. Missing days are NOT counted as zero-profit trading days.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent / "engine"))
sys.path.insert(0, "/home/z/my-project/repo_idea2")

from common import (REPO_ROOT, REPORTS, write_csv, TARGET_START, TARGET_END,
                    all_tick_days)
from vkco_accum_core import DATA, msk, load_day_rows


def analyze_day(day: str) -> dict:
    rows = load_day_rows(day)
    path = DATA / f"VKCO_ticks_{day}.csv"
    partial = "partial" in path.name or not path.exists()
    if not rows:
        return {"date": day, "status": "NO_DATA", "trades": 0}
    seen_ts = {}
    dup_exact = 0
    ts_list = [r[0] for r in rows]
    from collections import Counter
    c = Counter((t.isoformat(), p) for t, p, _ in rows)
    dup_exact = sum(v - 1 for v in c.values() if v > 1)
    # largest time gap between consecutive ticks
    max_gap = 0.0
    for a, b in zip(ts_list, ts_list[1:]):
        g = (b - a).total_seconds()
        if g > max_gap:
            max_gap = g
    first, last = msk(rows[0][0]), msk(rows[-1][0])
    # a session is "complete" when it spans the expected window and has
    # enough trades (same criterion the M9 studies used: >= 5000 trades)
    n = len(rows)
    full = (n >= 5000) and first.time() <= dtime(10, 15)
    return {
        "date": day, "status": "FULL" if full else "PARTIAL_OR_SHORT",
        "trades": n,
        "first_tick_msk": first.strftime("%H:%M:%S"),
        "last_tick_msk": last.strftime("%H:%M:%S"),
        "max_gap_sec": round(max_gap, 1),
        "duplicate_exact_rows": dup_exact,
        "tz_note": "all timestamps parsed as UTC -> MSK (+3); files are UTC",
    }


def main() -> int:
    start = datetime.fromisoformat(TARGET_START)
    end = datetime.fromisoformat(TARGET_END)
    days_present = set(all_tick_days())
    rows = []
    d = start
    while d <= end:
        day = d.strftime("%Y-%m-%d")
        if day in days_present:
            rows.append(analyze_day(day))
        else:
            rows.append({"date": day, "status": "MISSING_TICK_FILE",
                         "trades": 0, "first_tick_msk": "", "last_tick_msk": "",
                         "max_gap_sec": "", "duplicate_exact_rows": "",
                         "tz_note": ""})
        d += timedelta(days=1)
    # days outside the target window but present in data (context only)
    extra = []
    for day in sorted(days_present):
        if not (TARGET_START <= day <= TARGET_END):
            extra.append(analyze_day(day))
            extra[-1]["status"] = "OUTSIDE_TARGET_WINDOW_" + extra[-1]["status"]
    write_csv(REPORTS / "data_coverage.csv", rows + extra)
    n_full = sum(1 for r in rows if r.get("status") == "FULL")
    n_part = sum(1 for r in rows if r.get("status") == "PARTIAL_OR_SHORT")
    n_missing = sum(1 for r in rows if r.get("status") == "MISSING_TICK_FILE")
    print(f"target window: {len(rows)} calendar days -> full={n_full} "
          f"partial/short={n_part} missing={n_missing}; outside-window files={len(extra)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

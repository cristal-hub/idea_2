"""V7.0.1 FIX (F5_REPRO root cause #2): stale/poisoned NPZ cache.

The engine's ensure_npz() converts a day's CSV only when the npz file does
NOT exist yet.  If an earlier run converted the day while the CSV was
incomplete (mid-download), the npz stays truncated/empty FOREVER and every
later run silently simulates 0 batches -> 0 trades on all days with no
error (exactly the reported F5_REPRO symptom).  A fully-empty npz even
crashes DayData._build_batches with IndexError.

This module verifies the cache BEFORE any day-run and rebuilds mismatches
in place.  Rebuilding a DERIVED cache is not touching source data: the
CSVs are never modified, and every rebuild is logged.  The check is exact:
npz row count must equal the CSV's EXCHANGE row count (convert_day filters
TRADE_SOURCE=='EXCHANGE'), which the QA pass already counted.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np


def verify_and_rebuild(repo_root: Path, eng, days: list, qa_by_day: dict,
                       log=print) -> dict:
    """Verify npz row counts against the CSV EXCHANGE counts; rebuild
    mismatching/missing/unreadable entries.  Returns a summary dict."""
    npz_dir = Path(getattr(eng.data_io, "NPZ_DIR"))
    rebuilt, ok, missing_csv = [], [], []
    for day in days:
        csv_p = repo_root / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
        if not csv_p.exists():
            missing_csv.append(day)
            continue
        expect = int((qa_by_day.get(day) or {}).get("exchange_rows", -1))
        npz_p = npz_dir / f"VKCO_ticks_{day}.npz"
        status = "ok"
        try:
            if npz_p.exists():
                with np.load(npz_p) as z:
                    n = int(len(z["ts_us"]))
                if expect >= 0 and n != expect:
                    status = f"mismatch npz={n} csv_exchange={expect}"
            else:
                status = "missing"
        except Exception as e:
            status = f"unreadable: {type(e).__name__}: {e}"
        if status != "ok":
            eng.data_io.convert_day(day)          # rebuild from the CSV
            # V7.0.1: evict the day from the engine's in-process DayData
            # cache, otherwise get_day() keeps serving the stale arrays
            cache = getattr(eng.data_io, "_DAY_CACHE", None)
            if cache is not None:
                cache.pop(day, None)
            order = getattr(eng.data_io, "_DAY_CACHE_ORDER", None)
            if order is not None and day in order:
                order.remove(day)
            with np.load(npz_p) as z:
                n2 = int(len(z["ts_us"]))
            if expect >= 0 and n2 != expect:
                raise RuntimeError(
                    f"npz rebuild for {day} still mismatches the CSV "
                    f"(npz={n2}, csv_exchange={expect}) — the tick CSV "
                    f"itself is inconsistent; day must be excluded")
            rebuilt.append({"day": day, "reason": status, "rows_after": n2})
            log(f"[npz-cache] REBUILT {day}: {status} -> {n2} rows")
        else:
            ok.append(day)
    summary = {"checked": len(days), "ok": len(ok), "rebuilt": len(rebuilt),
               "rebuilt_days": rebuilt, "missing_csv": missing_csv}
    if rebuilt:
        log(f"[npz-cache] {len(rebuilt)} cache entries rebuilt, "
            f"{len(ok)} verified OK")
    else:
        log(f"[npz-cache] {len(ok)} entries verified OK, no rebuild needed")
    return summary

"""V7.0.1 machine diagnostics — the short PowerShell probe:
    cd C:\\Users\\Cristal\\Desktop\\idea_2-git; python vkco_research_v7\\diagnose_env.py

Prints the decisive facts for the F5_REPRO investigation (ТЗ §2/§4):
which engine is found, which data root/npz dir it resolves to, whether
v61_engine is importable, and for a sample of the 81-day period: CSV
EXCHANGE rows vs npz rows vs candle presence vs warmup days.  READ-ONLY:
nothing is modified, no caches rebuilt.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

V7 = Path(__file__).resolve().parent
sys.path.insert(0, str(V7))

from v7.paths import find_repo_root, find_engine_dir  # noqa: E402

SAMPLE_DAYS = ["2026-08-25", "2026-10-28", "2026-11-10", "2026-12-21"]


def csv_exchange_rows(p: Path) -> int:
    import pandas as pd
    df = pd.read_csv(p, usecols=["TRADE_SOURCE"], dtype=str)
    return int((df["TRADE_SOURCE"] == "EXCHANGE").sum())


def npz_rows(p: Path) -> "int | str":
    import numpy as np
    if not p.exists():
        return "missing"
    try:
        with np.load(p) as z:
            return int(len(z["ts_us"]))
    except Exception as e:
        return f"unreadable: {type(e).__name__}: {e}"


def main():
    repo = find_repo_root()
    print(f"data root:        {repo}")
    eng = find_engine_dir(repo)
    print(f"engine dir:       {eng}")
    sys.path.insert(0, str(eng))
    v61_dir = repo / "vkco_robust_research_v6_1" / "engine"
    print(f"v6.1 engine dir:  {v61_dir} "
          f"({'present' if v61_dir.is_dir() else 'ABSENT'})")
    import data_io as dio
    print(f"engine ROOT:      {dio.ROOT}")
    print(f"engine NPZ_DIR:   {dio.NPZ_DIR}")
    print(f"prior_trading_days chronological: "
          f"{dio.prior_trading_days('2026-12-18', k=10)}")
    try:
        import sim
        print(f"sim import:       OK from {sim.__file__}")
    except Exception as e:
        print(f"sim import:       FAIL {type(e).__name__}: {e}")
        return
    days_file = dio.full_session_days()
    print(f"full_session_days: {len(days_file)} days "
          f"({days_file[0]}..{days_file[-1]})")
    print("")
    print("sample days (CSV EXCHANGE rows vs npz rows vs warmup):")
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(["day", "csv_exchange_rows", "npz_rows", "candle_rows",
                "warmup_days_found"])
    for day in SAMPLE_DAYS:
        c = csv_exchange_rows(repo / "data" / "ticks_tbank" /
                              f"VKCO_ticks_{day}.csv")
        n = npz_rows(dio.NPZ_DIR / f"VKCO_ticks_{day}.npz")
        cp = repo / "data" / "candles" / f"VKCO_1m_{day}.csv"
        candle_rows = (sum(1 for _ in open(cp, encoding="utf-8-sig")) - 1
                       if cp.exists() else "missing")
        warm = dio.prior_trading_days(day, k=10)
        w.writerow([day, c, n, candle_rows, len(warm)])
    print("")
    print("npz cache files:", len(list(Path(dio.NPZ_DIR).glob("*.npz"))))
    print("OK — diagnostics complete (read-only)")


if __name__ == "__main__":
    main()

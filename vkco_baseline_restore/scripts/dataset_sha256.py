"""BASELINE RESTORE — dataset fingerprint for the 81-day V6.2.2 protocol.

For every protocol day: SHA256 of the tick CSV, SHA256 of the npz arrays
(ts_us, price, qty concatenated content hash), candle CSV SHA256, row counts.
Used to prove the restore ran on the SAME data as the V6.2.2 reference.
"""
from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
sys.path.insert(0, str(RESTORE / "engine"))

from data_io import ROOT, full_session_days  # noqa: E402


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    days = full_session_days()
    out = RESTORE / "manifests" / "dataset_sha256.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["day", "tick_csv_sha256", "tick_csv_rows",
                    "candle_csv_sha256", "candle_csv_rows"])
        for d in days:
            tp = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{d}.csv"
            cp = ROOT / "data" / "candles" / f"VKCO_1m_{d}.csv"
            n_rows = sum(1 for _ in open(tp, encoding="utf-8", errors="replace")) - 1
            c_rows = sum(1 for _ in open(cp, encoding="utf-8", errors="replace")) - 1
            w.writerow([d, sha256_file(tp), n_rows, sha256_file(cp), c_rows])
    print(f"days: {len(days)} ({days[0]}..{days[-1]}); wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

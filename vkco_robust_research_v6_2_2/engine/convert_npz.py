"""Convert all tick CSVs to npz caches (run once)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from data_io import ROOT, convert_day, full_session_days

if __name__ == "__main__":
    days = sorted({d for d in full_session_days()})
    # also convert the 9 diagnostic days (perm/audit completeness)
    extra = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
    for i, d in enumerate(days + extra, 1):
        out = convert_day(d)
        print(f"[{i}/{len(days) + len(extra)}] {d} -> {out.name}", flush=True)
    print("DONE")

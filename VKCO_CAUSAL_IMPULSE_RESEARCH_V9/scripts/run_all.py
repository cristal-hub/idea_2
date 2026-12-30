"""V9 orchestrator — runs all stages in order; resume-safe via chunks."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STAGES = [
    "s01_preflight.py",
    "s02_baseline_w.py",
    "s03_causality.py",
    "s04_impulse_catalog.py",
    "s05_journals.py",
    "s06_coverage.py",
    "s07_forensics.py",
    "s08_features.py",
    "s09_regimes_hours.py",
    "s10_arms.py",
    "s11_exit_variants.py",
    "s12_robustness_decomp.py",
    "s13_lists_manual.py",
    "s14_charts_registry.py",
    "s15_reports.py",
    "s16_package.py",
]


def main() -> int:
    for s in STAGES:
        print(f"=== {s} ===", flush=True)
        r = subprocess.run([sys.executable, str(HERE / s)],
                           cwd=str(HERE.parent))
        if r.returncode != 0:
            print(f"STAGE FAILED: {s} (rc={r.returncode})", flush=True)
            return r.returncode
    print("ALL STAGES DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

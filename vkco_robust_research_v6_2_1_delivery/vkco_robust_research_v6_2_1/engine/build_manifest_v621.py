"""V6.2.1 run manifest builder (ТЗ §13).

Writes manifests/run_manifest_v621.json:
  - source commit and base version
  - engine version + list of files changed vs V6.2
  - SHA256 of every input data file used (ticks + candles)
  - SHA256 of configurations
  - SHA256 of the changed engine/test files
  - full trading-day list
  - number of ticks processed
  - number of completed experiments (Mode A/B configs, wf, cost, sens, tests)
  - run parameters
"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ENG = Path(__file__).resolve().parent
V621 = ENG.parent
ROOT = ENG.parents[1]
sys.path.insert(0, str(ENG))

from data_io import full_session_days, sha256_file  # noqa: E402

RESULTS = V621 / "results"
V62 = ROOT / "vkco_robust_research_v6_2"

# files changed vs V6.2 (audit fixes + adaptation), relative to the version dir
CHANGED = [
    "engine/data_io.py",             # fix #1 chronological warmup
    "engine/run_remaining.py",       # fix #2 cost exact unpacking + 1.0x control
                                     # fix #3 sens unpacking + central control
    "engine/stages_robust.py",       # fix #4 stage_sensitivity JSON key lookup
    "engine/stages_core.py",         # perf-only day-major task order
    "engine/stages_report.py",       # V6.2.1 naming + guarded perm reads
    "engine/cert_smoke.py",          # V6.2.1 engine path
    "tests/test_v62.py",             # chronological warmup for both engines in cert
    "tests/test_v621.py",            # NEW regression suite (10+ mandatory tests)
    "run_research_v62.py",           # unchanged content, shipped for completeness
]

ORIGINAL_COMMIT = "fa7608f91bfa58e425bbd6f6269f8c94017594f8"
V62_MANIFEST_COMMIT = "333db4232d11d6fd60d378ddcef243cc345f94ac"  # V6.1 base


def _csv_len(p: Path) -> int:
    if not p.exists():
        return 0
    with open(p, newline="", encoding="utf-8-sig") as f:
        return max(0, sum(1 for _ in csv.DictReader(f)))


def git_rev(cwd=ROOT):
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd,
                              capture_output=True, text=True).stdout.strip()
    except Exception:
        return "unknown"


def build() -> Path:
    days = full_session_days()
    info = {}
    info["manifest_version"] = "v6_2_1"
    info["created_utc"] = datetime.now(timezone.utc).isoformat()
    info["source_commit"] = ORIGINAL_COMMIT
    info["source_commit_head_at_run"] = git_rev()
    info["base_versions"] = {
        "v6_2": "fa7608f (results and code NOT modified)",
        "v6_1_engine_import": V62_MANIFEST_COMMIT,
    }
    info["engine_version"] = "V6.2.1 (V6.2 + audit fixes #1-#4)"
    info["changed_files_vs_v62"] = {
        rel: {"sha256_v621": sha256_file(V621 / rel),
              "sha256_v62": (sha256_file(V62 / rel)
                             if (V62 / rel).exists() else None)}
        for rel in CHANGED if (V621 / rel).exists()}
    # ---- data checksums (every file used by the engine)
    data = {}
    for sub in ("ticks_tbank", "candles"):
        for p in sorted((ROOT / "data" / sub).glob("*.csv")):
            data[f"data/{sub}/{p.name}"] = sha256_file(p)
    info["data_sha256"] = data
    info["data_note"] = (
        "36 tick files are the tracked HEAD blobs of the source commit; "
        "84 candle files and 59 tick files were restored bit-exactly from "
        "git history commit def02e9 (the same restoration V6.2 itself "
        "performed; its own report documents it). 81 session days "
        "reproduced exactly as in the V6.2 manifest.")
    # ---- configs
    info["config_sha256"] = {
        str(p.relative_to(V621)): sha256_file(p)
        for p in sorted((V621 / "cfg").glob("*.json"))}
    # ---- trading days
    info["trading_days"] = days
    info["trading_days_count"] = len(days)
    info["diagnostic_days_excluded"] = ["2026-12-01", "2026-12-02",
                                        "2026-12-03", "2026-12-04",
                                        "2026-12-07", "2026-12-08",
                                        "2026-12-09", "2026-12-10"]
    # ---- ticks processed
    import numpy as np
    total_ticks = 0
    per_day = {}
    for d in days:
        z = np.load(ROOT / "data" / "ticks_npz" / f"VKCO_ticks_{d}.npz")
        per_day[d] = int(len(z["ts_us"]))
        total_ticks += per_day[d]
    info["ticks_total"] = int(total_ticks)
    (V621 / "manifests").mkdir(exist_ok=True)
    (V621 / "manifests" / "ticks_per_day.json").write_text(
        json.dumps(per_day, indent=0), encoding="utf-8")
    # ---- experiment counts
    exp = {}
    for fam in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        exp[f"signals_frozen_{fam}"] = _csv_len(
            RESULTS / "signals" / f"frozen_signals_{fam}.csv")
        exp[f"modeA_configs_{fam}"] = _csv_len(RESULTS / "modeA" / f"summary_{fam}.csv")
    exp["modeB_configs"] = _csv_len(RESULTS / "modeB" / "summary_modeB.csv")
    mb = RESULTS / "modeB" / "summary_modeB.csv"
    if mb.exists():
        with open(mb, newline="", encoding="utf-8-sig") as f:
            exp["modeB_trades_total"] = sum(int(float(r["trades"]))
                                            for r in csv.DictReader(f)
                                            if r.get("trades"))
    exp["walk_forward_picks"] = _csv_len(
        RESULTS / "walk_forward" / "walk_forward_picks.csv")
    exp["cost_exact_runs"] = _csv_len(
        RESULTS / "cost_stress" / "cost_exact_shortlist.csv")
    exp["cost_analytic_curves"] = _csv_len(
        RESULTS / "cost_stress" / "cost_curves_all.csv")
    exp["sensitivity_configs"] = _csv_len(
        RESULTS / "sensitivity" / "oat_neighbours.csv")
    exp["concentration_rows"] = _csv_len(
        RESULTS / "concentration" / "concentration.csv")
    exp["regime_rows"] = _csv_len(RESULTS / "regimes" / "regimes.csv")
    info["experiments"] = exp
    # ---- run parameters
    info["run_parameters"] = {
        "commission_per_side": 0.0005,
        "slippage_per_side": 0.0002,
        "stress_multipliers": [0.5, 1.0, 1.5, 2.0],
        "warmup_days_k": 10,
        "warmup_order": "chronological (oldest -> newest) — FIX #1",
        "folds": "3 folds x (train 30 / val 15 / test 16), step 16",
        "candidate_space": "25 bounded candidates (unchanged from V6.2)",
        "selection_criterion": "argmax val net, ties -> more trades (frozen)",
        "workers": 2,
        "no_overnight": True,
        "session_end_msk": "22:59",
    }
    out = V621 / "manifests" / "run_manifest_v621.json"
    out.write_text(json.dumps(info, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    print(f"[manifest] written {out}")
    return out


if __name__ == "__main__":
    build()

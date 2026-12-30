"""V6.2.2 SHA256 manifest builder (ТЗ §12).

Writes manifests/manifest_v622.json + manifest_v622.csv:
  - base commit (4235b6e, the V6.2.1 delivery layout)
  - data file SHA256 (ticks + candles used by the runs)
  - every V6.2.2 code/config file SHA256
  - results file SHA256
  - run parameters and stage completion flags
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
ROOT = ENG.parents[1]
sys.path.insert(0, str(ENG))

from data_io import full_session_days, ROOT as DATA_ROOT  # noqa: E402

BASE_COMMIT = "4235b6ebaa435164f6980028ebb3fe838ba076a3"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    info = {
        "manifest_version": "v6_2_2",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "base_commit": BASE_COMMIT,
        "base_layout": ("vkco_robust_research_v6_2_1_delivery/"
                        "vkco_robust_research_v6_2_1/ (commit 4235b6e)"),
        "data_root_used": str(DATA_ROOT),
        "data_root_note": ("data found via walk-up detection (defect #1 "
                           "fix) or explicit override; identical files as "
                           "V6.2/V6.2.1 — SHA256 below"),
        "run_parameters": {
            "commission_per_side": 0.0005,
            "slippage_per_side": 0.0002,
            "priority_configs": ["F4_n60_x1/BST/X1",
                                 "F4_n60_x1/BST_ATR/X1",
                                 "F5_a_x1/FIX08/X1"],
            "parameters_source": "strictly V6.2.1 (no re-optimization)",
            "trading_days": 81,
            "permutation_scenarios": ["base", "reversed"] +
                                     [f"rand{i}" for i in range(1, 21)],
            "cost_multipliers": [1.0, 1.5, 2.0],
        },
    }
    try:
        info["git_head_at_run"] = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
            text=True).stdout.strip()
    except Exception:
        info["git_head_at_run"] = "unknown"

    days = full_session_days()
    info["trading_days"] = days

    data = {}
    for sub in ("ticks_tbank", "candles"):
        for p in sorted((DATA_ROOT / "data" / sub).glob("*.csv")):
            data[f"data/{sub}/{p.name}"] = sha256(p)
    info["data_sha256"] = data

    code = {}
    for p in sorted(list((V622 / "engine").glob("*.py")) +
                    list((V622 / "engine" / "v61_completion").glob("*.py")) +
                    list((V622 / "cfg").glob("*.json")) +
                    list((V622 / "tests").glob("*.py"))):
        code[str(p.relative_to(V622))] = sha256(p)
    info["code_sha256"] = code

    results = {}
    for p in sorted((V622 / "results").rglob("*")):
        if p.is_file():
            results[str(p.relative_to(V622))] = sha256(p)
    info["results_sha256"] = results

    (V622 / "manifests").mkdir(exist_ok=True)
    (V622 / "manifests" / "manifest_v622.json").write_text(
        json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
    # csv variant (path,sha256)
    import csv as _csv
    with (V622 / "manifests" / "manifest_v622.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.DictWriter(f, fieldnames=["path", "sha256"])
        w.writeheader()
        for scope, prefix in (("data_sha256", ""), ("code_sha256", ""),
                              ("results_sha256", "results/")):
            for k, v in info[scope].items():
                w.writerow({"path": prefix + k, "sha256": v})
    print("[manifest] written manifests/manifest_v622.json + .csv")


if __name__ == "__main__":
    main()

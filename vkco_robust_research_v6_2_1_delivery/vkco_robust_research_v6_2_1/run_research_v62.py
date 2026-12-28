"""VKCO Robust Research V6.2 — single-command runner (ТЗ §26).

Usage:
    python3 vkco_robust_research_v6_2/run_research_v62.py [stage]

Stages: audit | freeze | modeA | modeB | mfe | wf | cost | sens | conc |
        regime | charts | v61 | report | all

Each stage is restartable; results live under vkco_robust_research_v6_2/results/.
The run manifest (parameters, code version, dates, inputs, checksums,
tick/trade counts, warnings) is written by the report stage to manifests/.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

V62 = Path(__file__).resolve().parent
ENG = V62 / "engine"


def run(stage: str) -> None:
    t0 = time.time()
    if stage in ("all", "freeze"):
        subprocess.run([sys.executable, str(ENG / "stages_core.py"), "freeze"],
                       check=True)
    if stage in ("all", "modeA"):
        subprocess.run([sys.executable, str(ENG / "stages_core.py"), "modeA"],
                       check=True)
    if stage in ("all", "modeB"):
        subprocess.run([sys.executable, str(ENG / "stages_core.py"), "modeB"],
                       check=True)
    if stage in ("all", "mfe"):
        subprocess.run([sys.executable, str(ENG / "stages_analytics.py")],
                       check=True)
    if stage in ("all", "wf"):
        subprocess.run([sys.executable, str(ENG / "stages_robust.py"), "wf"],
                       check=True)
    if stage in ("all", "cost"):
        subprocess.run([sys.executable, str(ENG / "stages_robust.py"), "cost"],
                       check=True)
    if stage in ("all", "sens"):
        subprocess.run([sys.executable, str(ENG / "stages_robust.py"), "sens"],
                       check=True)
    if stage in ("all", "conc"):
        subprocess.run([sys.executable, str(ENG / "stages_robust.py"), "conc"],
                       check=True)
    if stage in ("all", "regime"):
        subprocess.run([sys.executable, str(ENG / "stages_robust.py"), "regime"],
                       check=True)
    if stage in ("all", "audit"):
        subprocess.run([sys.executable, str(ENG / "stages_audit.py")],
                       check=True)
    if stage in ("all", "charts"):
        subprocess.run([sys.executable, str(ENG / "stages_charts.py")],
                       check=True)
    if stage in ("all", "report"):
        subprocess.run([sys.executable, str(ENG / "stages_report.py")],
                       check=True)
    if stage == "v61":
        subprocess.run([sys.executable,
                        str(ENG / "v61_completion" / "perm_sensitivity_fixed.py"),
                        "--shard", "0", "2"], check=True)
        subprocess.run([sys.executable,
                        str(ENG / "v61_completion" / "perm_sensitivity_fixed.py"),
                        "--shard", "1", "2"], check=True)
        subprocess.run([sys.executable,
                        str(ENG / "v61_completion" / "exit_research_fixed.py"),
                        "all"], check=True)
    print(f"[run_research_v62] stage '{stage}' done in {time.time()-t0:.0f}s")


if __name__ == "__main__":
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    run(stage)

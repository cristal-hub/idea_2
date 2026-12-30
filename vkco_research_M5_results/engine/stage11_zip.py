"""Stage 11 — ZIP archives (ТЗ §24-25) + final manifest/checksums."""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESEARCH_DIR, RESULTS_DIR, REPO_ROOT

RES = RESULTS_DIR
ZIPS = RESEARCH_DIR / "zips"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def make_manifest(zip_root: Path) -> None:
    rows = []
    for p in sorted(zip_root.rglob("*")):
        if p.is_file():
            rows.append({"path": str(p.relative_to(zip_root)), "sha256": sha256(p),
                         "bytes": p.stat().st_size})
    import pandas as pd
    pd.DataFrame(rows).to_csv(zip_root / "MANIFEST_sha256.csv", index=False)


def pack_tf(tf: str):
    out = ZIPS / f"vkco_research_{tf}_results"
    if out.exists():
        subprocess.run(["rm", "-rf", str(out)])
    out.mkdir(parents=True)
    # 1. source code (engine + tests + configs)
    subprocess.run(["cp", "-r", str(RESEARCH_DIR / "engine"), str(out / "engine")])
    subprocess.run(["cp", "-r", str(RESEARCH_DIR / "tests"), str(out / "tests")])
    # 2. data quality outputs
    dq = out / "data_quality"
    subprocess.run(["cp", "-r", str(RESEARCH_DIR / "data_audit"), str(dq)])
    # keep manifests, drop huge csv? day_audit is small enough
    # 3. per-TF results
    rdir = RES / tf
    for f in rdir.glob("*"):
        if f.is_file():
            subprocess.run(["cp", str(f), str(out / f.name)])
    # 4. stage outputs for this TF
    for sub in ("base_experiment", "modeA", "robustness", "studies", "impulses"):
        src = RES / sub / tf
        if src.exists():
            subprocess.run(["cp", "-r", str(src), str(out / sub)])
        # tf-specific files inside shared dirs (recursive for dirs)
        for f in (RES / sub).glob(f"*{tf}*"):
            if f.is_dir():
                subprocess.run(["cp", "-r", str(f), str(out / f.name)])
            else:
                subprocess.run(["cp", str(f), str(out / f.name)])
    # 5. top-level shared docs + audit evidence
    for name in ("data_quality_report.md",):
        src = RESEARCH_DIR / "data_audit" / name
        if src.exists():
            subprocess.run(["cp", str(src), str(out / name)])
    for rel in ("KNOWN_ISSUES.md", "README.md",
                "results/test_results.txt", "results/equivalence_check.txt",
                "results/trade_journal_audit.csv"):
        src = RESEARCH_DIR / rel
        if src.exists():
            dst = out / Path(rel).name
            subprocess.run(["cp", str(src), str(dst)])
    # F5 SHORT extra evidence (comparison-level artifacts)
    for rel in ("results/robustness/f5_short_cost_stress_M15.csv",
                "results/modeA/M15/random_control_F5_SHORT.csv",
                "results/modeA/M15/exit_matrix_F5_SHORT.csv",
                "results/h_open/h_open_results.csv",
                "results/xtf/xtf_filter_results.csv"):
        src = RESEARCH_DIR / rel
        if src.exists():
            subprocess.run(["cp", str(src), str(out / Path(rel).name)])
    # 6. run instructions
    readme = f"""# VKCO Research {tf} — Multi-Timeframe Research V1

Только историческое моделирование. Никаких реальных заявок.

## Структура
- engine/  — исходный код (движок, стадии 1-11)
- tests/   — автотесты движка (test_results.txt — последний прогон)
- data_quality/ — аудит данных, sha256 манифесты, исключённые дни
- EXECUTIVE_SUMMARY.md, FINAL_RESEARCH_REPORT.md — основные отчёты
- hypothesis_registry.csv, experiment_results.csv, trades_*.csv,
  monthly_results.csv, walk_forward_results.csv, cost_stress_results.csv,
  random_baseline_results.csv, confidence_intervals.csv
- base_experiment/, modeA/, robustness/, studies/, impulses/ — сырые выходы стадий

## Воспроизведение (Python 3.11+; на среде исследования Python 3.12.16)
```bash
export VKCO_REPO_ROOT=/path/to/idea_2     # shallow checkout с data/
python3 engine/stage1_audit.py            # аудит + npz-кэш (sha256 исходных)
python3 engine/stage2_base.py --tf {tf}
python3 engine/stage3_run.py   --tf {tf}
python3 engine/stage4_impulses.py --tf {tf}
python3 engine/stage5_studies.py  --tf {tf}
python3 engine/stage6_robust.py   --tf {tf}
python3 engine/stage7_reports.py  --tf {tf}
python3 engine/stage9_tfreport.py --tf {tf}
python3 -m pytest tests/test_engine.py -q
```
Точные SHA256 каждого файла результата — MANIFEST_sha256.csv.
"""
    (out / "README_RUN.md").write_text(readme, encoding="utf-8")
    make_manifest(out)
    zp = ZIPS / f"vkco_research_{tf}_results.zip"
    if zp.exists():
        zp.unlink()
    subprocess.run(["zip", "-qr", str(zp), out.name], cwd=ZIPS, check=True)
    print(f"{zp} ({zp.stat().st_size/1e6:.1f} MB)")
    return zp


def pack_comparison():
    out = ZIPS / "vkco_multi_timeframe_comparison"
    if out.exists():
        subprocess.run(["rm", "-rf", str(out)])
    out.mkdir(parents=True)
    src = RES / "comparison"
    for f in src.glob("*"):
        subprocess.run(["cp", str(f), str(out / f.name)])
    readme = """# VKCO Multi-Timeframe Comparison (Research V1)

Сравнение независимых исследований M5 / M15 / M30 / H1.
Основной файл: MULTI_TIMEFRAME_FINAL_COMPARISON.md
"""
    (out / "README.md").write_text(readme, encoding="utf-8")
    make_manifest(out)
    zp = ZIPS / "vkco_multi_timeframe_comparison.zip"
    if zp.exists():
        zp.unlink()
    subprocess.run(["zip", "-qr", str(zp), out.name], cwd=ZIPS, check=True)
    print(f"{zp} ({zp.stat().st_size/1e6:.1f} MB)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tfs", default="M5,M15,M30,H1")
    ap.add_argument("--skip-comparison", action="store_true")
    args = ap.parse_args()
    ZIPS.mkdir(parents=True, exist_ok=True)
    for tf in args.tfs.split(","):
        pack_tf(tf)
    if not args.skip_comparison:
        pack_comparison()
    print("ZIP PACKING DONE")


if __name__ == "__main__":
    main()

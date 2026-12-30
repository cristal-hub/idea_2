# VKCO Research M15 — Multi-Timeframe Research V1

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
python3 engine/stage2_base.py --tf M15
python3 engine/stage3_run.py   --tf M15
python3 engine/stage4_impulses.py --tf M15
python3 engine/stage5_studies.py  --tf M15
python3 engine/stage6_robust.py   --tf M15
python3 engine/stage7_reports.py  --tf M15
python3 engine/stage9_tfreport.py --tf M15
python3 -m pytest tests/test_engine.py -q
```
Точные SHA256 каждого файла результата — MANIFEST_sha256.csv.

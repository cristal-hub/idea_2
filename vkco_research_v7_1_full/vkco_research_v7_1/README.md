# VKCO Research V7.1 — полный аудит данных, валидация движка и двухлетний прогон

Дата: расчёт выполнен на инфраструктуре GLM на каноническом checkout
`cristal-hub/idea_2` @ commit `6963304`. Данные: 520 тик-файлов (515 MAIN +
5 partial), 509 свечных, 2.2 GB — из репозитория, без локальных данных
пользователя. Движок: V6.2.2 (без изменений). Обвязка: V7.1. Только
историческое виртуальное тестирование.

## Воспроизведение

```bash
# 1. checkout канонического состояния
git fetch origin && git worktree add <dir> 6963304
cd <dir>

# 2. инвентаризация датасета (§1)
python3 vkco_research_v7_1/v71_inventory.py

# 3. NPZ-конвертация всех дней
python3 v71_convert_npz.py

# 4. контрольный день + период V6.2.2 (55 сигналов / 42 сделки)
python3 vkco_research_v7/diagnose_one_day.py --day 2026-08-25 --tag v71_control --compare-manifest
python3 vkco_research_v7/run_research_v7.py check --tag v71_control
python3 vkco_research_v7/run_research_v7.py repro --tag v71_control

# 5. двухлетний прогон: NORMALIZED + STRICT + стресс издержек + отчёты
python3 v71_run.py
```

Все стадии пишут чанки с отпечатками (sha256 config + кода движка +
sha256 входных файлов); resume безопасен; устаревшие чанки переименовываются
в *.stale-*, старые результаты не используются молча.

## Состав (vkco_research_v7_1/)

- reports/ — все артефакты §9 ТЗ (dataset_manifest.csv, dataset_quality_report.md,
  dataset_fingerprints.json, reference_reproduction_report.md,
  engine_validation_report.md, daily_results.csv, trades.csv,
  equity_curve.csv, drawdown.csv, yearly_summary.csv, quarterly_summary.csv,
  train_validation_holdout.csv, cost_stress.csv, chronology_comparison.csv,
  excluded_dates.csv, errors.csv, performance_report.md, final_verdict.md);
- charts/ — equity, drawdown, PnL по месяцам/годам, распределение сделок,
  STRICT vs NORMALIZED;
- tests/ — регресс-тесты;
- v71_inventory.py, v71_convert_npz.py, v71_run.py — скрипты этапов;
- ../vkco_research_v7/ — исправленная обвязка V7.0.3 (diagnose_one_day.py,
  fingerprint.py, f5_audit.py и др.).

## Ключевые выводы

1. Датасет: 479 VALID + 30 VALID_WITH_FLAGS + 6 DEALER_ONLY + 5 PARTIAL;
   22.34M EXCHANGE строк; пропуски — только биржевые праздники.
2. Контрольный день 2026-08-25: файл идентичен во всех версиях git; эталон
   GLM (29097 батчей) построен из канонического файла; локальное
   расхождение пользователя — локальная замена файла, не проблема репозитория.
3. Эталон V6.2.2 воспроизводится на каноническом наборе побитово:
   55 сигналов, 42/42 сделки, 274/274, 237/237.
4. Двухлетний прогон: **все три конфигурации убыточны** (F4_BST −925.41,
   F4_BST_ATR −816.46, F5_FIX08 −32.55 ₽/акцию); вывод устойчив к политике
   хронологии (STRICT) и монотонно ухудшается при стрессе издержек.

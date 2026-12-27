# VKCO Robust Research V6

Итог: **NO EDGE** — проверяемого положительного ожидания после издержек не
найдено (по заранее зафиксированным критериям protocol.md). Полный отчёт:
`reports/final_report.md`. Аудит: `reports/audit_report.md` (стабильного
плюса в истории V3/V4/V5 нет; чувствительность к порядку внутри батча
подтверждена и устранена консервативной моделью V6).

## Структура

```
vkco_robust_research_v6/
├── README.md, protocol.md (sha c39f1dc3, зафиксирован до расчётов)
├── cfg/grid.json            35 предзарегистрированных конфигураций
├── engine/  v6_engine.py (консервативный батч-движок), stage0_v5_audit.py,
│            run_walkforward.py, evaluate_walkforward.py, trailing_stage3.py,
│            charts_v6.py
├── tests/test_v6_engine.py   16 тестов (пройдены до бэктеста)
├── results/  fold_metrics.csv (210), fold_picks.csv, evaluation_summary.csv,
│             selection_verdict.json, trades_<config>.csv (35),
│             trailing_same_entries.csv (567), fold_boundaries.csv
├── reports/  audit_report.md, final_report.md, strategies_inventory.csv (403),
│             data_manifest.csv (180 файлов, SHA-256), top_candidates.csv,
│             v5_audit_checks.csv, protocol_sha256.txt, full_sessions.txt
├── charts/  fold_equity.png, family_val_test.png, trailing_comparison.png
└── logs/     walkforward_run.log, trailing_stage3.log
```

## Воспроизведение (Python 3.12, только stdlib + matplotlib + pytest)

```bash
python3 -m pytest vkco_robust_research_v6/tests/ -q      # 16 passed
python3 vkco_robust_research_v6/engine/stage0_v5_audit.py       # ~6 мин
python3 vkco_robust_research_v6/engine/run_walkforward.py       # ~50 мин
python3 vkco_robust_research_v6/engine/evaluate_walkforward.py  # ~3 мин
python3 vkco_robust_research_v6/engine/trailing_stage3.py       # ~15 мин
python3 vkco_robust_research_v6/engine/charts_v6.py
```

## Ключевые числа

* Walk-forward (3 фолда): val Σ +69.34, test Σ **−15.72** (позитивных
  test-фолдов 1/3); стресс издержек ×1.5 → −29.71, ×2 → −43.69.
* Единственный val+test-положительный F4_n60_x1 (+44.07/+27.54) отклонён:
  топ-3 дня = 46% прибыли, медианный день отрицателен, декабрь −48.
* Трейлинги на одинаковых входах (81 сд.): все убыточны; лучший S1
  структурный −12.16 против контроля X0 −24.90; знак не меняется.
* Контроль ALWAYS-ENTER: −10.2/−12.5 — «просто входить» хуже F1 (+12.5/−3.2),
  но и F1 не платит за издержки.

## Статусы

* Завершено: этапы 0–4 (аудит, протокол, сетка, walk-forward, оценка,
  bootstrap, стресс, трейлинг same-entry, графики, отчёты).
* Не завершено: initial_sl_experiment.csv (скрипт готов, обрыв по лимиту
  времени сессии; перезапуск: `python3 vkco_robust_research_v6/engine/trailing_stage3.py`).
* ML отложено с обоснованием (protocol.md §7).

Только историческое виртуальное моделирование; V3/V4/V5 и данные не изменялись.

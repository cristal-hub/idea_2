# VKCO IMPULSE ENTRY RESEARCH V4

Только историческое моделирование по реальным тикам. Реальные торговые
операции не выполнялись и не предусмотрены.

Главный результат: причинно-корректный фреймворк раннего входа (6 семейств,
три уровня логики, единые выходы V3) + полный контрольный прогон. Краткий
вывод: ранние входы действительно раньше и по лучшей цене (семейство A:
медиана −79 с к ручным покупкам, 8/10 покрытий против 1/10 у V3), но при
фиксированной механике выходов V3 и расходах 0.07%/сторона ни одна
конфигурация не сохраняет прибыль на validation и OOS — включая сам V3
baseline. Подробности: `reports/final_report.md`.

## Структура

```
vkco_impulse_research_v4/
  README.md                  - этот файл
  config.json                - параметры исследования (период, расходы, сплит)
  engine/                    - исследовательский движок
    common.py                - пути, сплит 60/20/20, определение импульса
    features.py              - V4Recorder (причинный поток признаков дня),
                               RsiV4/AdxV4/EmaV4 с preview, DayFeatures
    families.py              - семейства A-F, разрешения/сеты/триггеры/фильтры,
                               replay-движок с выходами V3 (PositionGuard)
    metrics.py               - метрики, атрибуция импульсов, флаги ложных входов
  tests/
    test_stage0_accounting.py - 14 тестов учёта (дубли, баланс, закрытия)
    test_v4_correctness.py    - 14 тестов корректности (16 пунктов ТЗ §12)
  run_coverage.py            - Этап 8: data_coverage.csv
  run_v4_sweep.py            - прогон стадий (dev/filters/modes/val/oos/v3base)
  run_v4_ranking.py          - ранжирование и отбор между стадиями
  run_v4_reports.py          - консолидация отчётов
  run_v4_manual.py           - Этапы 1+7: признаки и диагностика ручных входов
  run_v4_manual_md.py        - генерация manual_entry_diagnostics.md
  run_v4_false_entries.py    - Этап 10: классификация убыточных сделок
  run_v4_charts.py           - Этап 17: графики
  reports/                   - все обязательные артефакты (см. ниже)
  charts/                    - графики лучших/худших входов, кривые, классификация
  manual_audit/
    manual_entries_features.csv - признаки 10 ручных входов
    screenshots/             - скриншоты из pic.zip (1.jpg..10.jpg, 3-4.jpg общий)
    timelines/               - минутные шкалы M1-M10 (-30/+15 мин)
  logs/                      - jsonl-выгрузки стадий + чекпоинты
```

## Обязательные отчёты (reports/)

data_coverage.csv, manual_entries_features.csv (в manual_audit/),
manual_entry_comparison.csv, strategy_ranking.csv, all_trades.csv,
daily_results.csv, false_entries_analysis.csv, missed_impulses.csv,
oos_results.csv, cost_sensitivity.csv, validation_report.md, final_report.md,
manual_entry_diagnostics.md, ranking_dev_*.csv (промежуточные ранги).

## Команды запусков

```bash
# Этап 0 (исправление двойного учёта) - тесты и контрольный перегон M9:
python3 -m pytest vkco_impulse_research_v4/tests/test_stage0_accounting.py -v
python3 run_vkco_stage3_full_rerun.py          # 129 дней x 9 конфигураций
python3 run_vkco_validity_checks.py            # 18 строгих проверок

# V4: покрытие данных, стадии, ранжирование, отчёты, диагностика:
python3 vkco_impulse_research_v4/run_coverage.py
python3 vkco_impulse_research_v4/run_v4_sweep.py dev_primitives
python3 vkco_impulse_research_v4/run_v4_ranking.py primitives
python3 vkco_impulse_research_v4/run_v4_sweep.py dev_filters
python3 vkco_impulse_research_v4/run_v4_sweep.py dev_modes
python3 vkco_impulse_research_v4/run_v4_ranking.py filters
python3 vkco_impulse_research_v4/run_v4_sweep.py validation
python3 vkco_impulse_research_v4/run_v4_ranking.py final
python3 vkco_impulse_research_v4/run_v4_sweep.py oos
python3 vkco_impulse_research_v4/run_v4_sweep.py v3_baseline
python3 vkco_impulse_research_v4/run_v4_sweep.py v3_baseline_costs
python3 vkco_impulse_research_v4/run_v4_reports.py
python3 vkco_impulse_research_v4/run_v4_manual.py
python3 vkco_impulse_research_v4/run_v4_manual_md.py
python3 vkco_impulse_research_v4/run_v4_false_entries.py
python3 vkco_impulse_research_v4/run_v4_charts.py

# Все тесты:
python3 -m pytest vkco_impulse_research_v4/tests/ -v
```

## Факты прогона

- Ветка: `research/signal-accumulation`; базовые коммиты M9: e118949
  (CorrectedRecorder), a28b8ac (129-дневный контрольный перегон), 56cd13e
  (исправление двойного учёта), далее коммиты V4 (см. git log).
- Период данных: тики Т-Банка VKCO, файлы 2026-06-29..2026-12-25 (135 файлов,
  959 МБ); анализируемое окно 2026-08-24..2026-12-25 — 89 полных дней
  (≥5000 биржевых сделок), сплит 53/18/18.
- Тесты: 28 passed (учёт + корректность) + 18/18 validity checks PASS.
- Время выполнения (это окружение): features ~1.5 с/день; dev_primitives ~3.5
  мин; dev_filters ~11 мин; dev_modes ~2 мин; validation/oos ~1-2 мин каждый;
  контрольный перегон M9 ~6 мин; полный конвейер ≈ 30 мин.
- Ограничения: см. `reports/final_report.md` §4 (реконструкция исполнения по
  лентам сделок, один инструмент/режим рынка, фиксированные выходы V3,
  переобучение фильтров внутри development не исключено).

## Что НЕ изменялось

- `vkco_engine.py`, `vkco_strategy_tester_v3.py`, `vkco_tester_v3_config.json` —
  не модифицированы (сверка sha256 в git history).
- Исторические данные `data/` — не изменялись.
- Результаты V3 и предыдущих исследований (`reports/vkco_*`) — сохранены.

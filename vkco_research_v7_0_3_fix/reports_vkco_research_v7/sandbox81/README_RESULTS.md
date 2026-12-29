# VKCO Research V7 — results (sandbox81)

Generated: 2026-12-29 09:30 UTC. Pipeline wall time: 132s.

## Данные (§11)

- Основных тиковых файлов: 90 (partial исключены: 5); свечных файлов: 90.
- EXCHANGE записей всего: 6987384; DEALER записей всего: 852 (DELER и EXCHANGE не смешиваются: движок использует только EXCHANGE).
- DEALER-only дни обнаружены автоматически: ['2026-10-25'] (плюс список из ТЗ в config.json).
- Дни с нарушениями хронологии MAIN-файла: ['2026-10-26', '2026-10-27', '2026-10-28', '2026-10-29', '2026-11-02', '2026-11-05', '2026-11-09', '2026-11-10', '2026-11-11', '2026-11-12', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-30', '2026-12-01', '2026-12-03', '2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-15', '2026-12-16', '2026-12-17', '2026-12-21', '2026-12-22', '2026-12-23'].
- Дни периода без свечей: ['2026-10-25'].
- Выбрано торговых дней: 81; исключено: 14 (полный список: excluded_days.json, причины по каждому дню).

## Окна для holdout-проверки (замороженное правило на TRAIN)

- F4_BST: выбрано 'None' (A) — argmax Net на TRAIN, tie -> PF; holdout в выборе не участвует.
- F4_BST_ATR: выбрано 'None' (A) — argmax Net на TRAIN, tie -> PF; holdout в выборе не участвует.

## Файлы результатов (§14)

- `data_quality_report.json` — OK
- `data_quality_per_day.csv` — OK
- `excluded_days.json` — OK
- `f5_reconciliation.csv` — ОТСУТСТВУЕТ
- `f5_reconciliation_summary.json` — ОТСУТСТВУЕТ
- `f5_trades_full_precision.csv` — OK
- `f4_strategy_summary.csv` — OK
- `f4_trades.csv` — OK
- `f4_daily.csv` — OK
- `f4_monthly.csv` — OK
- `f4_intraday_15m.csv` — OK
- `f4_intraday_monthly_stability.csv` — OK
- `f4_session_comparison.csv` — OK
- `f4_cost_stress.csv` — OK
- `f4_robustness.csv` — OK
- `f4_holdout.csv` — OK
- `repro_summary.json` — нет (см. примечание)
- `chunks/` — OK

Примечания:
- Repro-этап (воспроизведение V6.2.2) выполняется командой `run_research_v7.py repro`; его сводка — repro_summary.json.
- Часы/интервалы: время входа в MSK; тики/оборот по интервалам — из QA-прохода, это НЕ спред и НЕ глубина стакана.
- Метод journal_filter (атрибуция по журналу базового прогона) и метод rerun (полный перезапуск с ограничением времени входа) в f4_session_comparison.csv разделены и не подменяют друг друга.
- Издержки: комиссия 0.05%/сторона, проскальзывание 0.02%/сторона, контракт проверяется автоматически в f4_cost_stress.csv (cost_contract_check).
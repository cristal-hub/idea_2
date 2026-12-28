# VKCO Robust Research V6.2 — checkpoint состояния

Дата: 2026-12-28 (после двух аварийных прерываний сессии; откат файловой
системы к ~11:0x частично уничтожил результаты, все критичные кодовые
фиксы восстановлены и пересертифицированы: 0 расхождений).

## 1. Полностью завершено и сохранено

| Этап | Результат | Проверка |
|---|---|---|
| npz-конвертация 89 дней | `data/ticks_npz/*.npz` | 89 файлов |
| Заморозка сигналов (режим A, exit-независимых) | `results/signals/frozen_signals_{F1_a,F4_n60_x1,F5_a_x1}.csv` | 658 / 2131 / 60 строк |
| Валидность входов по 3 стопам | `results/signals/validity_summary.csv` | 9 строк |
| Режим A: 3 входа × 3 стопа × 8 вариантов (X0,C1,C2,A1,A2,A3,S1,X1) | `results/modeA/trades_*.csv` (72) + `summary_*.csv` (3) | 72 файла, полные |
| Режим B: та же матрица, последовательная торговля, 81 день | `results/modeB/trades_*.csv` (72) + `summary_modeB.csv` | 72 файла, 72 конфигурации |
| Тесты движка (28 сценариев ТЗ §24 + сертификация) | `tests/pytest_results_v62.txt` | 31 passed, cert 0 mismatches |
| Реконструкция grid.json V6 | `vkco_robust_research_v6/cfg/grid.json` | верифицирован по сделкам V6.1 |
| perm shard1 (F5_a_x1, V3_baseline_imit_x1, F2_nomacd_x1, 23 политики × 51 день) | `vkco_robust_research_v6_1/results/perm_sensitivity/perm_runs_shard1.csv` | 69 строк, полный для 3 конфигов |

## 2. Потеряно при откате сандбокса (пересчитать)

- `results/mfe_mae/`, `results/audit/`, `results/concentration/`,
  `results/regimes/` — быстрые CSV-стадии (аналитика, аудит, концентрация,
  режимы) — пересчёт ~10 мин;
- walk-forward — не начинался (память только о сбоях);
- perm для F4_n60_x1 + F3_macd_x1 (shard0) и итоговый merge;
- exit_research V6.1-completion (freeze/stop/trail/seq/moves);
- cost stress, sensitivity, charts, verify_repro, отчёты, manifest, ZIP.

## 3. Точная команда продолжения

```bash
cd /home/z/my-project/repo_idea_2
python3 vkco_robust_research_v6_2/engine/run_remaining.py --budget 540
# повторять вызов до полного завершения; каждый вызов обрабатывает
# очередь чанков до исчерпания бюджета, чанки сохраняются на диск
# после каждого юнита (engine/chunks/), выполненные пропускаются
```

## 4. Механизм устойчивости к прерываниям

- каждый юнит вычислений = отдельный чанк с дескриптором в `engine/chunks/`;
  результат пишется атомарно (tmp → rename) сразу после завершения юнита;
- `engine/checkpoints.jsonl` — журнал (этап, конфигурация, период, дни,
  сделки, seed, статус) после каждого юнита;
- повторный запуск автоматически пропускает завершённые чанки;
- одновременно выполняется ОДНА очередь; внутри юнита — Pool(2);
- потеря при обрыве ≤ одного незавершённого юнита (~30–180 с).

## 5. Приоритет очереди (по ТЗ)

perm → walk-forward → exit_research (V6.1 completion) → fastcsv-аналитика →
cost → sensitivity → charts → verify → отчёты → manifest → ZIP.

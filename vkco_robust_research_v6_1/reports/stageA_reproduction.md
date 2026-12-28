# Этап A — точное воспроизведение V6 (stage A reproduction)

Метод: движок V6.1 (`v61_engine.py`) в режиме ORIG (все флаги исправлений
выключены) прогнан через чекпойнт-раннер `run_compute.py` на той же сетке
(35 конфигураций), тех же данных (81 день без диагностических), тех же
фолдах (3 фолда: val 15 + test 16/16/4 дня) и тех же издержках, что и
исходный `vkco_robust_research_v6/engine/run_walkforward.py`.

## Результаты

* **Метрики: 210/210 строк (конфиг × фолд × сегмент) совпали точно** —
  поля trades / net / gross / pf / winrate / expectancy / max_dd /
  worst_day идентичны; ни одного расхождения ≥ 5e-5
  (`results/stageA_check/metrics_diff.csv` — пуст).
* **Журналы сделок: 33/33 конфигураций побитово идентичны** по пятёрке
  (entry_time, entry_price, exit_time, exit_price, exit_reason)
  (`results/stageA_check/trades_diff_summary.csv`): only_v61 = 0,
  only_v6 = 0 во всех строках.
* Причина достижимости: перед запуском фидельность ORIG-режима была
  сверена A/B-тестами на реальных днях (36 проверок, все семейства входов,
  включая F2/F3/F6/F7/CONTROL и X0/X1), и расхождения
  (legacy reclaim-флаг на reject-путях, порядок стоп-проверки) устранены.

## Вывод

V6 воспроизводится детерминированно и полностью. Все дальнейшие различия
между вариантами ORIGINAL / X1_ONLY / OTHER_ONLY / ALL — свойство
исправлений, а не шума прогона. Отдельно зафиксировано: 1785 задач
(конфиг × день) сохранены в чекпойнтах
(`results/compute/ORIGINAL/day_*.json`), повторный запуск не требуется.

Файлы:
* `results/stage_ORIGINAL/fold_metrics.csv` — метрики прогона ORIGINAL
* `results/stage_ORIGINAL/trades_*.csv` — 33 журнала сделок
* `results/stageA_check/metrics_diff.csv` — пуст (0 расхождений)
* `results/stageA_check/trades_diff_summary.csv` — сверка журналов
* `logs/pipeline.log` — лог запуска

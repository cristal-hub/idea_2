# Отчёт о тестировании (фикс M9)

Дата: 2026-12-27. Ветка: `research/signal-accumulation`, коммит `e118949`
(HEAD). Рабочее дерево чистое, V3 и `main` не изменены.

## 1. Полный набор тестов

Команда: `python3 -m pytest -q --tb=short -p no:cacheprovider` (и повторно
`pytest -v` для сырого лога `TEST_RUN_FULL_LOG.txt`) из корня репозитория.

**Результат: 244 passed, 0 failed, 0 skipped** за 126.44 с (повторный
verbose-прогон: 244 passed за 124.74 с). Лог: `TEST_RUN_FULL_LOG.txt`.

Среда: Python 3.12.16, pytest 9.0.2, Linux (код исследования рассчитан на
Python 3.11+, только stdlib; pytest — только раннер).

### Разбивка по файлам

| файл | тестов |
|---|---|
| `test_vkco_strategy_tester_v2.py` | 79 |
| `test_vkco_strategy_tester_v3.py` | 66 |
| `test_vkco_manual_audit.py` | 40 |
| `test_run_vkco_signal_audit.py` | 16 |
| `tests/test_vkco_engine.py` | 15 |
| `test_run_vkco_extended_test.py` | 14 |
| **`test_vkco_m9_recorder.py` (новый)** | **9** |
| `tests/test_bst_emergency.py` | 5 |
| **итого** | **244** |

### О числе «224»

В сообщении коммита `e118949` указано «224 tests OK» — арифметическая ошибка
при составлении сообщения: была взята устаревшая оценка 215 (набор на момент
этапа signal-audit) + 9 новых. Фактически на родительском коммите `cc937b5`
(`e118949~1`) набор собирает ровно **235 тестов** (проверено `pytest
--collect-only` на временном worktree этого коммита), 235 + 9 новых = **244**.
На результат прогонов это не влияет: до фикса — 235 passed, после — 244 passed.

## 2. 9 добавленных M9-тестов

Файл `test_vkco_m9_recorder.py` (классы `TestSyntheticDiscardedBar`,
`TestM9RealDay`). Все 9 зелёные.

| # | тест | что закрепляет |
|---|---|---|
| 1 | `test_ambiguous_batch_has_no_stream_row_and_discards_bar` | неоднозначный батч не даёт строку потока и не коммитит бар (close неизвестен) |
| 2 | `test_engine_and_corrected_stream_see_reset_old_stream_misses` | синтетика «отброшенный бар -> сброс baseline»: движок видит событие, исправленный поток его записывает (старый поток терял) |
| 3 | `test_corrected_stream_equals_engine_on_every_tick` | синтетика: исправленный поток == журнал событий движка на каждом тике |
| 4 | `test_only_the_trigger_tick_differs_old_vs_corrected` | синтетика: старый и исправленный потоки различаются только на тике-триггере |
| 5 | `test_corrected_stream_matches_engine_events_full_day` | день 09.12.2026 целиком: исправленный поток == журналу событий движка (26 492 тика, 0 расхождений) |
| 6 | `test_old_stream_divergent_rows_are_exactly_the_nine_documented` | 9 расходящихся строк старого потока закреплены по индексу и времени (первая — 10:12:00.106 МСК, цена 214.10) |
| 7 | `test_golden_events_in_m9_window` | золотые события окна 19:40-20:00 МСК закреплены списком (BST_UP + MACD_UP на тике 19:54:48.546560) |
| 8 | `test_no_mst_up_in_window_mst_already_up` | отсутствие MST_UP в окне закреплено как свойство данных: MST уже вверх с 19:29:08.868 МСК |
| 9 | `test_non_flag_fields_identical_old_vs_corrected` | не-флаговые поля потока старый/исправленный — байт-в-байт идентичны (формула SuperTrend/MACD не менялась) |

## 3. Контрольное воспроизведение (часть набора зафиксирована артефактами)

* этап 1: `m9_stage1_control_check.csv` — 10/10 строк идентичны сохранённым;
* бэктест A-E x R1/R2, дни 08.12-09.12: `m9_control_reproduction.csv` — 0/18
  конфигураций изменили сделки;
* эквивалентность дня M9: `m9_full_day_equivalence.json` —
  `FIXED_STREAM_MATCHES_ENGINE`, 9 расхождений старого потока, 0 несовпадений
  исправленного с движком.

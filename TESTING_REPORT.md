# Отчёт о тестировании (полный набор, ТЗ раздел 9)

Дата: 2026-12-27T14:15:49+03:00. Коммит: HEAD ветки `research/signal-accumulation` (V3 и main не изменены).

## Команда запуска

```
cd idea_2
python3 -m pytest -v --tb=short -p no:cacheprovider
```

## Результат

**244 passed, 0 failed, 0 skipped** за 151.40 с. Сырой лог: `reports/testing/test_run_full_log.txt`.

Среда: Python 3.12.16; pytest 9.0.2; Linux. Код исследования — Python 3.11+, только stdlib; pytest — только раннер.

## Разбивка по файлам

| файл | тестов |
|---|---|
| test_run_vkco_extended_test.py | 14 |
| test_run_vkco_signal_audit.py | 16 |
| test_vkco_m9_recorder.py | 9 |
| test_vkco_manual_audit.py | 40 |
| test_vkco_strategy_tester_v2.py | 79 |
| test_vkco_strategy_tester_v3.py | 66 |
| tests/test_bst_emergency.py | 5 |
| tests/test_vkco_engine.py | 15 |

## 9 добавленных M9-тестов (`test_vkco_m9_recorder.py`)

1. `test_ambiguous_batch_has_no_stream_row_and_discards_bar`
2. `test_engine_and_corrected_stream_see_reset_old_stream_misses`
3. `test_corrected_stream_equals_engine_on_every_tick`
4. `test_only_the_trigger_tick_differs_old_vs_corrected`
5. `test_corrected_stream_matches_engine_events_full_day`
6. `test_old_stream_divergent_rows_are_exactly_the_nine_documented`
7. `test_golden_events_in_m9_window`
8. `test_no_mst_up_in_window_mst_already_up`
9. `test_non_flag_fields_identical_old_vs_corrected`

Регрессионные результаты: все 9 зелёные; полный набор 244 passed —
отличий от ожидаемых 244 нет (см. FINAL_REPORT раздел 8).

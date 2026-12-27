# V4 validation report — корректность и проверки (ТЗ §12, §16)

Дата: 2026-12-27. Все проверки выполнены автоматическими тестами pytest и
скриптом `run_vkco_validity_checks.py`.

## 1. Этап 0 (учёт сделок)

| проверка | результат |
|---|---|
| причина дублей найдена | повторный `trades.append()` закрытой позиции в AccumulationReplay (исследовательский слой) |
| дубли после исправления | 0 (было 131 группа; все SESSION_END, байт-в-байт) |
| баланс opened = closed + remaining_open | PASS (14/14 тестов) |
| открытых позиций после сессии нет | PASS |
| автотесты против повторного закрытия | tests/test_stage0_accounting.py — 14 passed |
| контрольный перегон повторён | 129 дней × 9 конфигураций, все 18 проверок C01–C18 PASS |
| зависимые показатели пересчитаны | accumulation_summary/daily/trades/events/movement/missed заново; pre-fix копия в stage3_rerun/prefix_doubles/ |

Эффект исправления: trades 2885→2754; SESSION_END 262→131; net на конфигурацию
изменился на −0.17..−8.15 п.ц.; прочие причины выхода — без изменений.

## 2. Обязательные проверки корректности V4 (16 пунктов)

| # | проверка | тест | статус |
|---|---|---|---|
| 1 | отсутствие look-ahead | test_no_lookahead_truncated_tail (вход не меняется при удалении будущих тиков) | PASS |
| 2 | отсутствие двойного закрытия | test_no_double_close_or_entry_real_day; stage0 test_session_end_exactly_one_close | PASS |
| 3 | отсутствие двойного входа | test_no_double_close_or_entry_real_day (уникальность ключей, нет перекрытий) | PASS |
| 4 | корректность SL | test_sl_correct (выход tick×(1−0.02%), стоп не повышается ценой) | PASS |
| 5 | корректность BE | test_be_correct (+0.50% активация, уровень +0.14%, на тике активации не проверяется) | PASS |
| 6 | корректность TS | test_ts_correct_and_never_lowered (шаг 1.00% от пика, отступ 0.40%, стоп никогда не снижается) | PASS |
| 7 | корректность SESSION_END | test_session_end_close_once_and_no_open_positions (закрытие на первом тике ≥22:59 МСК, один раз) | PASS |
| 8 | одинаковые timestamp | test_ambiguous_batches_excluded (неоднозначные партии не дают строк/флипов; high/low учитываются, close — из однозначного тика) | PASS |
| 9 | отсутствие будущего High/Low | test_closed_features_no_future (last_closed монотонен; local_high = max по свечам ≤ L) | PASS |
| 10 | отсутствие входа задним числом | test_no_retroactive_entry (entry_time строго позже signal_time; fill по тику входа) | PASS |
| 11 | корректность комиссий | test_costs_and_pnl_real_trades (0.05% на сторону) | PASS |
| 12 | корректность проскальзывания | test_costs_and_pnl_real_trades (0.02% на сторону) | PASS |
| 13 | корректность PnL | test_costs_and_pnl_real_trades (net = gross − комиссии) | PASS |
| 14 | корректность часового пояса | test_timezone_msk (все решения/выходы в дне МСК; SESSION_END ≥22:59) | PASS |
| 15 | воспроизводимость | test_reproducible (два прогона — идентичные сделки) | PASS |
| 16 | агрегаты = индивидуальные | test_aggregates_match_daily + C17 validity checks | PASS |
| + | журнал решений на сделку | test_entry_context_present (trigger, MST/BST, MACD, RSI, ADX, VWAP, объём, уровни) | PASS |

Итог: `pytest vkco_impulse_research_v4/tests/` — **28 passed**
(14 учётных + 14 корректности). Строгие проверки `run_vkco_validity_checks.py`
по 129-дневному контрольному перегону — **ALL PASS (18/18)**, включая C08
(строгая проверка перекрытий без дедупликации) и C18 (строгая проверка дублей).

## 3. Соответствие эталонам

- Свечи, события и сделки V4-движка наследуют CorrectedRecorder, сверенный на
  день M9 с журналом IntrabarEngine (26 492 тика, 0 расхождений — см. M9-комплект).
- Независимая проверка закрытых SuperTrend-значений: перерасчёт по закрытым
  свечам совпал с captured-состоянием на 879/879 свечей дня 2026-12-09
  (направление и линия, доля совпадений 100%).
- V3 baseline в V4 запускается немодифицированным IntrabarEngine
  (entry_mode='baseline') — код выхода из V3 не менялся.

## 4. Известные особенности

- V3 baseline в V4 и M9-вариант A/R1 различаются исполнением входа:
  IntrabarEngine baseline входит на следующем однозначном тике, M9
  AccumulationReplay использует pullback-исполнение D. В V4 все семейства и
  V3 baseline используют одинаковое исполнение (следующий тик) для сравнимости.
- Сделки V3 baseline не содержат entry_context (журнал — events движка);
  у всех V4-сделок полный журнал на входе.

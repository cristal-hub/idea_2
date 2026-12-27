# VKCO_M9_FULL_RESEARCH_PACKAGE

Дата: 2026-12-27T14:15:49+03:00. Ветка-источник: `research/signal-accumulation`. Режим: только
историческое моделирование и виртуальные сделки. V3 и `main` не изменены.

## Распаковка в корень репозитория

```
cd /path/to/idea_2
unzip VKCO_M9_FULL_RESEARCH_PACKAGE.zip      # создаст ./VKCO_M9_FULL_RESEARCH_PACKAGE/
```

Архив распаковывается в корень репозитория `idea_2` одним каталогом
`VKCO_M9_FULL_RESEARCH_PACKAGE/` (без лишних вложенных обёрток). Тики и свечи
в архив НЕ дублированы — они уже лежат в репозитории (`data/ticks_tbank/`,
~960 МБ). Файлы в `code/` байт-в-байт идентичны файлам, использованным при
расчётах; проверка: `sha256sum -c SHA256SUMS.txt` из каталога пакета, роли и
хеши — `manifests/source_manifest.csv`.

## Структура и назначение файлов

```
VKCO_M9_FULL_RESEARCH_PACKAGE/
├── README.md                       этот файл
├── FINAL_REPORT.md                 итоговый отчёт (ТЗ разделы 3-9, цифры из артефактов)
├── TESTING_REPORT.md               отчёт о тестировании (244 passed)
├── SHA256SUMS.txt                  SHA-256 всех файлов пакета
├── code/                           код, реально использованный для расчётов
│   ├── vkco_accum_core.py          CorrectedRecorder (эффективный baseline), AccumulationReplay A-E
│   ├── run_vkco_stage3_full_rerun.py  ПОЛНЫЙ ПЕРЕПРОГОН 129 дней x 9 конфигураций (чекпоинты, resume)
│   ├── run_vkco_stage3_compare.py  сравнение старых/новых результатов -> comparisons/
│   ├── run_vkco_manual_entries_report.py  расширенная реконструкция M1-M10
│   ├── run_vkco_data_manifest.py   инвентаризация и валидация тик-файлов -> manifests/
│   ├── run_vkco_validity_checks.py контроль достоверности C01-C18 -> reports/testing/
│   ├── run_vkco_m9_fix_verify.py   короткая проверка M9 + контроль 08-09.12
│   ├── run_vkco_m9_tick_diagnostic.py  потиковая диагностика M9 (19:40-20:00 МСК)
│   ├── run_vkco_signal_accumulation.py  этапы 1-2 исследования
│   ├── run_vkco_accum_backtest.py  базовый этап 3
│   ├── test_vkco_m9_recorder.py    9 регрессионных M9-тестов
│   ├── vkco_engine.py              V3, без изменений (зависимость)
│   ├── vkco_strategy_tester_v3.py  V3, без изменений (зависимость)
│   ├── vkco_tester_v3_config.json  конфиг V3, без изменений
│   └── vkco_manual_annotations.csv ручная аннотация M1-M10 (M7: 211.35, опечатка 21.35 сохранена)
├── reports/
│   ├── m9_diagnostics/             диагностика M9 (09.12.2026) и контроль 08-09.12
│   │   ├── M9_TICK_DIAGNOSTIC_REPORT.md   полный отчёт диагностики и фикса
│   │   ├── m9_tick_diagnostic.csv         потиковая таблица окна 19:40-20:00 МСК
│   │   ├── m9_ambiguous_batches.csv       все 2855 неоднозначных батчей дня
│   │   ├── m9_full_day_equivalence.json   вердикт FIXED_STREAM_MATCHES_ENGINE (0 несовпадений)
│   │   ├── m9_stage1_control_check.csv    контроль этапа 1 (10/10)
│   │   ├── m9_control_reproduction.csv    контроль бэктеста 08-09.12 (0/18)
│   │   └── m9_diag_checkpoint.json / m9_diag_errors.log  чекпоинт и журнал
│   ├── manual_entries/             десять ручных покупок M1-M10
│   │   ├── user_entries_visual_reconstruction.csv  расширенная таблица (BST/MST/MACD на тике,
│   │   │          доступность A-E, позиция на момент покупки, покрытие, причины)
│   │   ├── MANUAL_ENTRIES_DETAILED_REPORT.md       по-эпизодный подробный отчёт
│   │   ├── user_entry_flip_candles.csv             свечи переворота BST и положение цены
│   │   └── pre_m9_fix_*.csv                        бэкапы этапа 1 до исправления
│   ├── stage3_full_replay/         полный перепрогон (исправленный поток)
│   │   ├── accumulation_daily_results.csv  1161 строка (129 дней x 9 конфигураций)
│   │   ├── accumulation_trades.csv         2885 строк сделок (включая известные дубли SESSION_END, см. C18)
│   │   ├── accumulation_events.csv         147672 события потока по конфигурациям
│   │   ├── accumulation_summary.csv        агрегаты по выборкам и конфигурациям
│   │   ├── movement_variant_matrix.csv     M1-M10 x A-E (сигналы/входы в окне движения)
│   │   ├── missed_moves_by_day.csv         покрытие сильных движений
│   │   ├── old_stream_replay_daily/trades.csv  старый поток (для сравнения)
│   │   ├── stream_event_diff.csv           потерянные/фантомные события по дням и конфигам
│   │   ├── baseline_provenance.csv         сверка старого прогона с сохранённым бейслайном
│   │   ├── stream_integrity.csv            строки потока == однозначные батчи (129 дней)
│   │   └── stage3_rerun_checkpoint.json    чекпоинт перепрогона
│   ├── comparisons/                старые против новых
│   │   ├── old_vs_corrected_comparison.csv  все метрики ТЗ по конфигурациям
│   │   ├── daily_comparison.csv             категоризация 1161 день x конфиг
│   │   ├── changed_trades.csv               61 изменённая сделка с датами и причинами
│   │   ├── comparison_summary.json          сводка и рейтинги
│   │   └── pre_m9_fix_stage3_baseline/      сохранённые CSV предыдущего исследования
│   └── testing/
│       ├── test_run_full_log.txt           сырой вывод pytest (244 passed)
│       └── validity_checks.csv / .json     контроль достоверности C01-C18
└── manifests/
    ├── data_manifest.csv           SHA-256 и валидация всех 135 тик-файлов
    ├── data_manifest_summary.json  подтверждение выборки 121 день
    └── source_manifest.csv         хеши и роли всех файлов кода
```

Чего НЕТ в архиве (и почему): тики/свечи (уже в репозитории, дублировать запрещено ТЗ),
токены и секреты (их нет и не было в файлах — проверено сканом), скриншоты
пользователя (не предоставлены; использованы сохранённые визуальные факты),
промежуточные JSONL-файлы перепрогона (временные; финальные CSV включены).

## Как запустить тесты

Из корня репозитория (файлы `code/` идентичны корневым, поэтому набор запускается
в репозитории):

```
cd /path/to/idea_2
python3 -m pytest -v --tb=short -p no:cacheprovider     # 244 passed
python3 -m pytest test_vkco_m9_recorder.py -v           # 9 M9-тестов
```

Либо скопируйте `code/*.py` и `code/*.csv` в корень репозитория (замена
байт-идентична), тесты и скрипты работают из корня.

## Как повторить короткую проверку M9

```
cd /path/to/idea_2
python3 run_vkco_m9_fix_verify.py
```

Требуются тики 08-09.12 (в репозитории). Ожидаемо: этап 1 — 10/10 идентичны,
бэктест 08-09.12 — 0/18 изменений; результаты в
`reports/vkco_signal_accumulation/m9_stage1_control_check.csv` и
`m9_control_reproduction.csv`. Чекпоинт и журнал ошибок пишутся рядом,
прерывание безопасно.

## Как повторить потиковую диагностику M9

```
python3 run_vkco_m9_tick_diagnostic.py    # день 09.12, окно 19:40-20:00 МСК
```

## Как повторить полный контрольный перепрогон

```
python3 run_vkco_data_manifest.py          # манифест данных (135 файлов, ~4 мин)
python3 run_vkco_stage3_full_rerun.py      # 129 дней x 9 конфигураций (~25 мин; resume по чекпоинту)
python3 run_vkco_stage3_compare.py         # сравнение с сохранённым бейслайном
python3 run_vkco_validity_checks.py        # C01-C18 (~7 мин)
python3 run_vkco_manual_entries_report.py  # расширенная реконструкция M1-M10 (~3 мин)
```

Все скрипты пишут в `reports/vkco_signal_accumulation/**` и не трогают V3,
`main` и исходные данные. Пересчёт безопасно прерывается и продолжается
с чекпоинта (последний обработанный день сохраняется).

## Целостность

* `sha256sum -c SHA256SUMS.txt` из каталога пакета — все файлы.
* Контейнер: `unzip -t VKCO_M9_FULL_RESEARCH_PACKAGE.zip`.
* Размер и SHA-256 архива сообщены в ответе с архивом.

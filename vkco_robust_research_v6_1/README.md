# VKCO V6.1 — контрольное исследование (README)

Итог: **устойчивое преимущество не обнаружено** после исправления 5 ошибок
движка V6, включая критический баг стопа X1 (BST-линия вместо 0.8% у всех
семейств, кроме контроля). Полный отчёт: `reports/final_report_v61.md`.
Аудит-таблица: `reports/audit_findings.csv` (11 находок).

## Структура

```
vkco_robust_research_v6_1/
├── README.md
├── engine/ v61_engine.py (флаги исправлений), run_stageBC.py (4 варианта ×
│           шардирование × cost_mult), stageA_reproduce.py (этап A),
│           stageD_aggregate.py
├── tests/test_v61_engine.py   16 тестов (6 воспроизводят баги старой реализации)
├── results/
│   ├── stageBC/ALL/           полный прогон V6.1 (210 строк метрик, сделки)
│   ├── stageBC/X1_ONLY/       изолированный фикс X1 (210 строк)
│   ├── stageBC/OTHER_ONLY/    частично (не завершён)
│   ├── stageA_original/       этап A (не завершён)
│   ├── stageD/                сводные таблицы, сравнение вариантов
│   └── fold_boundaries_v61.csv
└── reports/
    ├── final_report_v61.md    итоговый отчёт (рус.)
    ├── audit_findings.csv     таблица аудит: требование/факт/баг/фикс/тест
    └── manifest_original_v6.csv  SHA-256 исходных V6-файлов и данных (189)
```

## Статус выполнения

| пункт ТЗ | статус |
|---|---|
| §1 аудит (11 находок, F-01 критическая) | готов |
| §2 тесты: 16 passed (из них 6 bug-reproducing) | готов |
| §3 Этап B: ALL + X1_ONLY; OTHER_ONLY | ALL/X1 готовы; OTHER_ONLY не завершён |
| §3 Этап A (воспроизведение V6) | не завершён (фон) |
| §3 Этап C (издержки ×1.5/×2) | не завершён |
| §3 Этапы D/E (метрики, F4) | готов (по готовым вариантам) |
| §4 стопы/сопровождение | не завершён (скрипт нужен) |
| §5 отчёт + вердикт | готов |
| §6 архив в корне репо | готов |

## Ключевые числа (walk-forward, 3 фолда, 81 день без диагностических)

* V6 (сохранённые): val +69.34 → test **−15.72**
* X1_ONLY: val +70.00 → test **−24.51** — баг X1 не создавал val→test инверсию
* ALL (V6.1): val +47.12 → test **−36.96**
* Фикс X1 меняет знак 5 конфигов (F5_a_x1: −18.6/−17.3 → +7.8/+6.9 — баг
  мгновенно выбивал сделки BST-стопом на дистанции 0.108 п.ц.)
* F4_n60_x1: +44.07/+27.54 (V6) → +39.68/+25.64 (X1_ONLY) → +4.08/+4.53 (ALL)
* Дубликаты сетки подтверждены: F1_a_x1==F2_macd_x1 (126/126), F1_d==V3_baseline_imit_x1 (137/137)

## Воспроизведение

```bash
python3 -m pytest vkco_robust_research_v6_1/tests/test_v61_engine.py -q
python3 vkco_robust_research_v6_1/engine/run_stageBC.py ALL 0
python3 vkco_robust_research_v6_1/engine/run_stageBC.py ALL 1
python3 vkco_robust_research_v6_1/engine/stageD_aggregate.py ALL X1_ONLY OTHER_ONLY
```

Только историческое моделирование. V6 не изменена. Токены/секреты не включены.

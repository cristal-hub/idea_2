# VKCO Robust Research V6.2 — исследование сопровождения позиции

Продолжение V6.1 (коммит `333db42`, каталог не изменялся). Задача этапа —
**не искать новые входы**, а выяснить, можно ли из уже найденных входов
(F1_a / F4_n60_x1 / F5_a_x1, правила V6.1 дословно) выжать устойчивый
результат за счёт сопровождения позиции после входа.

Итог: **устойчивое преимущество не обнаружено** — см.
`reports/final_report_v62.md` (полные таблицы, ответы на 10 вопросов ТЗ,
классификация ROBUST/PROMISING/FRAGILE/REJECTED/INSUFFICIENT).

## Ключевые гарантии метода

* **Сертификация входов**: движок V6.2 (`engine/sim.py`) побитово
  воспроизводит сделки нетронутого `v61_engine` (тест
  `test_certification_vs_v61_engine`, 0 расхождений по 12 полям).
* **Режим A (независимые виртуальные позиции)**: поток сигналов
  замораживается ОДИН раз на семейство и не зависит ни от выхода, ни от
  стопа — все варианты сравниваются на строго одинаковых входах.
* **Режим B (последовательная торговля)**: одна позиция, сигналы при
  открытой позиции пропускаются, cooldown после выхода, закрытие 22:59 МСК.
  Результаты режимов нигде не смешиваются.
* Издержки ровно один раз на сторону: комиссия 0.05% + слипп 0.02%.
* Стоп LONG никогда не снижается; новый стоп не применяется ретроспективно;
  гэп исполняется по цене батча, не по уровню стопа.
* MFE/MAE — только по ценам после фактического входа.

## Матрица исследования

3 входа × 3 первоначальных стопа (BST / BST_ATR / FIX08) × 7 сопровождений
(X0 контроль / C1 / C2 классические трейлинги / A1 / A2 / A3 ATR-трейлинги /
S1 структурный) в двух режимах. Дополнительно: walk-forward (25 кандидатов
на (вход × стоп), выбор на val), стресс издержек ×0.5/×1.5/×2.0,
OAT-чувствительность, концентрация прибыли, режимы рынка, MFE/MAE-бакеты,
пост-выходные движения, сильные импульсы (MFE ≥ 1/2/3/4%).

## Структура

```
vkco_robust_research_v6_2/
├── README.md, CHANGELOG.md
├── cfg/research_config.json, cfg/exit_variants.json
├── engine/  data_io.py (npz-кэш), sim.py (сертифицированный движок),
│            exit_manager.py, studies.py (режимы A/B),
│            stages_core.py, stages_analytics.py, stages_robust.py,
│            stages_audit.py, stages_charts.py, stages_report.py,
│            v61_completion/ (исправленные exit_research/perm_sensitivity),
│            convert_npz.py, cert_smoke.py
├── tests/test_v62.py (31 тест: 28 сценариев ТЗ §24 + сертификация + спец.)
├── results/ signals/ modeA/ modeB/ mfe_mae/ walk_forward/ cost_stress/
│            sensitivity/ concentration/ regimes/ audit/
├── charts/ (10 типов сравнения + ≥20 детальных графиков сделок)
├── reports/final_report_v62.md
├── manifests/manifest_v62.csv (SHA-256)
└── run_research_v62.py (единая команда, стадии)
```

## Запуск

```bash
python3 -m pytest vkco_robust_research_v6_2/tests/test_v62.py -q
python3 vkco_robust_research_v6_2/run_research_v62.py all      # все стадии с нуля
python3 vkco_robust_research_v6_2/engine/run_remaining.py --budget 540
#   — устойчивое к прерываниям продолжение: юниты-чанки с атомарной
#     записью (engine/chunks/), журнал engine/checkpoints.jsonl,
#     выполненные юниты автоматически пропускаются при перезапуске
```

Стадии run_research_v62.py: audit / freeze / modeA / modeB / mfe / wf /
cost / sens / conc / regime / charts / v61 / report / all. Стадии
run_remaining.py (в порядке очереди): perm → wf → exitresearch (V6.1
completion: freeze/stop/trail/seq/moves) → fastcsv (analytics/audit/conc/
regime) → cost → sens → charts → verify → reports.

## Сертификации (записи в engine/certification_records/)

* `cert_v61_parity_F1F4F5.txt` — движок V6.2 против нетронутого
  `v61_engine`: 0 расхождений по 12 полям (3 дня × 3 семейства).
* `cert_v61_parity_F2F3F8.txt` — то же для F2/F3/F8_v3 (3 дня): 0 расхождений.
* `cert_fast_replay.txt` — быстрый numpy-реплей V6.1-completion против
  оригинального `_replay_day` (6 входов × 4 варианта): 0 расхождений.
* `perm_equivalence.txt` — перестановочная механика (DayView) против
  тиковой реализации (base и rand7, побитово): IDENTICAL.
* `pytest_31tests.txt` — 31 тест пройден.

## Важные примечания к данным

1. Коммит `1b6ca8a` удалил из репо 54 тиковых и 84 свечных файла (ради
   размера). Полный протокольный датасет (81 день) восстановлен из
   git-истории (`git restore --source=1b6ca8a^ -- data/...`). Код V6.1 не
   изменён.
2. `vkco_robust_research_v6/cfg/grid.json` в репо отсутствовал (каталога
   V6 нет вовсе) — реконструирован и верифицирован побитово по
   сохранённым сделкам V6.1 (6 используемых конфигов, 0 расхождений).
3. Рабочая среда дважды аварийно прерывалась; все вычисления
   продолжения разбиты на чанки с сохранением на диск после каждого
   юнита (механизм `engine/run_remaining.py`), потери при обрыве ≤ 1
   юнита (~30–180 с).

Только историческое моделирование. Никаких реальных заявок, токенов и
персональных данных в поставке нет.

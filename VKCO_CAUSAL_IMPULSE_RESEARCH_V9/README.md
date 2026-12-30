# VKCO V9 — CAUSAL IMPULSE & ENTRY FORENSIC RESEARCH

Дата: 2026-12-30. Репозиторий: cristal-hub/idea_2. База: поставка 3
(vkco_final_two_year_delivery_2026-12-30), коммит 260cbce (поставка 2 = 841b657).

## Статус выполнения (честно)

* Выполнено: preflight, baseline-воспроизведение (байт-в-байт на W),
  тесты причинности (48/48), каталог импульсов (491 день), покрытие C1..C7,
  причины пропусков, задержки входа, форензика входов/выходов, признаки,
  режимы/часы/последовательности, плечи раннего входа M1..M5, варианты
  сопровождения на фиксированных входах, walk-forward, устойчивость,
  декомпозиция, топ-листы, ручные примеры, реестр гипотез.
* НЕ выполнено (недоступно в текущей среде): тиковый пересчёт сегмента R
  (410 дней). Файлы тиков R существовали только в исчезнувшем workspace
  `idea_2_main`; в git и на GitHub их нет (проверено по всей истории);
  сеть песочницы закрыта (MOEX/T-Bank недоступны). Свечи R восстановлены
  полностью, для R выполнены свечные диагностики с пометкой
  `resolution=candle`. Путь восстановления тиков — в LIMITATIONS.md.

## Структура

- отчёты: EXECUTIVE_SUMMARY, FINAL_REPORT, BASELINE_AUDIT, CAUSALITY_AUDIT,
  IMPULSE_RESEARCH, ENTRY_FORENSICS, EXIT_FORENSICS, REGIME_ANALYSIS,
  HYPOTHESIS_REGISTRY, LIMITATIONS
- csv/ — все таблицы; charts/ — 20 графиков; cases/ — 26 кейсов;
  verification/ — preflight, сверки, тесты причинности, внешние эталонные CSV;
  checkpoints/ — возобновляемые чанки; scripts/ — s01..s15 + v9_common/v9_journal;
  configs/v9_config.json — заранее зафиксированные параметры исследования.

Запуск: см. LAUNCH_POWERSHELL.md (Windows, Python 3.11, без Git).

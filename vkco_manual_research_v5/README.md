# VKCO MANUAL ENTRY RECONSTRUCTION & TRAILING RESEARCH — V5

Дата: 2026-12-27. Репозиторий: `cristal-hub/idea_2` (ветка main, каталог
`vkco_manual_research_v5/`). Только историческое виртуальное моделирование
по тикам Т-Банка; реальные торговые операции не выполнялись и не
предусмотрены. V3, предыдущие исследования и исходные данные не изменялись.

## Главный результат

1. **Причина расхождения робота и трейдера найдена и доказана**: V3 строил
   свечи не так, как терминал — отбрасывал минуты с многопрайсовыми
   батчами одинакового timestamp (≈3000/день, именно в импульсные минуты)
   и сбрасывал индикаторы каждое утро с прогревом 150 минут. После
   восстановления терминальной семантики (движок V5, паритет с панелями
   скриншотов ~0.07 п.ц.) BST переключается в UP в ту же минуту, что и
   ручной вход, в 8 из 10 эпизодов.
2. Гипотеза «вход выше середины свечи BST» подтверждена качественно
   (7/10 ручных входов выше середины), но механическая стратегия с этими
   правилами при фиксированных выходах V3 убыточна на независимой истории
   (variant A: dev −52.1 п.ц., PF 0.35; OOS PF 0.16).
3. Трейлинг: широкий трейл (T1 0.4–0.8 пп, T3 ATR1.5–2) лучше удерживает
   сильные движения (захват MFE 43–46% против 34% у V3) и снижает убыток
   OOS (−46 → −27..−34 п.ц.), но не делает стратегию прибыльной; эффект
   неустойчив между выборками.

Итоговый отчёт: `reports/final_report.md`.

## Структура

```
vkco_manual_research_v5/
├── README.md                       этот файл
├── config.json                     параметры исследования
├── engine/                         исследовательский движок V5
│   ├── core.py                     тики/свечи/SuperTrend/MACD (terminal parity)
│   ├── v5_engine.py                дневной движок: входы A-F + выходы V3 (SL/BE/TS)
│   ├── stage0_data_audit.py        этап 0: аудит данных
│   ├── stage1_parity.py            этап 1: паритет индикаторов со скриншотами
│   ├── stage2_reconstruct.py       этап 2: реконструкция M1-M10 (+snapshots)
│   ├── stage2b_diagnostics.py      этап 2: manual_10_diagnostics.md
│   ├── stage3_matching.py          этап 3: строгое сопоставление входов
│   ├── stage45_backtest.py         этапы 4-5: A-F на dev/val/OOS
│   ├── trailing_research.py        трейлинг EXP1 (10 ручных входов)
│   ├── trailing_exp2.py            трейлинг EXP2 (последовательный робот)
│   ├── summary_stats.py            сводные таблицы
│   └── charts_gen.py               графики
├── tests/                          29 автотестов (pytest)
├── reports/                        обязательные артефакты (CSV + MD)
├── charts/                         12 графиков (M1-M10, трейлинг, equity)
├── logs/                           журналы прогонов
├── manual_audit/                   рабочие файлы реконструкции
└── trailing_research/              артефакты исследования трейлинга
```

## Обязательные артефакты (ТЗ §15)

* `reports/data_integrity_audit.csv`, `reports/data_discrepancies.md`
* `reports/indicator_parity_report.md`, `reports/indicator_parity_checks.csv`
* `reports/manual_10_reconstruction.csv`, `reports/manual_10_event_timeline.csv`,
  `reports/manual_10_diagnostics.md`
* `reports/entry_matching_results.csv`, `reports/entry_mismatch_reasons.csv`
* `reports/strategy_ranking.csv`, `reports/all_trades.csv`,
  `reports/daily_results.csv`, `reports/oos_results.csv`,
  `reports/period_split.json`
* `trailing_research/trailing_comparison.csv`,
  `trailing_research/trailing_trade_details.csv`,
  `trailing_research/impulse_retention_analysis.csv`,
  `trailing_research/trailing_exp2_comparison.csv`,
  `trailing_research/trailing_exp2_trades.csv`
* `reports/validation_report.md`, `reports/final_report.md`

## Воспроизведение (инструкция)

Из корня репозитория `idea_2` (Python 3.12, зависимости: только stdlib +
matplotlib/pandas для графиков; pytest для тестов):

```bash
# 0. Тесты (29 passed)
python3 -m pytest vkco_manual_research_v5/tests/ -q

# 1. Этап 0: аудит данных (~2 мин)
python3 vkco_manual_research_v5/engine/stage0_data_audit.py

# 2. Этап 1: паритет индикаторов (~4 мин)
python3 vkco_manual_research_v5/engine/stage1_parity.py

# 3. Этап 2: реконструкция 10 входов (~8 мин)
python3 vkco_manual_research_v5/engine/stage2_reconstruct.py
python3 vkco_manual_research_v5/engine/stage2b_diagnostics.py

# 4. Этап 3: строгое сопоставление (~8 мин)
python3 vkco_manual_research_v5/engine/stage3_matching.py

# 5. Этапы 4-5: полный прогон A-F на 81 дне (~9 мин)
python3 vkco_manual_research_v5/engine/stage45_backtest.py

# 6. Трейлинг: EXP1 (10 входов, ~2 мин), EXP2 (последовательный, ~15 мин)
python3 vkco_manual_research_v5/engine/trailing_research.py
python3 vkco_manual_research_v5/engine/trailing_exp2.py

# 7. Сводки и графики
python3 vkco_manual_research_v5/engine/summary_stats.py
python3 vkco_manual_research_v5/engine/charts_gen.py
```

Все скрипты детерминированы (проверено тестами воспроизводимости),
пишут только в `vkco_manual_research_v5/` и не трогают V3 и данные.

## Данные

Тики: `data/ticks_tbank/VKCO_ticks_YYYY-MM-DD.csv` (EXCHANGE-сделки, UTC,
суффикс Z; МСК = UTC+3). Свечи: `data/candles/VKCO_1m_YYYY-MM-DD.csv`
(для прогрева индикаторов предыдущими днями — как в терминале).
Период: 2026-08-24..2026-12-25; 89 дней с тиками; 81 полная сессия без
8 диагностических дней ручной разметки; сплит 49/16/16.

## Параметры (config.json)

* MST SuperTrend 20/4, BST SuperTrend 10/3, MACD 12/26/9.
* Входы: A (MST UP + MACD bull + свежий BST flip + цена выше середины
  провизионной свечи), B/C/D/E (варианты середины/запаса), F (без
  свежести BST).
* Выходы V3: SL = линия BST на входе; BE +0.50% → +0.14%; TS активация
  +0.50%, шаг 1.00%, отступ 0.40% (ступенчатый храповик); SESSION_END 22:59 МСК.
* Расходы: комиссия 0.05% и проскальзывание 0.02% на сторону.
* Трейлинг: T0 (V3), T1 (непрерывный 0.4–1.5 пп), T2 (расширяющийся),
  T3 (ATR 1–3), T4 (структурный по 5 завершённым барам), T5 (гибрид);
  стоп никогда не снижается; исполнение по тику (без гарантии цены стопа).

## Ограничения

* Точная реализация индикаторов терминала неизвестна; паритет доказан по
  видимым значениям панелей 9 скриншотов (26 точек, ~0.07 п.ц.).
* Исполнение реконструируется по ленте сделок; проскальзывание константно.
* Порядок сделок внутри одной секунды не гарантируется; решение принято по
  последней цене батча.
* 10 ручных сделок использованы для формирования гипотезы и не являются
  независимой OOS-проверкой.

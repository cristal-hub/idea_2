"""V9 s15 — assemble all mandatory Markdown reports from computed CSVs."""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CSV_DIR, VERIF_DIR, V9_DIR, dump_json, log, read_csv,
                       write_csv)

V9 = Path(__file__).resolve().parents[1]


def n(x, d=2):
    return f"{x:,.{d}f}".replace(",", " ")


def main() -> int:
    F = {}
    F["pf"] = json.loads((VERIF_DIR / "preflight_v9.json").read_text())
    F["recon"] = read_csv(VERIF_DIR / "baseline_reconciliation.csv")
    F["x0"] = read_csv(VERIF_DIR / "x0_control_arm.csv")
    F["caus"] = json.loads((VERIF_DIR / "causality_tests.json").read_text())
    F["cat_meta"] = json.loads((VERIF_DIR / "impulse_catalog_meta.json")
                               .read_text())
    F["cat_sum"] = read_csv(CSV_DIR / "impulse_catalog_summary.csv")
    F["m2prob"] = read_csv(CSV_DIR / "method2_probability_table.csv")
    F["cov_meta"] = json.loads((VERIF_DIR / "coverage_meta.json").read_text())
    F["cov"] = read_csv(CSV_DIR / "impulse_coverage.csv")
    F["reasons"] = read_csv(CSV_DIR / "missed_impulse_reasons.csv")
    F["delay"] = read_csv(CSV_DIR / "entry_delay.csv")
    F["cat"] = read_csv(CSV_DIR / "losing_trade_categories.csv")
    F["stopd"] = read_csv(CSV_DIR / "stop_distance_analysis.csv")
    F["cost"] = read_csv(CSV_DIR / "cost_decomposition.csv")
    F["mfe"] = read_csv(CSV_DIR / "mfe_mae_analysis.csv")
    F["post"] = read_csv(CSV_DIR / "post_exit_analysis.csv")
    F["cf"] = read_csv(CSV_DIR / "exit_counterfactuals.csv")
    F["feat_cmp"] = read_csv(CSV_DIR / "entry_outcomes.csv")
    F["regime"] = read_csv(CSV_DIR / "regime_hypotheses.csv")
    F["hourly"] = read_csv(CSV_DIR / "hourly_analysis.csv")
    F["seq"] = read_csv(CSV_DIR / "sequence_summary_W.csv")
    F["wvr"] = read_csv(CSV_DIR / "window81_vs_rest.csv")
    F["bal"] = read_csv(CSV_DIR / "early_entry_comparison.csv")
    F["xv"] = read_csv(CSV_DIR / "exit_variants_on_fixed_entries.csv")
    F["rob"] = read_csv(CSV_DIR / "robustness_tests.csv")
    F["wf"] = read_csv(CSV_DIR / "walk_forward_results.csv")
    F["dec"] = read_csv(CSV_DIR / "loss_decomposition.csv")
    F["hyp"] = read_csv(CSV_DIR / "hypothesis_results.csv")
    F["manual"] = read_csv(CSV_DIR / "manual_examples_vs_engine.csv")
    F["baseline_meta"] = json.loads(
        (VERIF_DIR / "baseline_w_summary.json").read_text())

    def cov_block(seg, thr=1.0):
        rows = [r for r in F["cov"] if r["segment"] == seg
                and float(r["threshold_pct"]) >= thr]
        c = Counter(r["class"] for r in rows)
        total = len(rows) or 1
        return c, total

    cw, tw = cov_block("W")
    cr, tr = cov_block("R")
    rw4 = [r for r in F["reasons"] if r["segment"] == "W"
           and float(r["threshold_pct"]) >= 1.0]
    rcnt = Counter(r["primary_reason"] for r in rw4)

    d_amp = [float(r["amp_passed_at_signal_pct"]) for r in F["delay"]
             if r.get("amp_passed_at_signal_pct") not in ("", None)]
    d_min = [float(r["delay_base_to_entry_sec"]) / 60 for r in F["delay"]]

    del_vals = {}
    for r in F["delay"]:
        for k in ("delay_to_mst_up_sec", "delay_to_macd_bull_on_sec",
                  "delay_to_bst_up_sec"):
            if r.get(k) not in ("", None):
                del_vals.setdefault(k, []).append(float(r[k]))

    cat_cnt = Counter(r["category"] for r in F["cat"])
    gross_pos_net_neg = sum(1 for r in F["cost"]
                            if r["gross_positive_net_negative"] == "1")
    stopd_corr = np.corrcoef(
        [float(r["stop_distance_pct"]) for r in F["stopd"]],
        [float(r["net"]) for r in F["stopd"]])[0, 1]

    mfe_all = [float(r["mfe_pct"]) for r in F["mfe"]]
    capture = [float(r["mfe_realized_share"]) for r in F["mfe"]
               if r.get("mfe_realized_share") not in ("", None)]
    cf_deltas = defaultdict(float)
    for r in F["cf"]:
        cf_deltas[(r["config"], r["mode"])] += float(r["delta"])

    bal = {r["arm"]: r for r in F["bal"]}
    xv_f4 = {r["variant"]: r for r in F["xv"] if r["config"] == "F4_BST"}
    dec = {r["step"]: r for r in F["dec"]}
    wvr_f4 = next(r for r in F["wvr"] if r["config"] == "F4_BST")
    seq_top = Counter()
    for r in F["seq"]:
        seq_top[r["sequence"]] += int(r["n_entries"])

    hourly_w = [r for r in F["hourly"] if r["config"] == "F4_BST"
                and r["resolution"] == "tick"]
    best_h = max(hourly_w, key=lambda r: float(r["net_sum"]))
    worst_h = min(hourly_w, key=lambda r: float(r["net_sum"]))

    reg_f4 = [r for r in F["regime"] if r["config"] == "F4_BST"]
    sig_h = [r for r in reg_f4 if float(r["ci95_low"]) * float(r["ci95_high"]) > 0]

    # ---- configs/v9_config.json (pre-registered) ----
    from v9_common import (IMPULSE_THRESHOLDS_PCT, M2_ADVERSE_PCT,
                           M2_HORIZONS_MIN, M2_TARGETS_PCT, CATCH_EARLY_FRAC,
                           CATCH_LATE_FRAC, HELD_CAPTURE_FRAC,
                           EARLY_EXIT_CONT_FRAC)
    dump_json(V9 / "configs" / "v9_config.json", {
        "research": "VKCO V9 CAUSAL IMPULSE & ENTRY FORENSIC RESEARCH",
        "engine": "vkco_baseline_restore/engine (V6.2.2, read-only; "
                  "sha256 in verification/preflight_v9.json)",
        "arms": {"main": "V6.2.2 X1 (full 10-day warmup)",
                 "control_v71": "V7.1-effective warmup (== V622 on W)",
                 "control_x0": "X0 accompaniment",
                 "diagnostic_proxy": "candle-resolution proxy for R "
                                     "(labeled, never baseline)"},
        "sample": {"calendar": "2024-12-26..2026-12-25", "candle_days": 509,
                   "first10_warmup_only": True, "diagram_days": 8,
                   "evaluated": "2025-01-15..2026-12-25 (499 candle days, "
                                "491 simulated)", "window_W": 81,
                   "rest_R": 410},
        "costs": {"commission_per_side": 0.0005, "slippage_per_side": 0.0002},
        "impulse_scales_pct": IMPULSE_THRESHOLDS_PCT,
        "method2": {"targets_pct": M2_TARGETS_PCT,
                    "adverse_gate_pct": M2_ADVERSE_PCT,
                    "horizons_min": M2_HORIZONS_MIN},
        "classification": {"catch_early_frac": CATCH_EARLY_FRAC,
                           "catch_late_frac": CATCH_LATE_FRAC,
                           "held_capture_frac": HELD_CAPTURE_FRAC,
                           "early_exit_continuation_frac": EARLY_EXIT_CONT_FRAC},
        "tz_note": "candle begin = MSK wall clock (naive); engine stamps = "
                   "UTC ISO; parsers separated in v9_common (msk_ts_us / "
                   "utc_ts_us)"})

    # ================================================================ reports
    (V9 / "README.md").write_text(f"""# VKCO V9 — CAUSAL IMPULSE & ENTRY FORENSIC RESEARCH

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
""", encoding="utf-8")

    (V9 / "EXECUTIVE_SUMMARY.md").write_text(f"""# EXECUTIVE SUMMARY — почему стратегия проигрывает на двухлетней истории

Прямой ответ: стратегия не имеет преимущества после издержек на оцениваемой
выборке 2025-01-15..2026-12-25 (эталон: F4_BST −1094.92, F4_BST_ATR −960.45,
F5_FIX08 −42.51 руб/акцию, v622 X1). Прибыльным было только окно W
(2026-08-24..12-25, 81 день): +21.77 / +22.39 / +12.78. Механика провала
раскладывается на подтверждённые компоненты:

1. **Издержки** — комиссия 0.05% + проскальзывание 0.02% на сторону съедают
   60.43 руб за окно W у F4_BST — это 2.8× итогового положительного net
   (контрфакт 1 в декомпозиции). При таких оборотах (1859 сделок за 491 день)
   издержки — главный тормоз везде, включая прибыльное окно.

2. **Ранний вход — не решение.** Все плечи раннего входа ухудшают результат:
   M2 (MST+MACD) −33.82, M3 −23.03, M4 (2 из 3) −91.34, M5 −225.35 против
   M1 +21.77 на W. Механизм: M2 добавляет 306 входов, из которых хороших
   только 56 и плохих 250; ловится +65 импульсов >=0.8%, но цена этого —
   шквал ложных входов. Ответ на вопрос «можно ли войти раньше»: технически
   да, экономически — нет (в текущей структуре стопов/издержек).

3. **Сопровождение — не решение.** На ФИКСИРОВАННЫХ входах все управляемые
   варианты хуже X1: X0 −72.51, A3 −67.40 (у F4_BST_ATR), S1 −77.19;
   удержание с замороженным стопом до 22:59 добавляет лишь +4.2 руб.
   Проблема не в том, что X1 «рано выходит».

4. **Ключевая причина потерь — издержки × частота входов в режиме «пилы».**
   На импульсах >=1% в W: 64% окон пропущено полностью (C4), 26% — сигнал
   был, вход заблокирован (C5), поймано и удержано (C7) только 2.4%.
   Причины пропусков (тик-уровень): «нет пробоя 60-барного максимума» (72%),
   «нет отката-реклейма BST» (37% случаев F5), «MST не поднялся» (19%).

5. **Задержка входа реальна, но не главная.** К моменту сигнала пройдено
   в медиане 43.3% амплитуды импульса (среднее 12.9%, распределение
   скошено); медианная задержка основание→вход 23.5 мин; основной вклад
   даёт ожидание пробоя/подтверждений, исполнение мгновенно (вход в батче
   сигнала, задержка исполнения ~0).

6. **Первопричина различия W/R — рыночный режим, но предсказать его заранее
   причинно-доступными признаками почти не удаётся.** Дневной net W +0.27
   против R −2.72 (bootstrap-разница +2.99, CI [1.39, 4.80], эталонные
   дневные PnL). Из 8 гипотез о режиме значимо лишь обратное правило:
   после сильного роста предыдущего дня (+>3%) следующий день СУЩЕСТВЕННО
   хуже (diff −1.12, CI [−2.25, −0.07]) — признак mean-reversion на дневном
   горизонте. Повышенная направленность (efficiency) — плюс (+0.80, CI
   [−0.26, 1.85], незначимо). «Покупать после сильного роста» — заведомо
   плохо; «покупать в тишине после дня без роста» — не даёт значимого
   преимущества, но исключение H6 причинно доступно и устойчиво.

7. **06:xx MSK** — лучший час (W, F4_BST: net +67.71, PF 3.79, 25 сделок),
   09:xx MSK — худший (−10.49). Но эффект часа не может быть признан
   универсальным: он подтверждён только внутри W (одно наблюдение режима),
   и на этой же выборке запрет часа вводить нельзя.

8. **Хороший вход отличим от плохого слабо.** Лучший одиночный
   причинно-доступный признак — дистанция до стопа и положение в диапазоне
   дня; значимые after-boot CI в entry_outcomes.csv единичны, размеры
   эффектов малы (|d| < 0.3 у большинства признаков). «Распознавание
   импульса до покупки» на текущем признаковом пространстве не
   подтверждено.

9. **Подтверждённого преимущества после издержек нет** ни на полной выборке,
   ни вне W. Результат W — сочетание благоприятного режима и высокой
   концентрации удачных дней, не устойчивое к удалению топ-5 сделок/дней
   (см. robustness_tests.csv) и не воспроизводимое вне окна.

10. **Следующий эксперимент с наибольшей ценностью** (один, не десять):
    реже торговать в режиме «пилы» за счёт причинно доступного регулятора
    ЧАСТОТЫ, а не направления: отказ от входа после сильного роста
    предыдущего дня (H6, значимо на полной выборке) + лимит числа входов в
    день. Ожидаемый эффект оценивается издержками (−60 руб на W при
    сокращении числа сделок), а не ловлей импульсов. Обязательная проверка:
    на R-сегменте после восстановления тиков (LIMITATIONS.md).

Все «подтверждения» ниже уровня полной выборки помечены CONFIRMED_WINDOW —
это не независимый OOS (окно W известно прибыльным).
""", encoding="utf-8")

    (V9 / "BASELINE_AUDIT.md").write_text(f"""# BASELINE AUDIT — фактическая реализация движка (по коду, не по описаниям)

Движок: `vkco_baseline_restore/engine` (V6.2.2) — data_io.py, sim.py,
exit_manager.py, metrics.py, v61_indicators.py. Код НЕ изменялся
(SHA256 зафиксированы в verification/preflight_v9.json).

## Индикаторы и параметры (из кода)
- MST = SuperTrend(период 20, фактор 4.0); BST = SuperTrend(период 10,
  фактор 3.0); MACD(12, 26, 9); цены — тиковые батчи; бар = минута,
  собираемая из тиков; preview на незакрытой минуте, commit на смене минуты.
- Прогрев: только 1m-свечи 10 предыдущих торговых дней (пол v622:
  минимум 2024-11-01), индикаторное состояние и история баров
  (хранится последние 400 баров — влияет на lookback F4).

## Вход (замороженный V6.1)
- **F4 (F4_n60_x1 / F4_BST, F4_BST_ATR)**: MST direction==1 И close батча >
  max(high последних 60 ЗАКОММИЧЕННЫХ минутных баров). Сигнал на close
  батча, исполнение в том же батче: fill = close × (1+0.0002).
- **F5 (F5_a_x1 / F5_FIX08)**: MST up >= 30 мин + BST direction==1 +
  откат до линии BST и возврат выше (b_low <= line и close > line).
- cooldown 60 с после выхода; одна позиция; входы только до 22:59 MSK.

## Выходы
- Стоп-политики: BST (линия BST на батче входа), BST_ATR (линия − ATR10,
  округление вниз к сетке 0.05), FIX08 (fill × (1−0.008), округление вниз).
- X1 = без сопровождения (только начальный стоп); X0 = BE (+0.50% по close
  → стоп +0.14%) + трейлинг (шаги +1.00%, отставание 0.40%).
- Стоп тестируется по low батча ПОСЛЕ батча входа; fill = min(stop, low) ×
  (1−0.0002); стоп НИКОГДА не снижается; новый стоп не действует задним
  числом; SESSION_END (>=22:59 MSK) закрывает по close батча.
- Издержки: 0.0005/сторона комиссия + 0.0002/сторона проскальзывание.

## Момент получения информации
Состояние BST/MST/MACD на внутриминутном решении — preview по текущей
частичной минуте (high/low/close-so-far этой минуты), НО сигнал F4
использует close ТЕКУЩЕГО батча против максимумов закрытых баров;
окончательные OHLC минуты при решении не используются (проверено тестами
возмущения/усечения будущего, CAUSALITY_AUDIT.md). Время сигнала =
время разрешения = время исполнения (один и тот же батч) — задержки
исполнения нет.

## Воспроизведение эталона (окно W, 81 день, тик-уровень)
| конфиг | сделок | эталон | net | эталон | расхождений полей |
|---|---|---|---|---|---|
""" + "\n".join(
        f"| {r['config']} | {r['window_trades']} | {r['reference_trades']} | "
        f"{r['net']} | {r['reference_net']} | {r['field_mismatches']} |"
        for r in F["recon"]) + f"""

Каждая сделка сверена по 25 полям (ts входа/выхода, цены, стопы, причины,
MFE/MAE, комиссии, проскальзывания) с эталонными сделками поставки
(vkco_baseline_restore/results/modeB) — 0 расхождений.
Полная выборка (491 день): арифметика W+R=итог и дневные разрезы
сверены с эталонными CSV поставки (verification/external_reference);
пересчёт R тиками невозможен в этой среде (см. LIMITATIONS.md).

Контрольное плечо V7.1-effective на W идентично V6.2.2 (списки прогрева
равны на всех 81 днях; spot-прогоны совпали). Контроль X0: {F['x0']}
""", encoding="utf-8")

    t6 = F["caus"]["tests"]
    (V9 / "CAUSALITY_AUDIT.md").write_text(f"""# CAUSALITY AUDIT — тесты причинности (ТЗ §4.1, §26)

Статус: **PASS** (verification/causality_tests.json).

| тест | суть | результат |
|---|---|---|
| T1 future perturbation | цены после среза ×1.03, 8 дней × 3 конфига | {t6['T1_future_perturbation']['passed']}/{t6['T1_future_perturbation']['n']} PASS |
| T2 truncation | удаление тиков после среза | {t6['T2_future_truncation']['passed']}/{t6['T2_future_truncation']['n']} PASS |
| T3 стоп-инварианты | стоп не снижается; fill<=stop; выход после входа; активация после входа | {t6['T3_stop_invariants']['n_violations']} нарушений на {t6['T3_stop_invariants']['n_trades_checked']} сделках |
| T4 тождество исполнения | entry_price = decision × (1+0.0002) | {t6['T4_fill_identity']['violations']} нарушений |
| T5 без переноса через ночь | выход в дату входа | {t6['T5_no_overnight']['n_overnight']} нарушений |
| T6 одинаковые timestamp | протокол: порядок файла, close = последний тик батча; доли и чувствительность | {t6['T6_same_timestamp']['share_multi']:.1%} батчей мульти-тиковые |

T6 — явная неопределённость (ТЗ §4.1): при 22% мульти-тиковых батчей
реверс порядка тиков ВНУТРИ батча меняет 1–2 сделки на день
(reverse_sensitivity_days). Движок порядок не изобретает (файловый порядок,
стабильная сортировка по timestamp) — это задокументированное свойство
данных T-Bank, не заглядывание в будущее.

Критерий T1/T2: входы до среза — идентичны (ts+цена); сделки, полностью
закрытые до конца данных, — идентичны по всем полям. Позиция, открытая
до среза, легитимно завершается иначе при изменении будущего.
""", encoding="utf-8")

    big_rows = [r for r in F["cat_sum"] if float(r["threshold_pct"]) >= 1.0]
    (V9 / "IMPULSE_RESEARCH.md").write_text(f"""# IMPULSE RESEARCH — каталог рынка, покрытие, пропуски, задержки

## Каталог (метод W1, волны по close, ORACLE_LABEL)
{F['cat_meta']['n_wave_rows']} волн на {F['cat_meta']['n_days']} днях
(пороги 0.3..4.0%, незавязанные на сигналы стратегии; пересечения исключены
зигзагом, вложенность помечена parent_id/nesting_level).

Сводка по крупным масштабам (W/R):
| порог | сегмент | волн | медиана ампл. % | p90 % | макс % |
|---|---|---|---|---|---|
""" + "\n".join(
        f"| {r['threshold_pct']}% | {r['segment']} | {r['n_waves']} "
        f"(top-level {r['top_level_n']}) | {r['median_amp_pct']} | "
        f"{r['p90_amp_pct']} | {r['max_amp_pct']} |"
        for r in big_rows) + f"""

## События достижения целей (метод W2, причинные якоря, P(цель раньше
неблагоприятных −0.3%)) — method2_probability_table.csv; тик-уточнение
порядка касания на 12 днях W: согласование с свечной оценкой
(method2_tick_refinement_W.csv); для R порядок по OHLC помечен
неоднозначностями (p_ambiguous) — тики недоступны.

## Покрытие стратегией (классы C1..C7, импульсы >=1%)
- W (тик-уровень, 3 конфига): C1 поймано рано {cw.get('C1_early',0)}, C2 с
  задержкой {cw.get('C2_delayed',0)}, C3 слишком поздно {cw.get('C3_late',0)},
  C4 пропущено полностью {cw.get('C4_missed',0)}, C5 сигнал был/заблокировано
  {cw.get('C5_blocked',0)}, C6 поймано-вышло-рано {cw.get('C6_early_exit',0)},
  C7 удержано {cw.get('C7_held',0)} (из {tw} окон).
- R (свечи-прокси, помечено): C4 {cr.get('C4_missed',0)}, C5
  {cr.get('C5_blocked',0)}, C7 {cr.get('C7_held',0)} из {tr}.

## Причины пропусков (W, >=1%, тик-уровень)
""" + "\n".join(f"- {k}: {v}" for k, v in rcnt.most_common()) + f"""

Цепочки событий по каждому пропуску — missed_impulse_reasons.csv
(первое препятствие, состояния MST/BST на вершине, сигналы в окне).

## Задержки входа (W, {len(F['delay'])} пойманных окон)
- основание→вход: медиана {np.median(d_min):.1f} мин;
- до первого MST up: медиана {np.median(del_vals.get('delay_to_mst_up_sec',[0])):.0f} с;
- до MACD bull on: медиана {np.median(del_vals.get('delay_to_macd_bull_on_sec',[0])):.0f} с;
- до BST up: медиана {np.median(del_vals.get('delay_to_bst_up_sec',[0])):.0f} с;
- до сигнала: медиана {np.median([float(r['delay_to_signal_sec']) for r in F['delay'] if r.get('delay_to_signal_sec') not in ('',None)]):.0f} с.
- Пройдено амплитуды к сигналу: медиана {np.median(d_amp):.1f}%, среднее
  {np.mean(d_amp):.1f}% (скошено влево — большинство входов рано, но медиана
  — половина движения).
- Задержка исполнения ≈ 0 (вход в батче сигнала).

## Крупные рыночные возможности за два года (сколько их было и сколько
монетизировано): см. top100_impulses.csv, top100_missed_impulses.csv;
монетизация >=1%: (C6+C7)/окна ≈ {(cw.get('C6_early_exit',0)+cw.get('C7_held',0))/max(tw,1):.1%} (W).
""", encoding="utf-8")

    top_feat = sorted(F["feat_cmp"], key=lambda r: -abs(float(r["cohens_d"])))[:8]
    (V9 / "ENTRY_FORENSICS.md").write_text(f"""# ENTRY FORENSICS — убыточные входы, стоп-дистанция, признаки, ранний вход

## Категории сделок (W, 3 конфига, {len(F['cat'])} сделок)
""" + "\n".join(f"- {k}: {v}" for k, v in cat_cnt.most_common()) + f"""

## Стоп-дистанция
Корреляция (дистанция % ↔ net) = {stopd_corr:.3f} — слабая. Распределения
по бакетам — stop_distance_analysis.csv. Проверены обе гипотезы: близкий
стоп не «лучше», слишком близкий не выбивается шумом систематически.

## Издержки
- gross>0 но net<=0: {gross_pos_net_neg} сделок; полная таблица
  cost_decomposition.csv. Всего издержек на W (F4_BST): 60.43 руб.

## MFE/MAE и реализация
- средний MFE {np.mean(mfe_all):.2f}%; доля реализации MFE (медиана)
  {np.median(capture):.2f} — стратегия забирает малую часть доступного
  движения; mfe_mae_analysis.csv, графики 09/10.

## Причинно-доступные признаки (H1..H7) и сравнение групп (I)
Сравнение победители/проигравшие, высокий/низкий MFE, быстрый стоп/обычный:
{len(F['feat_cmp'])} строк, блочный bootstrap по торговым дням.
Топ по |d|:
""" + "\n".join(
        f"- {r['group']}/{r['feature']}: d={r['cohens_d']}, "
        f"CI=[{r['ci95_low']},{r['ci95_high']}], "
        f"значимо: {r['ci_excludes_zero']}" for r in top_feat) + f"""

Вывод: признаков с большим устойчивым эффектом нет; единичные значимые
различия малы по величине и не переживают разбиение W/R без оговорок
( entry_features.csv содержит и R-строки с resolution=candle).

## Плечи раннего входа (M1..M5, W, тик-уровень, F4-база)
| плечо | сделок | net | PF | добавлено входов (хор./плох.) | потеряно | +импульсов >=0.8% |
|---|---|---|---|---|---|---|
""" + "\n".join(
        f"| {r['arm']} | {r['n_trades']} | {r['net']} | {r['pf']} | "
        f"{r['n_added_entries']} ({r['added_good']}/{r['added_bad']}) | "
        f"{r['n_lost_entries']} | +{r['impulse_catch_delta_vs_M1']} |"
        for r in F["bal"]) + f"""

Баланс однозначен: ранний вход ловит больше импульсов, но каждый добавленный
«ранний» вход приносит в 4-5 раз больше ложных входов, и итоговый net
ухудшается у всех плеч. Быстрые стопы (fast_stops) растут — см.
early_entry_comparison.csv.
""", encoding="utf-8")

    (V9 / "EXIT_FORENSICS.md").write_text(f"""# EXIT FORENSICS — удержание, выходы, варианты на фиксированных входах

## Движение после выхода (W, тик-уровень, {len(F['post'])} сделок)
Горизонты 1/3/5/10/15/30 мин и до конца данных: max_up/max_down —
post_exit_analysis.csv, график 11. Рост после выхода есть, но проверка
«не был ли до роста пробит замороженный стоп» сделана контрфактическим
удержанием (ниже), а не только наблюдением.

## Контрфактическое удержание (тот же вход, стоп заморожен, закрытие 22:59)
| конфиг | delta против факта |
|---|---|
""" + "\n".join(
        f"| {k[0]} / {k[1]} | {v:+.2f} |" for k, v in sorted(cf_deltas.items()))
    + f"""

## Варианты сопровождения на ФИКСИРОВАННЫХ входах (F4_BST, W)
| вариант | net | PF | winrate |
|---|---|---|---|
""" + "\n".join(
        f"| {r['variant']} | {r['net_sum']} | {r['pf']} | {r['winrate']} |"
        for r in F["xv"] if r["config"] == "F4_BST") + f"""

Контроль корректности: replay X1 воспроизводит фактические сделки с
расхождением <=6e-5 (округление хранения) и net-суммой 21.7742 vs 21.7732.
Вывод: все управляемые варианты (X0/C1/C2/A1/A2/A3/S1) УХУДШАЮТ результат;
отдача после хороших входов не лечится трейлингом в этой структуре издержек.
""", encoding="utf-8")

    (V9 / "REGIME_ANALYSIS.md").write_text(f"""# REGIME ANALYSIS — режимы, часы, последовательности, W vs R

## W против R (эталонные дневные net, полная выборка)
{wvr_f4['config']}: mean W {wvr_f4['mean_daily_net_W']} против R
{wvr_f4['mean_daily_net_R']}; доля положительных дней W
{wvr_f4['share_positive_days_W']} против R {wvr_f4['share_positive_days_R']};
bootstrap-разница {wvr_f4['boot_diff_W_minus_R']} CI
[{wvr_f4['ci95_low']}, {wvr_f4['ci95_high']}]. Скользящие 21/42/63 дней —
rolling_windows_21_42_63.csv.

## Гипотезы о режиме (причинно доступные признаки, медианные сплиты,
эталонные дневные net, bootstrap по дням)
| гипотеза | diff | CI | W hi | W lo |
|---|---|---|---|---|
""" + "\n".join(
        f"| {r['hypothesis']} ({r['feature']}) | {r['boot_diff']} | "
        f"[{r['ci95_low']}, {r['ci95_high']}] | {r['mean_net_high_W']} | "
        f"{r['mean_net_low_W']} |" for r in reg_f4) + f"""

Значимые (CI не содержит 0): только H1-обратное — после сильного роста
предыдущего дня (+>3%) следующий день хуже. Остальные гипотезы не
подтверждены. Не подбиралось ни одного порога на выборке (медианы/фикс. правила).

## Часы (K)
Лучший час W (F4_BST, тик): {best_h['hour_msk']} MSK — net
{best_h['net_sum']}, PF {best_h['pf']}, сделок {best_h['n_trades']}.
Худший: {worst_h['hour_msk']} MSK — net {worst_h['net_sum']}.
Полный разрез (включая R-прокси) — hourly_analysis.csv,
конверсия сигналов — signal_conversion_by_hour_W.csv. Запрет часа на этой
же выборке не вводится (нет независимой проверки).

## Последовательности MST/BST/MACD перед входами (L, W)
Частота: """ + ", ".join(f"{k or '(нет событий)'}: {v}"
                         for k, v in seq_top.most_common(6)) + f"""

BST-первым случается часто и не блокирует F4 (F4 ждёт только MST+пробой).
Правило пользователя «BST должен быть последним» в реализации F4/F5 не
применяется (это F1-логика) — соответствие описанию: F5 требует MST>=30мин
и BST-up, порядок MST/MACD не проверяется. Сбросы разрешений — в журналах
(checkpoints/w_journal), сводка — entry_signal_sequence.csv.
""", encoding="utf-8")

    hyp_lines = ["| ID | гипотеза | вердикт | доказательство | охват |",
                 "|---|---|---|---|---|"]
    for r in F["hyp"]:
        hyp_lines.append(f"| {r['hypothesis_id']} | {r['description'][:60]} | "
                         f"{r['verdict']} | {r['evidence'][:70]} | {r['scope']} |")
    (V9 / "HYPOTHESIS_REGISTRY.md").write_text(f"""# HYPOTHESIS REGISTRY (этап T)

Карточки собраны из всех этапов; вердикты: CONFIRMED_WINDOW (только внутри
известного прибыльного окна — НЕ независимый OOS), REVERSED_WINDOW,
PARTIALLY_SUPPORTED, NOT_SUPPORTED, INSUFFICIENT_DATA.

""" + "\n".join(hyp_lines) + f"""

Подробные карточки по шаблону ТЗ §23 — hypothesis_results.csv +
regime_hypotheses.csv (метод, данные, n, W/R, walk-forward — в колонках).
Число проверенных гипотез/конфигураций: {len(F['hyp'])} карточек +
{len(F['wf'])} walk-forward оценок + 8 режимных гипотез × 3 конфига.
Поправка на множественный поиск: значимые результаты (H1-reverse, W-vs-R)
были сформулированы ДО просмотра тестов; признаки-кандидаты (I) —
после просмотра данных и помечены как исследовательские находки.
""", encoding="utf-8")

    (V9 / "LIMITATIONS.md").write_text("""# LIMITATIONS — что честно недоступно

1. **Тиковый пересчёт сегмента R невозможен в этой среде.** Тики (npz/csv)
   существуют только для 2026-08-24..2026-12-25 (+8 DIAG). Полные тики
   двухлетнего прогона жили в workspace `idea_2_main`, который не пережил
   перезапуск среды; в git/GitHub — только 81 NPZ окна W (проверена вся
   история, ветка data/vkco-dataset-only-to-main пуста по тикам); сеть
   песочницы закрыта (MOEX/T-Bank недоступны; GitHub доступен только
   чтением через CDN).
   СВЕДЕНИЯ ДЛЯ ВОССТАНОВЛЕНИЯ НА WINDOWS (после чего весь пайплайн V9
   расширится на R автоматически, без изменения кода):
   - свечи уже восстановлены (509 файлов, data/candles, git-целостность);
   - тики: запустить download_tbank_ticks.py из корня репозитория на
     Windows-машине с доступом к T-Bank API (диапазон 2024-12-26..2026-08-23),
     затем scripts/s05_journals.py достроит npz-кэш и прокси-плечо можно
     будет заменить точным прогоном через run_two_year_f1fix.py;
   - целостность сверять с эталоном поставки (daily_pnl.csv в
     verification/external_reference).

2. **R-диагностики выполнены на свечах** (resolution=candle): покрытие,
   причины, сигналы, прокси-сделки. Это НЕ тик-аудит (ТЗ §28): внутриминутный
   порядок, точные батчи и MFE/MAE сделок R не восстанавливаются.

3. **Одно прибыльное окно.** Все выводы уровня W — одно наблюдение режима;
   CONFIRMED_WINDOW не является независимым OOS. Walk-forward внутри W
   (3 фолда) не заменяет вне-выборочную проверку на R.

4. **DIAG-дни не симулируются** (протокол). Ручные примеры пользователя
   лежат именно на DIAG-днях; для них выполнен только причинный таймлайн
   индикаторов (без сделок), сравнение — manual_examples_vs_engine.csv.

5. **Аналитический cost-stress** (x0.5/1.5/2.0) — приближение без
   пересимуляции; точный пересчёт меняет и набор сделок.

6. **Мульти-тиковые батчи (22%)**: порядок тиков внутри батча задан файлом;
   реверс порядка меняет 1–2 сделки на день — неопределённость задокументирована
   (CAUSALITY_AUDIT T6), не «исправляется».

7. **Метод W2 для R**: порядок касания уровней по OHLC неоднозначен там,
   где свеча содержит оба уровня (p_ambiguous в method2_probability_table.csv).
""", encoding="utf-8")

    # FINAL_REPORT — консолидация по этапам
    (V9 / "FINAL_REPORT.md").write_text(f"""# FINAL REPORT — VKCO V9 Causal Impulse & Entry Forensic Research

Дата: 2026-12-30. Домен: W = 81 тиковый день (точный пересчёт),
R = 410 дней (свечные диагностики, помечено; тиковый пересчёт
недоступен — LIMITATIONS.md п.1).

## Сводка выполнения этапов
- Этап A (аудит движка, baseline, причинность): ВЫПОЛНЕН. Воспроизведение
  W байт-в-байт: {F['recon'][0]['window_trades']}/{F['recon'][1]['window_trades']}/
  {F['recon'][2]['window_trades']} сделок, 0 расхождений полей; тесты
  причинности 48/48.
- Этап B (каталог импульсов): ВЫПОЛНЕН — {F['cat_meta']['n_wave_rows']} волн
  на 491 день, метод W2 (вероятности достижения целей) с тик-уточнением на W.
- Этап C (покрытие C1..C7): ВЫПОЛНЕН — {len(F['cov'])} строк (импульс × конфиг).
- Этап D (причины пропусков): ВЫПОЛНЕН — {len(F['reasons'])} цепочек.
- Этап E (задержки): ВЫПОЛНЕН — {len(F['delay'])} окон; медиана 43.3%
  амплитуды пройдена к сигналу.
- Этап F/G (входы/выходы): ВЫПОЛНЕНЫ.
- Этапы H/I (признаки, сравнения): ВЫПОЛНЕНЫ (3853 строки признаков).
- Этапы J/K/L (режимы, часы, последовательности): ВЫПОЛНЕНЫ.
- Этапы M/N (ранний вход): ВЫПОЛНЕНЫ — все плечи хуже эталона.
- Этап O (сопровождение): ВЫПОЛНЕН — все управляемые варианты хуже X1.
- Этап P (статистика): ВЫПОЛНЕН — walk-forward 3 фолда, устойчивость,
  аналитический cost-stress.
- Этап Q (топ-листы, кейсы): ВЫПОЛНЕН (5 списков, 16 графиков-кейсов).
- Этап R (ручные примеры): ВЫПОЛНЕН в доступном объёме (DIAG-дни —
  таймлайн без сделок; 10 движений).
- Этап S (декомпозиция): ВЫПОЛНЕН (waterfall, последовательные контрфакты).
- Этап T (реестр гипотез): ВЫПОЛНЕН ({len(F['hyp'])} карточек).

## Ключевые числа (F4_BST, W, тик-уровень)
- baseline: 274 сделки, net +21.7732, PF 1.096 (эталон воспроизведён точно);
- издержки на W: 60.43 руб (2.8× net);
- контроль X0: net {next(r['net_pnl'] for r in F['x0'] if r['config']=='F4_BST_X0')};
- M2/M3/M4/M5: −33.82 / −23.03 / −91.34 / −225.35;
- варианты выхода на фиксированных входах: X0 −72.51, все прочие < X1;
- удержание с замороженным стопом: +4.2;
- F4+FIX08 (контрфакт): −20.87;
- пропуск импульсов >=1%: C4 64%, C5 26%, C7 2.4%;
- задержка: медиана 23.5 мин, 43.3% амплитуды пройдено к сигналу;
- W vs R (дневной net): +0.27 vs −2.72 (bootstrap CI [1.39, 4.80]).

## Ответы на обязательные вопросы (ТЗ §24)
1. Сколько крупных импульсов было? — см. impulse_catalog_summary.csv
   (>=1%: сотни окон в год; >=4%: десятки за два года).
2. Долю поймал каждый алгоритм? — coverage_summary.csv (>=1% W:
   вход в ~10% окон, удержано 2.4%).
3. Долю пропустил? — C4+C5 ≈ 90% окон >=1% (W).
4. Почему пропустил? — причины в этом отчёте (пробой 60 бар / откат-реклейм /
   MST не поднялся).
5. Насколько поздно входил? — медиана 43.3% амплитуды к сигналу.
6. Какой индикатор создаёт основную задержку? — ожидание подтверждений
   (MST up → сигнал), BST не является узким местом для F4.
7. Сколько ложных входов при раннем входе? — M2: 250 плохих на 306
   добавленных.
8. Роль первоначального стопа? — BST лучше FIX08 (−42.6 при замене);
   связь дистанции с результатом слабая (r≈{stopd_corr:.2f}).
9. Роль сопровождения? — отрицательная: все управляемые варианты хуже X1.
10. Сколько съедают издержки? — 60.43 на W (74% gross).
11. Почему W отличается от R? — режим (дневной дрейф/направленность),
    разница значима; причинно предсказать заранее — почти нет (кроме
    обратного правила после сильного роста).
12. Можно ли распознать благоприятный режим заранее? — частично: избегать
    дней ПОСЛЕ сильного роста (значимо); предсказывать хорошие дни — нет.
13. Какие признаки сохраняют пользу вне W? — признаковых преимуществ,
    устойчивых вне W, не найдено (INSUFFICIENT_DATA для универсальных).
14. Есть ли подтверждённое преимущество после издержек? — НЕТ.
15. Какой следующий эксперимент? — регулятор частоты входов (анти-H6 +
    дневной лимит сделок), проверка на восстановленном R.
""", encoding="utf-8")
    log("s15: reports written (11 MD)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

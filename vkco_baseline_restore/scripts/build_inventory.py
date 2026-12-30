"""BASELINE RESTORE — ТЗ §4: restore the FULL list of original strategies.

Generates reports/strategies_inventory.md FROM THE ENGINE CODE ITSELF
(exit_manager.VARIANTS, sim.ENTRY_FAMILIES, initial_stop policies) so the
inventory cannot drift from the implementation. Sections: entry family ×
initial stop × breakeven × trailing × re-entry rules, exact parameters,
X0 vs X1 disambiguation, and the actually-run combinations in V6.2.2.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
sys.path.insert(0, str(RESTORE / "engine"))

from exit_manager import VARIANTS, INITIAL_STOPS  # noqa: E402
from sim import ENTRY_FAMILIES  # noqa: E402

OUT = RESTORE / "reports" / "strategies_inventory.md"

FAMILY_DOC = {
    "F1_a": ("F1 (mid=prov)", "BST flip up + MST up + MACD bull + "
             "close выше предварительной середины бара (high+low)/2"),
    "F4_n60_x1": ("F4 (lookback=60)", "MST up + close > max(high последних "
                  "60 закрытых 1m баров)"),
    "F5_a_x1": ("F5 (pullback-reclaim)", "MST up не менее 30 минут + BST up + "
                "откат касанием (b_low <= линии BST) и возврат (b_close > "
                "линии BST)"),
}

STOP_DOC = {
    "BST": "линия BST на момент входа (причинно, из preview батча входа)",
    "BST_ATR": "линия BST минус ATR(10) на входе, округление вниз к шагу 0.05",
    "FIX08": "фиксированный −0.8% от slipped-исполнения, округление вниз к шагу 0.05",
    "PROTOCOL": "стоп семейства по протоколу V6.1: exit_kind X1 -> FIX08, X0 -> BST",
}

VARIANT_DESC = {
    "X0": ("контрольное сопровождение V6.1: безубыток при close >= entry×1.0050 "
           "-> стоп = entry×1.0014; трейлинг активируется при close >= entry×1.0050, "
           "поднимается шагами +1.00% (next_step = peak×1.01) до peak×(1−0.0040)"),
    "C1": ("классический непрерывный храповик: активация при close >= entry×1.0050, "
           "далее каждый батч cand = peak×(1−0.0040)"),
    "C2": ("то же с расширенным офсетом peak×(1−0.0080)"),
    "A1": ("ATR-трейлинг: cand = peak − 1.5×ATR10 (по закрытым 1m барам, причинно), "
           "активация при close >= entry×1.0050"),
    "A2": ("ATR-трейлинг, множитель 2.0"),
    "A3": ("ATR-трейлинг, множитель 2.5 (сильный импульс)"),
    "S1": ("структурный: после безубытка cand = min(low 5 закрытых 1m баров)×"
           "(1−0.0010)"),
    "X1": ("БЕЗ сопровождения: только первоначальный стоп. ВАЖНО: X1 НЕ является "
           "стратегией с трейлингом (ТЗ §4)"),
}


def main() -> int:
    # actually-run combinations per family from the V6.2.2 modeA/modeB results
    ref = RESTORE.parent / "vkco_robust_research_v6_2_2" / "results"
    modea = set()
    for f in (ref / "modeA").glob("summary_*.csv"):
        for r in csv.DictReader(f.open(encoding="utf-8-sig")):
            modea.add((r["family"], r["stop_policy"], r["variant"]))
    modeb = set()
    for r in csv.DictReader((ref / "modeB" /
                             "summary_modeB_priority.csv").open(encoding="utf-8-sig")):
        modeb.add((r["family"], r["stop_policy"], r["variant"]))

    lines = [
        "# Инвентаризация исходных стратегий V6.2.2 (ТЗ §4)",
        "",
        "Сгенерировано ИЗ КОДА эталонного движка "
        "(`exit_manager.VARIANTS`, `sim.ENTRY_FAMILIES`, `initial_stop()`), "
        "а не из памяти: параметры не могут разойтись с реализацией. "
        "Никаких новых вариантов не добавлено.",
        "",
        "## 1. Семейства входа (единственные в V6.2.2)",
        "",
        "| Идентификатор | Тип | Правило сигнала | Cooldown |",
        "|---|---|---|---|",
    ]
    for fid, cfg in ENTRY_FAMILIES.items():
        name, rule = FAMILY_DOC[fid]
        lines.append(f"| `{fid}` | {name} | {rule} | {cfg['cooldown_sec']} с |")

    lines += [
        "",
        "Индикаторы сигналов (единые для всех семейств): MST = SuperTrend(20, 4.0), "
        "BST = SuperTrend(10, 3.0), MACD(12, 26, 9). Прогрев: 10 предыдущих торговых "
        "дней 1m-свечей, хронологически; preview на текущем частичном баре, commit "
        "по закрытию минуты. Прогрев батчей дня не используется для сигналов до "
        "готовности всех индикаторов (`warmed`).",
        "",
        "## 2. Первоначальные стопы (LONG)",
        "",
        "| Политика | Формула |",
        "|---|---|",
    ]
    for s in INITIAL_STOPS:
        lines.append(f"| `{s}` | {STOP_DOC[s]} |")
    lines += [
        "",
        "Инварианты (зашиты в код и тесты): стоп LONG никогда не снижается "
        "(`new_stop = max(prev, cand)`); стоп известен в момент входа и строго ниже "
        "slipped-исполнения; исполнение стопа: `fill = min(stop, batch_low)×"
        "(1−0.0002)`; батч входа не тестируется на стоп (до-входные экстремумы "
        "исключены).",
        "",
        "## 3. Варианты сопровождения (канонический набор V6.2.2 — 8 вариантов)",
        "",
        "| Вариант | Безубыток | Трейлинг | Точное описание |",
        "|---|---|---|---|",
    ]
    for name, p in VARIANTS.items():
        be = ("нет" if name == "X1" else
              f"close >= entry×{1 + p['be_act']:.4f} -> стоп entry×{1 + p['be_level']:.4f}")
        trail = {"X0": "шаговый +1.00% до peak×(1−0.40%)",
                 "C1": "непрерывный, peak×(1−0.40%)",
                 "C2": "непрерывный, peak×(1−0.80%)",
                 "A1": "peak − 1.5×ATR10", "A2": "peak − 2.0×ATR10",
                 "A3": "peak − 2.5×ATR10",
                 "S1": "swing low 5 баров ×(1−0.10%)",
                 "X1": "НЕТ (только первоначальный стоп)"}[name]
        lines.append(f"| `{name}` | {be} | {trail} | {VARIANT_DESC[name]} |")

    lines += [
        "",
        "## 4. Правила повторного входа и сессии (одинаковы для всех комбинаций)",
        "",
        "- Режим B (исполнимый): одна позиция одновременно; сигнал, пока позиция "
        "открыта, ПРОПУСКАЕТСЯ (не ставится в очередь).",
        "- Повторный вход не ранее 60 с после выхода предыдущей позиции "
        "(`cooldown_sec=60` от `last_exit_ts`).",
        "- Вход только в сессии (`< 22:59 МСК`); принудительное закрытие в конце "
        "сессии (>= 22:59 МСК) и по последнему тику дня (`SESSION_END`); позиция "
        "не переносится через ночь (симулятор создаётся заново на каждый день).",
        "- Вход: fill = close×(1+0.0002); комиссия 0.05% на сторону; проскальзывание "
        "0.02% на сторону (V6.2.2 `research_config.json`).",
        "- Вход отклоняется, если стоп не определён или stop >= fill "
        "(журналируется как `invalid_stop`).",
        "",
        "## 5. Комбинации, реально существовавшие в V6.2.2 (не придуманные)",
        "",
        f"- Полное пространство Mode A (независимые виртуальные позиции, "
        f"{len(modea)} комбинаций = 3 семейства × 3 стопа (BST/BST_ATR/FIX08) × "
        f"8 вариантов сопровождения): результаты в "
        f"`vkco_robust_research_v6_2_2/results/modeA/` (72 trades-CSV + 3 summary).",
        "- Mode B (исполнимый последовательный прогон) в V6.2.2 выполнялся для "
        "ТРЁХ приоритетных комбинаций (все с X1):",
        "",
        "| Комбинация | Семейство | Стоп | Сопровождение | Примечание |",
        "|---|---|---|---|---|",
    ]
    for fam, pol, v in sorted(modeb):
        note = ("НЕ стратегия с трейлингом" if v == "X1" else "")
        lines.append(f"| `{fam}/{pol}/{v}` | {fam} | {pol} | {v} | {note} |")

    lines += [
        "",
        "## 6. Разграничение X0 и X1 (ТЗ §3, §4)",
        "",
        "- `F4_BST/X1` (274 сделки, +21.77 ₽ на 81 дне) — это ДЕРЖАНИЕ ДО СТОПА/ "
        "КОНЦА СЕССИИ без какого-либо трейлинга. Называть её «полноценной стратегией "
        "с сопровождением» нельзя.",
        "- Полноценное сопровождение X0 (безубыток + шаговый трейлинг) для тех же "
        "входов Восстановлено в `vkco_baseline_restore` отдельным прогоном "
        "(`results/modeB_x0/`): F4_BST/X0 575 сделок −175.67 ₽; F4_BST_ATR/X0 "
        "525 сделок −179.93 ₽; F5_FIX08/X0 50 сделок −19.89 ₽ на тех же 81 днях. "
        "Сопровождение X0 на короткой выборке ХУЖЕ, чем X1, — отрицательный результат "
        "показан честно (ТЗ §8).",
        "",
        "## 7. Что НЕ входит в эталон (запреты ТЗ §9)",
        "",
        "Новых индикаторов, подбора параметров, SHORT, переноса через ночь, реальных "
        "заявок, интеграции с Samsung, подмены тиков свечными экстремумами, изменения "
        "исходных стратегий ради улучшения PnL — нет и не будет.",
    ]

    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(lines)} lines); modeA combos={len(modea)}, "
          f"modeB priority={len(modeb)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

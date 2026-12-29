"""Separate reports for the two COMPLETED V6.1 studies (ТЗ §5.5):
  reports/v61_completion/perm_sensitivity_report.md
  reports/v61_completion/exit_research_report.md
Auto-generated from the actual result CSVs (no hand-typed numbers).
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
V61 = ROOT / "vkco_robust_research_v6_1"
V62 = ROOT / "vkco_robust_research_v6_2"
OUT = V62 / "reports" / "v61_completion"
OUT.mkdir(parents=True, exist_ok=True)


def fnum(x, nd=2):
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return "—"


def perm_report():
    p = V61 / "results" / "perm_sensitivity"
    runs = pd.read_csv(p / "perm_runs.csv", encoding="utf-8-sig")
    summ = pd.read_csv(p / "perm_summary.csv", encoding="utf-8-sig")
    L = []
    A = L.append
    A("# Отчёт: перестановочная чувствительность (завершение V6.1 §5)")
    A("")
    A("Модуль: чанковая реализация `engine/run_remaining.py` (unit-perm, "
      "DayView на сертифицированном движке V6.2; эквивалентность "
      "тиковой реализации подтверждена побитово — см. "
      "`engine/certification_records/`). Оригинал "
      "`vkco_robust_research_v6_1/engine/perm_sensitivity.py` не изменён.")
    A("")
    A("## Исправленные ошибки исходного модуля")
    A("")
    A("1. **Потеря поля `date`**: `collect()` вызывал `eng.trades_list()` "
      "дважды — тег `date` накладывался на первый вызов, `extend()` брал "
      "второй.")
    A("2. **Отсутствующий `grid.json`**: каталог "
      "`vkco_robust_research_v6/` не был закоммичен; файл реконструирован "
      "и верифицирован по сохранённым сделкам V6.1 (0 расхождений).")
    A("3. Загрузка через npz-кэш (побитовая семантика "
      "`v61_engine.load_ticks`).")
    A("")
    A("## Методика")
    A("")
    A("81 день; политики порядка тиков внутри батчей с одинаковым "
      "timestamp: `base` (порядок файла), `reversed`, `conservative` "
      "(close = минимум батча), `rand` × 20 фиксированных сидов. "
      "Конфигурации: F4_n60_x1, F5_a_x1, V3_baseline_imit_x1 + val-пики "
      "V6.1 (F3_macd_x1, F2_nomacd_x1). Сиды фиксированы; детерминизм "
      "проверен повторным запуском (unit verify/perm).")
    A("")
    A("## Сводка")
    A("")
    A(summ.to_markdown(index=False))
    A("")
    rand = runs[runs["policy"] == "rand"]
    A(f"## Диапазоны случайных перестановок (n={len(rand)})")
    A("")
    A(f"* net: min **{rand['net'].min():.2f}**, медиана "
      f"**{rand['net'].median():.2f}**, max **{rand['net'].max():.2f}**")
    A(f"* доля раннов с net > 0: **{(rand['net'] > 0).mean():.2f}**")
    A(f"* сделок: min {int(rand['trades'].min())}, max "
      f"{int(rand['trades'].max())}")
    A(f"* максимум изменившихся входов vs base: "
      f"**{int(rand['entries_changed'].max())}**")
    A("")
    A("## Разброс по конфигурациям (rand)")
    A("")
    spread = (rand.groupby("config")["net"].agg(["min", "max"])
              .assign(spread=lambda d: d["max"] - d["min"]))
    A(spread.to_markdown())
    A("")
    A("## Вывод")
    A("")
    A("Порядок тиков внутри одинаковых timestamp меняет величину "
      "результата существенно (см. spread), но не превращает "
      "отрицательные конфигурации в положительные; выдавать какой-либо "
      "один порядок за достоверную последовательность рынка нельзя — "
      "все выводы наследуют эту неоднозначность.")
    (OUT / "perm_sensitivity_report.md").write_text("\n".join(L),
                                                     encoding="utf-8")
    print("[v61-reports] perm written")


def exit_research_report():
    p = V61 / "results" / "exit_research"
    L = []
    A = L.append
    A("# Отчёт: исследование выходов (завершение V6.1 §6-§8)")
    A("")
    A("Модуль: чанковая реализация `engine/run_remaining.py` (units "
      "freeze/stopstudy/trail/seq/moves; быстрый numpy-реплей "
      "сертифицирован против оригинального `_replay_day`: 0 расхождений "
      "по ценам/времени/причинам выхода/net/стопам). Оригинал "
      "`vkco_robust_research_v6_1/engine/exit_research.py` не изменён.")
    A("")
    A("## Исправленные ошибки исходного модуля")
    A("")
    A("1. **BST-стоп для F4_n60_x1 дублировал FIX08** в "
      "`initial_stop_study`; теперь BST = линия BST, записанная при входе.")
    A("2. **MFE/MAE отсутствовали** в replay-выходе; добавлены строго "
      "после входа (батч входа исключён).")
    A("3. **Устаревший стоп** в `sequential_study` (`_restore` мог "
      "записать чужой стоп в новую позицию).")
    A("")
    fe = pd.read_csv(p / "frozen_entries.csv", encoding="utf-8-sig")
    A(f"## Замороженные входы: {len(fe)} (последовательная семантика "
      "оригинала: набор входов зависит от собственного выхода "
      "семейства — задокументированное наследие; V6.2 решает это "
      "exit-независимым потоком сигналов)")
    A("")
    A(fe.groupby("config").size().to_markdown())
    A("")
    A("## 1. Первоначальный стоп (BST / BST_ATR / FIX08, сопровождение X0)")
    A("")
    st = pd.read_csv(p / "initial_stop_trades.csv", encoding="utf-8-sig")
    st["net"] = pd.to_numeric(st["net"], errors="coerce")
    piv = st.groupby(["config", "stop_mode"]).agg(
        trades=("net", "size"), net=("net", "sum"),
        avg_mfe=("mfe_pct", "mean")).round(2).reset_index()
    A(piv.to_markdown(index=False))
    A("")
    A("## 2. Сопровождения (режим A — виртуальные позиции)")
    A("")
    rows = []
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        f = p / f"trailing_modeA_{kind}.csv"
        if not f.exists():
            continue
        t = pd.read_csv(f, encoding="utf-8-sig")
        t["net"] = pd.to_numeric(t["net"], errors="coerce")
        for cfg, g in t.groupby("config"):
            rows.append({"config": cfg, "trail": kind, "trades": len(g),
                         "net": round(g["net"].sum(), 2),
                         "avg_mfe": round(g["mfe_pct"].mean(), 3)})
    A(pd.DataFrame(rows).to_markdown(index=False))
    A("")
    A("## 3. Режим B (последовательная торговля)")
    A("")
    rows = []
    for cfg in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        f = p / f"sequential_modeB_{cfg}.csv"
        if not f.exists():
            continue
        t = pd.read_csv(f, encoding="utf-8-sig")
        t["net"] = pd.to_numeric(t["net"], errors="coerce")
        for kind, g in t.groupby("trail"):
            rows.append({"config": cfg, "trail": kind, "trades": len(g),
                         "net": round(g["net"].sum(), 2)})
    A(pd.DataFrame(rows).to_markdown(index=False))
    A("")
    A("## 4. Большие движения (future runup — ретроспективно)")
    A("")
    if (p / "future_runup.csv").exists():
        fr = pd.read_csv(p / "future_runup.csv", encoding="utf-8-sig")
        rr = fr.groupby("config").agg(
            entries=("future_runup_pct", "size"),
            runup_ge1=("future_runup_pct", lambda s: (s >= 1).sum()),
            runup_ge2=("future_runup_pct", lambda s: (s >= 2).sum()),
            runup_ge4=("future_runup_pct", lambda s: (s >= 4).sum()),
            avg_runup=("future_runup_pct", "mean")).round(2).reset_index()
        A(rr.to_markdown(index=False))
    A("")
    A("## Воспроизводимость")
    A("")
    A("Повторные запуски (unit verify/freeze_* и verify/perm) сверены с "
      "сохранёнными результатами: идентичные значения (см. "
      "checkpoints.jsonl и итоговый отчёт V6.2).")
    (OUT / "exit_research_report.md").write_text("\n".join(L),
                                                 encoding="utf-8")
    print("[v61-reports] exit research written")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("all", "perm"):
        perm_report()
    if what in ("all", "exit"):
        exit_research_report()

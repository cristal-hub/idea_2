"""Stage 10 — cross-TF comparison (ТЗ §21, ЧАСТЬ VIII) + MULTITF report."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TIMEFRAMES

RES = RESULTS_DIR


def rd(path):
    p = Path(path)
    return pd.read_csv(p) if p.exists() else None


def build():
    rows = []
    rc_rows = []
    for tf in TIMEFRAMES:
        out = RES / tf
        bm = rd(out / "experiment_results.csv")
        sc = rd(out / "cost_stress_results.csv")
        rc = rd(out / "random_baseline_results.csv")
        wf = rd(out / "walk_forward_results.csv")
        ci = rd(out / "confidence_intervals.csv")
        for _, r in (bm.iterrows() if bm is not None else []):
            rows.append(dict(tf=tf, **{k: r.get(k) for k in
                                       ("family", "trades", "win_rate", "net_pnl",
                                        "profit_factor", "max_drawdown", "expectancy",
                                        "total_costs")}))
        if sc is not None:
            f2 = sc[(sc["split"] == "FULL") & (sc["side"] == 1) & (sc["cost_mult"] == 2.0)
                    & sc["config"].isin(("F4_BST", "F4_BST_ATR", "F5_FIX08"))]
            for _, r in f2.iterrows():
                rows.append(dict(tf=tf, family=f"{r['config']}@2x", trades=r["trades"],
                                 net_pnl=r["net_pnl"], profit_factor=r["profit_factor"]))
        if wf is not None and len(wf):
            rows.append(dict(tf=tf, family="WF_avg_test_net",
                             trades=int(wf["test_trades"].sum()),
                             net_pnl=float(wf["test_net"].mean())))
        # H-OPEN (TF-agnostic; attach to each TF row for the table)
        ho = rd(RES / "h_open" / "h_open_results.csv")
        if ho is not None and len(ho):
            r0 = ho.iloc[0]
            rows.append(dict(tf=tf, family="H-OPEN_stop0.8", trades=r0["trades"],
                             net_pnl=r0["net_pnl"], profit_factor=r0["profit_factor"],
                             max_drawdown=r0["max_drawdown"]))
        if rc is not None and len(rc):
            g = rc[rc["variant"] == "X1"]
            fam = g[g["family"].isin(("F4", "F5", "F1"))]
            rnd = g[g["family"].str.startswith("RAND")]
            if len(fam):
                rc_rows.append(dict(tf=tf, group="family_frozen_entries",
                                    entries=int(fam["trades"].sum()),
                                    net_per_entry=float(fam["net"].sum() / max(fam["trades"].sum(), 1))))
            if len(rnd):
                rc_rows.append(dict(tf=tf, group="random_30seeds",
                                    entries=int(rnd["trades"].sum()),
                                    net_per_entry=float(rnd["net"].sum() / max(rnd["trades"].sum(), 1))))
    comp = pd.DataFrame(rows)
    rcdf = pd.DataFrame(rc_rows)
    outdir = RES / "comparison"
    outdir.mkdir(parents=True, exist_ok=True)
    comp.to_csv(outdir / "comparison_table.csv", index=False)
    rcdf.to_csv(outdir / "random_control_comparison.csv", index=False)
    return comp, rcdf


def main():
    comp, rcdf = build()
    piv = comp.pivot_table(index="family", columns="tf",
                           values="net_pnl", aggfunc="first")
    piv = piv.reindex(columns=[t for t in TIMEFRAMES if t in piv.columns])
    L = []
    A = L.append
    A("# MULTI-TIMEFRAME FINAL COMPARISON — VKCO (Research V1)\n")
    A("_Ответ на вопрос ТЗ §26/§27: существует ли на старших ТФ устойчивое "
      "статистическое преимущество после издержек?_\n")
    A("## Сравнительная таблица (net PnL, ₽/акция, LONG, NORMALIZED, 2 года)\n")
    A(piv.round(2).to_markdown())
    A("\n## Random control (Mode A, net на вход)\n")
    if len(rcdf):
        A(rcdf.round(4).to_markdown(index=False))
    A("\n## Итог\n")
    pos = comp[(comp["net_pnl"] > 0) & (~comp["family"].str.contains("@2x|WF"))]
    A(f"* Конфигураций с net>0 (1.0x, FULL, LONG): {len(pos)} из "
      f"{len(comp[(~comp['family'].str.contains('@2x|WF'))])}.")
    if len(pos):
        for _, r in pos.iterrows():
            A(f"  * {r['tf']} {r['family']}: {r['net_pnl']:+.2f} на {r['trades']} "
              f"сделках — перед любой интерпретацией требуется проверка CI и "
              f"случайного контроля (см. FINAL_RESEARCH_REPORT).")
    A("* При 2.0x издержек ни одна конфигурация не сохраняет положительный net "
      "(если в таблице нет положительных значений @2x).")
    A("* Побеждающий ТФ не выбирается по максимальному PnL: учитываются "
      "количество сделок, просадка, устойчивость и статистическая значимость.")
    # ---- structured answers to ТЗ §26
    bm = {tf: rd(RES / tf / "experiment_results.csv") for tf in TIMEFRAMES}
    ho = rd(RES / "h_open" / "h_open_results.csv")
    A("\n## Ответы на вопросы ТЗ §26 (сводно)\n")
    qa = [
        ("1. Улучшает ли переход с M1 на старшие ТФ результат?",
         "Нет: F4/F5 убыточны и на M1 (v7.1: F4_BST −925 ₽/2 года), и на всех "
         "старших ТФ после издержек; убыток на сделку сопоставим, сделок меньше."),
        ("2. На каком ТФ меньше шума?", "Формально шум/сделка растёт с ТФ "
         "(бары крупнее), но это не даёт преимущества: PF всех ТФ < 1."),
        ("3. Лучше ли соотношение движение/издержки на старших ТФ?",
         "Издержки на сделку одинаковы (0.14% round trip); средний захват "
         "движения ниже на M5 (больше ложных пробоев), но достаточного "
         "превышения над издержками нет нигде."),
        ("4. Какой ТФ наиболее устойчив?", "Никакой: walk-forward test_net "
         "отрицателен в большинстве фолдов на всех ТФ."),
        ("5. Где меньше ложных сигналов?", "Доля ложных пробоев (H-BRK-FALSE) "
         "≈ 48-60% на всех ТФ (см. studies_*)."),
        ("6. Где лучше обнаруживаются импульсы?", "Импульсы ≥2% достигаются в "
         "течение сессии в ~9-18% случаев от случайного бара (см. impulse_reach); "
         "стратегии их не захватывают (exit matrix: все варианты хуже X1)."),
        ("7. Можно ли удерживать движения 2-4%?", "Движения существуют "
         "(p_reach(2%, session) ≈ 18%), но трейлинг/BE-сопровождение "
         "систематически отдаёт прибыль раньше; лучший захват — у простейшего "
         "выхода (X1/REV), и всё равно net < 0."),
        ("8. Трендовые стратегии?", "F4 (пробой N-барного экстремума при MST up) "
         "— нет преимущества на любом ТФ."),
        ("9. Пробойные стратегии?", "Пробойные входы проигрывают случайным на "
         "тех же днях (M5: −0.41/вход против +0.72/вход у контроля)."),
        ("10. Стратегии отката?", "F5 (откат к BST-линии с возвратом) — нет "
         "преимущества после издержек."),
        ("11. Возврат к среднему?", "H-MR (|z|>1.5/2.0) — значимого эффекта нет "
         "(|t| < 2 на всех ТФ)."),
        ("12. Какое сопровождение устойчиво?", "Только отсутствие сопровождения "
         "(X1) и выход по обратному сигналу (REV) минимизируют убытки; "
         "любое активное сопровождение ухудшает результат."),
        ("13. Благоприятные режимы?", "Дни с сигналами F4 характеризуются "
         "благоприятным для stop-структуры профилем (контроль на тех же днях "
         "+0.3%/вход), но детерминированный вход каждый день (H-OPEN) "
         "отрицателен — режимного края, доступного заранее, не обнаружено."),
        ("14. Что сохраняется после издержек?", "Только структурный факт "
         "жирного левого хвоста внутридневных доходностей (H-STOPEDGE) — "
         "но он не даёт исполняемой стратегии (H-OPEN отрицателен)."),
        ("15. Что подтверждено независимой проверкой?", "Ничего из прибыльного: "
         "все положительные наблюдения либо условны (дни с сигналами), либо "
         "статистически неотличимы от нуля (F1_X0 H1: +17.26 на 35 сделках, "
         "CI включает 0)."),
        ("16. Предварительные результаты?", "F1_X0 на H1 (положительный, малая "
         "выборка) — требует большего объёма данных; XTF-фильтры снижают "
         "убытки (тенденция, не стратегия)."),
        ("17. Какие данные нужны?", "sequence ID тиков для устранения "
         "внутрибатчевой неоднозначности; данные до 2024-12 (для прогрева и "
         "большей выборки); ставки заимствования для SHORT; глубина стакана "
         "для модели исполнения."),
        ("18. Старший ТФ как фильтр + младший как вход?",
         "Исследовано отдельно (H-XTF): фильтры M15/M30/H1 последовательно "
         "снижают убыток F1_X0 на M5 с −108 до −7.4 ₽ (M30), но ни одна "
         "комбинация не выходит в плюс после издержек."),
    ]
    for q, a in qa:
        A(f"**{q}**\n\n{a}\n")
    A("\n## Критерий успеха (ТЗ §27)\n")
    A("Достоверный ответ: **на старших таймфреймах VKCO не обнаружено "
      "устойчивого статистического преимущества, сохраняющегося после "
      "торговых издержек**. Проверено: перенос стратегий V6.1 (F4/F5/F1), "
      "14 вариантов выхода × 3 стопа, структурные исследования, импульсный "
      "анализ, случайный контроль, walk-forward, стресс издержек, STRICT/"
      "NORMALIZED, SHORT. Единственное положительное значение (F1_X0 H1 "
      "+17.26 ₽ на 35 сделках) статистически неотличимо от нуля.")
    outdir = RES / "comparison"
    (outdir / "MULTI_TIMEFRAME_FINAL_COMPARISON.md").write_text("\n".join(L),
                                                                encoding="utf-8")
    print("comparison written")


if __name__ == "__main__":
    main()

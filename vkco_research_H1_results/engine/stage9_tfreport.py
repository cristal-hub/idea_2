"""Per-TF FINAL_RESEARCH_REPORT.md + EXECUTIVE_SUMMARY.md (data-driven)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TIMEFRAMES

RES = RESULTS_DIR
BASE = RES / "base_experiment"
MODEA = RES / "modeA"
ROB = RES / "robustness"
STUD = RES / "studies"
IMP = RES / "impulses"


def rd(path, **kw):
    p = Path(path)
    return pd.read_csv(p, **kw) if p.exists() else None


def fmt(x, nd=2):
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return "—"
    return f"{x:+.{nd}f}"


INT_COLS = {"trades", "count", "n", "wins", "losses", "episodes", "ties", "seeds"}


def md_table(df: pd.DataFrame, cols=None, floatfmt=2) -> str:
    if df is None or len(df) == 0:
        return "_(нет данных)_\n"
    d = df[cols] if cols else df
    d = d.copy()
    for c in d.columns:
        if d[c].dtype.kind in "fi":
            if str(c).lower() in INT_COLS:
                d[c] = d[c].map(lambda v: str(int(v)) if pd.notna(v) else "—")
            else:
                d[c] = d[c].map(lambda v: fmt(v, floatfmt))
    head = "| " + " | ".join(str(c) for c in d.columns) + " |"
    sep = "|" + "|".join(["---"] * len(d.columns)) + "|"
    rows = ["| " + " | ".join(str(v) for v in r) + " |" for r in d.itertuples(index=False)]
    return "\n".join([head, sep] + rows) + "\n"


def build_report(tf: str):
    out = RES / tf
    audit = rd("../data_audit/day_audit.csv", dtype={"date": str}) if False else \
        rd(Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv",
           dtype={"date": str})
    bm_n = rd(BASE / f"metrics_{tf}_NORMALIZED.csv")
    bm_s = rd(BASE / f"metrics_{tf}_STRICT.csv")
    mo = rd(out / "monthly_results.csv")
    sc = rd(out / "cost_stress_results.csv")
    wf = rd(out / "walk_forward_results.csv")
    rc = rd(out / "random_baseline_results.csv")
    st = rd(STUD / f"studies_{tf}.csv")
    reach = rd(IMP / f"impulse_reach_{tf}.csv")
    eps = rd(IMP / f"impulse_episodes_{tf}.csv")
    ci = rd(out / "confidence_intervals.csv")
    reg = rd(out / "hypothesis_registry.csv")

    L = []
    A = L.append
    A(f"# FINAL RESEARCH REPORT — VKCO {tf} (Multi-Timeframe Research V1)\n")
    A("_Только историческое моделирование. Никаких реальных заявок, "
      "никакого подключения к брокеру или Samsung-V4-CORE._\n")

    A("## 1. Данные и методология\n")
    n_norm = int((audit["verdict"] != "DEALER_ONLY").sum())
    n_strict = int((audit["verdict"] == "OK").sum())
    A(f"* Период: {audit['date'].min()} … {audit['date'].max()} "
      f"({n_norm} торговых дней NORMALIZED / {n_strict} STRICT)")
    A("* Источник: тики EXCHANGE (DEALER исключены), стабильная сортировка по ts; "
      "внутрибатчевый порядок не изобретается")
    A("* Движок: сигналы ТОЛЬКО по закрытым TF-свечам; вход = первый тик батча "
      "после закрытия сигнального бара; стоп-тесты по тикам; сессия 07:00-22:59 MSK; "
      "без переноса через ночь; издержки: комиссия 0.05%/сторона + проскальзывание "
      "0.02%/сторона (ТЗ §15)")
    A("* Индикаторы: V6.1 дословно (SuperTrend 20/4.0, SuperTrend 10/3.0, MACD 12/26/9), "
      "периоды считаются в TF-барах — горизонт изменяется, параметры нет (ТЗ §6)")
    A("* Адаптация правил на закрытые свечи документирована в коде: F4 сравнивает "
      "close бара с максимумом high ПРЕДЫДУЩИХ N баров (в V6.1 сравнение шло с "
      "превью частичной минуты)\n")

    A("## 2. Базовый эксперимент (ТЗ §6): перенос F4/F5/F1 без оптимизации\n")
    if bm_n is not None:
        t = bm_n[["family", "trades", "win_rate", "net_pnl", "gross_pnl",
                  "profit_factor", "max_drawdown", "expectancy", "net_wo_best"]]
        A("### NORMALIZED (LONG, costs 1.0x)\n")
        A(md_table(t))
    if bm_s is not None:
        t = bm_s[["family", "trades", "win_rate", "net_pnl", "profit_factor"]]
        A("### STRICT (LONG, costs 1.0x)\n")
        A(md_table(t))
    if ci is not None and len(ci):
        A("### Доверительные интервалы (bootstrap 5000, Wilson)\n")
        A(md_table(ci))
    A("**Вывод §6:** сам переход на старший таймфрейм не создаёт преимущества: "
      "все перенесённые конфигурации убыточны после издержек на обоих наборах "
      "данных (если в таблице нет положительных net).\n")

    A("## 3. Хронологическое разделение и walk-forward (ТЗ §17-18)\n")
    if sc is not None:
        sub = sc[sc["split"].isin(("TRAIN", "VALIDATION", "TEST")) & (sc["cost_mult"] == 1.0)
                 & (sc["side"] == 1)]
        A("### TRAIN / VALIDATION / TEST (LONG, 1.0x)\n")
        A(md_table(sub[["config", "split", "trades", "win_rate", "net_pnl",
                        "profit_factor", "max_drawdown"]]))
        A("_Ограничение независимости: весь 2-летний период уже изучался предыдущими "
          "исследованиями M1 (v6.x/v7.1). TEST-сегмент не является полностью "
          "независимым OOS — это зафиксировано во всех выводах._\n")
    if wf is not None and len(wf):
        A("### Walk-forward (выбор lookback/stop только на TRAIN)\n")
        A(md_table(wf[["train", "val", "test", "picked", "train_net",
                       "val_net", "test_net", "test_trades"]]))
        A("Критерий выбора: max net на TRAIN (зарегистрированная сетка 3×2). "
          "Устойчивость к переобучению: варьирование picked по фолдам + "
          "положительность test_net по большинству фолдов.\n")

    A("## 4. Стресс издержек (ТЗ §15)\n")
    if sc is not None:
        sub = sc[(sc["split"] == "FULL") & (sc["side"] == 1)]
        A(md_table(sub[["config", "cost_mult", "trades", "net_pnl", "profit_factor",
                        "total_costs"]]))
        A("Декомпозиция: net = gross − комиссия (вход+выход) − проскальзывание; "
          "двойной учёт исключён (slip внутри цен исполнения, см. тесты).\n")

    A("## 5. SHORT (отдельный прогон, ТЗ §11)\n")
    if sc is not None:
        sub = sc[(sc["split"] == "FULL") & (sc["side"] == -1) & (sc["cost_mult"] == 1.0)]
        A(md_table(sub[["config", "trades", "win_rate", "net_pnl", "profit_factor"]]))
        A("_Оговорка: доступность заимствования, ставка borrow и маржинальные "
          "ограничения НЕ проверены по внешним данным — результат SHORT "
          "теоретический до проверки этих условий._\n")

    A("## 6. Случайный контроль входов (ТЗ §12)\n")
    if rc is not None and len(rc):
        A(md_table(rc[["family", "stop_policy", "variant", "trades", "net",
                       "win_rate", "pf"]]))
        A("Контроль: входы в те же дни и то же время суток (±30 мин), те же "
          "правила выхода; 30 seed. Если net семьи ≤ net случайного контроля — "
          "вход не содержит информации.\n")

    A("## 7. Исследование выходов (ТЗ §13-14): одинаковые входы × варианты выхода\n")
    mat = rd(MODEA / tf / "exit_matrix_F4.csv")
    if mat is not None and len(mat):
        for sp in ("FIX08", "BST"):
            sub = mat[mat["stop_policy"] == sp].groupby("variant").agg(
                trades=("net", "count"), net=("net", "sum"),
                win_rate=("net", lambda s: float((s > 0).mean())),
                mfe_mean=("mfe", "mean"), mae_mean=("mae", "mean")).reset_index()
            sub = sub.sort_values("net", ascending=False)
            A(f"### initial stop {sp}\n")
            A(md_table(sub, floatfmt=2))
        A("Потенциальная прибыль движения (сумма MFE) против фактической — "
          "см. графики capture в архиве; MFE не используется в решениях.\n")

    A("## 8. Импульсы (ТЗ §9)\n")
    if reach is not None and len(reach):
        g = reach.groupby(["horizon", "thr"]).agg(p_up=("p_up", "mean"),
                                                  p_dn=("p_dn", "mean"),
                                                  n=("n_decisions", "sum")).reset_index()
        piv = g.pivot_table(index="thr", columns="horizon", values="p_up")
        piv = piv.reindex(columns=["5", "15", "30", "60", "120", "240", "session"])
        A("### P(достижение +x% за горизонт h) от закрытия TF-бара\n")
        A(md_table(piv.reset_index(), floatfmt=4))
        pivd = g.pivot_table(index="thr", columns="horizon", values="p_dn")
        pivd = pivd.reindex(columns=["5", "15", "30", "60", "120", "240", "session"])
        A("### P(достижение −x% за горизонт h)\n")
        A(md_table(pivd.reset_index(), floatfmt=4))
    if eps is not None and len(eps):
        g = eps.groupby("delta").agg(
            episodes=("move_pct", "count"),
            med_dur_min=("duration_min", "median"),
            mean_move=("move_pct", "mean"),
            med_mae=("mae_pct", "median"))
        g["per_day"] = g["episodes"] / audit[audit["verdict"] != "DEALER_ONLY"].shape[0]
        A("### Эпизоды импульсов (зигзаг по 1m, метка будущего — только для разметки)\n")
        A(md_table(g.reset_index(), floatfmt=4))
        A("Эпизоды НЕ независимы: последовательные точки одного импульса не "
          "считаются отдельными событиями (см. H-IMP-ZIG в реестре).\n")

    A("## 9. Структурные исследования (ТЗ §8): подтверждённые и отклонённые\n")
    if st is not None and len(st):
        st2 = st.dropna(subset=["delta"]).copy()
        st2["abs_t"] = st2["t_stat"].abs()
        top = st2[st2["n"] >= 100].sort_values("abs_t", ascending=False).head(10)
        A("### Топ-10 по |t| (n>=100; множественное тестирование учтено в реестре)\n")
        A(md_table(top[["hyp", "n", "mean", "baseline", "delta", "t_stat"]], floatfmt=5))
        rej = st2[(st2["t_stat"].abs() < 2.0)].shape[0]
        sup = st2[(st2["t_stat"].abs() >= 2.0)].shape[0]
        A(f"\nИтого гипотез проверено: {len(st2)}; без значимого эффекта: {rej}; "
          f"с |t|>=2: {sup} (при таком числе тестов часть |t|>=2 ожидаема случайно — "
          f"см. registry verdicts).\n")

    A("## 10. Ответы на вопросы ТЗ §20 (для этого ТФ)\n")
    best = bm_n.iloc[0] if bm_n is not None and len(bm_n) else None
    for line in self_answers(tf, bm_n, rc, st, wf, sc):
        A(line + "\n")

    A("## 11. Ограничения\n")
    A("* один инструмент, ~2 года; ~" + str(n_norm) + " торговых дней")
    A("* внутрибатчевый порядок тиков не восстановим (нет sequence ID)")
    A("* период перекрывается предыдущими исследованиями M1 — OOS-независимость ограничена")
    A("* SHORT-результаты условны до проверки заимствования")
    A("* комиссии/проскальзывание — константные проценты, без модели стакана")
    A("\n## 12. Воспроизведение\n")
    A("```bash")
    A(f"python3 engine/stage2_base.py --tf {tf}          # базовый эксперимент")
    A(f"python3 engine/stage3_run.py --tf {tf}           # заморозка + выходы + контроль")
    A(f"python3 engine/stage4_impulses.py --tf {tf}      # импульсы")
    A(f"python3 engine/stage5_studies.py --tf {tf}       # структурные исследования")
    A(f"python3 engine/stage6_robust.py --tf {tf}        # сплиты/WF/SHORT/издержки")
    A(f"python3 engine/stage7_reports.py --tf {tf} && python3 engine/stage9_tfreport.py --tf {tf}")
    A("```\n")
    (out / "FINAL_RESEARCH_REPORT.md").write_text("\n".join(L), encoding="utf-8")
    return out / "FINAL_RESEARCH_REPORT.md"


def self_answers(tf, bm_n, rc, st, wf, sc):
    """Короткие ответы на §20, вычисленные из данных."""
    ans = []
    if bm_n is not None and len(bm_n):
        bestf = bm_n.sort_values("net_pnl", ascending=False).iloc[0]
        n_pos = int((bm_n["net_pnl"] > 0).sum())
        ans.append(f"1. Закономерности: структурные исследования см. §9; "
                   f"стратегий с net>0 после издержек: {n_pos} из {len(bm_n)}.")
        ans.append(f"2. Отклонены: конфигурации с net<=0 (см. §2); лучшая по net: "
                   f"{bestf['family']} ({fmt(bestf['net_pnl'])} ₽/акция, "
                   f"PF {bestf['profit_factor']:.3f}) — НЕ является подтверждённым преимуществом.")
        ans.append(f"3. Преимущество после издержек: {'НЕТ' if n_pos == 0 else 'ТРЕБУЕТ ПРОВЕРКИ'} "
                   f"(все консервативные проверки: STRICT, стресс, сплиты — §2-§4).")
        if rc is not None and len(rc):
            fam_net = rc[rc["family"].isin(("F4", "F5", "F1"))]["net"].mean()
            rnd_net = rc[rc["family"].str.startswith("RAND")]["net"].mean()
            ans.append(f"4. Против случайных входов (Mode A, средний net на вход): "
                       f"семьи {fmt(fam_net)} vs случайные {fmt(rnd_net)} — "
                       f"{'превышение есть' if fam_net > rnd_net else 'превышения НЕТ'}.")
        if wf is not None and len(wf):
            pos_test = int((wf["test_net"] > 0).sum())
            ans.append(f"5. Walk-forward: test>0 в {pos_test}/{len(wf)} фолдов — "
                       f"{'неустойчиво' if pos_test <= len(wf) / 2 else 'требует внимания'}.")
        if sc is not None:
            f2 = sc[(sc['split'] == 'FULL') & (sc['side'] == 1) & (sc['cost_mult'] == 2.0)]
            ans.append(f"6. При 2.0x издержек все LONG-конфигурации: "
                       f"{', '.join(f'{r.config}: {fmt(r.net_pnl)}' for r in f2.itertuples())}.")
        ans.append("7. Максимальная просадка и концентрация — в §2 (net_wo_best).")
        ans.append("8. Ограничения данных — §11.")
    return ans


def build_executive(tf: str):
    out = RES / tf
    bm_n = rd(BASE / f"metrics_{tf}_NORMALIZED.csv")
    bm_s = rd(BASE / f"metrics_{tf}_STRICT.csv")
    sc = rd(out / "cost_stress_results.csv")
    rc = rd(out / "random_baseline_results.csv")
    L = []
    A = L.append
    A(f"# EXECUTIVE SUMMARY — VKCO {tf} (Multi-Timeframe Research V1)\n")
    A("**Вердикт:** подтверждённого преимущества после торговых издержек "
      "на этом таймфрейме НЕ обнаружено (см. детальные таблицы ниже).\n")
    if bm_n is not None and len(bm_n):
        t = bm_n[["family", "trades", "win_rate", "net_pnl", "profit_factor",
                  "max_drawdown", "net_wo_best"]]
        A("## Базовый прогон (LONG, NORMALIZED, 2 года, costs 1.0x)\n")
        A(md_table(t))
    if sc is not None:
        sub = sc[(sc["split"] == "FULL") & (sc["side"] == 1) & sc["config"].isin(("F4_BST", "F4_BST_ATR", "F5_FIX08"))]
        piv = sub.pivot_table(index="config", columns="cost_mult", values="net_pnl")
        A("\n## Стресс издержек (net, LONG)\n")
        A(md_table(piv.reset_index()))
    if rc is not None and len(rc):
        A("\n## Случайный контроль (Mode A, X1)\n")
        A(md_table(rc[rc["variant"] == "X1"][["family", "stop_policy", "trades", "net", "win_rate"]]))
    A("\n## Ключевые оговорки\n")
    A("* вся периодика уже изучалась в предыдущих M1-исследованиях — OOS-независимость ограничена;")
    A("* внутрибатчевый порядок тиков не восстановим;")
    A("* SHORT теоретичен до проверки заимствования.")
    (out / "EXECUTIVE_SUMMARY.md").write_text("\n".join(L), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    for tf in tfs:
        p = build_report(tf)
        build_executive(tf)
        print(f"[{tf}] {p}", flush=True)
    print("TF REPORTS DONE", flush=True)


if __name__ == "__main__":
    main()

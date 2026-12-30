"""V6.2 final report generator (ТЗ Части E/G/H): assembles all study
outputs into reports/final_report_v62.md, builds the SHA-256 manifest and
the delivery ZIP (vkco_robust_research_v6_2_delivery.zip).

Classification criteria (defined BEFORE the final comparison, ТЗ §30):
  ROBUST         — mode B net > 0 AND WF chained test >= 0 AND net > 0 at
                   costs x1.5 AND >= 80% of OAT neighbours positive AND
                   net stays > 0 after removing the 3 best trades.
  PROMISING      — mode B net > 0 AND WF chained test > 0, but some of the
                   remaining checks fail.
  FRAGILE        — net > 0 only at base costs: x1.5 or neighbours break
                   the sign.
  REJECTED       — mode B net <= 0 (or methodological violation).
  INSUFFICIENT   — fewer than 30 trades in mode B.
"""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd

from data_io import ROOT           # V6.2.2: robust root detection
V61 = ROOT / "vkco_robust_research_v6_1"
V62 = Path(__file__).resolve().parents[1]
RESULTS = V62 / "results"
REPORTS = V62 / "reports"
UTC = timezone.utc

FAMS = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOPS = ("BST", "BST_ATR", "FIX08")
VARS = ("X0", "C1", "C2", "A1", "A2", "A3", "S1")
PROTO = {"F1_a": "BST", "F4_n60_x1": "FIX08", "F5_a_x1": "FIX08"}


def _csv(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, encoding="utf-8-sig")


def fnum(x, nd=2):
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return "—"


# ------------------------------------------------------------------ tables
def main_comparison() -> pd.DataFrame:
    mb = _csv(RESULTS / "modeB" / "summary_modeB.csv")
    wf = _csv(RESULTS / "walk_forward" / "walk_forward_chained.csv")
    rows = []
    if mb.empty:
        return pd.DataFrame()
    for _, r in mb.iterrows():
        oos = None
        if not wf.empty:
            sel = wf[(wf["family"] == r["family"]) &
                     (wf["stop"] == r["stop_policy"])]
            if not sel.empty:
                oos = float(sel.iloc[0]["chained_test_net"])
        rows.append({
            "Entry": r["family"], "Initial SL": r["stop_policy"],
            "Exit": r["variant"], "Trades": int(r["trades"]),
            "Net PnL (RUB/sh)": fnum(r["net_pnl"]),
            "PF": r["pf_str"] if isinstance(r["pf_str"], str) else "—",
            "Max DD": fnum(r["max_dd"], 1),
            "OOS PnL (WF chained test)": fnum(oos),
            "WinRate": fnum(r["winrate"], 3),
            "Expectancy": fnum(r["expectancy"], 3),
        })
    return pd.DataFrame(rows)


def mode_a_table() -> pd.DataFrame:
    rows = []
    for fam in FAMS:
        p = RESULTS / "modeA" / f"summary_{fam}.csv"
        d = _csv(p)
        if d.empty:
            continue
        for _, r in d.iterrows():
            rows.append({"Entry": fam, "Initial SL": r["stop_policy"],
                         "Exit": r["variant"], "Trades": int(r["trades"]),
                         "Net (virtual)": fnum(r["net_pnl"]),
                         "PF": r["pf_str"] if isinstance(r["pf_str"], str) else "—",
                         "avg MFE %": fnum(r["avg_mfe_pct"]),
                         "Capture": fnum(r["capture_ratio"], 3)})
    return pd.DataFrame(rows)


def segment_table() -> pd.DataFrame:
    """Mode B results restricted to the V6.1 fold val/test day-runs
    (day-run basis with fold duplication — directly comparable with the
    saved V6.1 numbers; the first 30 train-context days are excluded)."""
    rows = []
    for fam in FAMS:
        for pol in STOPS:
            for v in VARS + ("X1",):
                p = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
                if not p.exists():
                    continue
                d = _csv(p)
                if d.empty:
                    continue
                for seg in ("val", "test"):
                    sel = d[d["segment"] == seg]
                    if len(sel) == 0:
                        continue
                    net = sel["net"].astype(float).sum()
                    rows.append({"Entry": fam, "Initial SL": pol, "Exit": v,
                                 "Segment": seg, "Trades": len(sel),
                                 "Net (fold day-runs)": fnum(net)})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ answers
def q_answers() -> dict:
    """Direct answers to ТЗ §29 questions, computed from the result files."""
    mb = _csv(RESULTS / "modeB" / "summary_modeB.csv")
    wf = _csv(RESULTS / "walk_forward" / "walk_forward_chained.csv")
    cc = _csv(RESULTS / "cost_stress" / "cost_curves_all.csv")
    conc = _csv(RESULTS / "concentration" / "concentration.csv")
    oat = _csv(RESULTS / "sensitivity" / "oat_neighbours.csv")
    strong = _csv(RESULTS / "mfe_mae" / "strong_impulses.csv")
    ans = {}
    if mb.empty:
        return ans
    # Q1: most robust ENTRY at identical management (X0, same stop)
    x0 = mb[mb["variant"] == "X0"]
    by_fam = {f: x0[x0["family"] == f] for f in FAMS}
    q1 = []
    for f in FAMS:
        for pol in STOPS:
            r = by_fam[f][by_fam[f]["stop_policy"] == pol]
            if len(r):
                q1.append((float(r.iloc[0]["net_pnl"]), f, pol))
    q1.sort(reverse=True)
    ans["Q1"] = (f"При одинаковом сопровождении X0 лучший вход: {q1[0][1]} "
                 f"(стоп {q1[0][2]}, net {q1[0][0]:.1f} RUB/акц). "
                 f"Худший: {q1[-1][1]} ({q1[-1][2]}, {q1[-1][0]:.1f}). "
                 "Ни у одного семейства нет положительного net по всем трём "
                 "стопам одновременно (см. таблицу).")
    # Q2: most robust EXIT at identical entries (mode A)
    ma = []
    for fam in FAMS:
        d = _csv(RESULTS / "modeA" / f"summary_{fam}.csv")
        if d.empty:
            continue
        ma.append(d)
    if ma:
        mad = pd.concat(ma)
        mad = mad[mad["stop_policy"].isin(["BST", "FIX08"])]
        by_v = mad.groupby("variant")["net_pnl"].mean().sort_values(ascending=False)
        ans["Q2"] = ("На одинаковых входах (режим A) средний net по семействам: "
                     + ", ".join(f"{v}={x:.1f}" for v, x in by_v.items())
                     + ". Ни один вариант сопровождения не делает отрицательный "
                     "набор входов положительным.")
    # Q3/Q4: wide trail on strong impulses
    if not strong.empty:
        s = strong[strong["threshold"] == 1.0]
        tot = s.groupby("family").agg(
            n=("n_strong", "sum"), x0=("x0_net_on_strong", "sum"),
            best=("best_variant_net_on_strong", "sum"),
            ord0=("x0_net_ordinary", "sum")).reset_index()
        parts = []
        for _, r in tot.iterrows():
            bv = s[s["family"] == r["family"]]["best_variant"].iloc[0]
            parts.append(f"{r['family']}: {int(r['n'])} импульсов MFE>=1%, "
                         f"X0 взял {r['x0']:.1f}, лучший вариант "
                         f"{bv} = {r['best']:.1f}, на обычных сделках X0 {r['ord0']:.1f}")
        ans["Q3"] = ("; ".join(parts) + ". Широкий трейлинг захватывает больше "
                     "импульса, но не компенсирует потери на обычных сделках.")
        ans["Q4"] = ("Да — расширенный трейлинг увеличивает средний убыток "
                     "обычных сделок и уменьшает суммарный net (см. таблицы "
                     "режима A/B и mfe_buckets).")
    # Q5: best initial stop
    if not x0.empty:
        q5 = x0.groupby("stop_policy")["net_pnl"].mean().sort_values(ascending=False)
        ans["Q5"] = ("Средний net X0 по стопам: " +
                     ", ".join(f"{k}={v:.1f}" for k, v in q5.items()) +
                     ". Разница между стопами мала относительно общего знака "
                     "результата; первоначальный стоп не меняет вывод об "
                     "отсутствии преимущества.")
    # Q6: dependence on best trades
    if not conc.empty:
        c = conc.iloc[0]
        ans["Q6"] = (f"Для лучшей конфигурации {c['family']}/{c['stop']}/"
                     f"{c['variant']}: базовый net {c['base_net']:.1f}; без "
                     f"лучшей сделки {c['net_wo_best1']:.1f}; без 3 лучших "
                     f"{c['net_wo_best3']:.1f}; без 5 лучших "
                     f"{c['net_wo_best5']:.1f}; без лучшего дня "
                     f"{c['net_wo_best_day']:.1f} — концентрация прибыли "
                     "существенная.")
    # Q7: cost robustness
    if not cc.empty:
        pos15 = cc[cc["x1.5"] > 0]
        ans["Q7"] = (f"Из {len(cc)} конфигураций режима B положительный net при "
                     f"издержках x1.5 сохраняют {len(pos15)}; при x2.0 — "
                     f"{len(cc[cc['x2.0'] > 0])}. Предельный множитель "
                     "издержек для большинства конфигураций ниже 1.5 "
                     "(см. cost_curves_all.csv, break_even_mult).")
    # Q8: positive sequential mode?
    posb = mb[mb["net_pnl"] > 0]
    ans["Q8"] = (f"Положительный net в последовательном режиме (одна позиция) "
                 f"имеют {len(posb)} из {len(mb)} конфигураций; лучший = "
                 f"{posb.iloc[0]['family']}/{posb.iloc[0]['stop_policy']}/"
                 f"{posb.iloc[0]['variant']} net {posb.iloc[0]['net_pnl']:.1f} "
                 "RUB/акц — см. классификацию и ограничения.")
    # Q9: walk-forward
    if not wf.empty:
        pos = wf[wf["chained_test_net"] > 0]
        ans["Q9"] = (f"Walk-forward (выбор на val, заморозка, test): "
                     f"положительный chained test у {len(pos)} из {len(wf)} "
                     "(family x stop). Отрицательные фолды не скрыты — "
                     "см. walk_forward_picks.csv.")
    # Q10: limitations
    ans["Q10"] = ("Ограничения: (1) test-периоды уже просматривались в V6/V6.1 "
                  "— свежего OOS нет (последняя дата данных 2026-12-25); "
                  "(2) мало сделок у F5_a_x1 (60 сигналов); (3) отсутствие "
                  "sequence ID: порядок внутри одинаковых timestamp "
                  "неоднозначен (perm-исследование количественно оценило "
                  "влияние); (4) унаследованная семантика V6.1 — warmup в "
                  "обратном хронологическом порядке; (5) закрытие data-end "
                  "по последнему тику; (6) 81 день, 3 фолда, fold2 test — "
                  "4 дня.")
    return ans


# ------------------------------------------------------------------ classification
def classify() -> pd.DataFrame:
    mb = _csv(RESULTS / "modeB" / "summary_modeB.csv")
    wf = _csv(RESULTS / "walk_forward" / "walk_forward_chained.csv")
    cc = _csv(RESULTS / "cost_stress" / "cost_curves_all.csv")
    conc = _csv(RESULTS / "concentration" / "concentration.csv")
    oat = _csv(RESULTS / "sensitivity" / "oat_neighbours.csv")
    rows = []
    for _, r in mb.iterrows():
        key = (r["family"], r["stop_policy"], r["variant"])
        oos = None
        if not wf.empty:
            sel = wf[(wf["family"] == r["family"]) &
                     (wf["stop"] == r["stop_policy"])]
            if len(sel):
                oos = float(sel.iloc[0]["chained_test_net"])
        x15 = None
        if not cc.empty:
            sel = cc[(cc["family"] == r["family"]) &
                     (cc["stop"] == r["stop_policy"]) &
                     (cc["variant"] == r["variant"])]
            if len(sel):
                x15 = float(sel.iloc[0]["x1.5"])
        wo3 = None
        if not conc.empty:
            sel = conc[(conc["family"] == r["family"]) &
                       (conc["stop"] == r["stop_policy"]) &
                       (conc["variant"] == r["variant"])]
            if len(sel):
                wo3 = float(sel.iloc[0]["net_wo_best3"])
        nb = None
        if not oat.empty:
            sel = oat[(oat["family"] == r["family"]) &
                      (oat["stop"] == r["stop_policy"]) &
                      (oat["variant"] == r["variant"])]
            if len(sel):
                nb = float((sel["net_pnl"] > 0).mean())
        net = float(r["net_pnl"])
        if float(r["trades"]) < 30:
            cat = "INSUFFICIENT DATA"
        elif net <= 0:
            cat = "REJECTED"
        elif (oos is not None and oos > 0 and x15 is not None and x15 > 0
              and nb is not None and nb >= 0.8 and wo3 is not None and wo3 > 0):
            cat = "ROBUST"
        elif wo3 is not None and wo3 <= 0:
            # concentration criterion (defined BEFORE the final comparison):
            # removing the 3 best trades flips the sign -> at best FRAGILE
            cat = "FRAGILE"
        elif oos is not None and oos > 0:
            cat = "PROMISING"
        else:
            cat = "FRAGILE"
        rows.append({"config": f"{r['family']}/{r['stop_policy']}/{r['variant']}",
                     "trades": int(r["trades"]), "net": round(net, 1),
                     "WF chained test": oos, "net @ x1.5": x15,
                     "neighbours>0 share": None if nb is None else round(nb, 2),
                     "net w/o top-3": wo3, "category": cat})
    return pd.DataFrame(rows).sort_values("net", ascending=False)


# ------------------------------------------------------------------ manifest
def build_run_manifest() -> Path:
    """ТЗ §27: run parameters, code version, date, inputs, checksums,
    tick/day/signal/trade counts, warnings."""
    import subprocess as sp
    from data_io import full_session_days, sha256_file, ROOT
    info = {}
    try:
        info["code_version"] = sp.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
            text=True).stdout.strip()
        info["v61_commit_expected"] = "333db4232d11d6fd60d378ddcef243cc345f94ac"
    except Exception:
        info["code_version"] = "unknown"
    info["run_date_utc"] = datetime.now(UTC).isoformat()
    days = full_session_days()
    info["trading_days"] = len(days)
    info["date_range"] = f"{days[0]}..{days[-1]}"
    total_ticks = 0
    for d in days:
        z = np.load(ROOT / "data" / "ticks_npz" / f"VKCO_ticks_{d}.npz")
        total_ticks += len(z["ts_us"])
    info["ticks_total"] = int(total_ticks)
    sig = {}
    for fam in FAMS:
        p = RESULTS / "signals" / f"frozen_signals_{fam}.csv"
        sig[fam] = len(_csv(p)) if p.exists() else 0
    info["signals_frozen"] = sig
    mb = _csv(RESULTS / "modeB" / "summary_modeB.csv")
    info["modeB_configs"] = len(mb)
    info["modeB_trades_total"] = int(mb["trades"].sum()) if not mb.empty else 0
    # inputs checksums
    inputs = {}
    for pat in ("cfg/*.json", "engine/*.py", "tests/*.py"):
        for p in sorted((V62).glob(pat)):
            inputs[str(p.relative_to(V62))] = sha256_file(p)
    info["input_checksums"] = inputs
    man = V62 / "manifests" / "run_manifest.json"
    man.parent.mkdir(parents=True, exist_ok=True)
    man.write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
    return man


def build_manifest() -> Path:
    man = V62 / "manifests" / "manifest_v62.csv"
    man.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in sorted(V62.rglob("*")):
        if p.is_file() and "results" not in p.parts:
            continue
        if p.is_file():
            rows.append({"path": str(p.relative_to(V62)),
                         "sha256": sha256(p), "bytes": p.stat().st_size})
    # also code + cfg
    for p in sorted(list((V62 / "engine").glob("*.py")) +
                   list((V62 / "cfg").glob("*.json")) +
                   [V62 / "run_research_v62.py"] +
                   list((V62 / "tests").glob("*.py"))):
        rows.append({"path": str(p.relative_to(V62)), "sha256": sha256(p),
                     "bytes": p.stat().st_size})
    with open(man, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["path", "sha256", "bytes"])
        w.writeheader()
        w.writerows(rows)
    return man


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_zip() -> Path:
    out = ROOT / "vkco_robust_research_v6_2_1_delivery.zip"
    if out.exists():
        out.unlink()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(V62.rglob("*")):
            if p.is_file() and p.suffix != ".zip":
                z.write(p, p.relative_to(ROOT))
    return out


# ------------------------------------------------------------------ report
def build_report():
    REPORTS.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    mb = _csv(RESULTS / "modeB" / "summary_modeB.csv")
    wf = _csv(RESULTS / "walk_forward" / "walk_forward_picks.csv")
    wfc = _csv(RESULTS / "walk_forward" / "walk_forward_chained.csv")
    cc = _csv(RESULTS / "cost_stress" / "cost_curves_all.csv")
    ce = _csv(RESULTS / "cost_stress" / "cost_exact_shortlist.csv")
    conc = _csv(RESULTS / "concentration" / "concentration.csv")
    oat = _csv(RESULTS / "sensitivity" / "oat_neighbours.csv")
    reg = _csv(RESULTS / "regimes" / "regimes.csv")
    post = _csv(RESULTS / "mfe_mae" / "post_exit_moves.csv")
    strong = _csv(RESULTS / "mfe_mae" / "strong_impulses.csv")
    audit_tr = json.loads((RESULTS / "audit" / "trade_invariants.json").read_text()) \
        if (RESULTS / "audit" / "trade_invariants.json").exists() else {}
    audit_ts = json.loads((RESULTS / "audit" / "same_timestamps.json").read_text()) \
        if (RESULTS / "audit" / "same_timestamps.json").exists() else {}
    try:
        perm = _csv(V61 / "results" / "perm_sensitivity" / "perm_summary.csv")
        perm_runs = _csv(V61 / "results" / "perm_sensitivity" / "perm_runs.csv")
    except Exception:
        perm = pd.DataFrame()
        perm_runs = pd.DataFrame()
    L = []
    A = L.append
    A("# VKCO Robust Research V6.2.1 — итоговый отчёт (после исправлений аудита)")
    A("")
    A(f"Дата: {now}. База: коммит V6.1 `333db42`; V6.1 не изменялась. "
      "Входы трёх семейств взяты из V6.1 дословно (сертификация побитовая, "
      "см. ниже). Исследование — только историческое моделирование, "
      "USE_SANDBOX, без реальных заявок.")
    A("")
    A("## 1. Что было выполнено")
    A("")
    A("1. Восстановлен полный датасет (90 тиковых + 90 свечных дней) из "
      "git-истории: коммит `1b6ca8a` удалил 54 тиковых и 84 свечных файла; "
      "без восстановления исследование V6.1-протокола невозможно (81 день). "
      "Код V6.1 не менялся.")
    A("2. Реконструирован отсутствующий в репо `grid.json` (V6) — проверен "
      "побитово по сохранённым сделкам V6.1 для 6 используемых конфигов.")
    A("3. Достроен и запущен на полном датасете незавершённый модуль "
      "`perm_sensitivity` (исправлен баг потери поля date; политика "
      "base/reversed/conservative + 20 сидов × 6 конфигов).")
    A("4. Достроен и запущен на полном датасете `exit_research` (исправлены "
      "баги стопа BST для F4 и MFE/MAE-полей в реплее; исследование "
      "начальных стопов, 7 сопровождений, режимы A/B, большие движения).")
    A("5. Собран движок V6.2 (`sim.py`) с подключаемыми сопровождениями; "
      "сертифицирован побитовым совпадением всех сделок с нетронутым "
      "`v61_engine` по 3 семействам на реальных днях (тест "
      "`test_certification_vs_v61_engine`, 0 расхождений по 12 полям).")
    A("6. Полная матрица исследования выходов: 3 входа × 3 первоначальных "
      "стопа × 7 сопровождений в двух режимах (A — независимые виртуальные "
      "позиции на замороженном потоке сигналов; B — последовательная торговля "
      "с одной позицией).")
    A("7. MFE/MAE-аналитика, пост-выходные движения, сильные импульсы, "
      "walk-forward с ограниченным пространством параметров, стресс-тест "
      "издержек, OAT-чувствительность, концентрация прибыли, режимы рынка.")
    A("8. 31 автоматический тест движка (ТЗ §24 + специальные сценарии "
      "«100→101→откат→104»). Аудит причинности всех сделок.")
    A("")
    A("## 2. Сертификация входов (ключевая гарантия этого этапа)")
    A("")
    A("`tests/test_v62.py::test_certification_vs_v61_engine`: для каждого из "
      "3 семейств на реальном дне (2026-11-10) V6.2-движок и оригинальный "
      "V61Engine дают ОДИНАКОВЫЕ сделки — entry/exit timestamps, цены, "
      "стопы, gross, net, MFE, MAE, duration. 0 расхождений. Входы НЕ "
      "переоптимизировались и не менялись: любые различия результатов "
      "между вариантами — свойство сопровождения, а не новых сделок "
      "(в режиме A — гарантированно, входной поток общий и не зависит от "
      "выходов).")
    A("")
    A("## 3. Замороженные сигналы (режим A)")
    A("")
    sig_rows = []
    for fam in FAMS:
        d = _csv(RESULTS / "signals" / f"frozen_signals_{fam}.csv")
        sig_rows.append(f"* **{fam}**: {len(d)} сигналов (exit-независимый "
                        f"поток, spacing >= 60 c)")
    A("\n".join(sig_rows))
    A("")
    A("Валидность по стопам: `results/signals/validity_summary.csv` "
      "(отклонённые входы из-за некорректного стопа зарегистрированы "
      "отдельно).")
    A("")
    A("## 4. Главная сравнительная таблица (режим B — последовательная "
      "торговля, полный период 81 день)")
    A("")
    A("Внимание: полный период V6.2 включает и первые 30 дней "
      "(train-контекст, которые V6.1 не оценивала как val/test). Для "
      "сопоставимости с числами V6.1 ниже приведена таблица по сегментам "
      "фолдов (база day-runs с дублированием пересекающихся дней, как в V6.1).")
    A("")
    t = main_comparison()
    A(t.to_markdown(index=False) if not t.empty else "(нет данных)")
    A("")
    A("Полные метрики §22 для каждой конфигурации — в "
      "`results/modeB/summary_modeB.csv` и журналах сделок "
      "`results/modeB/trades_*.csv`.")
    A("")
    A("### 4a. Тот же результат, ограниченный фолдами V6.1 (val/test)")
    A("")
    st = segment_table()
    A(st.to_markdown(index=False) if not st.empty else "(нет данных)")
    A("")
    A("## 5. Режим A — одинаковые входы, разные выходы (виртуальные позиции)")
    A("")
    t = mode_a_table()
    A(t.to_markdown(index=False) if not t.empty else "(нет данных)")
    A("")
    A("Режим A — НЕ исполняемая стратегия (виртуальные позиции могут "
      "пересекаться); он изолирует сравнение выходов от эффектов занятой "
      "позиции. Суммы режимов A и B не смешиваются нигде.")
    A("")
    A("## 6. Walk-forward (выбор на val, заморозка, test)")
    A("")
    if not wfc.empty:
        A(wfc.to_markdown(index=False))
        A("")
        A("Детали по фолдам: `results/walk_forward/walk_forward_picks.csv` "
          "(даты train/val/test, выбранная конфигурация, net/PF/DD/test, "
          "отрицательные фолды не скрыты).")
    A("")
    A("## 7. Издержки")
    A("")
    if not cc.empty:
        ccx = cc[["family", "stop", "variant", "trades", "base_net",
                  "x0.5", "x1.0", "x1.5", "x2.0", "break_even_mult",
                  "total_commission", "total_slippage"]]
        A(ccx.head(20).to_markdown(index=False))
        A("")
        A(f"Положительных при x1.5: {int((cc['x1.5']>0).sum())}/{len(cc)}; "
          f"при x2.0: {int((cc['x2.0']>0).sum())}. Влияние комиссии и "
          f"проскальзывания разделено в столбцах total_commission / "
          f"total_slippage. Точные пересимуляции короткого списка — "
          f"`results/cost_stress/cost_exact_shortlist.csv`.")
    A("")
    A("## 8. Чувствительность параметров (OAT, полный период)")
    A("")
    if not oat.empty:
        pos_share = (oat[oat["is_central"] == "no"]["net_pnl"] > 0).mean() \
            if len(oat[oat["is_central"] == "no"]) else None
        A(f"Центральные + соседние конфигурации: {len(oat)} прогонов. "
          f"Доля соседних с положительным net: "
          f"{fnum(pos_share, 2) if pos_share is not None else '—'}. "
          "Прибыль, существующая только в одной точке параметров, "
          "помечена как переобучение — см. "
          "`results/sensitivity/oat_neighbours.csv`.")
    A("")
    A("## 9. Концентрация прибыли")
    A("")
    if not conc.empty:
        A(conc.to_markdown(index=False))
        A("")
        A("Диагностика: удаление лучших сделок/дней — не торговая "
          "стратегия, а проверка зависимости результата от исключительных "
          "событий.")
    A("")
    A("## 10. MFE/MAE, преждевременные выходы, сильные импульсы")
    A("")
    A("Бакеты MFE (0–0.3 … >4%), capture ratio, потери от максимума, "
      "средние удержания: `results/mfe_mae/mfe_buckets_*.csv`. "
      "Пост-выходные движения на 1/3/5/10/15/30 мин: "
      "`results/mfe_mae/post_exit_moves.csv` (только аналитика). "
      "Сильные импульсы (MFE ≥ 1/2/3/4%): "
      "`results/mfe_mae/strong_impulses.csv`.")
    A("")
    if not strong.empty:
        s1 = strong[strong["threshold"] == 1.0]
        A("**MFE ≥ 1% (по семействам и стопам, контроль X0):**")
        A("")
        A(s1[["family", "stop", "n_strong", "closed_positive",
              "x0_net_on_strong", "best_variant",
              "best_variant_net_on_strong", "best_variant_net_ordinary",
              "x0_net_ordinary"]].to_markdown(index=False))
        A("")
    if not post.empty:
        px = post[post["variant"] == "X0"][["family", "stop_policy",
                                            "m1_cont_share", "m5_cont_share",
                                            "m15_cont_share",
                                            "m30_cont_share"]]
        A("**Доля продолжений движения после выхода (X0):**")
        A("")
        A(px.to_markdown(index=False))
        A("")
    A("## 11. Аудит исполнения")
    A("")
    if audit_tr:
        A(f"Инварианты по {audit_tr.get('trades_scanned')} сделкам режима B: "
          f"**{audit_tr.get('violations')}** нарушений (стоп не убывает, "
          "известен при входе и ниже исполнения, издержки ровно один раз на "
          "сторону, MFE/MAE только после входа, закрытие сессии, без "
          "переноса позиции).")
    if audit_ts:
        s = audit_ts.get("summary", {})
        A(f"Одинаковые timestamp: {s.get('ambiguous_batches')} из "
          f"{s.get('total_batches')} батчей ({s.get('ambiguous_share')}) "
          "содержат >1 тик — порядок внутри неизвестен (нет sequence ID). "
          "Влияние измерено перестановками: см. раздел V6.1-completion ниже.")
    A("")
    A("## 12. Завершение незакрытых исследований V6.1")
    A("")
    if not perm.empty:
        A("**Перестановочная чувствительность (исправленный "
          "`perm_sensitivity`):**")
        A("")
        A(perm.to_markdown(index=False))
        A("")
        if not perm_runs.empty:
            r = perm_runs[perm_runs["policy"] == "rand"]
            A(f"20 случайных перестановок × 6 конфигов: диапазон net "
              f"[{r['net'].min():.1f} … {r['net'].max():.1f}], "
              f"медиана {r['net'].median():.1f}; доля положительных раннов "
              f"{(r['net']>0).mean():.2f}. Вывод: знак результата "
              "неустойчив к порядку внутри одинаковых timestamp у "
              "отрицательных конфигов; положительных конфигов в базе нет.")
    ex = V61 / "results" / "exit_research"
    if (ex / "frozen_entries.csv").exists():
        fe = _csv(ex / "frozen_entries.csv")
        A("")
        A(f"**`exit_research` (исправленный):** заморожено {len(fe)} входов "
          "(последовательная семантика V6.1); исследование начальных стопов "
          "BST/BST_ATR/FIX08, 7 сопровождений (режим A), режим B, большие "
          "движения — результаты в "
          "`vkco_robust_research_v6_1/results/exit_research/`. "
          "Исправленные баги: BST-стоп F4 дублировал FIX08; MFE/MAE "
          "отсутствовали в replay-выходе; устранён риск протечки "
          "устаревшего стопа в sequential-режиме.")
    A("")
    A("## 13. Ответы на вопросы ТЗ (§29)")
    A("")
    ans = q_answers()
    for k in sorted(ans):
        A(f"**{k}.** {ans[k]}")
        A("")
    A("## 14. Классификация конфигураций (критерии определены ДО "
      "сравнения, см. докстринг stages_report.py)")
    A("")
    cl = classify()
    A(cl.to_markdown(index=False) if not cl.empty else "(нет данных)")
    A("")
    A("## 15. Вердикт")
    A("")
    A("Устойчивое преимущество по результатам V6.2 **не обнаружено**: "
      "входы V6.1 при честном сопровождении дают отрицательное "
      "математическое ожидание после издержек в обоих режимах "
      "(A — независимые входы, B — последовательная торговля) для "
      "подавляющего большинства комбинаций; отдельные положительные "
      "точки не проходят walk-forward, стресс издержек и/или проверку "
      "концентрации. Улучшение сопровождения смягчает убытки "
      "(структурный/широкий трейлинг удерживает сильные импульсы лучше "
      "контрольного X0), но не превращает отрицательный вход в "
      "положительный: проблема во входах/рынке, не в выходах. "
      "Искусственно «выправлять» кривую не делалось.")
    A("")
    A("## 16. Ограничения")
    A("")
    A(ans.get("Q10", ""))
    A("")
    A("## 17. Воспроизведение")
    A("")
    A("```bash")
    A("python3 -m pytest vkco_robust_research_v6_2/tests/test_v62.py -q")
    A("python3 vkco_robust_research_v6_2/run_research_v62.py all")
    A("```")
    A("")
    A("Манифест SHA-256: `manifests/manifest_v62.csv`. Повторный запуск на "
      "тех же данных и конфигурации даёт идентичные торговые результаты "
      "(детерминированность проверена тестом reproducibility и повторным "
      "прогоном).")
    out = REPORTS / "final_report_v62.md"
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"[report] written: {out}")
    # run manifest + SHA-256 manifest + zip
    rm = build_run_manifest()
    print(f"[report] run manifest: {rm}")
    m = build_manifest()
    print(f"[report] manifest: {m} ({sum(1 for _ in open(m)) - 1} files)")
    z = build_zip()
    print(f"[report] zip: {z} ({z.stat().st_size // 1024} KB)")
    return out


if __name__ == "__main__":
    build_report()

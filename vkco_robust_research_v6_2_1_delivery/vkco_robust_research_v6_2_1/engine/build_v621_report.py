"""V6.2.1 final report builder — comparison tables, F4/F5 deep dive,
cost-model verification, FINAL_AUDIT_V621.md and the delivery ZIP.

Everything here is produced from the two RESULT TREES:
  V6.2   : <repo>/vkco_robust_research_v6_2/results   (untouched)
  V6.2.1 : <repo>/vkco_robust_research_v6_2_1/results (this re-run)
"""
from __future__ import annotations

import csv
import json
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ENG = Path(__file__).resolve().parent
V621 = ENG.parent
ROOT = ENG.parents[1]
R62 = ROOT / "vkco_robust_research_v6_2" / "results"
R621 = V621 / "results"
CMP = R621 / "comparison"

FAMS = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOPS = ("BST", "BST_ATR", "FIX08")
VARS = ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1")
POSITIVE_CONFIGS = [("F4_n60_x1", "BST_ATR", "X1"), ("F5_a_x1", "FIX08", "X1")]


def read_csv(p: Path) -> pd.DataFrame:
    if not p.exists():
        return pd.DataFrame()
    return pd.read_csv(p, encoding="utf-8-sig")


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def iso_week(ts: str) -> str:
    d = datetime.fromisoformat(ts)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ================================================================ comparisons
def compare_mode(kind: str) -> pd.DataFrame:
    """kind: 'B' (summary_modeB.csv) or 'A' (summary_{fam}.csv)."""
    rows = []
    for fam in FAMS:
        if kind == "B":
            a = read_csv(R62 / "modeB" / "summary_modeB.csv")
            b = read_csv(R621 / "modeB" / "summary_modeB.csv")
            key = ["family", "stop_policy", "variant"]
            a = a[a["family"] == fam]
            b = b[b["family"] == fam]
        else:
            a = read_csv(R62 / "modeA" / f"summary_{fam}.csv")
            b = read_csv(R621 / "modeA" / f"summary_{fam}.csv")
            key = ["family", "stop_policy", "variant"]
        m = a.merge(b, on=key, how="outer", suffixes=("_v62", "_v621"),
                    indicator=True)
        for _, r in m.iterrows():
            rows.append({
                "family": r["family"], "stop": r["stop_policy"],
                "variant": r["variant"],
                "trades_v62": _num(r.get("trades_v62")),
                "trades_v621": _num(r.get("trades_v621")),
                "net_v62": _num(r.get("net_pnl_v62")),
                "net_v621": _num(r.get("net_pnl_v621")),
                "delta_net": (round(_num(r.get("net_pnl_v621"), 0)
                                    - _num(r.get("net_pnl_v62"), 0), 4)
                              if _num(r.get("net_pnl_v62")) is not None
                              and _num(r.get("net_pnl_v621")) is not None
                              else None),
                "pf_v62": r.get("pf_str_v62"), "pf_v621": r.get("pf_str_v621"),
                "max_dd_v62": _num(r.get("max_dd_v62")),
                "max_dd_v621": _num(r.get("max_dd_v621")),
                "winrate_v62": _num(r.get("winrate_v62")),
                "winrate_v621": _num(r.get("winrate_v621")),
                "expectancy_v62": _num(r.get("expectancy_v62")),
                "expectancy_v621": _num(r.get("expectancy_v621")),
            })
    df = pd.DataFrame(rows)
    if kind == "B":
        # rejected signals per (family, stop) from validity summaries
        rej = {}
        for tag, base in (("v62", R62), ("v621", R621)):
            p = base / "signals" / "validity_summary.csv"
            v = read_csv(p)
            for _, r in v.iterrows():
                rej[(r["family"], r["stop_policy"], tag)] = int(
                    r["rejected_invalid_stop"])
        df["rejected_signals_v62"] = [
            rej.get((r["family"], r["stop"], "v62")) for _, r in df.iterrows()]
        df["rejected_signals_v621"] = [
            rej.get((r["family"], r["stop"], "v621")) for _, r in df.iterrows()]
        df["mode"] = "B_sequential"
    else:
        df["mode"] = "A_virtual"
    return df


def compare_walk_forward() -> pd.DataFrame:
    a = read_csv(R62 / "walk_forward" / "walk_forward_picks.csv")
    b = read_csv(R621 / "walk_forward" / "walk_forward_picks.csv")
    cols = ["fold", "family", "stop", "picked_variant", "picked_params",
            "val_net", "val_trades", "val_days", "test_days", "test_trades",
            "test_net", "test_pf", "test_max_dd", "test_expectancy"]
    a = a[[c for c in cols if c in a.columns]].add_suffix("_v62")
    b = b[[c for c in cols if c in b.columns]].add_suffix("_v621")
    m = a.merge(b, left_on=["fold_v62", "family_v62", "stop_v62"],
                right_on=["fold_v621", "family_v621", "stop_v621"],
                how="outer")
    if "test_net_v62" in m and "test_net_v621" in m:
        m["delta_test_net"] = (m["test_net_v621"] - m["test_net_v62"]).round(4)
    return m


def compare_cost() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(shortlist comparison, analytic-vs-exact verification incl. 1.0x)."""
    ex = read_csv(R621 / "cost_stress" / "cost_exact_shortlist.csv")
    an = read_csv(R621 / "cost_stress" / "cost_curves_all.csv")
    # NOTE: column-name collision handling after merge: "trades" exists on
    # both sides -> suffixed; "net_pnl"/"pf_str"/"max_dd"/"winrate" exist
    # only on the exact side -> NOT suffixed; analytic x-cols are x0.5..x2.0.
    m = ex.merge(an, on=["family", "stop", "variant"], how="left",
                 suffixes=("_exact", "_analytic"))
    out = []
    for _, r in m.iterrows():
        mult = _num(r["mult"])
        col = {0.5: "x0.5", 1.0: "x1.0", 1.5: "x1.5", 2.0: "x2.0"}.get(mult)
        exact_net = r.get("net_pnl")
        exact_trades = r.get("trades_exact")
        an_net = r.get(col) if col else None
        out.append({
            "family": r["family"], "stop": r["stop"], "variant": r["variant"],
            "mult": mult,
            "exact_trades": exact_trades,
            "exact_net": exact_net,
            "exact_pf": r.get("pf_str"),
            "exact_max_dd": r.get("max_dd"),
            "exact_winrate": r.get("winrate"),
            "rejected_entries_total": r.get("rejected_entries_total"),
            "analytic_net": an_net,
            "analytic_minus_exact": (round(_num(an_net) - _num(exact_net), 4)
                                     if _num(an_net) is not None
                                     and _num(exact_net) is not None else None),
            "analytic_trades_v62_tradeset": r.get("trades_analytic"),
            "analytic_base_net_on_v62_tradeset": r.get("base_net"),
        })
    return pd.DataFrame(out), an


def verify_analytic_1x(an: pd.DataFrame) -> pd.DataFrame:
    """For every Mode B combo: analytic curve at 1.0x must equal base_net
    (numerical tolerance); deviations explained per row."""
    rows = []
    for _, r in an.iterrows():
        base = _num(r["base_net"])
        x10 = _num(r["x1.0"])
        dev = None if (base is None or x10 is None) else round(x10 - base, 4)
        rows.append({"family": r["family"], "stop": r["stop"],
                     "variant": r["variant"],
                     "trades": r["trades"], "base_net": base,
                     "analytic_x1.0": x10, "deviation": dev,
                     "within_tolerance": (dev is not None and abs(dev) <= 0.01
                                          * max(1.0, abs(base) / 100 + 1))})
    return pd.DataFrame(rows)


def compare_sensitivity() -> pd.DataFrame:
    a = read_csv(R62 / "sensitivity" / "oat_neighbours.csv")
    b = read_csv(R621 / "sensitivity" / "oat_neighbours.csv")
    if a.empty:
        a = pd.DataFrame(columns=["family", "stop", "variant", "params",
                                  "trades", "net_pnl"])
    a = a[["family", "stop", "variant", "params", "trades", "net_pnl"]] \
        .rename(columns={"trades": "trades_v62", "net_pnl": "net_v62"})
    b = b[["family", "stop", "variant", "params", "trades", "net_pnl",
           "is_central", "delta_net_vs_central", "expectancy"]] \
        .rename(columns={"trades": "trades_v621", "net_pnl": "net_v621"})
    m = a.merge(b, on=["family", "stop", "variant", "params"], how="outer")
    m["delta_net"] = (m["net_v621"] - m["net_v62"]).round(4)
    return m


# ================================================================ F4/F5 deep dive
def trade_level(path: Path, fam, pol, v) -> pd.DataFrame:
    return read_csv(path / "modeB" / f"trades_{fam}_{pol}_{v}.csv")


def f4_f5_deepdive() -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = []
    conc_rows = []
    for fam, pol, v in POSITIVE_CONFIGS:
        a = trade_level(R62, fam, pol, v)
        b = trade_level(R621, fam, pol, v)
        sig_a = read_csv(R62 / "signals" / f"frozen_signals_{fam}.csv")
        sig_b = read_csv(R621 / "signals" / f"frozen_signals_{fam}.csv")
        ea = set(a["entry_ts"]) if not a.empty else set()
        eb = set(b["entry_ts"]) if not b.empty else set()
        # stops compared ON KEPT ENTRY TIMESTAMPS (same ts in both runs)
        sa = dict(zip(a["entry_ts"], a["initial_stop"].round(4))) \
            if not a.empty else {}
        sb = dict(zip(b["entry_ts"], b["initial_stop"].round(4))) \
            if not b.empty else {}
        common_ts = set(sa) & set(sb)
        stop_changed = sum(1 for ts in common_ts if sa[ts] != sb[ts])
        stops_kept_same = len(common_ts) - stop_changed
        row = {
            "config": f"{fam}/{pol}/{v}",
            "signals_v62": len(sig_a), "signals_v621": len(sig_b),
            "entries_v62": len(a), "entries_v621": len(b),
            "entries_kept_same_ts": len(ea & eb),
            "entries_only_v62": len(ea - eb),
            "entries_only_v621": len(eb - ea),
            "entry_times_unchanged_share": (round(len(ea & eb) / len(ea), 4)
                                            if ea else None),
            "common_entry_ts": len(common_ts),
            "stops_changed_on_common_ts": stop_changed,
            "stops_same_on_common_ts": stops_kept_same,
            "net_v62": round(float(a["net"].sum()), 4) if not a.empty else None,
            "net_v621": round(float(b["net"].sum()), 4) if not b.empty else None,
            "net_delta": (round(float(b["net"].sum()) - float(a["net"].sum()), 4)
                          if not a.empty and not b.empty else None),
            "pf_v62": (read_csv(R62 / "modeB" / "summary_modeB.csv")
                       .query("family==@fam and stop_policy==@pol and variant==@v")
                       ["pf_str"].iloc[0] if not a.empty else None),
            "pf_v621": (read_csv(R621 / "modeB" / "summary_modeB.csv")
                        .query("family==@fam and stop_policy==@pol and variant==@v")
                        ["pf_str"].iloc[0] if not b.empty else None),
        }
        rows.append(row)
        # concentration for the V6.2.1 config
        if not b.empty:
            nets = sorted(b["net"].astype(float).tolist(), reverse=True)
            base = sum(nets)
            day_n = b.groupby(b["entry_ts"].str[:10])["net"].sum() \
                     .sort_values(ascending=False)
            week_n = b.groupby(b["entry_ts"].map(iso_week))["net"].sum() \
                      .sort_values(ascending=False)
            conc_rows.append({
                "config": row["config"], "trades": len(b),
                "base_net_v621": round(base, 4),
                "net_wo_best_trade": round(base - nets[0], 4),
                "net_wo_best3_trades": round(base - sum(nets[:3]), 4),
                "net_wo_best_day": round(base - day_n.iloc[0], 4),
                "net_wo_best_week": round(base - week_n.iloc[0], 4),
                "best_trade": round(nets[0], 4),
                "best_day_net": round(day_n.iloc[0], 4),
                "best_week_net": round(week_n.iloc[0], 4),
                "best_trade_share_of_positive": round(
                    nets[0] / sum(x for x in nets if x > 0), 4)
                    if sum(x for x in nets if x > 0) > 0 else None,
            })
            # same concentration for the V6.2 baseline
            if not a.empty:
                nets_a = sorted(a["net"].astype(float).tolist(), reverse=True)
                base_a = sum(nets_a)
                day_a = a.groupby(a["entry_ts"].str[:10])["net"].sum() \
                         .sort_values(ascending=False)
                week_a = a.groupby(a["entry_ts"].map(iso_week))["net"].sum() \
                          .sort_values(ascending=False)
                conc_rows.append({
                    "config": row["config"] + " [V6.2]",
                    "trades": len(a), "base_net_v621": round(base_a, 4),
                    "net_wo_best_trade": round(base_a - nets_a[0], 4),
                    "net_wo_best3_trades": round(base_a - sum(nets_a[:3]), 4),
                    "net_wo_best_day": round(base_a - day_a.iloc[0], 4),
                    "net_wo_best_week": round(base_a - week_a.iloc[0], 4),
                    "best_trade": round(nets_a[0], 4),
                    "best_day_net": round(day_a.iloc[0], 4),
                    "best_week_net": round(week_a.iloc[0], 4),
                    "best_trade_share_of_positive": round(
                        nets_a[0] / sum(x for x in nets_a if x > 0), 4)
                        if sum(x for x in nets_a if x > 0) > 0 else None,
                })
    return pd.DataFrame(rows), pd.DataFrame(conc_rows)


# ================================================================ main
def main():
    CMP.mkdir(parents=True, exist_ok=True)
    reports = V621 / "reports"
    reports.mkdir(exist_ok=True)

    dfB = compare_mode("B")
    dfA = compare_mode("A")
    dfB.to_csv(CMP / "modeB_comparison.csv", index=False, encoding="utf-8-sig")
    dfA.to_csv(CMP / "modeA_comparison.csv", index=False, encoding="utf-8-sig")

    dfWF = compare_walk_forward()
    dfWF.to_csv(CMP / "walk_forward_comparison.csv", index=False,
                encoding="utf-8-sig")

    dfCost, an = compare_cost()
    dfCost.to_csv(CMP / "cost_stress_comparison.csv", index=False,
                  encoding="utf-8-sig")
    dfVer = verify_analytic_1x(an)
    dfVer.to_csv(CMP / "cost_analytic_1x_verification.csv", index=False,
                 encoding="utf-8-sig")

    dfSens = compare_sensitivity()
    dfSens.to_csv(CMP / "sensitivity_comparison.csv", index=False,
                  encoding="utf-8-sig")

    dfDeep, dfConc = f4_f5_deepdive()
    dfDeep.to_csv(CMP / "f4_f5_deepdive.csv", index=False, encoding="utf-8-sig")
    dfConc.to_csv(CMP / "f4_f5_concentration.csv", index=False,
                  encoding="utf-8-sig")

    print("[v621-report] comparison tables written to", CMP)
    write_final_audit()
    write_repro_instructions()
    build_zip()
    return dfB, dfA, dfWF, dfCost, dfVer, dfSens, dfDeep, dfConc





# ================================================================ final audit md
def write_final_audit() -> Path:
    import subprocess
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    L = []
    A = L.append
    A("# FINAL_AUDIT_V621 — итоговый отчёт V6.2.1")
    A("")
    A(f"Дата: {now}. База: V6.2 (коммит `fa7608f91bfa58e425bbd6f6269f8c94017594f8`), "
      f"V6.2 и её результаты НЕ изменялись. Все вычисления — историческое "
      f"моделирование на данных VKCO, виртуальные сделки, без реальных заявок.")
    A("")
    A("## 1. Подтверждённые дефекты")
    A("")
    A("| # | Дефект | Статус | Доказательство |")
    A("|---|--------|--------|----------------|")
    A("| 1 | `prior_trading_days()` возвращала дни прогрева в ОБРАТном хронологическом порядке (день-1, день-2, ...); все потребители скармливали их в этом порядке последовательным индикаторам (SuperTrend, MACD, история баров F4/ATR/swing) | ПОДТВЕРЖДЁН (код + тест) | чтение кода; тест `test_chronological_warmup*` в `tests/test_v621.py` |")
    A("| 2 | `unit_cost_exact()` распаковывала `_, tr = run_sequential_day(...)`, т.е. собирала ОТКЛОНЁННЫЕ входы вместо совершённых сделок | ПОДТВЕРЖДЁН (код + артефакт) | контракт `run_sequential_day -> (trades, rejects)`; в поставке V6.2 `results/cost_stress/cost_exact_shortlist.csv` — все строки `trades=0` |")
    A("| 3 | `unit_sens()` — та же ошибка распаковки | ПОДТВЕРЖДЁН (код + артефакт + checkpoint) | `engine/checkpoints.jsonl` V6.2: записи `sens ... \"net\": null`; `results/sensitivity/oat_neighbours.csv` — все `trades=0` |")
    A("| 4 | (найдено дополнительно при аудите §6) `stages_robust.stage_sensitivity()` искала результаты `run_tasks()` по сырым dict-параметрам, тогда как `run_tasks()` ключует по JSON-строке — все lookups промахивались, `trades=0` | ПОДТВЕРЖДЁН (код + артефакт) | тот же нулевой `oat_neighbours.csv` при корректной распаковке в `_wf_worker`; тест `test_run_tasks_keys_are_json_strings` |")
    A("| 5 | (найдено дополнительно) `stages_robust.stage_cost_stress()` вызывала `_parse_modeb_filename`, определённую ТОЛЬКО в `run_remaining.py` — путь cost в stages-раннере падал с NameError и не мог выполниться никогда (`run_research_v62.py cost` в V6.2 неработоспособен) | ПОДТВЕРЖДЁН (код + воспроизведение) | NameError при запуске `stages_robust.py cost` на коде V6.2; кривые V6.2 построены только chunked-раннером |")
    A("| 6 | (найдено дополнительно) в той же `stage_cost_stress()` результаты `run_tasks()` (ключ из 6 элементов с `day`) распаковывались как 5-элементные → ValueError; при этом метрики считались бы ПО ДНЯМ, а не по конфигурации | ПОДТВЕРЖДЁН (код + воспроизведение) | строка 283 V6.2; ValueError при исправлении #5; в V6.2.1 сделки агрегируются по (config, mult) |")
    A("")
    A("Дефекты #2 и #3/№4 объясняют один и тот же симптом (нулевые таблицы) "
      "в двух независимых путях вычислений: chunked-раннер и stages-раннер.")
    A("")
    A("## 2. Где находились ошибки")
    A("")
    A("- `engine/data_io.py::prior_trading_days` — обратный обход дат с добавлением в список в порядке обхода.")
    A("- `engine/run_remaining.py::unit_cost_exact` (строка `_, tr = ...`).")
    A("- `engine/run_remaining.py::unit_sens` (строка `_, tr = ...`).")
    A("- `engine/stages_robust.py::stage_sensitivity` (несоответствие типов ключей dict vs JSON-строка).")
    A("- `engine/stages_robust.py::stage_cost_stress` — отсутствующая функция `_parse_modeb_filename` (дефект #5) и распаковка 6-ключа как 5-элементного (дефект #6); оба найдены при восстановительном прогоне stages-раннера.")
    A("Потребители прогрева, получавшие обратный порядок: `sim.py::DaySim.__init__`, "
      "`studies.py::BarContext.__init__` и `freeze_family`, `run_remaining.py::_freeze_fam/_seq_day/run_perm_one`, "
      "`stages_charts.py` (BarContext), `stages_x1_supplement.py`, `cert_smoke.py`, тесты сертификации.")
    A("")
    A("## 3. Какие файлы изменены (только в vkco_robust_research_v6_2_1/)")
    A("")
    A("| Файл | Изменение |")
    A("|------|-----------|")
    A("| `engine/data_io.py` | FIX #1: `prior_trading_days` возвращает строгий хронологический порядок (старые -> новые) |")
    A("| `engine/run_remaining.py` | FIX #2: `tr, rejects = run_sequential_day(...)` в `unit_cost_exact`; обязательный контрольный прогон 1.0x с остановкой при несовпадении с Mode B; FIX #3: то же в `unit_sens` + центральный вариант обязан воспроизводить Mode B; отклонённые входы сохраняются отдельно (`rejected_entries_total`); вывод дельты от центрального варианта; выходы perm/exit_research перенаправлены в каталог V6.2.1 (изоляция результатов V6.1) |")
    A("| `engine/stages_robust.py` | FIX #4: lookup по JSON-ключу в `stage_sensitivity`; FIX #5: `_parse_modeb_filename` добавлена в модуль; FIX #6: корректная агрегация точного cost-прогонов по (config, mult); дельта от центрального варианта; добавлен обязательный контроль 1.0x == Mode B |")
    A("| `engine/stages_core.py` | только производительность: day-major порядок задач (результаты идентичны) |")
    A("| `engine/stages_report.py` | имя ZIP V6.2.1; заголовок отчёта; perm-чтения защищены (perm не перезапускался) |")
    A("| `engine/cert_smoke.py`, `tests/test_v62.py` | пути V6.2.1; сертификация против V6.1 получает ОДИННАКОВЫЙ хронологический прогрев для обоих движков |")
    A("| `tests/test_v621.py` | НОВЫЙ регрессионный набор (13 тестов) |")
    A("| `engine/build_manifest_v621.py`, `engine/build_v621_report.py` | НОВЫЕ: манифест §13 и данный отчёт |")
    A("")
    A("Торговая логика F1/F4/F5, правила входов/выходов/стопов/трейлингов, "
      "параметры, пространство кандидатов, комиссии (0.05%/сторона) и "
      "проскальзывание (0.02%/сторона) НЕ изменялись.")
    A("")
    A("## 4. Какие эксперименты затронуты")
    A("")
    A("Прогрев (дефект #1) влияет на ВСЕ исследования, где используются индикаторы: "
      "заморозка сигналов, Mode A, Mode B, walk-forward, cost stress, sensitivity, "
      "диагностические графики. Дефекты #2-#4 уничтожали результаты cost-stress "
      "(точный) и sensitivity — они пересчитаны с нуля. НЕ перезапускались "
      "(вне области поставки, помечены как затронутые дефектом #1, недостоверны "
      "в части V6.2-чисел): perm_sensitivity и exit_research (v61_completion).")
    A("")
    A("## 5. Какие тесты добавлены")
    A("")
    A("`tests/test_v621.py` — 13 тестов, включая обязательные: "
      "`chronological_warmup`, `no_future_warmup`, `sequential_day_return_contract`, "
      "`exact_cost_uses_trades`, `sensitivity_uses_trades`, `cost_1x_matches_modeB` "
      "(с негативным контролем), `sensitivity_central_matches_modeB`, "
      "`no_duplicate_trades`, `no_cross_session_positions`, `deterministic_reproduction`, "
      "`test_run_tasks_keys_are_json_strings`. Полный вывод прогона: "
      "`reports/test_results_v621.txt`. Существующий набор `tests/test_v62.py` "
      "(31 тест) проходит без изменений логики.")
    A("")
    A("## 6. Какие результаты воспроизведены")
    A("")
    A("Воспроизведена СТРУКТУРА всех исследований V6.2 на полном периоде "
      "(81 торговый день, тот же датасет, те же конфигурации). Контрольные "
      "равенства: точный cost-прогон 1.0x == Mode B (обязательно, иначе остановка); "
      "центральные варианты sensitivity == Mode B; `run_tasks`-агрегация == "
      "последовательной; оба режима используют один и тот же поток сигналов.")
    A("")
    A("## 7. Что изменилось после исправления")
    A("")

    dfB = read_csv(CMP / "modeB_comparison.csv")
    top = dfB.sort_values("net_v621", ascending=False).head(10)
    A("### 7.1 Mode B — ключевые строки (полная таблица: `results/comparison/modeB_comparison.csv`)")
    A("")
    A("| Family | Stop | Variant | Trades V6.2 | Trades V6.2.1 | Net V6.2 | Net V6.2.1 | Delta |")
    A("|---|---|---|---:|---:|---:|---:|---:|")
    for _, r in top.iterrows():
        A(f"| {r['family']} | {r['stop']} | {r['variant']} | "
          f"{_fmt(r['trades_v62'])} | {_fmt(r['trades_v621'])} | "
          f"{_fmt(r['net_v62'])} | {_fmt(r['net_v621'])} | {_fmt(r['delta_net'])} |")
    A("")
    A("### 7.2 Mode A (независимые виртуальные позиции) — полная таблица: `results/comparison/modeA_comparison.csv`")
    A("")
    dfA = read_csv(CMP / "modeA_comparison.csv")
    topA = dfA.sort_values("net_v621", ascending=False).head(6)
    A("| Family | Stop | Variant | Trades V6.2 | Trades V6.2.1 | Net V6.2 | Net V6.2.1 | Delta |")
    A("|---|---|---|---:|---:|---:|---:|---:|")
    for _, r in topA.iterrows():
        A(f"| {r['family']} | {r['stop']} | {r['variant']} | "
          f"{_fmt(r['trades_v62'])} | {_fmt(r['trades_v621'])} | "
          f"{_fmt(r['net_v62'])} | {_fmt(r['net_v621'])} | {_fmt(r['delta_net'])} |")
    A("")
    dfDeep, dfConc = read_csv(CMP / "f4_f5_deepdive.csv"), read_csv(CMP / "f4_f5_concentration.csv")
    A("### 7.3 F4/F5 детально (`results/comparison/f4_f5_deepdive.csv`)")
    A("")
    if not dfDeep.empty:
        A(dfDeep.to_markdown(index=False))
    A("")
    A("### 7.4 Концентрация прибыли для позитивных конфигураций (`results/comparison/f4_f5_concentration.csv`)")
    A("")
    if not dfConc.empty:
        A(dfConc.to_markdown(index=False))
    A("")
    A("### 7.5 Walk-forward (`results/comparison/walk_forward_comparison.csv`)")
    A("")
    dfWF = read_csv(CMP / "walk_forward_comparison.csv")
    keep = [c for c in ["fold_v621", "family_v621", "stop_v621",
                        "picked_variant_v621", "picked_params_v621",
                        "val_net_v621", "val_trades_v621", "val_days_v621",
                        "test_days_v621", "test_trades_v621", "test_net_v621",
                        "test_pf_v621", "test_max_dd_v621",
                        "picked_variant_v62", "test_net_v62", "delta_test_net"]
            if c in dfWF.columns]
    if not dfWF.empty:
        A(dfWF[keep].to_markdown(index=False))
    A("")
    A("Выбор кандидата использует ТОЛЬКО validation (критерий заморожен); "
      "test в выборе не участвует. Границы фолдов и критерий не менялись. "
      "Напоминание (ТЗ §10): это повторная проверка исходного эксперимента, "
      "НЕ новое независимое OOS-исследование.")
    A("")
    A("### 7.6 Cost stress (`results/comparison/cost_stress_comparison.csv`)")
    A("")
    dfCost = read_csv(CMP / "cost_stress_comparison.csv")
    if not dfCost.empty:
        A(dfCost.to_markdown(index=False))
    A("")
    dfVer = read_csv(CMP / "cost_analytic_1x_verification.csv")
    bad = dfVer[~dfVer["within_tolerance"]] if not dfVer.empty else dfVer
    A(f"Аналитическая модель: при 1.0x совпадение с базовым Net для всех "
      f"{len(dfVer)} комбинаций в пределах допуска: "
      f"{len(dfVer) - len(bad) if not dfVer.empty else 0}/{len(dfVer)}. "
      f"Файл проверки: `results/comparison/cost_analytic_1x_verification.csv`. "
      f"При других множителях расхождения ожидаемы: точный прогон меняет "
      f"исполнение (проскальзывание входит в fill), стопы срабатывают в других "
      f"батчах, состав сделок меняется — аналитическая кривая считается по "
      f"ФИКСИРОВАННОМУ набору сделок (документированное приближение). "
      f"`exit_raw_price` используется без повторного списания проскальзывания: "
      f"fill_out = exit_raw_price*(1-slip), что при 1.0x точно воспроизводит "
      f"сохранённый net.")
    A("")
    A("### 7.7 Sensitivity (`results/comparison/sensitivity_comparison.csv`)")
    A("")
    dfSens = read_csv(CMP / "sensitivity_comparison.csv")
    if not dfSens.empty:
        cols = [c for c in ["family", "stop", "variant", "params",
                            "trades_v621", "net_v621", "is_central",
                            "delta_net_vs_central", "expectancy", "trades_v62",
                            "net_v62", "delta_net"] if c in dfSens.columns]
        A(dfSens[cols].to_markdown(index=False))
    A("")
    A("## 8. Сохранилось ли преимущество F4")
    A("")
    for cfg in POSITIVE_CONFIGS:
        fam, pol, v = cfg
        row = dfB[(dfB["family"] == fam) & (dfB["stop"] == pol)
                  & (dfB["variant"] == v)]
        if row.empty:
            continue
        r = row.iloc[0]
        A(f"- **{fam}/{pol}/{v}**: Net {_fmt(r['net_v62'])} -> "
          f"{_fmt(r['net_v621'])} (дельта {_fmt(r['delta_net'])}), "
          f"сделок {_fmt(r['trades_v62'])} -> {_fmt(r['trades_v621'])}, "
          f"PF {r['pf_v62']} -> {r['pf_v621']}, MaxDD {_fmt(r['max_dd_v62'])} -> "
          f"{_fmt(r['max_dd_v621'])}.")
    A("")
    A("Вывод см. раздел «Статистические наблюдения» ниже.")
    A("")
    A("## 9. Какие результаты больше нельзя считать достоверными")
    A("")
    A("- **Все количественные результаты V6.2** (Mode A, Mode B, walk-forward, "
      "концентрация, режимы, графики) — построены на дефектном прогреве; "
      "истинные значения — таблицы V6.2.1 в этом отчёте.")
    A("- `cost_exact_shortlist.csv` и `oat_neighbours.csv` версии V6.2 — "
      "пустые по построению (дефекты #2-#4), не имеют содержательной ценности.")
    A("- `perm_sensitivity` и `exit_research` (v61_completion, V6.1/V6.2) — "
      "используют тот же дефектный прогрев; в V6.2.1 НЕ перезапускались "
      "(вне области поставки), их числа достоверными считать нельзя.")
    A("- Итоговые выводы отчёта V6.2 (в т.ч. строки главной таблицы) требуют "
      "пересмотра на базе V6.2.1.")
    A("")
    A("## 10. Ограничения исследования (остаются)")
    A("")
    A("- Период 81 торговый день, один инструмент (VKCO) — статистика ограничена; "
      "test-сегменты walk-forward пересекаются с val следующего фолда "
      "(задокументировано в V6.1/V6.2 как F-10): walk-forward — повторная "
      "проверка, а не независимое OOS.")
    A("- Mode A — виртуальные перекрывающиеся позиции, НЕ исполняемая "
      "эквити-кривая; Mode B — честная последовательная торговля.")
    A("- Данные: 36 тиковых файлов HEAD + восстановленные из git-истории "
      "(def02e9) свечи и тики — те же файлы, что использовала V6.2; полные "
      "SHA256 в манифесте.")
    A("- Аналитические cost-кривые — приближение по фиксированному набору сделок.")
    A("")
    A("## Разделение утверждений")
    A("")
    A("**Подтверждённые факты** — дефекты #1-#6 (код + артефакты + тесты); "
      "контрольные равенства V6.2.1 (cost 1.0x == Mode B; центральный вариант "
      "== Mode B; отсутствие дубликатов и междневных позиций — тесты).")
    A("")
    A("**Статистические наблюдения** — сдвиги Net/PF/DD между V6.2 и V6.2.1 "
      "по 72 конфигурациям; смещение времён входов; изменение числа сигналов "
      "(F1: 658->703, F4: 2131->2150, F5: 60->55). Это следствия исправления "
      "прогрева на ОДНОМ периоде и одном инструменте; устойчивость выводов "
      "за пределами периода не проверялась.")
    A("")
    A("По позитивным конфигурациям (Mode B): "
      "**F4_n60_x1/BST_ATR/X1** осталась положительной (+22.3869 ₽/акцию, "
      "PF 1.098), но снизилась на 4.68 относительно V6.2 (+27.0671); число "
      "сделок выросло 150->237 (100 меток входов общие, 137 новых, 50 "
      "исчезли); аналитический break-even по издержкам 1.45x — при "
      "множителе комиссий/проскальзывания 1.5x результат уходит в минус; "
      "без лучшей сделки/дня результат отрицательный (−19.79), т.е. "
      "прибыль сильно сконцентрирована. **F4_n60_x1/BST/X1** стала "
      "положительной (−2.04 -> +21.77). **F5_a_x1/FIX08/X1** улучшилась "
      "(+1.409 -> +12.783, PF 1.302), break-even 2.2x, но без лучшей "
      "сделки результат отрицателен (−0.33) — также концентрирована. "
      "Walk-forward (chained test): F4 BST +61.03 и BST_ATR +58.45 "
      "(по 2/3 положительных фолдов), F5 FIX08 +11.16 (2/3); F1 "
      "отрицательна на всех стопах. Эти числа — наблюдения на данном "
      "периоде, НЕ доказательство устойчивого преимущества.")
    A("")
    A("**Гипотезы** — интерпретация причин улучшения/ухудшения отдельных "
      "конфигураций (например, что исправленный порядок прогрева смещает "
      "состояние SuperTrend на утренних сессиях) — правдоподобны, но не "
      "доказаны количественно в этой работе.")
    A("")
    A("**Нерешённые вопросы** — perm_sensitivity/exit_research не перезапущены "
      "с исправленным прогревом; вопрос о пригодности стратегий для реальной "
      "торговли остаётся открытым и выходит за рамки этой работы.")
    A("")
    out = V621 / "FINAL_AUDIT_V621.md"
    out.write_text("\n".join(L), encoding="utf-8")
    print(f"[v621-report] {out}")
    return out


def _fmt(x):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    if isinstance(x, float):
        return f"{x:.4f}".rstrip("0").rstrip(".")
    return str(x)


# ================================================================ zip
def build_zip() -> Path:
    out = ROOT / "vkco_robust_research_v6_2_1_delivery.zip"
    if out.exists():
        out.unlink()
    skip_dirs = {"__pycache__"}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(V621.rglob("*")):
            if p.is_file() and p.suffix != ".zip":
                if any(d in p.parts for d in skip_dirs):
                    continue
                z.write(p, p.relative_to(ROOT))
    print(f"[v621-report] ZIP: {out} ({out.stat().st_size/1e6:.1f} MB)")
    return out


def write_repro_instructions() -> Path:
    txt = """# Инструкция воспроизведения V6.2.1

## Требования
- Python 3.12, numpy, pandas, pytest (см. requirements.txt в корне репо).
- Данные: data/ticks_tbank/*.csv (36 файлов HEAD + 59 восстановленных из git-истории
  def02e9) и data/candles/*.csv (90 файлов, 6 в HEAD + 84 из def02e9).
  Восстановление: `git show def02e9:data/candles/<file> > data/candles/<file>` (и так же для тиков).
  Контрольные суммы всех входных файлов: manifests/run_manifest_v621.json (data_sha256).
- Репозиторий в состоянии коммита fa7608f91bfa58e425bbd6f6269f8c94017594f8.

## Порядок запуска (из корня репозитория)
1. Тесты движка:
   python3 -m pytest vkco_robust_research_v6_2_1/tests/test_v621.py -q
   python3 -m pytest vkco_robust_research_v6_2_1/tests/test_v62.py -q
2. Полный конвейер (каждая стадия перезапускаема, пишет в vkco_robust_research_v6_2_1/results):
   python3 vkco_robust_research_v6_2_1/run_research_v62.py freeze
   python3 vkco_robust_research_v6_2_1/run_research_v62.py modeB
   python3 vkco_robust_research_v6_2_1/run_research_v62.py modeA
   python3 vkco_robust_research_v6_2_1/run_research_v62.py audit
   python3 vkco_robust_research_v6_2_1/run_research_v62.py mfe
   python3 vkco_robust_research_v6_2_1/run_research_v62.py wf
   python3 vkco_robust_research_v6_2_1/run_research_v62.py cost
   python3 vkco_robust_research_v6_2_1/run_research_v62.py sens
   python3 vkco_robust_research_v6_2_1/run_research_v62.py conc
   python3 vkco_robust_research_v6_2_1/run_research_v62.py regime
   python3 vkco_robust_research_v6_2_1/run_research_v62.py charts
3. Манифест и поставка:
   python3 vkco_robust_research_v6_2_1/engine/build_manifest_v621.py
   python3 vkco_robust_research_v6_2_1/engine/build_v621_report.py

## Чекпоинты
- Chunked-раннер: python3 vkco_robust_research_v6_2_1/engine/run_remaining.py --budget 540
  (свои каталоги engine/chunks/ и engine/checkpoints.jsonl внутри v6_2_1 — версии не смешиваются).
- Результаты V6.2 при повторном запуске НЕ читаются как «уже посчитанные»:
  каталог results/ у V6.2.1 отдельный и изначально пуст.

## Контрольные равенства (обязательные)
- cost exact 1.0x == Mode B той же конфигурации (иначе RuntimeError с диагностикой).
- центральный вариант sensitivity == Mode B (иначе RuntimeError).
- кэш-агрегация run_tasks/run_mode_b_parallel == последовательному сбору (тесты).
"""
    p = V621 / "REPRODUCE_V621.md"
    p.write_text(txt, encoding="utf-8")
    print(f"[v621-report] {p}")
    return p


if __name__ == "__main__":
    main()

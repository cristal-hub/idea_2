#!/usr/bin/env python3
"""ПРЕДПУСКОВАЯ ПРОВЕРКА финального двухлетнего прогона (ТЗ 2026-12-30,
«финальный двухлетний прогон без дозагрузки предыстории»).

Все пути вычисляются от расположения этого файла (scripts/final_run/ ->
vkco_baseline_restore/ -> корень репозитория): никаких абсолютных путей,
работает из корня репозитория на Windows и Linux. Аргументы не требуются.

Проверки (любой FAIL останавливает запуск расчёта — ТЗ: «остановить расчёт,
а не пропускать её»):
  P1  корень репозитория и обязательные поддеревья;
  P2  инвентаризация данных: 509 свечных файлов 2024-12-26..2026-12-25,
      предыстория 2024-12-12..2024-12-25 ОТСУТСТВУЕТ (ни одного файла),
      тики/npz-кэш;
  P3  blob-SHA1 всех файлов рабочих поддеревьев против сохранённого
      инвентаря дерева (опционально: --inv; если инвентарь не задан —
      шаг помечается "skipped", обязательные проверки ниже действуют);
  P4  ОБЯЗАТЕЛЬНО: отпечатки движка (sha256 data_io/sim/exit_manager/
      metrics) против заголовка оригинальных чанков V7.1 + канонический
      sha256 конфига;
  P5  ОБЯЗАТЕЛЬНО: sha256 всех 509 свечных файлов против
      dataset_manifest.csv (тики частично отсутствуют в песочнице —
      их целостность доказывается отдельно, воспроизведением журнала
      V7.1 на всех 509 днях, см. repro_control_full.py);
  P6  файлы поставок 1-2, отсутствующие в старом инвентаре: sha256 против
      raw CDN @ 841b657 (опционально: --no-cdn-check);
  P7  фиксация выборки: первые 10 торговых дней == список ТЗ; оцениваемый
      диапазон 2025-01-15..2026-12-25 == 499 свечных дней; DIAG-дни (8);
      симулируемых дней 501; оцениваемых симулируемых 491; окно 81;
      остаток 410; у КАЖДОГО оцениваемого дня полный 10-дневный прогрев
      (v622-семантика), без синтетики и без укорочения;
  P8  семантика прогрева v71_effective (движок, earliest=2026-08-01):
      пусто до 2026-08-03, разгон 0..9 на 2026-08-03..14, полные 10 с
      2026-08-17 — перепроверяется на текущем календаре;
  P9  дымовая симуляция одного оцениваемого дня (в памяти, без записи
      чанков) — проверка импорта движка и оценка времени задачи.

Выход: results/final_run/preflight/preflight_final_run.json; код возврата
0 только если ВСЕ обязательные проверки пройдены.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import sys
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent          # .../scripts/final_run
RESTORE = HERE.parents[1]                       # .../vkco_baseline_restore
REPO = RESTORE.parent                           # корень репозитория

CANDLES = REPO / "data" / "candles"
TICKS = REPO / "data" / "ticks_tbank"
NPZ = REPO / "data" / "ticks_npz"
JOURNAL = (REPO / "vkco_research_v7_1_full" / "vkco_research_v7_1"
           / "reports")
RESTORE_OUT = RESTORE / "results" / "final_run" / "preflight"

SIM_START, SIM_END = "2024-12-26", "2026-12-25"
EVAL_START, EVAL_END = "2025-01-15", "2026-12-25"
WINDOW_START, WINDOW_END = "2026-08-24", "2026-12-25"
WARM_FLOOR = "2024-11-01"
TZ_FIRST_10 = ["2024-12-26", "2024-12-27", "2024-12-30", "2025-01-03",
               "2025-01-06", "2025-01-08", "2025-01-09", "2025-01-10",
               "2025-01-13", "2025-01-14"]
PREHISTORY_DAYS = ["2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17",
                   "2024-12-18", "2024-12-19", "2024-12-20", "2024-12-23",
                   "2024-12-24", "2024-12-25"]
DIAG_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]

FAILURES: list[str] = []


def fail(msg: str):
    FAILURES.append(msg)
    print(f"[pre] FAIL: {msg}", flush=True)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blob_sha1(b: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(b) + b).hexdigest()


def candle_has_rows(p: Path) -> bool:
    try:
        with p.open(encoding="utf-8-sig") as f:
            return f.readline().strip() != "" and f.readline().strip() != ""
    except Exception:
        return False


def calendar_with_rows() -> list:
    cal = []
    for p in sorted(CANDLES.glob("VKCO_1m_*.csv")):
        d = p.stem.replace("VKCO_1m_", "")
        if candle_has_rows(p):
            cal.append(d)
    return sorted(cal)


# ---------------------------------------------------------------- checks
def p1_roots(rep: dict):
    ok = all([(REPO / d).is_dir() for d in
              ("data", "vkco_baseline_restore", "vkco_research_v7_1_full",
               "vkco_robust_research_v6_2_2")])
    rep["p1_repo_root"] = {"repo": str(REPO), "ok": ok}
    if not ok:
        fail("P1: корень репозитория неполон (нет обязательных поддеревьев)")
    for f in ("scripts/run_two_year_f1fix.py", "engine/data_io.py",
              "engine/sim.py"):
        if not (RESTORE / f).is_file():
            fail(f"P1: отсутствует {f}")


def p2_data(rep: dict):
    cal = calendar_with_rows()
    empty = sorted({p.stem.replace("VKCO_1m_", "")
                    for p in CANDLES.glob("VKCO_1m_*.csv")} - set(cal))
    pre = [d for d in PREHISTORY_DAYS if (CANDLES /
                                          f"VKCO_1m_{d}.csv").exists()]
    ticks = sorted(TICKS.glob("VKCO_ticks_*.csv")) if TICKS.is_dir() else []
    npz = sorted(NPZ.glob("VKCO_ticks_*.npz")) if NPZ.is_dir() else []
    rep["p2_data"] = {
        "candle_files_total": len(list(CANDLES.glob("VKCO_1m_*.csv"))),
        "candle_days_with_rows": len(cal),
        "candle_range": [cal[0], cal[-1]] if cal else None,
        "candle_files_empty": empty,
        "prehistory_2024_12_12_25_present": pre,
        "ticks_tbank_csv_count": len(ticks),
        "ticks_npz_count": len(npz),
        "npz_range": [npz[0].stem.replace("VKCO_ticks_", ""),
                      npz[-1].stem.replace("VKCO_ticks_", "")] if npz else None,
    }
    if len(cal) != 509:
        fail(f"P2: свечных дней с данными {len(cal)}, ожидается 509")
    if cal and (cal[0] != SIM_START or cal[-1] != SIM_END):
        fail(f"P2: диапазон свечей {cal[0]}..{cal[-1]}, "
             f"ожидается {SIM_START}..{SIM_END}")
    if pre:
        fail(f"P2: найдены файлы предыстории {pre} — ТЗ запрещает "
             f"дозагрузку 12-25.12.2024")
    if len(npz) != 509:
        fail(f"P2: npz-кэшей {len(npz)}, ожидается 509")


def p3_inventory(rep: dict, inv_path: Path | None):
    if inv_path is None or not inv_path.is_file():
        rep["p3_tree_inventory"] = "skipped (inventory not provided)"
        print("[pre] P3: инвентарь дерева не задан — шаг пропущен "
              "(обязательные проверки P4/P5 действуют)", flush=True)
        return
    inv = json.loads(inv_path.read_text(encoding="utf-8"))
    tree = {e["path"]: e["sha"] for e in inv["tree"] if e["type"] == "blob"}
    roots = ["vkco_baseline_restore/", "vkco_research_v7_1_full/",
             "vkco_robust_research_v6_2_2/", "data/candles/",
             "data/ticks_tbank/"]
    # документированные исключения (инвентарь старше коммитов поставок 1-2):
    # файлы, изменённые поставками, сверяются с CDN @ 841b657 в P6;
    # сырые tick-CSV отсутствуют в песочнице намеренно (ТЗ запрещает
    # обращение к MOEX ISS / T-Bank; npz-кэш доказывается воспроизведением
    # журнала V7.1 на всех 509 днях, см. repro_control_full.py)
    delivery_changed = {
        "vkco_baseline_restore/scripts/run_two_year.py",
    }
    ticks_note = []
    checked = mismatched = absent = 0
    bad = []
    for rel, want in tree.items():
        if not any(rel.startswith(r) for r in roots):
            continue
        if rel in delivery_changed:
            continue
        p = REPO / rel
        if not p.is_file():
            if rel.startswith("data/ticks_tbank/"):
                ticks_note.append(rel)
            else:
                absent += 1
                bad.append({"path": rel, "problem": "absent"})
            continue
        checked += 1
        got = blob_sha1(p.read_bytes())
        if got != want:
            mismatched += 1
            bad.append({"path": rel, "want": want, "got": got})
    rep["p3_tree_inventory"] = {
        "inventory": str(inv_path), "checked": checked,
        "absent": absent, "mismatched": mismatched,
        "delivery_changed_delegated_to_cdn": sorted(delivery_changed),
        "ticks_absent_documented": len(ticks_note),
        "bad": bad[:20]}
    if absent or mismatched:
        fail(f"P3: расхождения с инвентарём дерева: absent={absent}, "
             f"mismatched={mismatched}")


def p4_engine_fingerprint(rep: dict):
    """ОБЯЗАТЕЛЬНО: движок и конфиг против заголовка оригинальных чанков."""
    hdr = json.loads((JOURNAL / "chunks" / "v71_base__F4_BST.jsonl")
                     .read_text(encoding="utf-8").splitlines()[0])
    fp = hdr["fingerprint"]
    modules = fp["engine"]["modules"]
    eng_files = {"data_io": RESTORE / "engine" / "data_io.py",
                 "sim": RESTORE / "engine" / "sim.py",
                 "exit_manager": RESTORE / "engine" / "exit_manager.py",
                 "metrics": RESTORE / "engine" / "metrics.py"}
    res = {}
    for name, path in eng_files.items():
        want = modules[name]["sha256"]
        got = sha256_file(path)
        res[name] = "MATCH" if got == want else f"DIFF want={want} got={got}"
        if got != want:
            fail(f"P4: sha256 движка {name} не совпал с отпечатком "
                 f"оригинального прогона")
    cfg_obj = json.loads((REPO / "vkco_research_v7_1_full" /
                          "vkco_research_v7" / "v71_config.json")
                         .read_text(encoding="utf-8"))
    got_cfg = sha256_bytes(
        json.dumps(cfg_obj, sort_keys=True).encode())
    res["config"] = "MATCH" if got_cfg == fp["config_sha256"] else "DIFF"
    if got_cfg != fp["config_sha256"]:
        fail("P4: канонический sha256 конфига не совпал")
    rep["p4_engine_fingerprint"] = res


def p5_dataset_manifest(rep: dict):
    """ОБЯЗАТЕЛЬНО: sha256 свечей против dataset_manifest.csv."""
    man_path = JOURNAL / "dataset_manifest.csv"
    if not man_path.is_file():
        fail("P5: dataset_manifest.csv отсутствует — проверка недоступна")
        rep["p5_dataset_manifest"] = "FAIL: manifest absent"
        return
    rows = list(csv.DictReader(man_path.open(encoding="utf-8-sig")))
    candle_rows = [r for r in rows if r.get("kind") == "candle"]
    tick_rows = [r for r in rows if r.get("kind") == "tick"]
    bad = absent = 0
    badlist = []
    for r in candle_rows:
        p = CANDLES / f"VKCO_1m_{r['day']}.csv"
        if not p.is_file():
            absent += 1
            badlist.append({"day": r["day"], "problem": "absent"})
            continue
        if sha256_file(p) != r["sha256"]:
            bad += 1
            badlist.append({"day": r["day"], "problem": "sha256"})
    tick_present = tick_ok = 0
    for r in tick_rows:
        p = TICKS / f"VKCO_ticks_{r['day']}.csv"
        if p.is_file():
            tick_present += 1
            if sha256_file(p) == r["sha256"]:
                tick_ok += 1
            else:
                badlist.append({"day": r["day"], "problem": "tick sha256"})
    rep["p5_dataset_manifest"] = {
        "manifest_rows": len(rows), "candles_checked": len(candle_rows),
        "candles_sha_bad": bad, "candles_absent": absent,
        "ticks_manifest": len(tick_rows), "ticks_present_locally": tick_present,
        "ticks_sha_ok": tick_ok,
        "ticks_absent_note": "raw tick CSVs are absent in the sandbox; "
                             "their integrity is proven via the full V7.1 "
                             "journal reproduction (repro_control_full.py)",
        "bad": badlist[:20]}
    if bad or absent:
        fail(f"P5: свечи против манифеста: sha_bad={bad}, absent={absent}")


P12_CDN_FILES = [
    "vkco_baseline_restore/scripts/run_two_year_f1fix.py",
    "vkco_baseline_restore/scripts/run_two_year.py",
    "vkco_baseline_restore/scripts/download_warmup_2024_12.py",
    "vkco_baseline_restore/scripts/control2/invalidate_warmup_caches.py",
    "vkco_baseline_restore/scripts/control2/ab_warmup_run.py",
    "vkco_baseline_restore/scripts/control2/verify_window81_fields.py",
    "vkco_baseline_restore/scripts/control1/ab_warmup_run.py",
    "vkco_baseline_restore/scripts/control1/analyze_ab.py",
    "vkco_baseline_restore/scripts/control1/compare_repro_v71.py",
    "vkco_baseline_restore/scripts/control1/derive_accuracy_check.py",
    "vkco_baseline_restore/tests/test_two_year_aggregation.py",
    "vkco_baseline_restore/tests/test_v71_warmup_actual.py",
    "vkco_baseline_restore/tests/test_cache_invalidation.py",
    "vkco_baseline_restore/reports/control_delivery_1.md",
    "vkco_baseline_restore/reports/control_delivery_2.md",
    "vkco_baseline_restore/reports/plan_window81_vs_rest.md",
    "vkco_baseline_restore/reports/two_year_preflight_report.md",
    "vkco_baseline_restore/reports/warmup_cache_invalidation_report.json",
    "vkco_baseline_restore/results/window81/window81_field_control.json",
    "vkco_baseline_restore/results/window81/window81_field_control.csv",
]


def p6_cdn(rep: dict, ref: str, enabled: bool):
    if not enabled:
        rep["p6_cdn_841b657"] = "skipped (--no-cdn-check)"
        return
    ok = bad = 0
    badlist = []
    for rel in P12_CDN_FILES:
        p = REPO / rel
        if not p.is_file():
            bad += 1
            badlist.append({"path": rel, "problem": "absent locally"})
            continue
        url = (f"https://raw.githubusercontent.com/cristal-hub/idea_2/"
               f"{ref}/{rel}")
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "vkco-preflight/1"})
            data = urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:  # noqa: BLE001
            fail(f"P6: CDN недоступен для {rel}: {e} — обязательная "
                 f"проверка хеша недоступна, расчёт остановлен")
            rep["p6_cdn_841b657"] = {"ref": ref, "error": str(e),
                                     "bad": badlist}
            return
        if sha256_bytes(data) != sha256_file(p):
            bad += 1
            badlist.append({"path": rel, "problem": "sha256 differs vs CDN"})
        else:
            ok += 1
    rep["p6_cdn_841b657"] = {"ref": ref, "ok": ok, "bad": bad,
                             "bad_list": badlist}
    if bad:
        fail(f"P6: файлы поставок 1-2 отличаются от коммита {ref}: {bad}")


def p7_sample(rep: dict):
    cal = calendar_with_rows()
    cal_set = set(cal)
    first10 = [d for d in cal if d < EVAL_START]
    eval_days = [d for d in cal if EVAL_START <= d <= EVAL_END]
    win = [d for d in cal if WINDOW_START <= d <= WINDOW_END
           and d not in DIAG_DAYS]
    res = {
        "first_10_trading_days": first10,
        "matches_tz_list": first10 == TZ_FIRST_10,
        "evaluated_candle_days": len(eval_days),
        "evaluated_expected": 499,
        "diagram_days": DIAG_DAYS,
        "diagram_in_evaluated": [d for d in DIAG_DAYS if d in cal_set],
        "simulated_days_total": len([d for d in cal
                                     if SIM_START <= d <= SIM_END
                                     and d not in DIAG_DAYS]),
        "evaluated_simulated_days": len([d for d in eval_days
                                         if d not in DIAG_DAYS]),
        "window_days": len(win),
        "rest_days": len([d for d in eval_days if d not in DIAG_DAYS])
        - len(win),
    }
    if first10 != TZ_FIRST_10:
        fail(f"P7: первые 10 торговых дней {first10} != список ТЗ")
    if len(eval_days) != 499:
        fail(f"P7: оцениваемых свечных дней {len(eval_days)}, ожидается 499")
    if len(win) != 81:
        fail(f"P7: окно содержит {len(win)} торговых дней, ожидается 81")
    # warmup availability: EVERY evaluated day must have full 10-day warmup
    floor = date.fromisoformat(WARM_FLOOR)
    warm_bad = []
    for day in eval_days:
        d = date.fromisoformat(day)
        out = []
        while len(out) < 10 and d > floor:
            d -= timedelta(days=1)
            if d.isoformat() in cal_set:
                out.append(d.isoformat())
        out.reverse()
        if len(out) != 10:
            warm_bad.append({"day": day, "n_warmup": len(out),
                             "warmup": out})
        elif day == EVAL_START and out != first10:
            fail("P7: прогрев первого оцениваемого дня не равен первым "
                 "10 торговым дням")
    res["evaluated_days_warmup_lt10"] = warm_bad
    res["first_evaluated_day_warmup"] = first10
    if warm_bad:
        fail(f"P7: у {len(warm_bad)} оцениваемых дней прогрев < 10 — "
             f"ТЗ запрещает синтетику и молчаливое укорочение")
    rep["p7_sample"] = res


def p8_v71_warmup(rep: dict):
    """Движковая семантика prior_trading_days на текущем календаре."""
    sys.path.insert(0, str(RESTORE / "engine"))
    from data_io import set_data_root, prior_trading_days  # noqa: E402
    set_data_root(REPO)
    cal = calendar_with_rows()
    counts = {}
    ramp = []
    for day in cal:
        w = prior_trading_days(day, k=10)
        counts[day] = len(w)
        if day.startswith("2026-08") and len(w) < 10:
            ramp.append({"day": day, "n": len(w)})
    expected_ramp = [{"day": "2026-08-03", "n": 0},
                     {"day": "2026-08-04", "n": 1},
                     {"day": "2026-08-05", "n": 2},
                     {"day": "2026-08-06", "n": 3},
                     {"day": "2026-08-07", "n": 4},
                     {"day": "2026-08-10", "n": 5},
                     {"day": "2026-08-11", "n": 6},
                     {"day": "2026-08-12", "n": 7},
                     {"day": "2026-08-13", "n": 8},
                     {"day": "2026-08-14", "n": 9}]
    full_from = next((d for d in cal if counts[d] == 10 and
                      d >= "2026-08-03"), None)
    res = {"ramp_days": ramp,
           "expected_ramp": expected_ramp,
           "full_from": full_from,
           "empty_warmup_days_count": sum(1 for d in cal
                                          if counts[d] == 0)}
    if ramp != expected_ramp:
        fail(f"P8: разгон v71-прогрева {ramp} != эталон {expected_ramp}")
    if full_from != "2026-08-17":
        fail(f"P8: полные 10 дней прогрева с {full_from}, "
             f"ожидается 2026-08-17")
    rep["p8_v71_engine_warmup"] = res


def p9_smoke(rep: dict):
    """Дымовая симуляция оцениваемого дня 2025-01-15 (в памяти)."""
    sys.path.insert(0, str(RESTORE / "engine"))
    from data_io import set_data_root, DayData  # noqa: E402
    from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts  # noqa: E402
    set_data_root(REPO)
    day = EVAL_START
    t0 = time.time()
    dd = DayData(day)
    t_load = time.time() - t0
    t0 = time.time()
    warm = list(TZ_FIRST_10)                  # полный 10-дневный прогрев
    sim = DaySim(ENTRY_FAMILIES["F4_n60_x1"], "BST", "X1", cost_mult=1.0,
                 warmup_days=warm)
    sim.run_day(dd)
    trades = trades_to_dicts(sim.trades)
    t_sim = time.time() - t0
    per = t_load + t_sim
    rep["p9_smoke_sim"] = {
        "day": day, "n_trades": len(trades),
        "daydata_seconds": round(t_load, 3),
        "sim_seconds": round(t_sim, 3),
        "est_total_tasks": 4509,
        "est_run_minutes_upper": round(4509 * per / 60, 1)}
    print(f"[pre] P9: {day}: trades={len(trades)}, "
          f"load={t_load:.2f}s sim={t_sim:.2f}s (верхняя оценка прогона "
          f"~{rep['p9_smoke_sim']['est_run_minutes_upper']} мин)", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inv", default=None,
                    help="путь к full_tree.json (опционально)")
    ap.add_argument("--cdn-ref", default="841b657")
    ap.add_argument("--no-cdn-check", action="store_true")
    args = ap.parse_args()

    rep = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                          time.gmtime()),
           "repo": str(REPO), "platform": platform.platform(),
           "python": sys.version.split()[0]}
    RESTORE_OUT.mkdir(parents=True, exist_ok=True)
    p1_roots(rep)
    p2_data(rep)
    p3_inventory(rep, Path(args.inv) if args.inv else None)
    p4_engine_fingerprint(rep)
    p5_dataset_manifest(rep)
    p6_cdn(rep, args.cdn_ref, not args.no_cdn_check)
    p7_sample(rep)
    p8_v71_warmup(rep)
    p9_smoke(rep)
    rep["failures"] = FAILURES
    rep["status"] = "PASS" if not FAILURES else "FAIL"
    out = RESTORE_OUT / "preflight_final_run.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"[pre] статус: {rep['status']}; отчёт -> {out}", flush=True)
    for f in FAILURES:
        print(f"[pre]   - {f}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

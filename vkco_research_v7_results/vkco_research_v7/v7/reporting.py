"""V7 §14: README_RESULTS.md generation + delivery zip assembly.

The zip contains the V7 code, config, tests and COMPACT results; raw tick
data is never included; oversized trade journals go to a separate zip.
"""
from __future__ import annotations

import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

V7 = Path(__file__).resolve().parent.parent


def write_readme_results(cfg: dict, out: Path, qa: dict, n_days: int,
                         excluded: list, elapsed: float,
                         chosen_by_cfg: dict):
    s = qa.get("summary", {})
    L = []
    A = L.append
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    A(f"# VKCO Research V7 — results ({out.name})")
    A("")
    A(f"Generated: {now}. Pipeline wall time: {elapsed:.0f}s.")
    A("")
    A("## Данные (§11)")
    A("")
    A(f"- Основных тиковых файлов: {s.get('tick_files_main')} "
      f"(partial исключены: {s.get('tick_files_partial')}); "
      f"свечных файлов: {s.get('candle_files')}.")
    A(f"- EXCHANGE записей всего: {s.get('exchange_rows_total')}; "
      f"DEALER записей всего: {s.get('dealer_rows_total')} "
      f"(DELER и EXCHANGE не смешиваются: движок использует только EXCHANGE).")
    A(f"- DEALER-only дни обнаружены автоматически: "
      f"{s.get('dealer_only_days_detected')} (плюс список из ТЗ в config.json).")
    A(f"- Дни с нарушениями хронологии MAIN-файла: "
      f"{s.get('chronology_violation_days') or 'не обнаружены'}.")
    A(f"- Дни периода без свечей: "
      f"{s.get('missing_candle_days_in_period') or 'нет'}.")
    A(f"- Выбрано торговых дней: {n_days}; исключено: {len(excluded)} "
      f"(полный список: excluded_days.json, причины по каждому дню).")
    A("")
    A("## Окна для holdout-проверки (замороженное правило на TRAIN)")
    A("")
    for cfg_id, (label, window) in (chosen_by_cfg or {}).items():
        A(f"- {cfg_id}: выбрано '{label}' "
          f"({'-'.join(window) if window else 'A'}) — argmax Net на TRAIN, "
          f"tie -> PF; holdout в выборе не участвует.")
    A("")
    A("## Файлы результатов (§14)")
    A("")
    for name in ("data_quality_report.json", "data_quality_per_day.csv",
                 "excluded_days.json", "f5_reconciliation.csv",
                 "f5_reconciliation_summary.json",
                 "f5_trades_full_precision.csv",
                 "f4_strategy_summary.csv", "f4_trades.csv", "f4_daily.csv",
                 "f4_monthly.csv", "f4_intraday_15m.csv",
                 "f4_intraday_monthly_stability.csv",
                 "f4_session_comparison.csv", "f4_cost_stress.csv",
                 "f4_robustness.csv", "f4_holdout.csv",
                 "repro_summary.json", "chunks/"):
        p = out / name
        mark = "OK" if p.exists() else ("нет (см. примечание)" if
                                        name == "repro_summary.json"
                                        else "ОТСУТСТВУЕТ")
        A(f"- `{name}` — {mark}")
    A("")
    A("Примечания:")
    A("- Repro-этап (воспроизведение V6.2.2) выполняется командой "
      "`run_research_v7.py repro`; его сводка — repro_summary.json.")
    A("- Часы/интервалы: время входа в MSK; тики/оборот по интервалам — "
      "из QA-прохода, это НЕ спред и НЕ глубина стакана.")
    A("- Метод journal_filter (атрибуция по журналу базового прогона) и "
      "метод rerun (полный перезапуск с ограничением времени входа) в "
      "f4_session_comparison.csv разделены и не подменяют друг друга.")
    A("- Издержки: комиссия 0.05%/сторона, проскальзывание 0.02%/сторона, "
      "контракт проверяется автоматически в f4_cost_stress.csv "
      "(cost_contract_check).")
    out.mkdir(parents=True, exist_ok=True)
    (out / "README_RESULTS.md").write_text("\n".join(L), encoding="utf-8")
    print(f"[report] {out / 'README_RESULTS.md'}")


def build_zip(cfg: dict, out: Path, v7_dir: Path) -> Path:
    zip_path = out.parent / "vkco_research_v7_results.zip"
    thr = cfg.get("trade_journal_zip_threshold_mb", 20) * 1e6
    big = []
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        # code, config, tests
        for p in sorted(v7_dir.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, Path("vkco_research_v7") / p.relative_to(v7_dir))
        # top-level check/repro artifacts (f5 reconciliation, QA, repro)
        for name in ("f5_reconciliation.csv", "f5_reconciliation_summary.json",
                     "f5_trades_full_precision.csv",
                     "data_quality_report.json", "data_quality_per_day.csv",
                     "repro_summary.json"):
            p = out.parent / name
            if p.exists() and not (out / name).exists():
                z.write(p, Path("reports_vkco_research_v7") / name)
        # compact results
        for p in sorted(out.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts:
                continue
            if p.suffix == ".zip":
                continue
            if p.name in ("f4_trades.csv", "f5_trades_full_precision.csv") \
                    and p.stat().st_size > thr:
                big.append(p)
                continue
            z.write(p, Path("reports_vkco_research_v7") /
                    p.relative_to(out))
        # oversized journals -> separate zip inside the main archive
        for p in big:
            sub = p.with_suffix(".trades.zip")
            if sub.exists():
                sub.unlink()
            with zipfile.ZipFile(sub, "w", zipfile.ZIP_DEFLATED) as zz:
                zz.write(p, p.name)
            z.write(sub, Path("reports_vkco_research_v7") / sub.name)
            sub.unlink()
    print(f"[report] ZIP: {zip_path} ({zip_path.stat().st_size/1e6:.1f} MB)")
    return zip_path

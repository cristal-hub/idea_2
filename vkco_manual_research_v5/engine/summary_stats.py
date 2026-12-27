"""Aggregate stage-3 strict matching stats into entry_matching_results levels
and impulse retention summary, then write validation_report.md inputs."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"


def main():
    reports = V5 / "reports"
    match = list(csv.DictReader((reports / "entry_matching_results.csv").open(
        newline="", encoding="utf-8-sig")))
    recon = list(csv.DictReader((reports / "manual_10_reconstruction.csv").open(
        newline="", encoding="utf-8-sig")))
    print("=== Воспроизведение 10 ручных входов (строгие уровни) ===")
    for variant in ("A", "B", "C", "D"):
        rows = [r for r in match if r["variant"] == variant]
        lv = {}
        for r in rows:
            lvl = r["match_level"] or "missed"
            lv[lvl] = lv.get(lvl, 0) + 1
        print(variant, lv)
    print()
    print("=== Ручные входы vs первый допустимый вход робота (A) ===")
    for r in recon:
        print(r["movement_id"], "ручной", r["entry_time_manual"], "@", r["entry_price_manual"],
              "| 1-й допустимый", (r["first_all_conditions_time"] or "-")[11:19],
              "@", r["first_all_conditions_price"],
              "| Δt", r["first_cond_vs_manual_dt_sec"], "c, Δц",
              r["first_cond_vs_manual_price_diff"], "п.ц.")
    print()
    print("=== Восстановленные сильные движения (для трейлинга) ===")
    details = list(csv.DictReader((V5 / "trailing_research" /
                                    "trailing_trade_details.csv").open(
        newline="", encoding="utf-8-sig")))
    for r in details:
        if r["variant"] == "T0_v3":
            print(r["movement_id"], "MFE%", r["mfe_pct"], "нет-результат V3",
                  r["net"], "| после выхода макс%", r["after_exit_max_pct"])


if __name__ == "__main__":
    main()

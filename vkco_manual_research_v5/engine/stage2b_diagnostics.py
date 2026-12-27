"""Stage 2b: generate manual_10_diagnostics.md from reconstruction CSVs."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"


def fmt(x, default="—"):
    if x is None or x == "":
        return default
    return x


def main():
    reports = V5 / "reports"
    recon = list(csv.DictReader((reports / "manual_10_reconstruction.csv").open(
        newline="", encoding="utf-8-sig")))
    timeline = list(csv.DictReader((reports / "manual_10_event_timeline.csv").open(
        newline="", encoding="utf-8-sig")))
    match = list(csv.DictReader((reports / "entry_matching_results.csv").open(
        newline="", encoding="utf-8-sig")))

    md = ["# Диагностика 10 ручных входов (V5, terminal-parity реплей)", "",
          "Все времена московские. Индикаторы: SuperTrend 20/4 (MST), 10/3 (BST), MACD 12/26/9; "
          "прогрев — свечами предыдущих 10 торговых дней (как в терминале), "
          "свечи строятся из всех сделок ленты, ambiguous-батчи не отбрасываются.", ""]
    for r in recon:
        mid_ = r["movement_id"]
        mrows = [m for m in match if m["movement_id"] == mid_]
        va = next((m for m in mrows if m["variant"] == "A"), {})
        md += [f"## {mid_} — {r['date']} {fmt(r['entry_time_manual'])} @ {fmt(r['entry_price_manual'])} "
               f"(выход {fmt(r['exit_time_manual'])} @ {fmt(r['exit_price_manual'])})", ""]
        md += [
            f"- Снимок на тике входа: {fmt(r['snap_time_at_entry'])[11:19]}, цена {fmt(r['snap_price_at_entry'])}.",
            f"- BST на тике входа: {fmt(r['bst_dir_at_entry_snap'])} (линия {fmt(r['bst_line_at_entry'])}); "
            f"последний переворот BST вверх до входа: {fmt(r['last_bst_flip_up_before'])}.",
            f"- Переворот BST вверх в окне ±90 с от входа: {fmt(r['bst_flip_at_entry_window'])}.",
            f"- MST на тике входа: {fmt(r['mst_dir_at_entry'])} (линия {fmt(r['mst_line_at_entry'])}).",
            f"- MACD: {fmt(r['macd_at_entry'])} против сигнала {fmt(r['signal_at_entry'])} → "
            f"{'бычий' if r['macd_bull_at_entry'] == 'True' else 'медвежий'}.",
            f"- Свеча минуты входа (на момент решения): H={fmt(r['bar_high_so_far_entry'])}, "
            f"L={fmt(r['bar_low_so_far_entry'])}, середина {fmt(r['bar_mid_so_far_entry'])}; "
            f"цена относительно середины: {fmt(r['price_vs_mid'])} п.ц. ({fmt(r['price_vs_mid_pct'])}%).",
            f"- Первый момент всех условий (MST UP + MACD bull + BST UP + цена выше середины): "
            f"{fmt(r['first_all_conditions_time'])[11:19]} по {fmt(r['first_all_conditions_price'])}; "
            f"Δ к ручному входу: {fmt(r['first_cond_vs_manual_dt_sec'])} c, "
            f"{fmt(r['first_cond_vs_manual_price_diff'])} п.ц. ({fmt(r['first_cond_vs_manual_price_diff_pct'])}%).",
            f"- Робот A: ближайший вход {fmt(r['robot_variantA_entry_near'])[11:19] if r['robot_variantA_entry_near'] else '—'} "
            f"@ {fmt(r['robot_variantA_entry_price_near'])}; "
            f"позиция открыта в момент ручного входа: {fmt(r['robot_held_at_entry'], 'нет')}; "
            f"сделок за день: {fmt(r['robot_trades_day'])}.",
            f"- Классификация совпадения (вариант A, строгое): {fmt(va.get('classification'))}"
            f" (уровень {fmt(va.get('match_level'))}, Δt={fmt(va.get('dt_sec'))} c, "
            f"Δцена={fmt(va.get('d_price_rub'))} п.ц.).",
            "",
        ]
    # timeline appendix (compressed)
    md += ["", "## Временные шкалы (сжатые: только смены состояний)",
           "Полные шкалы — manual_10_event_timeline.csv.", ""]
    for r in recon:
        mid_ = r["movement_id"]
        rows = [t for t in timeline if t["movement_id"] == mid_]
        md += [f"### {mid_}", "", "| время | цена | MST | BST | MACD−сигнал | выше середины | BST flip |",
               "|---|---|---|---|---|---|---|"]
        prev_key = None
        shown = 0
        for t in rows:
            key = (t["mst_dir"], t["bst_dir"], t["price_above_mid"])
            if key != prev_key or t["bst_flip_up_this_tick"] == "True":
                md.append(f"| {t['ts'][11:19]} | {t['price']} | {t['mst_dir']} | {t['bst_dir']} | "
                          f"{t['macd_minus_signal']} | {t['price_above_mid']} | "
                          f"{'**FLIP**' if t['bst_flip_up_this_tick'] == 'True' else ''} |")
                prev_key = key
                shown += 1
                if shown > 60:
                    md.append("| … | | | | | | |")
                    break
        md.append("")
    (reports / "manual_10_diagnostics.md").write_text("\n".join(md), encoding="utf-8")
    print("written", reports / "manual_10_diagnostics.md")


if __name__ == "__main__":
    main()

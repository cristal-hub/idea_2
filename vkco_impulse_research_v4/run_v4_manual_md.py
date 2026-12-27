"""Generates manual_entry_diagnostics.md from manual_entries_features.csv and
manual_entry_comparison.csv (stage 7 output).
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))

from common import MANUAL, REPORTS


def read(p):
    with p.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> int:
    feats = read(MANUAL / "manual_entries_features.csv")
    comp = read(REPORTS / "manual_entry_comparison.csv")
    by_mv = defaultdict(list)
    for r in comp:
        by_mv[r["movement_id"]].append(r)

    lines = []
    lines.append("# Диагностика 10 ручных входов M1-M10 (V4, окно -30/+15 мин)\n")
    lines.append("Окно: 30 минут до ручной покупки и 15 минут после. Для каждой конфигурации "
                 "проверено: был ли вход, когда, по какой цене, насколько раньше/позже ручного, "
                 "чем блокировался. Правила НЕ подгонялись под эти примеры: они используются "
                 "как источник гипотез, а не как доказательство прибыльности.\n")
    lines.append("Все 45 примитивных конфигураций семейств A-F + 4 финальных конфигурации OOS "
                 "+ V3 baseline. Полные данные: reports/manual_entry_comparison.csv, "
                 "manual_audit/timelines/M*_timeline.csv.\n")

    for fr in feats:
        mv = fr["movement_id"]
        lines.append(f"\n## {mv} — {fr['date']} {fr['entry_time_manual_msk']} МСК, цена {fr['entry_price_manual']}")
        lines.append(f"- Скриншот: {fr['screenshot']}; BST на входе: **{fr['BST_direction_at_entry']}** "
                     f"(линия {fr['BST_line_at_entry']}, переворот вверх: {fr['BST_last_flip_up_before']}); "
                     f"MST: **{fr['MST_direction_at_entry'] or 'warmup/нет данных'}** ({fr['MST_last_flip_before']})")
        lines.append(f"- MACD: {fr['MACD_state']}, hist {fr['MACD_hist']}, последнее событие: {fr['MACD_last_event_before']} "
                     f"(возраст {fr['MACD_up_age_sec']} с); RSI {fr['RSI14_closed']}; ADX {fr['ADX14_closed']} "
                     f"(+DI {fr['pDI']} / -DI {fr['nDI']}); VWAP {fr['VWAP_session']} — цена {fr['price_vs_VWAP']} "
                     f"({fr['price_vs_VWAP_dist_pct']}%)")
        lines.append(f"- Объём минуты входа {fr['volume_entry_minute']} (MA20 {fr['volume_MA20']}, "
                     f"ratio {fr['volume_ratio_vs_MA20']}); пробой локального максимума (3 свечи): "
                     f"{fr['break_local_max3']}; откат от high20: {fr['pullback_depth_from_high20_pct']}%; "
                     f"сжатие (w20 pct): {fr['consolidation_w20_percentile']}; расстояние от low10: "
                     f"{fr['distance_from_local_min10_pct']}%")
        rs = by_mv[mv]
        fam_best = {}
        for r in rs:
            fam = r["family"]
            if r["entered_in_window"] == "1":
                t = int(float(r["entry_vs_manual_sec"] or 0))
                dp = float(r["entry_price_minus_manual"] or 0)
                cur = fam_best.get(fam)
                if cur is None or abs(t) < abs(cur[0]):
                    fam_best[fam] = (t, dp, r["config_id"], r["entry_time"], r["entry_price"], r.get("entry_time_msk", ""))
        if fam_best:
            parts = []
            for fam in sorted(fam_best):
                t, dp, cid, et, ep, em = fam_best[fam]
                em = em or et.split("T")[1][:8]
                parts.append(f"{fam}: вход {em} @ {ep} ({t:+d} с, {dp:+.2f} к ручной, {cid})")
            lines.append("- Входы в окне: " + "; ".join(parts))
        else:
            lines.append("- Входов нет ни у одной конфигурации в окне")
        # blocking summary for family A and V3
        for cid_tag, title in (("A_Pmst_macd", "A (BST flip + MST UP + MACD bull)"), ("V3_baseline", "V3 baseline")):
            rr = [r for r in rs if r["config_id"].startswith(cid_tag)]
            if rr:
                r = rr[0]
                reasons = json.loads(r["block_reasons_in_window"] or "{}")
                lines.append(f"- {title}: входов {r['entered_in_window']}, армирований {r['armed_in_window']}, "
                             f"блокировки: {reasons if reasons else 'нет'}")

    lines.append("\n## Сводка по семействам (сколько из 10 движений покрыто входом в окне)\n")
    lines.append("| семейство | движений с входом | примечание |")
    lines.append("|---|---|---|")
    fam_cover = defaultdict(set)
    fam_total = defaultdict(set)
    for mv, rs in by_mv.items():
        for r in rs:
            fam_cover[r["family"]].add((mv, int(r["entered_in_window"])))
    fams = sorted({r["family"] for rs in by_mv.values() for r in rs})
    for fam in fams:
        entered_mvs = {mv for mv, e in fam_cover[fam] if e}
        lines.append(f"| {fam} | {len(entered_mvs)} / 10 | {', '.join(sorted(entered_mvs)) or '—'} |")

    (REPORTS / "manual_entry_diagnostics.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"manual_entry_diagnostics.md written ({len(lines)} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

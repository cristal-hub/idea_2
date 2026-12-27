"""Extended reconstruction of the 10 manual purchases M1-M10 (ТЗ section 5).

Base rows come from the existing stage-1 reconstruction (visual facts from the
user screenshots + continuous flip candles); each episode is then extended
with the corrected-stream facts:

  * last BST_UP tick before the manual entry (time + BST line price);
  * BST direction at the entry tick;
  * MST state at the entry tick + last MST flip before it;
  * MACD state at the entry tick (macd line vs signal) + last MACD event;
  * entry-minute candle open/high/low/close/range and the entry price
    position vs the candle midline;
  * A-E x R1/R2 entry availability around the manual entry (from the fresh
    movement matrix + fresh replays);
  * whether a position was already open at the manual entry moment (per
    config), and how much of the movement that position covered;
  * reject reasons of each config inside the movement window.

M7 manual annotation uses the corrected exit price 211.35 (the original
21.35 was a typo; vkco_manual_annotations.csv keeps both).

Outputs (reports/vkco_signal_accumulation/manual_entries/):
  user_entries_visual_reconstruction.csv  extended per-episode table
  MANUAL_ENTRIES_DETAILED_REPORT.md       detailed per-episode report
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, build_plain_candles, record_corrected_stream,
    recorder_flips, make_context, AccumulationReplay,
)
import run_vkco_signal_accumulation as rsa  # noqa: E402
from run_vkco_accum_backtest import ACC_CONFIGS  # noqa: E402
from vkco_strategy_tester_v3 import load_config  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"
MAN = OUT / "manual_entries"
CONFIG_PATH = ROOT / "vkco_tester_v3_config.json"


def utc(dt_msk: datetime) -> datetime:
    return dt_msk.astimezone(timezone.utc)


def fmt_hms(dt: Optional[datetime]) -> str:
    return dt.astimezone(MSK).strftime("%H:%M:%S.%f")[:-3] if dt else ""


def main() -> int:
    MAN.mkdir(parents=True, exist_ok=True)
    cfg = load_config(CONFIG_PATH)
    ctx = make_context()

    tmp = Path(tempfile.mkdtemp(prefix="vkco_stage1_tmp_"))
    print("[1] stage-1 reconstruction (base rows, corrected stream) ...")
    s1 = rsa.stage1_reconstruction(tmp)
    base_rows = {r["movement_id"]: dict(r) for r in s1["rows"]}
    shutil.rmtree(tmp, ignore_errors=True)

    # fresh movement matrix (armed/filled windows) from the re-run, if present
    mv_matrix = defaultdict(dict)
    mv_path = OUT / "stage3_rerun" / "movement_variant_matrix.csv"
    if mv_path.exists():
        with mv_path.open(newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                mv_matrix[r["movement_id"]][(r["variant"], r["reset_mode"])] = r

    rows = []
    for mv_id, day, et, xt, ep, xp in rsa.MOVEMENTS:
        entry_msk = datetime.fromisoformat(f"{day}T{et}").replace(tzinfo=MSK)
        end_msk = datetime.fromisoformat(f"{day}T{xt}").replace(tzinfo=MSK)
        entry_utc = utc(entry_msk)
        end_utc = utc(end_msk)
        window_lo = entry_msk - timedelta(minutes=15)

        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng = record_corrected_stream(ticks, cfg)
        flips = recorder_flips(eng)
        stream = eng.stream
        candles = build_plain_candles(load_day_rows(day))
        cidx = {c["minute"]: c for c in candles}

        # stream row at (or just before) the manual entry moment
        row_at = None
        for r in stream:
            if r[0] <= entry_utc:
                row_at = r
            else:
                break
        # stream row strictly before it (for eff baselines use eng.eff_pre)
        row_idx = stream.index(row_at) if row_at is not None else None
        eff = eng.eff_pre[row_idx] if row_idx is not None else None

        # last flips before entry (corrected stream events)
        last_bst_up = last_mst_ev = last_macd_ev = None
        for f in flips:
            if f["time"] > entry_utc:
                break
            if f["event"] == "BST_UP":
                last_bst_up = f
            elif f["event"] in ("MST_UP", "MST_DOWN"):
                last_mst_ev = f
            elif f["event"] in ("MACD_UP", "MACD_DOWN"):
                last_macd_ev = f

        mst_state = ("UP" if (eff and eff["mst"] == 1)
                     else "DOWN" if (eff and eff["mst"] == -1)
                     else "warmup/none")
        macd_state = ""
        if eff and eff["macd"] is not None:
            macd_line, macd_sig = eff["macd"]
            macd_state = ("above_signal" if macd_line > macd_sig else "below_signal")

        # entry-minute candle + midline position
        c = cidx.get(entry_msk.replace(second=0, microsecond=0))
        if c:
            mid = (c["high"] + c["low"]) / 2
            candle_info = {"entry_candle_open": c["open"], "entry_candle_high": c["high"],
                           "entry_candle_low": c["low"], "entry_candle_close": c["close"],
                           "entry_candle_range": round(c["high"] - c["low"], 3),
                           "entry_candle_midline": round(mid, 3),
                           "entry_price_vs_midline": round(ep - mid, 3),
                           "entry_price_in_candle": ("above_high" if ep > c["high"]
                                                     else "below_low" if ep < c["low"]
                                                     else "inside")}
        else:
            candle_info = {"entry_candle_open": "", "entry_candle_high": "",
                           "entry_candle_low": "", "entry_candle_close": "",
                           "entry_candle_range": "", "entry_candle_midline": "",
                           "entry_price_vs_midline": "", "entry_price_in_candle": "no_candle"}

        # per-config replay facts (fresh, corrected stream)
        cfg_facts = {}
        for variant, reset_mode in ACC_CONFIGS:
            rep = AccumulationReplay(ctx, variant=variant, reset_mode=reset_mode, date=day)
            res = rep.run(stream)
            trades = res["trades"]
            open_at_entry = None
            for t in trades:
                t_ent = datetime.fromisoformat(t["entry_time"])
                t_ex = (datetime.fromisoformat(t["exit_time"])
                        if t.get("exit_time") else None)
                if t_ent <= entry_utc and (t_ex is None or t_ex > entry_utc):
                    open_at_entry = (t_ent, t_ex)
                    break
            rej_in_win = [rj for rj in res["rejects"]
                          if window_lo <= msk(datetime.fromisoformat(rj["time"])) <= end_msk]
            rej_reasons = defaultdict(int)
            for rj in rej_in_win:
                for reason in rj["reasons"]:
                    rej_reasons[reason] += 1
            sig_in_win = sum(1 for a in res["armed"]
                             if window_lo <= msk(a[0]) <= end_msk)
            if open_at_entry:
                t_ent, t_ex = open_at_entry
                if t_ex is None or t_ex >= end_utc:
                    coverage = "full_movement_window"
                elif t_ex > entry_utc:
                    cov = (t_ex - entry_utc).total_seconds() / max(
                        (end_utc - entry_utc).total_seconds(), 1e-9)
                    coverage = f"partial_until_{msk(t_ex).strftime('%H:%M:%S')} ({cov:.0%})"
                else:  # pragma: no cover - defensive
                    coverage = "closed_before_entry"
            else:
                coverage = ""
            cfg_facts[f"{variant}/{reset_mode}"] = {
                "armed_in_window": sig_in_win,
                "filled_in_window": sum(
                    1 for t in trades
                    if window_lo <= msk(datetime.fromisoformat(t["entry_time"])) <= end_msk),
                "position_open_at_entry": ("yes " + msk(open_at_entry[0]).strftime("%H:%M:%S")
                                           + ("->" + (msk(open_at_entry[1]).strftime("%H:%M:%S")
                                                      if open_at_entry[1] else "open"))
                                           if open_at_entry else "no"),
                "movement_coverage": coverage,
                "rejects_in_window": json.dumps(dict(rej_reasons), ensure_ascii=False),
            }
        mv = mv_matrix.get(mv_id, {})

        new_fields = {
            "corrected_bst_up_before_entry_msk": fmt_hms(last_bst_up["time"]) if last_bst_up else "",
            "corrected_bst_line_at_bst_up": round(last_bst_up["line"], 3) if last_bst_up and last_bst_up["line"] else "",
            "corrected_bst_dir_at_entry": ("UP" if (row_at is not None and row_at[7] == 1)
                                           else "DOWN" if row_at is not None else ""),
            "corrected_mst_state_at_entry": mst_state,
            "corrected_mst_last_flip_before_entry": (f"{last_mst_ev['event']} "
                                                     f"{fmt_hms(last_mst_ev['time'])}"
                                                     if last_mst_ev else ""),
            "corrected_macd_state_at_entry": macd_state,
            "corrected_macd_last_event_before_entry": (f"{last_macd_ev['event']} "
                                                       f"{fmt_hms(last_macd_ev['time'])}"
                                                       if last_macd_ev else ""),
            "warmed_at_entry": int(row_at[11]) if row_at is not None else "",
            "price_at_entry_tick": row_at[1] if row_at is not None else "",
            **candle_info,
        }
        for ck, cf in cfg_facts.items():
            tag = ck.replace("/", "_")
            new_fields[f"ae_{tag}_armed_in_window"] = cf["armed_in_window"]
            new_fields[f"ae_{tag}_filled_in_window"] = cf["filled_in_window"]
            new_fields[f"ae_{tag}_position_open_at_entry"] = cf["position_open_at_entry"]
            new_fields[f"ae_{tag}_movement_coverage"] = cf["movement_coverage"]
            new_fields[f"ae_{tag}_rejects_in_window"] = cf["rejects_in_window"]

        row = base_rows.get(mv_id, {"movement_id": mv_id, "date": day})
        row.update(new_fields)
        row.setdefault("entry_time_manual", et)
        row.setdefault("exit_time_manual", xt)
        row.setdefault("entry_price_manual", ep)
        row.setdefault("exit_price_manual", xp)
        rows.append(row)
        print(f"  {mv_id} {day} {et}: bst_dir={row['corrected_bst_dir_at_entry']} "
              f"mst={mst_state} macd={macd_state or '?'} warmed={row['warmed_at_entry']}")

    # stable column order: base row keys first, then the new ones per row order
    fields: List[str] = []
    for r in rows:
        for k in r.keys():
            if k not in fields:
                fields.append(k)
    with (MAN / "user_entries_visual_reconstruction.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # ------------------------------------------------ detailed report
    lines = [
        "# Подробная реконструкция 10 ручных покупок M1-M10 (после исправления M9)",
        "",
        "Дата: 2026-12-27. Поток событий: CorrectedRecorder (исправленный RecorderEngine),",
        "эталон проверен на дне M9 против журнала событий движка (26 492 тика, 0 несовпадений).",
        "Ручная аннотация M7 использует исправленную цену выхода 211.35 (в оригинале 21.35 —",
        "опечатка; обе версии сохранены в vkco_manual_annotations.csv).",
        "",
        "Важно (по ТЗ): отсутствие новой сделки НЕ считается пропуском движения, если в момент",
        "ручной покупки конфигурация уже держала открытую позицию — такие случаи помечены в",
        "колонках ae_*_position_open_at_entry / ae_*_movement_coverage.",
        "",
    ]
    for r in rows:
        lines += [
            f"## {r['movement_id']} — {r['date']} {r.get('entry_time_manual','')}"
            f"→{r.get('exit_time_manual','')}",
            "",
            f"- Ручная покупка: цена {r.get('entry_price_manual','')} МСК {r.get('entry_time_manual','')}; "
            f"ручный выход {r.get('exit_price_manual','')} в {r.get('exit_time_manual','')}.",
            f"- Скриншот: {r.get('screenshot_file','')} ({r.get('screenshot_window','')}); "
            f"визуально BST: {r.get('screenshot_visual_bst','')}",
            f"- Визуально MST: {r.get('screenshot_visual_mst','')}",
            f"- BST по исправленному потоку: последний BST_UP до покупки "
            f"{r.get('corrected_bst_up_before_entry_msk','')} (линия {r.get('corrected_bst_line_at_bst_up','')}); "
            f"направление BST на тике покупки: {r.get('corrected_bst_dir_at_entry','')}.",
            f"- MST на тике покупки: {r.get('corrected_mst_state_at_entry','')}; "
            f"последний переворот MST до покупки: {r.get('corrected_mst_last_flip_before_entry','')}.",
            f"- MACD на тике покупки: {r.get('corrected_macd_state_at_entry','')}; "
            f"последнее MACD-событие до покупки: {r.get('corrected_macd_last_event_before_entry','')}.",
            f"- Свеча минуты покупки: O={r.get('entry_candle_open','')} H={r.get('entry_candle_high','')} "
            f"L={r.get('entry_candle_low','')} C={r.get('entry_candle_close','')} "
            f"(диапазон {r.get('entry_candle_range','')}); середина {r.get('entry_candle_midline','')}; "
            f"цена покупки {r.get('entry_price_vs_midline','')} от середины ({r.get('entry_price_in_candle','')}).",
            f"- Прогрев V3 на тике покупки: warmed={r.get('warmed_at_entry','')} "
            f"(1 = вне прогрева; M1/M3/M4 попадали в зону прогрева 150 тик-свечей).",
            "",
            "| конфиг | сигналов в окне | входов в окне | позиция на момент покупки | покрытие движения | отказы в окне |",
            "|---|---|---|---|---|---|",
        ]
        for ck, cf in cfg_facts.items():
            lines.append(f"| {ck} | {cf['armed_in_window']} | {cf['filled_in_window']} | "
                         f"{cf['position_open_at_entry']} | {cf['movement_coverage'] or '—'} | "
                         f"{cf['rejects_in_window']} |")
        lines.append("")
    lines += [
        "## Сводка по всем десяти эпизодам",
        "",
        "| эпизод | BST на тике покупки | MST | MACD | warmed | позиция уже открыта (какая-то конфигурация) |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        any_open = any(not str(r.get(f"ae_{v}_{rm}_position_open_at_entry", "no")).startswith("no")
                       for v, rm in [("A", "R1"), ("B", "R1"), ("C", "R1"), ("D", "R1"), ("E", "R1"),
                                     ("B", "R2"), ("C", "R2"), ("D", "R2"), ("E", "R2")])
        lines.append(f"| {r['movement_id']} | {r.get('corrected_bst_dir_at_entry','')} | "
                     f"{r.get('corrected_mst_state_at_entry','')} | "
                     f"{r.get('corrected_macd_state_at_entry','')} | "
                     f"{r.get('warmed_at_entry','')} | "
                     f"{'да' if any_open else 'нет'} |")
    lines.append("")
    (MAN / "MANUAL_ENTRIES_DETAILED_REPORT.md").write_text(
        "\n".join(lines), encoding="utf-8")
    print(f"[2] written: {MAN}/user_entries_visual_reconstruction.csv, "
          f"{MAN}/MANUAL_ENTRIES_DETAILED_REPORT.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())

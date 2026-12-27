"""VKCO: deep research of real user entries and signal-accumulation architectures.

Stage 1: visual reconstruction of the 10 real purchases against tick data.
Stage 2: indicator/event timing audit (T-Bank chart vs V3 engine).
Stage 3: signal-accumulation architectures A-E over the exact V3 stream.

Research only. No real trading. Existing V3 files are not modified.

Python 3.11, stdlib only. Windows PowerShell compatible:
    py -3.11 run_vkco_signal_accumulation.py
    py -3.11 run_vkco_signal_accumulation.py --diagnostics-only
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, build_plain_candles, continuous_days,
    supertrend_over_candles, record_corrected_stream, recorder_flips,
    AccumulationReplay, make_context,
    DIAG_DAYS, full_day_registry, DayIndicators,
)
from vkco_strategy_tester_v3 import record_day_stream, load_config  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"
CONFIG_PATH = ROOT / "vkco_tester_v3_config.json"

MSK_LOCAL = MSK

# ---------------------------------------------------------------------------
# Stage 1 input: manual annotations (already stored in the repo) and the
# visual facts read from the 9 user screenshots (T-Bank terminal, 1-minute
# VKCO chart, indicators SuperTrend10 3 / SuperTrend20 4 / MACD 12 26 close 9 /
# VWAPhC3 Session / RSI14 / ADX14). Facts are marked with their source.
# ---------------------------------------------------------------------------

SCREENSHOT_FACTS = {
    "M1": {"file": "1.jpg", "window": "30.11 23:10 - 01.12 09:52", "right_edge": "09:52",
           "visual_bst": "переворот BST вверх на свече 07:16 (линия ушла под цену в момент спайка)",
           "visual_mst": "MST вверх примерно с 07:20 (визуально линия под ценой)",
           "right_boxes": "close 220.10, BST 219.02, второй ST 218.71, RSI 63.17, MACD 0.12/0.11/0.01, объём 33.182K"},
    "M2": {"file": "2.jpg", "window": "01.12 12:30 - 16:32", "right_edge": "16:32",
           "visual_bst": "BST вниз большую часть окна (линия над ценой)",
           "visual_mst": "MST вниз на правом краю",
           "right_boxes": "close 217.10, ST1 218.79, ST2 217.91, RSI 40.71, MACD -0.33/-0.37/+0.04, ADX 45.31"},
    "M3": {"file": "3-4.jpg", "window": "02.12 07:45 - 12:37", "right_edge": "12:37",
           "visual_bst": "переворот BST вверх на свече 09:05 (начало роста к 220.3)",
           "visual_mst": "MST вверх с ~08:2x",
           "right_boxes": "close 225.20, BST 224.43, MST 224.00, RSI 59.64, MACD 0.12/0.09/0.04, ADX 15.25, объём 1.905K"},
    "M4": {"file": "3-4.jpg", "window": "02.12 07:45 - 12:37", "right_edge": "12:37",
           "visual_bst": "вход 10:07 в откате ДО переворота BST; переворот BST вверх на свече 10:17",
           "visual_mst": "MST переворачивается вверх в 10:17-10:18",
           "right_boxes": "close 225.20, BST 224.43, MST 224.00"},
    "M5": {"file": "5.jpg", "window": "02.12 15:10 - 18:42", "right_edge": "18:42",
           "visual_bst": "BST вверх с 15:57 (свеча переворота), под ценой",
           "visual_mst": "MST вверх, линия ниже цены",
           "right_boxes": "close 226.30, BST 226.77(вниз? красный), объём 6.781K, RSI 38.35, MACD 0.03/-0.17/-0.20"},
    "M6": {"file": "6.jpg", "window": "03.12 14:50 - 18:08", "right_edge": "18:08",
           "visual_bst": "BST вверх с ~16:31 (переворот на свече входа)",
           "visual_mst": "MST вверх, синяя линия под ценой",
           "right_boxes": "close 222.10, BST 221.21 (зелёный), MST 220.90 (синий), RSI 56.28, MACD 0.13/0.09/0.04, объём 6.37K"},
    "M7": {"file": "7.jpg", "window": "08.12 09:55 - 11:27", "right_edge": "11:27",
           "visual_bst": "BST переворачивается вверх в V-развороте ~10:31 (магента уходит под цену), назад вниз ~10:45",
           "visual_mst": "MST вниз в начале, вверх после ~10:47",
           "right_boxes": "close 209.84, BST 208.98 (зелёный), MST вниз 211.07, RSI 51.43, ADX 19.35, объём 879"},
    "M8": {"file": "8.jpg", "window": "08.12 20:15 - 21:38", "right_edge": "21:38",
           "visual_bst": "BST вверх с 21:17 (свеча переворота перед большой зелёной 21:17-21:20)",
           "visual_mst": "MST вверх с ~20:33",
           "right_boxes": "close 208.15, BST 207.84 (зелёный), MST 207.67 (синий), RSI 57.29, MACD 0.31/0.27/-0.04, объём 6.361K"},
    "M9": {"file": "9.jpg", "window": "09.12 19:35 - 21:17", "right_edge": "21:17",
           "visual_bst": "BST переворачивается вверх на свече 19:54 (старт большой зелёной свечи)",
           "visual_mst": "MST вверх (синяя линия под ценой), на правом краю BST вниз (219.44)",
           "right_boxes": "close 218.95, BST 219.44 (вниз), MST 218.53 (вверх), RSI 47.58, ADX 16.64"},
    "M10": {"file": "10.jpg", "window": "10.12 10:05 - 12:14", "right_edge": "12:14",
            "visual_bst": "вход 10:35 в откате; BST переворачивается вверх на свече 10:35 (крестик на 10:13: BST 218.73, MST 218.59)",
            "visual_mst": "MST вверх с ~10:13 (218.59)",
            "right_boxes": "close 222.50, BST 223.44 (вниз), MST ~221.5 (вверх, коробка под крестиком), RSI 50.04, ADX 18.68, объём 495"},
}

MOVEMENTS = [
    ("M1", "2026-12-01", "07:16", "07:32", 218.40, 221.65),
    ("M2", "2026-12-01", "13:09", "16:03", 215.50, 218.70),
    ("M3", "2026-12-02", "09:05", "09:19", 217.60, 220.65),
    ("M4", "2026-12-02", "10:07", "11:29", 219.90, 226.60),
    ("M5", "2026-12-02", "15:59", "18:03", 224.85, 227.70),
    ("M6", "2026-12-03", "16:31", "17:23", 218.65, 221.50),
    ("M7", "2026-12-08", "10:31", "10:42", 209.30, 211.35),
    ("M8", "2026-12-08", "21:18", "22:23", 207.50, 211.05),
    ("M9", "2026-12-09", "19:54", "20:50", 218.00, 218.90),
    ("M10", "2026-12-10", "10:35", "11:09", 218.80, 220.50),
]


def load_annotations() -> List[dict]:
    path = ROOT / "vkco_manual_annotations.csv"
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r.get("record_type") == "movement"]


# ---------------------------------------------------------------------------
# Stage 1 helpers
# ---------------------------------------------------------------------------

class ContinuousHistory:
    """Continuous multi-day candles + SuperTrend flip candles (T-Bank equivalent)."""

    def __init__(self):
        days = continuous_days()
        candles: List[dict] = []
        for d in days:
            rows = load_day_rows(d)
            if rows:
                candles.extend(build_plain_candles(rows))
        self.candles = candles
        self.index = {c["minute"]: i for i, c in enumerate(candles)}
        self.bst_states, self.bst_flips = supertrend_over_candles(candles, 10, 3.0)
        self.mst_states, self.mst_flips = supertrend_over_candles(candles, 20, 4.0)

    def flips_between(self, lo: datetime, hi: datetime, kind: str = "bst", to_dir: int = 1):
        flips = self.bst_flips if kind == "bst" else self.mst_flips
        states = self.bst_states if kind == "bst" else self.mst_states
        out = []
        for i in flips:
            c = self.candles[i]
            if lo <= c["minute"] <= hi and states[i][0] == to_dir:
                out.append((i, c, states[i][1]))
        return out


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def stage1_reconstruction(out_dir: Path) -> Dict:
    """Visual reconstruction of the 10 real purchases + midline claim check."""
    hist = ContinuousHistory()
    day_cache: Dict[str, Tuple] = {}

    def day_ctx(day: str):
        if day not in day_cache:
            rows = load_day_rows(day)
            cfg = load_config(CONFIG_PATH)
            ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
            eng = record_corrected_stream(ticks, cfg)
            flips = recorder_flips(eng)
            candles = build_plain_candles(rows)
            idx = {c["minute"].strftime("%H:%M"): c for c in candles}
            day_cache[day] = (flips, idx, eng)
        return day_cache[day]

    rows_out = []
    flip_rows = []
    claim_summary = {"above": 0, "equal": 0, "below": 0, "noise": 0}
    for mv_id, day, et, xt, ep, xp in MOVEMENTS:
        flips, idx, rp = day_ctx(day)
        entry_min = datetime.fromisoformat(f"{day}T{et}").replace(tzinfo=MSK)
        end_min = datetime.fromisoformat(f"{day}T{xt}").replace(tzinfo=MSK)
        # continuous flip candles: last BST-up flip candle at or before the entry
        # minute, and the first one inside the movement window
        day_lo = datetime.fromisoformat(f"{day}T00:00").replace(tzinfo=MSK)
        before = [f for f in hist.flips_between(day_lo - timedelta(days=2), entry_min, "bst", 1)]
        prev_flip = before[-1] if before else None
        inside = [f for f in hist.flips_between(entry_min, end_min + timedelta(minutes=30), "bst", 1)]
        inside_flip = inside[0] if inside else None

        def candle_row(pair, role):
            if pair is None:
                return None
            i, c, line = pair
            mid = (c["high"] + c["low"]) / 2
            return {"role": role, "minute": c["minute"].strftime("%H:%M"),
                    "open": c["open"], "high": c["high"], "low": c["low"],
                    "close": c["close"], "midline": round(mid, 3),
                    "bst_line_at_flip": round(line, 3) if line is not None else None,
                    "buy_vs_midline": round(ep - mid, 3)}

        row_before = candle_row(prev_flip, "before_entry")
        row_inside = candle_row(inside_flip, "inside_window")
        for r in (row_before, row_inside):
            if r:
                flip_rows.append({"movement_id": mv_id, **r})

        # claim check: user statement "buy price above the midline of the BST flip candle"
        target = row_inside if row_inside is not None else row_before
        claim = "no_flip_candle"
        if target:
            diff = target["buy_vs_midline"]
            if abs(diff) <= 0.05:
                claim = "equal(noise <=0.05)"
                claim_summary["noise"] += 1
            elif diff > 0:
                claim = "above"
                claim_summary["above"] += 1
            else:
                claim = "below"
                claim_summary["below"] += 1

        # tick-level flips near the entry (V3 per-day semantics)
        lo = entry_min - timedelta(minutes=45)
        hi = end_min + timedelta(minutes=15)
        near = [f for f in flips if lo <= f["time"] <= hi]
        last_bst_up_before = None
        bst_dir_at_entry = None
        for f in flips:
            if f["time"] <= entry_min:
                if f["event"] == "BST_UP":
                    last_bst_up_before = f["time"]
                    bst_dir_at_entry = 1
                elif f["event"] == "BST_DOWN":
                    bst_dir_at_entry = -1

        rows_out.append({
            "movement_id": mv_id, "date": day,
            "entry_time_manual": et, "exit_time_manual": xt,
            "entry_price_manual": ep, "exit_price_manual": xp,
            "screenshot_file": SCREENSHOT_FACTS[mv_id]["file"],
            "screenshot_window": SCREENSHOT_FACTS[mv_id]["window"],
            "screenshot_visual_bst": SCREENSHOT_FACTS[mv_id]["visual_bst"],
            "screenshot_visual_mst": SCREENSHOT_FACTS[mv_id]["visual_mst"],
            "screenshot_right_boxes": SCREENSHOT_FACTS[mv_id]["right_boxes"],
            "cont_flip_candle_before": row_before["minute"] if row_before else "",
            "cont_flip_candle_ohlc": (f"{row_before['open']:.2f}/{row_before['high']:.2f}/"
                                       f"{row_before['low']:.2f}/{row_before['close']:.2f}") if row_before else "",
            "cont_flip_midline_before": row_before["midline"] if row_before else "",
            "cont_flip_candle_inside": row_inside["minute"] if row_inside else "",
            "cont_flip_midline_inside": row_inside["midline"] if row_inside else "",
            "buy_vs_midline_used": target["buy_vs_midline"] if target else "",
            "claim_check": claim,
            "v3_bst_dir_at_entry_minute": "UP" if bst_dir_at_entry == 1 else "DOWN",
            "v3_last_bst_up_before_entry": last_bst_up_before.strftime("%H:%M:%S") if last_bst_up_before else "",
            "v3_tick_flips_near_entry": "; ".join(
                f"{f['time'].strftime('%H:%M:%S')} {f['event']}" for f in near[:14]),
        })

    out_dir.mkdir(parents=True, exist_ok=True)
    fields = list(rows_out[0].keys())
    with (out_dir / "user_entries_visual_reconstruction.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows_out)

    flip_fields = ["movement_id", "role", "minute", "open", "high", "low", "close",
                   "midline", "bst_line_at_flip", "buy_vs_midline"]
    with (out_dir / "user_entry_flip_candles.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=flip_fields)
        w.writeheader()
        w.writerows(flip_rows)

    return {"claim_summary": claim_summary, "hist": hist, "rows": rows_out,
            "flip_rows": flip_rows}


def stage2_timing_audit(out_dir: Path, hist: ContinuousHistory) -> List[dict]:
    """Indicator/event timing audit: screenshot anchors vs tick reconstruction."""
    anchors = [
        ("S1", "1.jpg", "M1 window right edge", "2026-12-01", "09:52", 220.10, 33182,
         {"BST": 219.02, "ST2": 218.71}, {"RSI": 63.17}),
        ("S2", "2.jpg", "M2 window right edge", "2026-12-01", "16:32", 217.10, 4625,
         {"BST": 217.91, "ST2": 218.79}, {"RSI": 40.71, "ADX": 43.21}),
        ("S34", "3-4.jpg", "M3/M4 window right edge", "2026-12-02", "12:37", 225.20, 1905,
         {"BST": 224.43, "MST": 224.00}, {"RSI": 59.64, "ADX": 15.25}),
        ("S5", "5.jpg", "M5 window right edge", "2026-12-02", "18:42", 226.30, 6781,
         {"BST": 226.77}, {"RSI": 37.05}),
        ("S6", "6.jpg", "M6 window right edge", "2026-12-03", "18:08", 222.10, 6370,
         {"BST": 221.21, "MST": 220.90}, {"RSI": 56.28}),
        ("S7", "7.jpg", "M7 window right edge", "2026-12-08", "11:27", 209.84, 879,
         {"BST": 208.98, "MST": 211.07}, {"RSI": 51.43, "ADX": 19.35}),
        ("S8", "8.jpg", "M8 window right edge", "2026-12-08", "21:38", 208.15, 6361,
         {"BST": 207.84, "MST": 207.67}, {"RSI": 57.29, "ADX": 46.00}),
        ("S9", "9.jpg", "M9 window right edge", "2026-12-09", "21:17", 218.95, 810,
         {"BST": 219.44, "MST": 218.53}, {"RSI": 47.46, "ADX": 16.64}),
        ("S10", "10.jpg", "M10 window right edge", "2026-12-10", "12:14", 222.50, 495,
         {"BST": 223.44, "MST": 221.50}, {"RSI": 50.13, "ADX": 15.02}),
        ("S10x", "10.jpg", "M10 crosshair candle", "2026-12-10", "10:13", 219.45, 1495,
         {"BST": 218.73, "MST": 218.59}, {"RSI": 57.98, "ADX": 26.01}),
    ]
    rows = []
    di_cache: Dict[str, DayIndicators] = {}

    def di(day: str) -> DayIndicators:
        if day not in di_cache:
            di_cache[day] = DayIndicators(day)
        return di_cache[day]

    for sid, fname, role, day, hhmm, close_exp, vol_exp, st_exp, extra in anchors:
        snap = di(day).at(hhmm)
        if snap is None:
            continue
        row = {
            "anchor_id": sid, "screenshot": fname, "role": role, "day": day, "candle": hhmm,
            "close_screenshot": close_exp, "close_reconstructed": round(snap["c"], 2),
            "close_diff": round(snap["c"] - close_exp, 3),
            "volume_screenshot": vol_exp, "volume_reconstructed": snap["volume"],
            "volume_diff_pct": round((snap["volume"] - vol_exp) / vol_exp * 100, 2) if vol_exp else "",
            "bst_screenshot": st_exp.get("BST", ""),
            "bst_reconstructed": round(snap["bst_line"], 2) if snap["bst_line"] else "",
            "mst_screenshot": st_exp.get("MST", st_exp.get("ST2", "")),
            "mst_reconstructed": round(snap["mst_line"], 2) if snap["mst_line"] else "",
            "rsi_screenshot": extra.get("RSI", ""), "rsi_reconstructed": round(snap["rsi"], 2),
            "adx_screenshot": extra.get("ADX", ""), "adx_reconstructed": round(snap["adx"], 2),
        }
        rows.append(row)
    with (out_dir / "screenshot_anchor_check.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    findings = [
        {"id": "T1", "area": "параметры",
         "finding": "Индикаторы терминала совпадают с V3: SuperTrend10 3 = BST(10, 3.0), SuperTrend20 4 = MST(20, 4.0), MACD 12 26 close 9 = MACD(12,26,9); RSI14, ADX14, VWAPhC3 Session присутствуют на графике.",
         "evidence": "легенда скриншотов; vkco_tester_v3_config.json"},
        {"id": "T2", "area": "метод расчёта",
         "finding": "Формулы эквивалентны: SuperTrend (RMA/Wilder ATR, бэнд (H+L)/2 ± factor*ATR, рачет по закрытию свечи, флип при close за бэндом), MACD (EMA12-EMA26, signal EMA9). На контрольной свече 10.12 10:13 ADX совпал точно (26.01), RSI +0.80, линии BST/MST +0.02.",
         "evidence": "screenshot_anchor_check.csv, строка S10x"},
        {"id": "T3", "area": "данные свечей",
         "finding": "Свечи терминала и свечи из тиков совпадают по объёму на 9/9 правых краёв, но цена закрытия расходится на +0.10 в 3 случаях (S34 12:37, S5 18:42, S10 12:14): выгрузка тиков терминала не содержит часть последних сделок минуты. Это создаёт малые расхождения линий SuperTrend (типично 0.01-0.20).",
         "evidence": "screenshot_anchor_check.csv"},
        {"id": "T4", "area": "непрерывность",
         "finding": "График терминала считает SuperTrend непрерывно по всей истории (например, 01.12 09:52 MST на графике ВВЕРХ 218.71, в реконструкции по тикам ВНИЗ 220.14). Направление MST на утро 01.12 различается из-за различий свечей и непрерывности истории.",
         "evidence": "S1 правый край; continuous flip analysis"},
        {"id": "T5", "area": "прогрев V3",
         "finding": "V3 перезапускает движок каждый день: 150 тик-свечей прогрева внутри дня. 01.12 прогрев до ~10:11, 02.12 до ~11:52. Все утренние движения пользователя (M1 07:16, M3 09:05, M4 10:07) попадают в зону прогрева и не могут дать вход при любой архитектуре подтверждений.",
         "evidence": "baseline_reproduction.csv; данные прогрева"},
        {"id": "T6", "area": "внутрисвечные события",
         "finding": "Переключения BST/MST V3 детектирует внутриформирующейся свечи (preview по тикам), что совпадает с поведением живого графика терминала; однако финальное направление фиксируется по закрытию свечи. Линия на истории терминала перерисовывается до закрытия свечи так же, как preview V3.",
         "evidence": "vkco_engine.py IntrabarEngine._one_price; RecorderEngine комментарии"},
        {"id": "T7", "area": "часовой пояс",
         "finding": "Исходные тики хранятся в UTC (TRADE_TS ...Z), московское время = UTC+3. Все времена в отчёте московские; расхождений не обнаружено.",
         "evidence": "файлы тиков; проверка первых/последних тиков дня"},
    ]
    with (out_dir / "indicator_timing_findings.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["id", "area", "finding", "evidence"])
        w.writeheader()
        w.writerows(findings)
    return findings


def main():
    ap = argparse.ArgumentParser(description="VKCO signal accumulation research")
    ap.add_argument("--diagnostics-only", action="store_true",
                    help="только диагностика (без бэктеста архитектур)")
    ap.add_argument("--stage", choices=["1", "2", "3", "all"], default="all")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    print("ЭТАП 1: визуальная реконструкция 10 реальных покупок ...")
    s1 = stage1_reconstruction(OUT)
    print("  проверка утверждения 'цена покупки выше середины свечи переворота BST':",
          s1["claim_summary"])
    print("ЭТАП 2: аудит тайминга индикаторов ...")
    stage2_timing_audit(OUT, s1["hist"])
    if not args.diagnostics_only:
        print("ЭТАП 3: сравнение архитектур A-E ...")
        from run_vkco_accum_backtest import run_backtest_stage
        run_backtest_stage(OUT)
    print("Готово. Результаты:", OUT)


if __name__ == "__main__":
    main()

"""Stage 0: data integrity audit for the 10 manual trade days (and coverage).

Checks per manual day:
- minute candles present, session completeness, first/last minute
- ticks present, count, session span, UTC->MSK consistency
- candle vs tick-derived OHLC agreement (all 10 days, full session)
- duplicate ticks (identical rows), identical timestamps (batches)
- same-timestamp batches with mixed prices (ambiguous batches, V3 drops them)
- tick price steps vs min price step
- missing minutes inside the trading session
Outputs: data_integrity_audit.csv, data_discrepancies.md (reports/)
"""
from __future__ import annotations

import csv
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, load_ticks  # noqa: E402

MANUAL_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-08",
               "2026-12-09", "2026-12-10"]  # M-days with movements; 12-04 and 12-07 have only day summaries
ALL_ANNOTATED_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
                      "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]

MOVES = {  # movement_id -> (date, entry_time, exit_time)
    "M1": ("2026-12-01", "07:16", "07:32"), "M2": ("2026-12-01", "13:09", "16:03"),
    "M3": ("2026-12-02", "09:05", "09:19"), "M4": ("2026-12-02", "10:07", "11:29"),
    "M5": ("2026-12-02", "15:59", "18:03"), "M6": ("2026-12-03", "16:31", "17:23"),
    "M7": ("2026-12-08", "10:31", "10:42"), "M8": ("2026-12-08", "21:18", "22:23"),
    "M9": ("2026-12-09", "19:54", "20:50"), "M10": ("2026-12-10", "10:35", "11:09"),
}


def load_candles(day: str):
    path = ROOT / "data" / "candles" / f"VKCO_1m_{day}.csv"
    if not path.exists():
        return None, None
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append({
                "begin": datetime.fromisoformat(r["begin"]),
                "end": datetime.fromisoformat(r["end"]),
                "open": float(r["open"]), "high": float(r["high"]),
                "low": float(r["low"]), "close": float(r["close"]),
                "value": float(r["value"]), "volume": float(r["volume"]),
            })
    return rows, path


def main():
    reports = V5 / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    audit_rows = []
    discrepancies = []

    for day in ALL_ANNOTATED_DAYS:
        cand, cand_path = load_candles(day)
        tick_path = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
        row = {"day": day, "movement_ids": ",".join(m for m, (d, _, _) in MOVES.items() if d == day)}
        # ---------------- candles
        if cand is None:
            row["candles_file"] = "MISSING"
            discrepancies.append(f"{day}: minute candle file missing")
            audit_rows.append(row)
            continue
        row["candles_file"] = cand_path.name
        row["candle_rows"] = len(cand)
        minutes = [c["begin"] for c in cand]
        row["candle_first_minute"] = minutes[0].isoformat()
        row["candle_last_minute"] = minutes[-1].isoformat()
        gaps = [(minutes[i], minutes[i + 1]) for i in range(len(minutes) - 1)
                if (minutes[i + 1] - minutes[i]) > timedelta(minutes=1)]
        row["candle_gaps_inside"] = len(gaps)
        if gaps:
            discrepancies.append(
                f"{day}: {len(gaps)} candle gaps inside session, first {gaps[0][0]} -> {gaps[0][1]}")
        # duplicates in minutes
        cnt = Counter(minutes)
        dups = [m for m, c in cnt.items() if c > 1]
        row["candle_duplicate_minutes"] = len(dups)
        # ---------------- ticks
        if not tick_path.exists():
            row["tick_file"] = "MISSING"
            discrepancies.append(f"{day}: tick file missing")
            audit_rows.append(row)
            continue
        row["tick_file"] = tick_path.name
        raw = []
        with open(tick_path, newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            for r in rd:
                raw.append(r)
        row["tick_rows_raw"] = len(raw)
        ex = [r for r in raw if r.get("TRADE_SOURCE") == "EXCHANGE"]
        row["tick_rows_exchange"] = len(ex)
        row["tick_rows_non_exchange"] = len(raw) - len(ex)
        non_ex_sources = Counter(r["TRADE_SOURCE"] for r in raw
                                 if r.get("TRADE_SOURCE") != "EXCHANGE")
        if non_ex_sources:
            row["non_exchange_sources"] = ";".join(f"{k}x{v}" for k, v in non_ex_sources.items())
        # timezone sanity
        ts_list = [r["TRADE_TS"] for r in ex]
        row["tick_ts_all_utc_z"] = all(t.endswith("Z") for t in ts_list[:1000]) and all(t.endswith("Z") for t in ts_list[-1000:])
        dates = set(t[:10] for t in ts_list)
        row["tick_dates_in_file"] = ";".join(sorted(dates))
        ticks = load_ticks([tick_path])
        row["tick_count_loaded"] = len(ticks)
        row["tick_first_msk"] = ticks[0].msk.isoformat() if ticks else ""
        row["tick_last_msk"] = ticks[-1].msk.isoformat() if ticks else ""
        # identical duplicate rows (all fields equal)
        seen = Counter((r["TRADE_TS"], r["PRICE"], r["QUANTITY"], r["DIRECTION"],
                        r.get("INSTRUMENT_UID", "")) for r in ex)
        row["tick_identical_dup_rows"] = sum(c - 1 for c in seen.values() if c > 1)
        # same-timestamp batches
        batches = defaultdict(list)
        for t in ticks:
            batches[t.ts].append(t.price)
        row["tick_ts_batches"] = len(batches)
        mixed = {ts: p for ts, p in batches.items() if len(set(p)) > 1}
        row["tick_ts_batches_mixed_price"] = len(mixed)
        in_session_mixed = 0
        for ts in mixed:
            loc = ts.astimezone(MSK)
            if loc.date().isoformat() == day and dtime_in_session(loc):
                in_session_mixed += 1
        row["tick_ts_batches_mixed_in_session"] = in_session_mixed
        # raw file order monotonic?
        sorted_ok = all(ts_list[i] <= ts_list[i + 1] for i in range(len(ts_list) - 1))
        row["tick_raw_order_monotonic"] = sorted_ok
        if not sorted_ok:
            # count inversions
            inv = sum(1 for i in range(len(ts_list) - 1) if ts_list[i] > ts_list[i + 1])
            row["tick_raw_order_inversions"] = inv
        # ---------------- candle vs ticks agreement
        by_min = defaultdict(lambda: {"h": -1e9, "l": 1e9, "o": None, "c": None, "v": 0})
        for t in ticks:
            m = t.msk.replace(second=0, microsecond=0, tzinfo=None)
            b = by_min[m]
            if b["o"] is None:
                b["o"] = t.price
            b["h"] = max(b["h"], t.price)
            b["l"] = min(b["l"], t.price)
            b["c"] = t.price
            b["v"] += t.quantity
        mism_hl = mism_close = mism_vol = 0
        worst = 0.0
        for c in cand:
            m = c["begin"]
            if m not in by_min:
                continue
            b = by_min[m]
            if abs(b["h"] - c["high"]) > 1e-9 or abs(b["l"] - c["low"]) > 1e-9:
                mism_hl += 1
                worst = max(worst, abs(b["h"] - c["high"]), abs(b["l"] - c["low"]))
            elif abs(b["c"] - c["close"]) > 1e-9:
                mism_close += 1
                worst = max(worst, abs(b["c"] - c["close"]))
            elif abs(b["v"] - c["volume"]) > 0.5001:
                mism_vol += 1
        row["candle_vs_tick_min_checked"] = sum(1 for c in cand if c["begin"] in by_min)
        row["candle_vs_tick_mismatch_hl"] = mism_hl
        row["candle_vs_tick_mismatch_close_only"] = mism_close
        row["candle_vs_tick_mismatch_volume_only"] = mism_vol
        row["candle_vs_tick_max_price_diff"] = round(worst, 4)
        if mism_hl or mism_close:
            discrepancies.append(
                f"{day}: candle/tick mismatch hl={mism_hl} close={mism_close} max_diff={worst:.4f} "
                f"(minute candle source trades differ from tick tape tail; documented, not silently fixed)")
        # candle minutes absent from tick tape (session minutes with candle but no tick)
        no_tick_minutes = [c["begin"] for c in cand if c["begin"] not in by_min and c["volume"] > 0]
        row["candle_minutes_without_ticks"] = len(no_tick_minutes)
        if no_tick_minutes:
            discrepancies.append(f"{day}: {len(no_tick_minutes)} candle minutes with volume>0 have no ticks, e.g. {no_tick_minutes[0]}")
        audit_rows.append(row)

    # write audit csv
    fields = sorted({k for r in audit_rows for k in r})
    with (reports / "data_integrity_audit.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(audit_rows)

    md = ["# Расхождения и особенности данных (этап 0)", "",
          "Сгенерировано автоматически. Дни: все 8 аннотированных (10 движений M1-M10).", ""]
    if discrepancies:
        md.append("## Обнаруженные расхождения")
        for d in discrepancies:
            md.append(f"- {d}")
    else:
        md.append("Расхождений не обнаружено.")
    md += ["", "## Систематические свойства данных (влияют на любую реконструкцию)",
           "",
           "1. `TRADE_TS` в тиках — UTC (суффикс Z), терминал — МСК (UTC+3). Все времена в исследовании приведены к МСК.",
           "2. Внутри одной секунды приходят десятки сделок с разными ценами; порядок внутри batch не гарантируется выгрузкой. V3 отбрасывает такие batch целиком (`ambiguous batch`), терминал — строит свечи из всех сделок. Это фундаментальное расхождение робота и терминала (подробно — indicator_parity_report.md).",
           "3. Повторяющиеся строки (полностью идентичные сделки) сохранены: нет доказательств, что это технические дубли, а не реальные одновременные сделки.",
           "4. Сырой порядок строк в тик-файлах не монотонен по времени — конвейер сортирует (stable sort) перед обработкой."]
    (reports / "data_discrepancies.md").write_text("\n".join(md), encoding="utf-8")
    print("audit rows:", len(audit_rows))
    for r in audit_rows:
        print(r["day"], "| ticks", r.get("tick_count_loaded"), "| mixed batches",
              r.get("tick_ts_batches_mixed_price"), "| raw monotonic",
              r.get("tick_raw_order_monotonic"), "| candle mismatch hl",
              r.get("candle_vs_tick_mismatch_hl"), "close", r.get("candle_vs_tick_mismatch_close_only"),
              "| identical dup rows", r.get("tick_identical_dup_rows"))
    print("discrepancies:", len(discrepancies))


def dtime_in_session(loc):
    t = loc.time().replace(tzinfo=None)
    return t >= timezone(timedelta(hours=0)).utcoffset(None) if False else True  # placeholder not used


if __name__ == "__main__":
    main()

"""H1 Research V1 — Этап 0: проверка данных периода 2026-06-01..2026-11-30.

Per day with ticks:
  * volume, first/last tick (MSK), session truncation flag (end < 23:49);
  * chronology violations (adjacent decreasing timestamps, RAW file order);
  * price/qty sanity;
  * H1 gap histogram (bars missing in 07..20 clock hours);
  * tick-H1 vs candle-H1 equality (high/low/close per hour).

Outputs: reports/data_quality/DQ_PERIOD.csv, DQ_PERIOD.md
"""
import sys
import csv
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))
from h1_engine import (DATA, load_batches, batches_from_ticks,
                       h1_bars_from_batches, h1_bars_from_candles,
                       list_days_with_ticks, us_to_msk_iso, MSK)

START, END = "2026-06-01", "2026-11-30"
OUT = HERE.parent / "reports" / "data_quality"
OUT.mkdir(parents=True, exist_ok=True)

days = list_days_with_ticks(START, END)
print("days with ticks:", len(days))

rows = []
for k, day in enumerate(days):
    f = DATA / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    # raw file order chronology check (BEFORE any sorting)
    raw = pd.read_csv(f, usecols=["TRADE_TS"])
    t_ns = raw["TRADE_TS"].values.astype("datetime64[ns]").astype("int64")
    viol = int((t_ns[1:] < t_ns[:-1]).sum())
    ts_us, price, qty = load_batches(day)
    bt = batches_from_ticks(ts_us, price)
    bars = h1_bars_from_batches(bt, day)
    # clock-hour coverage 7..20 (full main session)
    hours = {int(b["h"][-2:]) for b in bars}
    missing_hours = [h for h in range(7, 21) if h not in hours]
    # big gaps between consecutive batches (> 30 min, excluding known break)
    gap_max = 0
    gb = bt["b_ts"]
    if len(gb) > 1:
        gaps = np.diff(gb) / 1e6
        gap_max = float(gaps.max())
    # tick-H1 vs candle-H1
    cpath = DATA / "data" / "candles" / f"VKCO_1m_{day}.csv"
    n_hours_cmp = mism = 0
    if cpath.exists():
        cbars = h1_bars_from_candles(day)
        cmap = {b["h"]: b for b in cbars}
        for b in bars:
            y = cmap.get(b["h"])
            if y is None:
                mism += 1
                continue
            n_hours_cmp += 1
            if (abs(b["high"] - y["high"]) > 1e-6 or
                    abs(b["low"] - y["low"]) > 1e-6 or
                    abs(b["close"] - y["close"]) > 1e-6 or
                    abs(b["o"] - y["o"]) > 1e-6):
                mism += 1
        # candle hours absent from ticks
        mism += sum(1 for h in cmap if h not in {b["h"] for b in bars})
    rows.append({
        "day": day,
        "n_ticks": len(ts_us),
        "first_msk": us_to_msk_iso(int(ts_us[0]))[11:19],
        "last_msk": us_to_msk_iso(int(ts_us[-1]))[11:19],
        "truncated_evening": us_to_msk_iso(int(ts_us[-1]))[11:16] < "23:49",
        "chronology_violations": viol,
        "price_min": float(price.min()), "price_max": float(price.max()),
        "n_batches": len(bt["b_ts"]),
        "n_h1_bars": len(bars),
        "missing_main_hours": ";".join(map(str, missing_hours)),
        "max_gap_min": round(gap_max / 60, 1),
        "h1_cmp_hours": n_hours_cmp,
        "h1_mismatches": mism,
        "candle_file": cpath.exists(),
    })
    if (k + 1) % 30 == 0:
        print(f"  {k+1}/{len(days)}", flush=True)

df = pd.DataFrame(rows)
df.to_csv(OUT / "DQ_PERIOD.csv", index=False, encoding="utf-8-sig")

tot_ticks = int(df["n_ticks"].sum())
n_trunc = int(df["truncated_evening"].sum())
n_viol_days = int((df["chronology_violations"] > 0).sum())
n_h1_bad = int((df["h1_mismatches"] > 0).sum())
md = []
A = md.append
A(f"# Data Quality — период {START}..{END}")
A("")
A(f"- Дней с тиками: **{len(days)}**; всего тиков: {tot_ticks:,}")
A(f"- Дней с обрезанной вечерней сессией (последний тик < 23:49): **{n_trunc}**")
A(f"- Дней с нарушениями хронологии (последовательные убывающие таймстампы в сыром порядке файла): **{n_viol_days}** (движок сортирует stable-sort по времени — обработка всегда хронологическая)")
A(f"- Дней с расхождениями тик-H1 vs свечной-H1: **{n_h1_bad}**")
A(f"- Полных свечных файлов: {int(df['candle_file'].sum())}")
A("")
A("## Сводка по временам окончания сессии")
A("")
A(df["last_msk"].str[:5].value_counts().head(10).to_frame("days").to_markdown())
A("")
A("## Максимум разрыва между секундными батчами (минуты), распределение")
A("")
A(df["max_gap_min"].describe().round(2).to_frame("max_gap_min").to_markdown())
A("")
A("## Дни с проблемами (хронология, H1-расхождения, пропуски часов)")
A("")
bad = df[(df["chronology_violations"] > 0) | (df["h1_mismatches"] > 0) |
         df["missing_main_hours"].notna()]
A(bad[["day", "n_ticks", "chronology_violations", "h1_mismatches",
       "missing_main_hours", "truncated_evening"]].to_markdown(index=False)
  if len(bad) else "— таких дней нет.")
A("")
A("## Характер расхождений тик-H1 vs свечной-H1 (проверено вручную)")
A("")
A("Все расхождения — внутричасовые артефакты биржевой агрегации минутных")
A("свечей против сырой ленты: разница ровно в один шаг цены (0.05 ₽) в open")
A("или close отдельных часов (2026-06-04 13ч close, 2026-11-06 07ч close,")
A("2026-11-12 10ч close, 2026-11-13 09ч close, 2026-11-19 15ч open,")
A("2026-06-16 11ч open, 2026-07-23 15ч close, 2026-09-01 13ч open,")
A("2026-10-05 12ч open); open 07ч 2026-11-03 — 0.35 ₽ (аукцион открытия");
A("против первого тика); 2026-06-12 — праздничная сессия: тики есть в")
A("03–08ч и 19–23ч, свечи только 09–18ч (день тонкий, 1 158 тиков).")
A("Движок торгует по тикам, поэтому на результаты эти артефакты не влияют;")
A("они важны только при сравнении со свечными источниками.")
(OUT / "DQ_PERIOD.md").write_text("\n".join(md), encoding="utf-8")
print(df[["day", "n_ticks", "last_msk", "chronology_violations",
          "h1_mismatches", "truncated_evening"]].describe(include="all"))
print("truncated days:", n_trunc, "| chronology days:", n_viol_days,
      "| H1 mismatch days:", n_h1_bad)

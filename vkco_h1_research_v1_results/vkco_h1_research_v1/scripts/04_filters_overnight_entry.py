"""H1 Research V1 — Этапы В/Г: фильтры, overnight, сравнение входов.

Matrix (all F4 N=60, period 2026-06-01..2026-11-30, intraday unless noted):

  Фильтры (канонические пороги, без подгонки) на FIX08_X1 и BST_X1:
    f_adx20    ADX(14) >= 20
    f_ema50    close > EMA(50) H1
    f_atr040   ATR10(H1)/close >= 0.4%
    f_er030    Kaufman ER(10) >= 0.30
    f_chopp55  Choppiness(14) <= 55
  Overnight:
    ov_FIX08   overnight=True, FIX08_X1
    ov_BST     overnight=True, BST_X1
  Вход (сравнение тайминга):
    ib_FIX08   entry_mode=intrabar_breakout, FIX08_X1
    ib_BST     entry_mode=intrabar_breakout, BST_X1

Concentration metric: net_ex_top1 = net − best single trade (устойчивость
к одной сделке).  Split-half: Jun..Sep vs Oct..Nov (без оптимизации).

Outputs: reports/{filters,overnight,entry_comparison}/…  + MATRIX.md
"""
import sys
import json
import time
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))
from h1_engine import (H1Sim, list_days_with_ticks, prior_days,
                       metrics_from_trades, trades_to_dicts)

START, END = "2026-06-01", "2026-11-30"
OUT = HERE.parent / "reports"
for sub in ("filters", "overnight", "entry_comparison"):
    (OUT / sub).mkdir(parents=True, exist_ok=True)

WARM = prior_days(START, 15, source="candles")
DAYS = list_days_with_ticks(START, END)
print(f"period days: {len(DAYS)}")

RUNS = []
for pol in ("FIX08", "BST"):
    for fname, f in [("f_adx20", {"adx_min": 20}),
                     ("f_ema50", {"ema50": True}),
                     ("f_atr040", {"atr_pct_min": 0.004}),
                     ("f_er030", {"er_min": 0.30}),
                     ("f_chopp55", {"chopp_max": 55.0})]:
        RUNS.append((f"{fname}_{pol}", dict(family="F4", lookback=60,
                    stop_policy=pol, variant="X1", filters=f)))
    RUNS.append((f"ov_{pol}", dict(family="F4", lookback=60,
                stop_policy=pol, variant="X1", overnight=True)))
    RUNS.append((f"ib_{pol}", dict(family="F4", lookback=60,
                stop_policy=pol, variant="X1",
                entry_mode="intrabar_breakout")))


def run_one(name, kw):
    t0 = time.time()
    sim = H1Sim(warmup_days=WARM, warmup_source="candles", **kw)
    for d in DAYS:
        sim.run_day(d)
    sim.finish(DAYS[-1])
    trades = trades_to_dicts(sim)
    m = metrics_from_trades(trades)
    print(f"[{name}] trades={m['trades']} net={m['net_pnl']:.1f} "
          f"({time.time()-t0:.0f}s)", flush=True)
    return name, sim, trades, m


if __name__ == "__main__":
    from multiprocessing import Pool
    with Pool(4) as pool:
        res = pool.starmap(run_one, RUNS)

    rows = []
    for name, sim, trades, m in res:
        nets = sorted([t["net"] for t in trades], reverse=True)
        top1 = nets[0] if nets else 0.0
        # split halves (chronological by entry date)
        h1n = sum(t["net"] for t in trades if t["entry_ts"][:7] <= "2026-09")
        h2n = sum(t["net"] for t in trades if t["entry_ts"][:7] >= "2026-10")
        n1 = sum(1 for t in trades if t["entry_ts"][:7] <= "2026-09")
        row = {"run": name, "trades": m["trades"], "net": round(m["net_pnl"], 2),
               "pf": round(m["pf"], 3) if m["pf"] else None,
               "winrate": round(m["winrate"], 3) if m["winrate"] is not None else None,
               "expectancy": round(m["expectancy"], 2) if m["expectancy"] is not None else None,
               "max_dd": round(m["max_dd"], 2),
               "net_ex_top1": round(m["net_pnl"] - top1, 2),
               "top1_trade": round(top1, 2),
               "h1_jun_sep_net": round(h1n, 2), "h1_jun_sep_n": n1,
               "h2_oct_nov_net": round(h2n, 2), "h2_oct_nov_n": m["trades"] - n1,
               "overnight": name.startswith("ov_"),
               "entry_mode": "intrabar" if name.startswith("ib_") else "bar_close",
               "rejected": len(sim.rejected)}
        rows.append(row)
        sub = ("overnight" if name.startswith("ov_")
               else "entry_comparison" if name.startswith("ib_")
               else "filters")
        pd.DataFrame(trades).to_csv(OUT / sub / f"trades_{name}.csv",
                                    index=False, encoding="utf-8-sig")
    df = pd.DataFrame(rows)
    df.to_csv(OUT / "MATRIX.csv", index=False, encoding="utf-8-sig")
    cols = ["run", "trades", "net", "pf", "winrate", "max_dd",
            "net_ex_top1", "top1_trade", "h1_jun_sep_net", "h2_oct_nov_net"]
    md = ["# Матрица: фильтры / overnight / вход (F4 N60, 2026-06..11)", "",
          df[cols].to_markdown(index=False), "",
          "Примечания: net_ex_top1 = net без лучшей сделки (устойчивость к",
          "одной сделке). h1/h2 — помесячные половины без оптимизации.",
          "Фильтры канонические (ADX>=20, close>EMA50, ATR10%>=0.4%, ER10>=0.3,",
          "CHOPP<=55) — НЕ подогнаны под период."]
    (OUT / "MATRIX.md").write_text("\n".join(md), encoding="utf-8")
    print("matrix written")

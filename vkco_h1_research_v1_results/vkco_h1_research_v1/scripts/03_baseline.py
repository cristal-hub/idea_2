"""H1 Research V1 — Этап B: базовые стратегии на периоде 2026-06-01..2026-11-30.

Configs (family F4, lookback N=60 H1 bars, MST(20,4)/BST(10,3)/MACD(12,26,9)):
  F4_N60_FIX08_X1     — fixed stop 0.8%, no management (audited baseline)
  F4_N60_BST_X1       — initial stop = BST line at entry
  F4_N60_BSTATR_X1    — initial stop = BST line - ATR10(H1)
  F4_N60_FIX08_A2     — FIX08 start + ATR(2.0) trailing ratchet
  F4_N60_BST_A2       — BST start + ATR(2.0) trailing ratchet

All intraday (session-end close 22:59 MSK), 1 share, commission 0.05%/side,
slippage 0.02%/side.  ONE continuous sim per config across the whole period
(warmup = 15 prior candle days before 2026-06-01, indicators carry between
days).  No parameter tuning here — canonical parameters only.

Outputs: reports/baseline/{baseline_summary.csv, trades_*.csv,
equity_*.csv, decisions_F4_N60_FIX08_X1.csv, BASELINE.md}
"""
import sys
import csv
import time
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))
from h1_engine import (H1Sim, list_days_with_ticks, prior_days,
                       metrics_from_trades, trades_to_dicts)

START, END = "2026-06-01", "2026-11-30"
OUT = HERE.parent / "reports" / "baseline"
OUT.mkdir(parents=True, exist_ok=True)

CONFIGS = [
    ("F4_N60_FIX08_X1",  dict(family="F4", lookback=60, stop_policy="FIX08",
                              variant="X1")),
    ("F4_N60_BST_X1",    dict(family="F4", lookback=60, stop_policy="BST",
                              variant="X1")),
    ("F4_N60_BSTATR_X1", dict(family="F4", lookback=60, stop_policy="BST_ATR",
                              variant="X1")),
    ("F4_N60_FIX08_A2",  dict(family="F4", lookback=60, stop_policy="FIX08",
                              variant="A2")),
    ("F4_N60_BST_A2",    dict(family="F4", lookback=60, stop_policy="BST",
                              variant="A2")),
]

WARM = prior_days(START, 15, source="candles")
DAYS = list_days_with_ticks(START, END)
print(f"period days: {len(DAYS)}, warmup: {WARM[0]}..{WARM[-1]}")


def run_config(name, kw):
    t0 = time.time()
    sim = H1Sim(overnight=False, warmup_days=WARM, warmup_source="candles",
                **kw)
    for d in DAYS:
        sim.run_day(d)
    sim.finish(DAYS[-1])
    trades = trades_to_dicts(sim)
    m = metrics_from_trades(trades)
    print(f"[{name}] trades={m['trades']} net={m['net_pnl']:.0f} "
          f"pf={m['pf']} wr={m['winrate']} "
          f"({time.time()-t0:.0f}s)", flush=True)
    return sim, trades, m


def run_all_serial():
    results = {}
    for name, kw in CONFIGS:
        results[name] = run_config(name, kw)
    return results


def run_all_parallel():
    from multiprocessing import Pool
    with Pool(min(4, len(CONFIGS))) as pool:
        res = pool.starmap(run_config, [(n, k) for n, k in CONFIGS])
    return {n: r for (n, _), r in zip(CONFIGS, res)}


if __name__ == "__main__":
    results = run_all_parallel()

    # ---------------- summary
    rows = []
    for name, (sim, trades, m) in results.items():
        rows.append({"config": name, **{k: m[k] for k in
                    ("trades", "net_pnl", "gross_pnl", "pf", "winrate",
                     "expectancy", "max_dd", "max_losing_streak",
                     "avg_duration_h", "overnight_share")},
                     "rejected_entries": len(sim.rejected)})
    pd.DataFrame(rows).to_csv(OUT / "baseline_summary.csv", index=False,
                              encoding="utf-8-sig")

    # ---------------- trades / equity / decisions
    for name, (sim, trades, m) in results.items():
        pd.DataFrame(trades).to_csv(OUT / f"trades_{name}.csv", index=False,
                                    encoding="utf-8-sig")
        eq = pd.DataFrame(trades).groupby(
            lambda i: trades[i]["entry_ts"][:10])["net"].sum() \
            if trades else pd.Series(dtype=float)
        eqdf = eq.rename("net").reset_index().rename(columns={"index": "day"})
        eqdf["cum_net"] = eqdf["net"].cumsum()
        eqdf.to_csv(OUT / f"equity_{name}.csv", index=False,
                    encoding="utf-8-sig")
    sim0, trades0, _ = results["F4_N60_FIX08_X1"]
    pd.DataFrame(sim0.decisions).to_csv(
        OUT / "decisions_F4_N60_FIX08_X1.csv", index=False,
        encoding="utf-8-sig")

    # ---------------- report
    md = []
    A = md.append
    A("# Baseline — H1 F4(N60) на 2026-06-01..2026-11-30")
    A("")
    A(f"- Торговых дней: {len(DAYS)}; warmup: {WARM[0]}..{WARM[-1]} (свечи)")
    A("- Интрадей (закрытие по 22:59 MSK), 1 акция, комиссия 0.05%/сторона,")
    A("  слиппедж 0.02%/сторона; решение на закрытии H1-бара, вход первым")
    A("  секундным батчем следующего часа; стоп-тест по LOW секундных батчей.")
    A("- Параметры канонические (без подгонки под период).")
    A("")
    A("## Итоги")
    A("")
    A("| Конфиг | Сделок | Net, ₽ | PF | Winrate | Expect, ₽ | MaxDD, ₽ | Макс. серия минусов | Ср. длит., ч | Отклон. входов |")
    A("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        pf = f"{r['pf']:.2f}" if r["pf"] else "—"
        wr = f"{r['winrate']*100:.0f}%" if r["winrate"] is not None else "—"
        A(f"| {r['config']} | {r['trades']} | {r['net_pnl']:.0f} | {pf} | {wr} | "
          f"{r['expectancy']:.2f} | {r['max_dd']:.0f} | {r['max_losing_streak']} | "
          f"{r['avg_duration_h']:.1f} | {r['rejected_entries']} |")
    A("")
    A("## Помесячная разбивка net (F4_N60_FIX08_X1)")
    A("")
    if trades0:
        tr = pd.DataFrame(trades0)
        tr["month"] = tr["entry_ts"].str[:7]
        A(tr.groupby("month")["net"].agg(["sum", "count"]).to_markdown(
            headers=["Net, ₽", "Сделок"]))
    else:
        A("— сделок нет.")
    (OUT / "BASELINE.md").write_text("\n".join(md), encoding="utf-8")
    print("baseline report written")

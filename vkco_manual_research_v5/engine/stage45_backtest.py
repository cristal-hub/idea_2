"""Stage 4+5: full-period backtest of entry variants on dev/val/OOS.

Variants (per ТЗ §8):
- V3 baseline reference (from existing V3 reports, not re-run here)
- A: MST UP + MACD bull + fresh BST flip + price > provisional mid
- B: wait-after-flip — trigger on mid-cross at any time while BST UP (no fresh flip needed)
- C: fixed flip-candle mid (mid of the candle where BST flipped, as known then)
- D: return above mid after dipping below (re-cross)
- E: margin above mid (0/1/2/3 price steps of 0.05)
- F: all three aligned (no fresh flip required): BST UP + MST UP + MACD bull + price > mid

Period: 2026-08-24 .. 2026-12-25, full sessions only (>=5000 exchange ticks),
split 60/20/20 chronological: dev / validation / OOS.
Costs: commission 0.05%+slippage 0.02% per side. Session end 22:59 MSK.
Exits: V3 PositionGuard mechanics (SL=BST line at entry, BE, TS).

Outputs: reports/strategy_ranking.csv, all_trades.csv, daily_results.csv, oos_results.csv
"""
from __future__ import annotations

import csv
import json
import sys
import time as time_mod
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, load_ticks  # noqa: E402
from engine.v5_engine import V5Engine, default_params, load_candle_rows, warm_with_candles  # noqa: E402
import engine.stage2_reconstruct as s2  # noqa: E402

PERIOD_START = "2026-08-24"
PERIOD_END = "2026-12-25"
DIAG_DAYS = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}
MIN_TICKS_FULL_DAY = 5000

VARIANTS = {
    "A": {"variant": "A"},
    "B": {"variant": "B"},
    "C": {"variant": "C"},
    "D": {"variant": "D"},
    "E0": {"variant": "E", "mid_margin_steps": 0, "allow_later": True},
    "E1": {"variant": "E", "mid_margin_steps": 1, "allow_later": True},
    "E2": {"variant": "E", "mid_margin_steps": 2, "allow_later": True},
    "E3": {"variant": "E", "mid_margin_steps": 3, "allow_later": True},
    "F": {"variant": "F"},
}


def available_days():
    days = []
    d = datetime.fromisoformat(PERIOD_START).date()
    end = datetime.fromisoformat(PERIOD_END).date()
    while d <= end:
        p = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{d.isoformat()}.csv"
        c = ROOT / "data" / "candles" / f"VKCO_1m_{d.isoformat()}.csv"
        if p.exists() and c.exists():
            days.append(d.isoformat())
        d += timedelta(days=1)
    return days


def day_is_full(day):
    """Full session heuristic: >=5000 exchange ticks and >=900 candle minutes."""
    c = load_candle_rows(day)
    if c is None or len(c) < 900:
        return False
    # quick tick count without full parse
    n = 0
    with open(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv", newline="",
              encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("TRADE_SOURCE") == "EXCHANGE":
                n += 1
    return n >= MIN_TICKS_FULL_DAY


def split_days(days):
    n = len(days)
    n_dev = int(round(n * 0.6))
    n_val = int(round(n * 0.2))
    return days[:n_dev], days[n_dev:n_dev + n_val], days[n_dev + n_val:]


def run_variant(variant_key, cfg, days, split_name, checkpoint=None):
    p = default_params()
    p.update(cfg)
    trades_out = []
    daily_out = []
    for idx, day in enumerate(days):
        warm = s2.prior_trading_days(day, k=10)
        eng = V5Engine(p, warm)
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng.run_day(ticks)
        day_net = 0.0
        for t in eng.trades:
            ep = round(t.entry_price, 4)
            xp = round(t.exit_price, 4)
            # recompute gross/net from the ROUNDED prices so the CSV is
            # internally consistent (gross = exit - entry; costs from prices)
            gross = round(xp - ep, 5)
            net = round(gross - ep * 0.0005 - xp * 0.0005, 5)
            trades_out.append({
                "split": split_name, "variant": variant_key,
                "trade_id": f"{variant_key}-{t.trade_id}",
                "date": day,
                "entry_time": t.entry_time, "entry_price": ep,
                "exit_time": t.exit_time, "exit_price": xp,
                "exit_reason": t.exit_reason,
                "initial_stop": round(t.initial_stop, 4),
                "final_stop": round(t.extra.get("final_stop", 0.0), 4),
                "net_pnl": net,
                "gross_pnl": gross,
                "mfe_pct": round(t.mfe_pct * 100, 4),
                "mae_pct": round(t.mae_pct * 100, 4),
                "be_active": t.be_active, "ts_active": t.ts_active,
            })
            day_net += net
        daily_out.append({"split": split_name, "variant": variant_key, "date": day,
                          "trades": len(eng.trades),
                          "net": round(day_net, 5)})
        if checkpoint and idx % 10 == 0:
            checkpoint(variant_key, idx, day)
    return trades_out, daily_out


def metrics(trades):
    if not trades:
        return {"trades": 0, "net": 0.0, "pf": None, "winrate": None,
                "max_dd": 0.0, "avg_win": None, "avg_loss": None, "expectancy": None}
    nets = [t["net_pnl"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    # max drawdown over trade sequence (per-day aggregation for realism)
    pf = gross_win / gross_loss if gross_loss > 0 else None
    dd = 0.0
    run = 0.0
    peak = 0.0
    for x in nets:
        run += x
        peak = max(peak, run)
        dd = max(dd, peak - run)
    return {"trades": len(nets), "net": round(sum(nets), 4),
            "pf": round(pf, 4) if pf is not None else None,
            "winrate": round(len(wins) / len(nets), 4),
            "max_dd": round(dd, 4),
            "avg_win": round(sum(wins) / len(wins), 4) if wins else None,
            "avg_loss": round(sum(losses) / len(losses), 4) if losses else None,
            "expectancy": round(sum(nets) / len(nets), 4),
            "mfe_avg": round(sum(t["mfe_pct"] for t in trades) / len(trades), 4),
            "mae_avg": round(sum(t["mae_pct"] for t in trades) / len(trades), 4)}


def main():
    reports = V5 / "reports"
    t0 = time_mod.time()
    days_all = available_days()
    full = []
    for d in days_all:
        if d in DIAG_DAYS:
            continue
        if day_is_full(d):
            full.append(d)
    dev, val, oos = split_days(full)
    print(f"period days available: {len(days_all)}, full non-diag: {len(full)}")
    print(f"dev {len(dev)} ({dev[0]}..{dev[-1]}), val {len(val)} ({val[0]}..{val[-1]}), oos {len(oos)} ({oos[0]}..{oos[-1]})")

    all_trades = []
    all_daily = []
    ranking = []
    for key, cfg in VARIANTS.items():
        tv, dv = run_variant(key, cfg, dev, "dev")
        tva, dva = run_variant(key, cfg, val, "validation")
        tos, dos = run_variant(key, cfg, oos, "oos")
        all_trades += tv + tva + tos
        all_daily += dv + dva + dos
        for split_name, tr in (("dev", tv), ("validation", tva), ("oos", tos)):
            m = metrics(tr)
            ranking.append({"variant": key, "split": split_name, **m})
        print(f"{key}: dev={metrics(tv)['net']} val={metrics(tva)['net']} oos={metrics(tos)['net']} ({time_mod.time()-t0:.0f}s)")

    with (reports / "strategy_ranking.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(ranking[0].keys()))
        w.writeheader()
        w.writerows(ranking)
    with (reports / "all_trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(all_trades[0].keys()))
        w.writeheader()
        w.writerows(all_trades)
    with (reports / "daily_results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(all_daily[0].keys()))
        w.writeheader()
        w.writerows(all_daily)
    with (reports / "oos_results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(ranking[0].keys()))
        w.writeheader()
        w.writerows([r for r in ranking if r["split"] == "oos"])
    (reports / "period_split.json").write_text(
        json.dumps({"dev": dev, "validation": val, "oos": oos, "full": full}, indent=1),
        encoding="utf-8")
    print("total trades rows:", len(all_trades))
    print("done in", round(time_mod.time() - t0, 1), "s")


if __name__ == "__main__":
    main()

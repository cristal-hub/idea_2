"""V6.2 metrics (ТЗ §22) — full metric set from trade records.

Trades are dicts from sim.trades_to_dicts. All PnL in RUB per 1 share;
percent = fraction of entry price (sum of per-trade percents, explicitly
NOT a capital return); R units divide gross by the initial risk
(entry_price - initial_stop) when positive.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Optional


def _pf(gw, gl):
    if gl == 0.0:
        return None if gw == 0.0 else float("inf")
    return gw / gl


def max_drawdown(nets):
    eq = peak = dd = 0.0
    for x in nets:
        eq += x
        if eq > peak:
            peak = eq
        if peak - eq > dd:
            dd = peak - eq
    return dd


def streaks(nets):
    """(max losing streak, max winning streak)."""
    ml = mw = cl = cw = 0
    for x in nets:
        if x <= 0:
            cl += 1; cw = 0
            ml = max(ml, cl)
        else:
            cw += 1; cl = 0
            mw = max(mw, cw)
    return ml, mw


def metrics_from_trades(trades: list) -> dict:
    if not trades:
        return {"trades": 0}
    nets = [t["net"] for t in trades]
    gross = [t["gross"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gw, gl = sum(wins), -sum(losses)
    durs = [t["duration_sec"] for t in trades if t.get("duration_sec") is not None]
    durs_sorted = sorted(durs)
    mfe = [t["mfe_pct"] for t in trades]
    mae = [t["mae_pct"] for t in trades]
    ml, mw = streaks(nets)
    # capture ratio: realized gross % / MFE % (per trade, then averaged)
    caps = []
    for t in trades:
        if t["mfe_pct"] and t["mfe_pct"] > 0:
            realized_pct = t["gross"] / t["entry_price"] * 100
            caps.append(realized_pct / t["mfe_pct"])
    comm = sum(t["entry_commission"] + t["exit_commission"] for t in trades)
    slip = sum(t["entry_slip"] + t["exit_slip"] for t in trades)
    r_units = []
    for t in trades:
        risk = t["entry_price"] - t["initial_stop"]
        if risk > 0:
            r_units.append(t["gross"] / risk)
    return {
        "trades": len(trades),
        "wins": len(wins), "losses": len(losses),
        "winrate": round(len(wins) / len(nets), 4),
        "gross_profit": round(gw, 4), "gross_loss": round(gl, 4),
        "gross_pnl": round(sum(gross), 4),
        "net_pnl": round(sum(nets), 4),
        "pf": (round(_pf(gw, gl), 4) if _pf(gw, gl) is not None else None)
              if _pf(gw, gl) != float("inf") else float("inf"),
        "pf_str": (f"{_pf(gw, gl):.3f}" if gl > 0 else
                   ("inf" if gw > 0 else "n/a")),
        "expectancy": round(sum(nets) / len(nets), 5),
        "avg_win": round(gw / len(wins), 4) if wins else None,
        "avg_loss": round(gl / len(losses), 4) if losses else None,
        "payoff": round((gw / len(wins)) / (gl / len(losses)), 4)
                  if wins and losses and gl > 0 else None,
        "max_dd": round(max_drawdown(nets), 4),
        "max_losing_streak": ml, "max_winning_streak": mw,
        "avg_hold_min": round(sum(durs) / len(durs) / 60, 1) if durs else None,
        "med_hold_min": (round(durs_sorted[len(durs_sorted) // 2] / 60, 1)
                         if durs_sorted else None),
        "avg_mfe_pct": round(sum(mfe) / len(mfe), 4),
        "avg_mae_pct": round(sum(mae) / len(mae), 4),
        "capture_ratio": round(sum(caps) / len(caps), 4) if caps else None,
        "total_commission": round(comm, 4),
        "total_slippage": round(slip, 4),
        "avg_r": round(sum(r_units) / len(r_units), 4) if r_units else None,
        "net_pnl_pct": round(sum(t["net"] / t["entry_price"] * 100
                                 for t in trades), 4),
    }


def by_day(trades: list) -> dict:
    out = defaultdict(float)
    for t in trades:
        out[t["entry_ts"][:10]] += float(t["net"])
    return dict(out)


def by_period(trades: list, key) -> dict:
    out = defaultdict(float)
    for t in trades:
        out[key(t)] += float(t["net"])
    return dict(out)

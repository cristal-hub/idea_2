"""V7 §10 robustness + §6 cost stress tables."""
from __future__ import annotations

import csv
from collections import defaultdict

from v7.analytics import summarize


def robustness_table(trades: list, cfg_id: str) -> list:
    """Concentration diagnostics: dependence of the result on the largest
    winners.  Large profitable trades are NOT treated as a defect — the
    point is to quantify how much the result depends on them."""
    if not trades:
        return [{"config": cfg_id, "trades": 0}]
    chron = sorted(trades, key=lambda t: t["entry_ts"])
    s = summarize(chron)
    nets = sorted((t["net_pnl"] for t in trades), reverse=True)
    pos = sum(x for x in nets if x > 0)
    # best day / month by net
    by_day, by_month = defaultdict(float), defaultdict(float)
    for t in trades:
        by_day[t["day"]] += t["net_pnl"]
        by_month[t["entry_ts"][:7]] += t["net_pnl"]
    best_day = max(by_day.values())
    best_month = max(by_month.values())
    top_shares = {}
    for k in (1, 3, 5, 10):
        top_shares[f"top{k}_share_of_gross_profit"] = (
            round(sum(nets[:k]) / pos, 4) if pos > 0 else None)
    return [{
        "config": cfg_id,
        "trades": s["trades"],
        "net_pnl": s["net_pnl"],
        "pf": s["pf"],
        "net_wo_best1": round(sum(nets) - nets[0], 4),
        "net_wo_best5": round(sum(nets) - sum(nets[:5]), 4),
        "net_wo_best10": round(sum(nets) - sum(nets[:10]), 4),
        "net_wo_best_day": round(sum(nets) - best_day, 4),
        "net_wo_best_month": round(sum(nets) - best_month, 4),
        "best_trade": round(nets[0], 4),
        "best_day_net": round(best_day, 4),
        "best_month_net": round(best_month, 4),
        "max_dd": s["max_dd"],
        "max_losing_streak": s["max_losing_streak"],
        **top_shares,
    }]


def cost_stress_table(base_trades: list, runs_by_mult: dict, cfg_id: str,
                      comm: float, slip: float) -> list:
    """runs_by_mult: {mult: trades} (1.0 == base run).  Contract check:
    commission/slippage charged EXACTLY once per side at the configured
    rates; cost_mult scales both."""
    rows = []
    for mult, trades in sorted(runs_by_mult.items()):
        s = summarize(trades)
        row = {"config": cfg_id, "mult": mult,
               "trades": s.get("trades", 0),
               "net_pnl": s.get("net_pnl"),
               "pf": s.get("pf"), "max_dd": s.get("max_dd"),
               "expectancy": s.get("expectancy"),
               "commission_total": s.get("commission_total"),
               "slippage_total": s.get("slippage_total")}
        if trades:
            t0 = trades[0]
            c_exp = comm * mult
            s_exp = slip * mult
            e_ok = abs(t0["entry_commission"] -
                       t0["entry_price"] * c_exp) < 1e-9
            s_ok = abs(t0["entry_slippage"] -
                       (t0["entry_price"] - t0["entry_decision_price"])) < 1e-9
            x_ok = abs(t0["exit_commission"] -
                       t0["exit_price"] * c_exp) < 1e-9
            xs_ok = abs(t0["exit_slippage"] -
                        (t0["exit_raw_price"] - t0["exit_price"])) < 1e-9
            row["cost_contract_check"] = ("OK" if (e_ok and s_ok and x_ok
                                                   and xs_ok) else "FAIL")
        rows.append(row)
    return rows


def write_csv(path, rows):
    if not rows:
        path.write_text("no_data\n", encoding="utf-8-sig")
        return
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

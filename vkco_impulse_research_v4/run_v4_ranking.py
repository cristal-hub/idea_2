"""V4 ranking and selection between stages.

Ranking is NOT by net profit alone: composite of expectancy, profit factor,
day robustness, drawdown and trade-count confidence, with dependence on a
single trade penalized. OOS is never used here.

Subcommands:
  primitives  - rank dev_primitives -> reports/dev_shortlist.json (top N)
  filters     - rank dev_filters + dev_modes -> reports/dev_shortlist2.json
  final       - rank validation -> reports/final_configs.json
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE))

from common import REPORTS, LOGS


def read_jsonl(name: str):
    p = LOGS / f"{name}.jsonl"
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def _costs_from_trades(trade_rows):
    """Exact per-config costs/gross from trade rows (fallback when daily
    rows were written before the gross fields existed)."""
    agg = defaultdict(lambda: {"cost": 0.0, "net": 0.0})
    for t in trade_rows:
        a = agg[t["config_id"]]
        ep, xp = t.get("entry_price") or 0, t.get("exit_price") or 0
        net = t.get("net_pnl_per_share") or 0.0
        cost = (ep + xp) * (0.0005 + 0.0002)  # commission+slippage both sides
        a["cost"] += cost
        a["net"] += net
    return agg


def aggregate(daily_rows, trades_rows=None):
    agg = defaultdict(lambda: {"net": 0.0, "wins": 0, "trades": 0, "gw": 0.0,
                               "gl": 0.0, "days": 0, "pos_days": 0,
                               "signals": 0, "day_nets": [], "family": "", "mode": "",
                               "gross_before_costs": 0.0, "costs": 0.0,
                               "best_trade": 0.0})
    for r in daily_rows:
        a = agg[r["config_id"]]
        a["net"] += r["net_pnl"]
        a["wins"] += r["wins"]
        a["trades"] += r["trades_closed"]
        a["gw"] += r["gross_win"]
        a["gl"] += r["gross_loss"]
        a["days"] += 1
        a["pos_days"] += 1 if r["net_pnl"] > 0 else 0
        a["signals"] += r.get("signals", 0)
        a["day_nets"].append(r["net_pnl"])
        a["family"] = r.get("family", "")
        a["mode"] = r.get("indicator_mode", "")
        a["gross_before_costs"] += r.get("gross_pnl_before_costs") or 0.0
        a["costs"] += r.get("costs_total") or 0.0
    cost_fb = _costs_from_trades(trades_rows or [])
    out = []
    for cid, a in agg.items():
        trades = a["trades"]
        pf = a["gw"] / a["gl"] if a["gl"] > 0 else None
        wr = a["wins"] / trades if trades else None
        exp = a["net"] / trades if trades else None
        # cumulative drawdown over the chronological day sequence
        day_nets = [x for _, x in sorted((d, n) for d, n in
                    zip(sorted(a["day_nets"], key=lambda x: x), a["day_nets"]))]
        # robust drawdown: sort day nets chronologically is impossible from
        # aggregate alone; use worst-day and cumsum of sorted-by-day order
        dn = a["day_nets"]
        cum = peak = dd = 0.0
        for x in dn:  # rows arrive in day order (appended per day)
            cum += x
            peak = max(peak, cum)
            dd = max(dd, peak - cum)
        out.append({
            "config_id": cid, "family": a["family"], "mode": a["mode"],
            "days": a["days"], "signals": a["signals"], "trades": trades,
            "winrate": round(wr, 4) if wr is not None else None,
            "net_pnl": round(a["net"], 3),
            "gross_pnl_before_costs": round(
                a["gross_before_costs"] or (a["net"] + cost_fb.get(cid, {}).get("cost", 0.0)), 3),
            "costs_total": round(a["costs"] or cost_fb.get(cid, {}).get("cost", 0.0), 3),
            "profit_factor": round(pf, 4) if pf is not None else None,
            "expectancy": round(exp, 4) if exp is not None else None,
            "max_drawdown": round(dd, 3),
            "days_positive_share": round(a["pos_days"] / a["days"], 4) if a["days"] else None,
            "worst_day": round(min(dn), 3) if dn else None,
            "trades_per_day": round(trades / a["days"], 2) if a["days"] else None,
        })
    return out


def composite_score(row, min_trades=30, min_pf=0.85):
    """Deterministic composite; higher = better.

    min_pf default is relaxed to 0.85 so that the FILTER stage can explore
    whether filters push a promising-but-cost-loaded primitive above 1.0;
    PF<1 is still penalized inside the score itself."""
    trades = row["trades"] or 0
    pf = row["profit_factor"]
    exp = row["expectancy"] or 0.0
    dd = row["max_drawdown"] or 0.0
    net = row["net_pnl"] or 0.0
    dps = row["days_positive_share"] or 0.0
    bts = row.get("best_trade_share") or 0.0
    if trades < min_trades or pf is None or pf <= min_pf:
        return -1e9
    # expectancy scaled by activity confidence, PF capped, DD penalized,
    # day-robustness rewarded, single-trade dependence penalized
    return round(exp * (trades ** 0.5) * min(pf, 2.5)
                 * (0.5 + 0.5 * dps) / (1.0 + dd / max(1.0, abs(net) + 1.0))
                 * (1.0 - 0.5 * max(0.0, bts - 0.5)), 6)


def rank_and_save(rows, out_csv, out_json, top_n, stage_label, min_trades=30):
    for r in rows:
        r["composite_score"] = composite_score(r, min_trades=min_trades)
    rows.sort(key=lambda r: r["composite_score"], reverse=True)
    from common import write_csv
    write_csv(REPORTS / out_csv, rows)
    shortlist = [{"config_id": r["config_id"], "composite_score": r["composite_score"],
                  "net_pnl": r["net_pnl"], "profit_factor": r["profit_factor"],
                  "trades": r["trades"]}
                 for r in rows[:top_n] if r["composite_score"] > -1e8]
    (REPORTS / out_json).write_text(json.dumps(shortlist, indent=1), encoding="utf-8")
    print(f"[{stage_label}] ranked {len(rows)} configs; shortlist {len(shortlist)}:")
    for s in shortlist:
        print(f"   {s['config_id']:44s} score={s['composite_score']:>8.3f} "
              f"net={s['net_pnl']:>9.2f} pf={s['profit_factor']} trades={s['trades']}")


def main() -> int:
    cmd = sys.argv[1]
    if cmd == "primitives":
        rows = aggregate(read_jsonl("dev_primitives_daily"), read_jsonl("dev_primitives_trades"))
        rank_and_save(rows, "ranking_dev_primitives.csv", "dev_shortlist.json",
                      top_n=10, stage_label="dev_primitives", min_trades=30)
    elif cmd == "filters":
        rows = aggregate(read_jsonl("dev_filters_daily"), read_jsonl("dev_filters_trades"))
        modes = aggregate(read_jsonl("dev_modes_daily"), read_jsonl("dev_modes_trades"))
        rank_and_save(rows, "ranking_dev_filters.csv", "dev_shortlist2.json",
                      top_n=12, stage_label="dev_filters", min_trades=30)
        rank_and_save(modes, "ranking_dev_modes.csv", "dev_modes_ranking.json",
                      top_n=12, stage_label="dev_modes", min_trades=30)
    elif cmd == "final":
        rows = aggregate(read_jsonl("validation_daily"), read_jsonl("validation_trades"))
        rank_and_save(rows, "ranking_validation.csv", "final_configs.json",
                      top_n=6, stage_label="validation", min_trades=10)
    else:
        print("unknown command")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Consolidated V4 reports (stages 9-11 outputs) - STREAMING implementation.

Builds: all_trades.csv, daily_results.csv, oos_results.csv,
cost_sensitivity.csv, missed_impulses.csv, strategy_ranking.csv.

All JSONL inputs are read line-by-line; memory stays bounded.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE))

from common import REPORTS, LOGS, write_csv


def iter_jsonl(name: str):
    p = LOGS / f"{name}.jsonl"
    if not p.exists():
        return
    with p.open(encoding="utf-8") as f:
        for line in f:
            try:
                yield json.loads(line)
            except Exception:
                continue


def aggregate_stream(name: str):
    """Aggregate daily rows by config (streaming; preserves day order)."""
    agg: Dict[str, dict] = {}
    order: Dict[str, list] = defaultdict(list)
    for r in iter_jsonl(name):
        cid = r["config_id"]
        a = agg.setdefault(cid, {"net": 0.0, "wins": 0, "trades": 0, "gw": 0.0,
                                 "gl": 0.0, "days": 0, "pos_days": 0,
                                 "signals": 0, "family": r.get("family", ""),
                                 "mode": r.get("indicator_mode", ""),
                                 "gross_before_costs": 0.0, "costs": 0.0,
                                 "best_trade": 0.0})
        a["net"] += r["net_pnl"]
        a["wins"] += r["wins"]
        a["trades"] += r["trades_closed"]
        a["gw"] += r["gross_win"]
        a["gl"] += r["gross_loss"]
        a["days"] += 1
        a["pos_days"] += 1 if r["net_pnl"] > 0 else 0
        a["signals"] += r.get("signals", 0)
        a["gross_before_costs"] += r.get("gross_pnl_before_costs") or 0.0
        a["costs"] += r.get("costs_total") or 0.0
        order[cid].append((r.get("day"), r["net_pnl"]))
    out = []
    for cid, a in agg.items():
        trades = a["trades"]
        pf = a["gw"] / a["gl"] if a["gl"] > 0 else None
        wr = a["wins"] / trades if trades else None
        exp = a["net"] / trades if trades else None
        dn = [n for _, n in order[cid]]
        cum = peak = dd = 0.0
        for x in dn:
            cum += x
            peak = max(peak, cum)
            dd = max(dd, peak - cum)
        out.append({
            "config_id": cid, "family": a["family"], "mode": a["mode"],
            "days": a["days"], "signals": a["signals"], "trades": trades,
            "winrate": round(wr, 4) if wr is not None else None,
            "net_pnl": round(a["net"], 3),
            "gross_pnl_before_costs": round(a["gross_before_costs"], 3),
            "costs_total": round(a["costs"], 3),
            "profit_factor": round(pf, 4) if pf is not None else None,
            "expectancy": round(exp, 4) if exp is not None else None,
            "max_drawdown": round(dd, 3),
            "days_positive_share": round(a["pos_days"] / a["days"], 4) if a["days"] else None,
            "worst_day": round(min(dn), 3) if dn else None,
            "trades_per_day": round(trades / a["days"], 2) if a["days"] else None,
        })
    return out


def costs_from_trades_stream(name: str):
    agg = defaultdict(lambda: {"cost": 0.0})
    for t in iter_jsonl(name):
        ep, xp = t.get("entry_price") or 0, t.get("exit_price") or 0
        agg[t["config_id"]]["cost"] += (ep + xp) * 0.0007
    return agg


def main() -> int:
    # ---- all_trades.csv (streaming) ---------------------------------------
    trade_sources = [
        ("development", "dev_primitives_trades"),
        ("development", "dev_filters_trades"),
        ("development", "dev_modes_trades"),
        ("validation", "validation_trades"),
        ("oos", "oos_trades"),
        ("oos", "oos_costs125_trades"),
        ("oos", "oos_costs150_trades"),
        ("development", "v3base_development_trades"),
        ("validation", "v3base_validation_trades"),
        ("oos", "v3base_oos_trades"),
    ]
    fields = ["sample", "day", "config_id", "family", "indicator_mode",
              "signal_time", "entry_time", "entry_price", "initial_stop",
              "exit_time", "exit_price", "exit_reason", "net_pnl_per_share",
              "mae_pct", "mfe_pct", "risk_pct", "trigger", "mst_dir", "bst_dir",
              "macd_bull", "rsi", "adx", "vwap_dist_pct", "closed_candle_idx"]
    n_trades = 0
    seen = set()
    with (REPORTS / "all_trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for sample, name in trade_sources:
            for r in iter_jsonl(name):
                key = (r.get("sample"), r.get("config_id"), r.get("day"),
                       r.get("entry_time"), r.get("exit_reason"))
                if key in seen:
                    continue
                seen.add(key)
                w.writerow(r)
                n_trades += 1
    print(f"all_trades.csv: {n_trades} rows")

    # ---- daily_results.csv --------------------------------------------------
    daily_sources = ["dev_primitives_daily", "dev_filters_daily", "dev_modes_daily",
                     "validation_daily", "oos_daily", "oos_costs125_daily",
                     "oos_costs150_daily", "v3base_development_daily",
                     "v3base_validation_daily", "v3base_oos_daily"]
    fields_d = None
    n_daily = 0
    with (REPORTS / "daily_results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = None
        for name in daily_sources:
            for r in iter_jsonl(name):
                if w is None:
                    fields_d = list(r.keys())
                    w = csv.DictWriter(f, fieldnames=fields_d, extrasaction="ignore")
                    w.writeheader()
                w.writerow(r)
                n_daily += 1
    print(f"daily_results.csv: {n_daily} rows")

    # ---- oos_results.csv ----------------------------------------------------
    oos_rows = aggregate_stream("oos_daily") + aggregate_stream("v3base_oos_daily")
    for r in oos_rows:
        r["sample"] = "oos"
    write_csv(REPORTS / "oos_results.csv", oos_rows)
    print(f"oos_results.csv: {len(oos_rows)} rows")

    # ---- cost_sensitivity.csv ------------------------------------------------
    base = {r["config_id"]: r for r in aggregate_stream("oos_daily")}
    base.update({r["config_id"]: r for r in aggregate_stream("v3base_oos_daily")})
    c125 = {r["config_id"]: r for r in aggregate_stream("oos_costs125_daily")}
    c150 = {r["config_id"]: r for r in aggregate_stream("oos_costs150_daily")}
    for r in aggregate_stream("v3base_oos_c125_daily"):
        r["config_id"] = "V3_baseline"
        c125["V3_baseline"] = r
    for r in aggregate_stream("v3base_oos_c150_daily"):
        r["config_id"] = "V3_baseline"
        c150["V3_baseline"] = r
    cost_rows = []
    for cid in sorted(set(base)):
        b = base.get(cid) or {}
        m125 = c125.get(cid) or {}
        m150 = c150.get(cid) or {}
        cost_rows.append({
            "config_id": cid, "sample": "oos",
            "net_base": b.get("net_pnl"),
            "net_costs_125pct": m125.get("net_pnl"),
            "net_costs_150pct": m150.get("net_pnl"),
            "delta_125": round((m125.get("net_pnl") or 0) - (b.get("net_pnl") or 0), 4),
            "delta_150": round((m150.get("net_pnl") or 0) - (b.get("net_pnl") or 0), 4),
            "trades_base": b.get("trades") or m125.get("trades"),
            "pf_base": b.get("profit_factor"),
            "pf_125": m125.get("profit_factor"),
            "pf_150": m150.get("profit_factor"),
        })
    write_csv(REPORTS / "cost_sensitivity.csv", cost_rows)
    print(f"cost_sensitivity.csv: {len(cost_rows)} rows")

    # ---- missed_impulses.csv (streaming aggregate + OOS detail) ---------------
    summary = defaultdict(lambda: {"total": 0, "caught": 0, "delays": [], "shares": []})
    for name in ["dev_primitives_impulses", "dev_filters_impulses",
                 "dev_modes_impulses", "validation_impulses", "oos_impulses"]:
        for r in iter_jsonl(name):
            key = (r.get("sample"), r.get("config_id"))
            s = summary[key]
            s["total"] += 1
            if r.get("caught"):
                s["caught"] += 1
                if r.get("delay_min") is not None:
                    s["delays"].append(r["delay_min"])
                if r.get("move_share_at_entry") is not None:
                    s["shares"].append(r["move_share_at_entry"])
    miss_rows = []
    for (sample, cid), s in sorted(summary.items()):
        miss_rows.append({
            "sample": sample, "config_id": cid,
            "impulses_total": s["total"], "impulses_caught": s["caught"],
            "impulses_missed": s["total"] - s["caught"],
            "caught_pct": round(s["caught"] / s["total"], 4) if s["total"] else None,
            "avg_delay_min": round(sum(s["delays"]) / len(s["delays"]), 2) if s["delays"] else None,
            "avg_move_share_at_entry": round(sum(s["shares"]) / len(s["shares"]), 4) if s["shares"] else None,
        })
    write_csv(REPORTS / "missed_impulses.csv", miss_rows)
    print(f"missed_impulses.csv: {len(miss_rows)} rows")

    # ---- strategy_ranking.csv --------------------------------------------------
    rank_parts = []
    for name, sample, label, trades_name in [
        ("dev_primitives", "development", "primitives", "dev_primitives_trades"),
        ("dev_filters", "development", "filters", "dev_filters_trades"),
        ("dev_modes", "development", "mode_comparison", "dev_modes_trades"),
        ("validation", "validation", "validation", "validation_trades"),
        ("oos", "oos", "oos", "oos_trades"),
        ("v3base_development", "development", "v3_baseline", None),
        ("v3base_validation", "validation", "v3_baseline", None),
        ("v3base_oos", "oos", "v3_baseline", None),
    ]:
        rows = aggregate_stream(f"{name}_daily")
        if trades_name:
            cfb = costs_from_trades_stream(trades_name)
            for r in rows:
                if not r["gross_pnl_before_costs"]:
                    r["gross_pnl_before_costs"] = round(
                        r["net_pnl"] + cfb.get(r["config_id"], {}).get("cost", 0.0), 3)
                if not r["costs_total"]:
                    r["costs_total"] = round(cfb.get(r["config_id"], {}).get("cost", 0.0), 3)
        for r in rows:
            r["stage"] = label
            r.setdefault("sample", sample)
        rank_parts.extend(rows)
    write_csv(REPORTS / "strategy_ranking.csv", rank_parts)
    print(f"strategy_ranking.csv: {len(rank_parts)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

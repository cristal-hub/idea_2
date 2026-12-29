"""V7 §7: intraday 15-minute analysis (results grouped by ENTRY time, MSK).

Hypothesis (NOT assumed true): morning and late-evening intervals may hurt
performance.  Every metric from the ТЗ is computed per interval; monthly
stability of intervals is reported as a pivot; tick count and turnover per
interval come from the QA pass (EXCHANGE ticks only) and are NOT presented
as spread or order-book depth.

STOP exits = stop_type in stop reasons; TRAILING exits = trailing /
breakeven / ATR / structural raises; "never in profit" = MFE == 0.
"""
from __future__ import annotations

import csv
from collections import defaultdict

from v7.analytics import entry_bucket, bucket_label

STOP_REASONS = {"INITIAL_BST_SL", "INITIAL_BST_ATR_SL", "FIXED_SL_X1",
                "INITIAL_SL"}
TRAIL_REASONS = {"TRAILING_STOP", "BREAKEVEN_STOP", "ATR_TRAILING_STOP",
                 "STRUCTURAL_STOP"}


def intraday_table(trades: list, qa_report: dict) -> list:
    by = defaultdict(list)
    for t in trades:
        by[entry_bucket(t)].append(t)
    tick_b = defaultdict(int)
    turn_b = defaultdict(float)
    for day, v in (qa_report.get("per_day") or {}).items():
        for b, c in enumerate(v.get("tick_buckets_15m", [])):
            tick_b[b] += c
            turn_b[b] += v.get("turnover_buckets_15m", [0.0] * 96)[b]
    rows = []
    for b in sorted(by):
        ts = by[b]
        nets = [t["net_pnl"] for t in ts]
        wins = [x for x in nets if x > 0]
        losses = [x for x in nets if x <= 0]
        gw, gl = sum(wins), -sum(losses)
        durs = [t["duration_sec"] for t in ts if t.get("duration_sec")]
        rows.append({
            "bucket": bucket_label(b),
            "entries": len(ts),
            "wins": len(wins), "losses": len(losses),
            "winrate": round(len(wins) / len(ts), 4),
            "gross_pnl": round(sum(t["gross_pnl"] for t in ts), 4),
            "net_pnl": round(sum(nets), 4),
            "avg_net": round(sum(nets) / len(ts), 4),
            "pf": (round(gw / gl, 4) if gl > 0 else None),
            "avg_win": round(gw / len(wins), 4) if wins else None,
            "avg_loss": round(gl / len(losses), 4) if losses else None,
            "max_loss": round(min(nets), 4),
            "avg_mfe_pct": round(sum(t["mfe_pct"] for t in ts) / len(ts), 4),
            "avg_mae_pct": round(sum(t["mae_pct"] for t in ts) / len(ts), 4),
            "avg_hold_min": (round(sum(durs) / len(durs) / 60, 1) if durs
                             else None),
            "stop_exits": sum(1 for t in ts if t["exit_reason"] in STOP_REASONS),
            "trailing_exits": sum(1 for t in ts
                                  if t["exit_reason"] in TRAIL_REASONS),
            "session_end_exits": sum(1 for t in ts
                                     if t["exit_reason"] == "SESSION_END"),
            "never_in_profit": sum(1 for t in ts if t["mfe_pct"] <= 0),
            "ticks_in_bucket": tick_b.get(b, 0),
            "turnover_in_bucket": round(turn_b.get(b, 0.0), 0),
        })
    return rows


def monthly_stability(trades: list) -> list:
    pivot = defaultdict(lambda: defaultdict(float))
    for t in trades:
        pivot[t["entry_ts"][:7]][entry_bucket(t)] += t["net_pnl"]
    rows = []
    for month in sorted(pivot):
        for b, net in sorted(pivot[month].items()):
            rows.append({"month": month, "bucket": bucket_label(b),
                         "net_pnl": round(net, 4)})
    return rows


def write_csv(path, rows):
    if not rows:
        path.write_text("no_data\n", encoding="utf-8-sig")
        return
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

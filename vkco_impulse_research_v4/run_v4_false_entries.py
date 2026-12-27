"""Stage 10: false_entries_analysis.csv - formal classification of losing trades.

Classification rules (deterministic, first match wins, priority order):
  1 REENTRY_AFTER_STOP   - entry <= 30 min after previous SL exit of same config
  2 SHARP_REVERSAL       - MAE <= -0.5% (fast adverse move right after entry)
  3 FALSE_BREAKOUT       - SL exit and MFE never reached BE activation (+0.5%)
  4 NO_CONTINUATION      - SL/BE exit and MFE < +0.3%
  5 LATE_ENTRY           - move_share_at_entry >= 0.5 (>=50% of impulse passed)
  6 AGAINST_LOCAL_MOVE   - MST down AND price below VWAP at entry
  7 CHOP                 - ADX < 15 at entry OR range-compression percentile < 0.25
  8 WIDE_STOP            - initial stop distance > 1.2% of entry price
  9 LOW_VOLUME           - entry-minute volume < 0.5 x volume MA20
 10 UNCLASSIFIED
Winning trades get "not_losing". All inputs come from entry snapshots recorded
at decision time (no future data), except LATE_ENTRY which uses the impulse
attribution (future data allowed for evaluation only).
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


def classify(t, prev_sl_time, move_share):
    """Returns (reason_code, evidence) for one trade."""
    net = t.get("net_pnl_per_share") or 0.0
    if net > 0:
        return "not_losing", ""
    mae = t.get("mae_pct") or 0.0
    mfe = t.get("mfe_pct") or 0.0
    ec = t.get("entry_context") or {}
    risk = t.get("risk_pct") or 0.0
    exit_reason = t.get("exit_reason") or ""
    if prev_sl_time is not None:
        try:
            from datetime import datetime
            ent = datetime.fromisoformat(t["entry_time"])
            if (ent - prev_sl_time).total_seconds() <= 1800:
                return "REENTRY_AFTER_STOP", f"prev SL at {prev_sl_time.isoformat()}"
        except Exception:
            pass
    if mae <= -0.005:
        return "SHARP_REVERSAL", f"mae={mae:.4f}"
    if exit_reason == "INITIAL_BST_SL" and mfe < 0.005:
        return "FALSE_BREAKOUT", f"mfe={mfe:.4f} < BE activation"
    if exit_reason in ("INITIAL_BST_SL", "BREAKEVEN_STOP") and mfe < 0.003:
        return "NO_CONTINUATION", f"mfe={mfe:.4f} < 0.3%"
    if move_share is not None and move_share >= 0.5:
        return "LATE_ENTRY", f"move_share={move_share:.2f}"
    adx = ec.get("adx")
    w20 = ec.get("w20_pct")
    if (adx is not None and adx < 15) or (w20 is not None and w20 < 0.25):
        return "CHOP", f"adx={adx}, w20pct={w20}"
    if risk > 1.2:
        return "WIDE_STOP", f"stop distance={risk:.2f}%"
    vol = ec.get("minute_vol") or 0
    vma = ec.get("vol_ma20")
    if vma and vol < 0.5 * vma:
        return "LOW_VOLUME", f"vol={vol:.0f} < 0.5*ma20={vma:.0f}"
    if ec.get("mst_dir") != 1 and (ec.get("vwap_dist_pct") or 0) < 0:
        return "AGAINST_LOCAL_MOVE", f"mst={ec.get('mst_dir')}, vwap_dist={ec.get('vwap_dist_pct')}"
    return "UNCLASSIFIED", ""


def main() -> int:
    # impulse move-share per (config, day, entry_time) from impulse jsonl files
    share_by_key = {}
    for name in ("dev_primitives_impulses", "dev_filters_impulses", "dev_modes_impulses",
                 "validation_impulses", "oos_impulses"):
        for r in iter_jsonl(name):
            if r.get("caught") and r.get("move_share_at_entry") is not None:
                share_by_key[(r["config_id"], r["day"], r["entry_time"])] = r["move_share_at_entry"]

    out_rows = []
    summary_counts = defaultdict(int)
    by_cfg = defaultdict(lambda: defaultdict(int))
    for name in ("dev_primitives_trades", "dev_filters_trades", "dev_modes_trades",
                 "validation_trades", "oos_trades", "v3base_development_trades",
                 "v3base_validation_trades", "v3base_oos_trades"):
        prev_sl = {}
        key_prev = {}
        for t in iter_jsonl(name):
            cid = t.get("config_id")
            day = t.get("day")
            k = (cid, day)
            prev_sl_time = key_prev.get(k)
            ms = share_by_key.get((cid, day, t.get("entry_time")))
            reason, evidence = classify(t, prev_sl_time, ms)
            summary_counts[reason] += 1
            by_cfg[cid][reason] += 1
            if t.get("exit_reason") == "INITIAL_BST_SL" and t.get("exit_time"):
                from datetime import datetime
                try:
                    key_prev[k] = datetime.fromisoformat(t["exit_time"])
                except Exception:
                    pass
            out_rows.append({
                "config_id": cid, "day": day,
                "entry_time": t.get("entry_time"),
                "exit_time": t.get("exit_time"),
                "exit_reason": t.get("exit_reason"),
                "net_pnl_per_share": t.get("net_pnl_per_share"),
                "mae_pct": t.get("mae_pct"), "mfe_pct": t.get("mfe_pct"),
                "move_share_at_entry": ms,
                "false_reason": reason, "evidence": evidence,
            })
    write_csv(REPORTS / "false_entries_analysis.csv", out_rows)
    total = sum(summary_counts.values())
    print(f"false_entries_analysis.csv: {len(out_rows)} trades classified")
    print("reason distribution:")
    for reason, n in sorted(summary_counts.items(), key=lambda kv: -kv[1]):
        print(f"  {reason:22s} {n:>6d} ({100*n/total:.1f}%)")
    # losing-only distribution
    losing = {k: v for k, v in summary_counts.items() if k not in ("not_losing",)}
    losing_total = sum(losing.values())
    print("losing-trade reasons:")
    for reason, n in sorted(losing.items(), key=lambda kv: -kv[1]):
        print(f"  {reason:22s} {n:>6d} ({100*n/losing_total:.1f}% of losers)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Old vs corrected comparison (ТЗ section 7).

Builds, from the stage-3 full re-run artifacts:
  comparisons/old_vs_corrected_comparison.csv  per sample x config, all metrics
  comparisons/daily_comparison.csv             per day x config with category
  comparisons/changed_trades.csv               every changed trade with reasons
  comparisons/comparison_summary.json          headline numbers + rankings

Definitions:
  OLD  = old RecorderEngine stream (pre-fix semantics) replayed through the
         same AccumulationReplay (old_stream_replay_*.csv) - the "previous
         control study" stream per the ТЗ;
  NEW  = corrected stream (CorrectedRecorder);
  baseline = the saved stage-3 CSVs of the previous study
         (pre_m9_fix_stage3_baseline/) - used as the provenance cross-check.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

OUT = ROOT / "reports" / "vkco_signal_accumulation"
RERUN = OUT / "stage3_rerun"
BASELINE = OUT / "pre_m9_fix_stage3_baseline"
CMP = OUT / "comparisons"

EXIT_TYPES = ["INITIAL_BST_SL", "BREAKEVEN_STOP", "TRAILING_STOP",
              "SESSION_END", "SESSION_END_UNFILLED", "OPEN_AT_DATA_END"]


def read_csv(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def trade_key(t: dict) -> tuple:
    return (t["signal_time"], t["entry_time"], t.get("exit_reason"),
            t.get("exit_time"), round(float(t.get("entry_price") or 0), 6))


def trade_stats(trades: List[dict]) -> dict:
    closed = [t for t in trades
              if t.get("exit_price") not in (None, "", "None")]
    nets = [float(t["net_pnl_per_share"]) for t in closed]
    exits = defaultdict(int)
    for t in closed:
        exits[t.get("exit_reason") or ""] += 1
    holds = []
    for t in closed:
        try:
            ent = datetime.fromisoformat(t["entry_time"])
            ex = datetime.fromisoformat(t["exit_time"])
            holds.append((ex - ent).total_seconds())
        except Exception:
            pass
    # drawdown on cumulative per-share net, chronological by exit time
    ordered = sorted(closed, key=lambda t: (t.get("exit_time") or t["entry_time"]))
    cum = peak = dd = 0.0
    streak = max_streak = 0
    for t in ordered:
        n = float(t["net_pnl_per_share"])
        cum += n
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        streak = streak + 1 if n <= 0 else 0
        max_streak = max(max_streak, streak)
    return {
        "n_trades": len(trades),
        "n_closed": len(closed),
        "net_total": round(sum(nets), 4),
        "avg_trade": round(sum(nets) / len(nets), 4) if nets else None,
        "median_trade": (round(sorted(nets)[len(nets) // 2], 4)
                         if nets else None),
        "wins": sum(1 for n in nets if n > 0),
        "winrate": round(sum(1 for n in nets if n > 0) / len(nets), 4) if nets else None,
        "max_drawdown": round(dd, 4),
        "max_losing_streak": max_streak,
        "avg_hold_sec": round(sum(holds) / len(holds), 1) if holds else None,
        "median_hold_sec": (round(sorted(holds)[len(holds) // 2], 1)
                            if holds else None),
        **{f"exit_{e.lower()}": exits.get(e, 0) for e in EXIT_TYPES},
    }


def daily_agg(daily: List[dict]) -> Dict[tuple, dict]:
    """Aggregate per (sample, variant, reset_mode) daily rows -> totals."""
    out: Dict[tuple, dict] = {}
    groups: Dict[tuple, List[dict]] = defaultdict(list)
    for r in daily:
        groups[(r["sample"], r["variant"], r["reset_mode"])].append(r)
    for key, rows in groups.items():
        out[key] = {
            "days": len(rows),
            "signals": sum(int(r["signals"]) for r in rows),
            "entries": sum(int(r["entries"]) for r in rows),
            "closed": sum(int(r["closed"]) for r in rows),
            "open_at_end": sum(int(r["open_at_end"] or 0) for r in rows),
            "net": round(sum(float(r["net"]) for r in rows), 4),
        }
    return out


def fmt(v) -> str:
    return "" if v is None else v


def main() -> int:
    CMP.mkdir(parents=True, exist_ok=True)

    daily_new = read_csv(RERUN / "accumulation_daily_results.csv")
    daily_old = read_csv(RERUN / "old_stream_replay_daily.csv")
    trades_new = read_csv(RERUN / "accumulation_trades.csv")
    trades_old = read_csv(RERUN / "old_stream_replay_trades.csv")
    eventdiff = read_csv(RERUN / "stream_event_diff.csv")
    baseline_daily_rows = read_csv(BASELINE / "accumulation_daily_results.csv")
    baseline_trades_rows = read_csv(BASELINE / "accumulation_trades.csv")

    if not daily_new:
        print("no rerun outputs; run run_vkco_stage3_full_rerun.py first", file=sys.stderr)
        return 1

    agg_new = daily_agg(daily_new)
    agg_old = daily_agg(daily_old)

    tr_new: Dict[tuple, List[dict]] = defaultdict(list)
    for t in trades_new:
        tr_new[(t["date"], t["variant"], t["reset_mode"])].append(t)
    tr_old: Dict[tuple, List[dict]] = defaultdict(list)
    for t in trades_old:
        tr_old[(t["date"], t["variant"], t["reset_mode"])].append(t)
    tr_base: Dict[tuple, List[dict]] = defaultdict(list)
    for t in baseline_trades_rows:
        tr_base[(t["date"], t["variant"], t["reset_mode"])].append(t)
    evd: Dict[tuple, dict] = {(r["date"], r["variant"], r["reset_mode"]): r for r in eventdiff}

    samples = sorted({(r["sample"], r["variant"], r["reset_mode"]) for r in daily_new})

    # ---------------------------------------------------------------
    # 1. old_vs_corrected_comparison.csv
    # ---------------------------------------------------------------
    comp_rows = []
    baseline_trades_match_days = defaultdict(int)
    baseline_days_total = defaultdict(int)
    for sample, variant, reset_mode in samples:
        s_new = trade_stats([t for t in trades_new
                             if (t.get("sample"), t["variant"], t["reset_mode"])
                             == (sample, variant, reset_mode)])
        s_old = trade_stats([t for t in trades_old
                             if (t.get("sample"), t["variant"], t["reset_mode"])
                             == (sample, variant, reset_mode)])
        a_new = agg_new[(sample, variant, reset_mode)]
        a_old = agg_old[(sample, variant, reset_mode)]
        # changed trades on the days of this sample x config
        changed = 0
        for r in daily_new:
            if (r["sample"], r["variant"], r["reset_mode"]) != (sample, variant, reset_mode):
                continue
            key = (r["date"], variant, reset_mode)
            ok = sorted(trade_key(t) for t in tr_old.get(key, []))
            nk = sorted(trade_key(t) for t in tr_new.get(key, []))
            if ok != nk:
                changed += 1
            # baseline provenance on trade level (both sides are CSV rows with
            # 4-decimal prices -> exact comparison)
            if key in tr_base and key in tr_old:
                baseline_days_total[(sample, variant, reset_mode)] += 1
                bk = sorted(trade_key(t) for t in tr_base[key])
                olk = sorted(trade_key(t) for t in tr_old[key])
                if bk != olk:
                    baseline_trades_match_days[(sample, variant, reset_mode)] += 1
        row = {
            "sample": sample, "variant": variant, "reset_mode": reset_mode,
            "days": a_new["days"],
            "signals_old": a_old["signals"], "signals_new": a_new["signals"],
            "entries_old": a_old["entries"], "entries_new": a_new["entries"],
            "closed_old": a_old["closed"], "closed_new": a_new["closed"],
            "open_at_end_old": a_old["open_at_end"], "open_at_end_new": a_new["open_at_end"],
            "net_per_share_total_old": s_old["net_total"], "net_per_share_total_new": s_new["net_total"],
            "net_delta": round(s_new["net_total"] - s_old["net_total"], 4),
            "avg_trade_old": s_old["avg_trade"], "avg_trade_new": s_new["avg_trade"],
            "median_trade_old": s_old["median_trade"], "median_trade_new": s_new["median_trade"],
            "wins_old": s_old["wins"], "wins_new": s_new["wins"],
            "winrate_old": s_old["winrate"], "winrate_new": s_new["winrate"],
            "max_drawdown_old": s_old["max_drawdown"], "max_drawdown_new": s_new["max_drawdown"],
            "max_losing_streak_old": s_old["max_losing_streak"],
            "max_losing_streak_new": s_new["max_losing_streak"],
            "avg_hold_sec_old": s_old["avg_hold_sec"], "avg_hold_sec_new": s_new["avg_hold_sec"],
            "median_hold_sec_old": s_old["median_hold_sec"],
            "median_hold_sec_new": s_new["median_hold_sec"],
            "trades_changed_days": changed,
            **{f"exit_{e.lower()}_old": s_old[f"exit_{e.lower()}"]
               for e in EXIT_TYPES},
            **{f"exit_{e.lower()}_new": s_new[f"exit_{e.lower()}"]
               for e in EXIT_TYPES},
        }
        comp_rows.append(row)
    with (CMP / "old_vs_corrected_comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(comp_rows[0].keys()))
        w.writeheader()
        w.writerows(comp_rows)

    # ---------------------------------------------------------------
    # 2. daily_comparison.csv (per day x config)
    # ---------------------------------------------------------------
    base_daily_k = {(r["date"], r["variant"], r["reset_mode"]): r
                    for r in baseline_daily_rows}
    daily_rows = []
    cat_counts = defaultdict(int)
    for r in daily_new:
        key = (r["date"], r["variant"], r["reset_mode"])
        old_row = next((o for o in daily_old
                        if (o["date"], o["variant"], o["reset_mode"]) == key), None)
        base = base_daily_k.get(key)
        ok_tr = sorted(trade_key(t) for t in tr_old.get(key, []))
        nk_tr = sorted(trade_key(t) for t in tr_new.get(key, []))
        trades_equal = ok_tr == nk_tr
        ed = evd.get(key, {})
        events_equal = (int(ed.get("events_recovered", 0)) == 0
                        and int(ed.get("events_phantom", 0)) == 0)
        net_old = float(old_row["net"]) if old_row else None
        net_new = float(r["net"])
        base_net = float(base["net"]) if base else None
        if trades_equal and events_equal:
            cat = "identical"
        elif trades_equal and abs(net_new - net_old) < 1e-9:
            cat = "events_changed_trades_same"
        elif not trades_equal and abs(net_new - net_old) < 1e-9:
            cat = "trades_changed_net_same"
        else:
            cat = "trades_and_net_changed"
        cat_counts[cat] += 1
        daily_rows.append({
            "date": r["date"], "sample": r["sample"],
            "variant": r["variant"], "reset_mode": r["reset_mode"],
            "signals_old_replay": old_row["signals"] if old_row else "",
            "signals_new": r["signals"],
            "entries_old_replay": old_row["entries"] if old_row else "",
            "entries_new": r["entries"],
            "closed_old_replay": old_row["closed"] if old_row else "",
            "closed_new": r["closed"],
            "net_old_replay": old_row["net"] if old_row else "",
            "net_new": r["net"],
            "net_delta_new_minus_old": round(net_new - net_old, 4) if old_row else "",
            "net_baseline_saved": base["net"] if base else "",
            "net_delta_new_minus_baseline": (round(net_new - base_net, 4)
                                             if base is not None else ""),
            "events_recovered": ed.get("events_recovered", ""),
            "events_phantom": ed.get("events_phantom", ""),
            "trades_equal_old_vs_new": int(trades_equal),
            "category": cat,
        })
    with (CMP / "daily_comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(daily_rows[0].keys()))
        w.writeheader()
        w.writerows(daily_rows)

    # ---------------------------------------------------------------
    # 3. changed_trades.csv
    # ---------------------------------------------------------------
    changed_rows = []
    for key in sorted(set(tr_old.keys()) | set(tr_new.keys())):
        ok_tr = {trade_key(t): t for t in tr_old.get(key, [])}
        nk_tr = {trade_key(t): t for t in tr_new.get(key, [])}
        removed = [ok_tr[k] for k in ok_tr.keys() - nk_tr.keys()]
        added = [nk_tr[k] for k in nk_tr.keys() - ok_tr.keys()]
        if not removed and not added:
            continue
        date, variant, reset_mode = key
        ed = evd.get(key, {})
        reason = (f"stream_event_diff: recovered={ed.get('events_recovered', 0)} "
                  f"({ed.get('recovered_by_type', '')}), "
                  f"phantom={ed.get('events_phantom', 0)} "
                  f"({ed.get('phantom_by_type', '')})")
        for status, tlist in (("in_old_only", removed), ("in_new_only", added)):
            for t in tlist:
                changed_rows.append({
                    "date": date, "variant": variant, "reset_mode": reset_mode,
                    "status": status,
                    "signal_time": t.get("signal_time", ""),
                    "entry_time": t.get("entry_time", ""),
                    "exit_time": t.get("exit_time", ""),
                    "exit_reason": t.get("exit_reason", ""),
                    "entry_price": t.get("entry_price", ""),
                    "exit_price": t.get("exit_price", ""),
                    "net_pnl_per_share": t.get("net_pnl_per_share", ""),
                    "reason": reason,
                })
    with (CMP / "changed_trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        if changed_rows:
            w = csv.DictWriter(f, fieldnames=list(changed_rows[0].keys()))
            w.writeheader()
            w.writerows(changed_rows)

    # ---------------------------------------------------------------
    # 4. baseline provenance + summary
    # ---------------------------------------------------------------
    prov = read_csv(RERUN / "baseline_provenance.csv")
    n_prov = len(prov)
    n_old_match = sum(int(r["old_replay_metrics_match_baseline"]) for r in prov)
    n_corr_match = sum(int(r["corrected_metrics_match_baseline"]) for r in prov)
    n_corr_tr_match = sum(int(r["corrected_trades_match_baseline"]) for r in prov)
    # trade-level baseline match, recomputed here on 4-decimal CSV keys
    n_base_tr_days = sum(baseline_days_total.values())
    n_base_tr_mismatch = sum(baseline_trades_match_days.values())

    changed_by_cfg = defaultdict(int)
    for r in changed_rows:
        changed_by_cfg[(r["variant"], r["reset_mode"])] += 1
    net_delta_by_cfg = {}
    for r in comp_rows:
        net_delta_by_cfg[(r["variant"], r["reset_mode"])] = r["net_delta"]

    days_identical = cat_counts["identical"]
    summary = {
        "old_definition": "старый RecorderEngine (до исправления M9) через тот же AccumulationReplay",
        "new_definition": "CorrectedRecorder (исправленный поток) через тот же AccumulationReplay",
        "baseline_definition": "сохранённые CSV предыдущего исследования (pre_m9_fix_stage3_baseline)",
        "day_config_rows_checked": len(daily_rows),
        "categories": dict(cat_counts),
        "configs_ranked_by_changed_trades": [
            {"variant": v, "reset_mode": rm, "changed_trade_rows": n}
            for (v, rm), n in sorted(changed_by_cfg.items(),
                                     key=lambda kv: -kv[1])],
        "configs_ranked_by_abs_net_delta": [
            {"variant": k[0], "reset_mode": k[1], "net_delta": v}
            for k, v in sorted(net_delta_by_cfg.items(),
                               key=lambda kv: -abs(kv[1] or 0))[:9]],
        "baseline_provenance": {
            "rows": n_prov,
            "old_replay_metrics_match_baseline": f"{n_old_match}/{n_prov}",
            "old_replay_trades_match_baseline_days": (
                f"{n_base_tr_days - n_base_tr_mismatch}/{n_base_tr_days} (ключи сделок, цены 4 знака)"),
            "corrected_metrics_match_baseline": f"{n_corr_match}/{n_prov}",
            "corrected_trades_match_baseline": f"{n_corr_tr_match}/{n_prov} (полная точность ключа; см. trades_match_days для точной оценки)",
        },
        "changed_trades_total": len(changed_rows),
    }
    (CMP / "comparison_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

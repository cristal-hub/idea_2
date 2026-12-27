"""Validity controls over the full re-run results (ТЗ section 8).

Independent checks (research layer, V3 untouched):

  C01 config_matches_tz            V3 config equals the ТЗ parameters
  C02 stream_rows_ambiguous_safe   stream rows == unambiguous batches, all days
  C03 loaders_identical            load_ticks == load_day_rows, all days
  C04 entry_after_signal           entry tick strictly after signal tick
  C05 no_entry_after_session_end   entries only before 22:59 MSK
  C06 signal_tick_warmed_session   signal tick warmed=1 and before_session_end=1
  C07 stop_is_bst_line             initial stop == BST line of the entry tick
  C08 no_position_overlap          no second entry while a position is open
                                   (after deduplicating known SESSION_END
                                   double-append, see C18)
  C18 session_end_double_append    duplicates are byte-identical SESSION_END
                                   rows only; known accounting behaviour of
                                   AccumulationReplay, identical in old and
                                   new runs; separate fix proposed
  C09 exit_tick_price_cross        stop exits: tick price <= final stop, exit
                                   price == tick price * (1 - slippage)
  C10 be_ts_activation_before_exit BE/TS activation threshold reached strictly
                                   before the exit tick (no same-tick retro stop)
  C11 be_level_formula             be_stop_price == entry * (1 + 0.0014)
  C12 ts_stop_bounds              final TS stop <= peak * (1 - 0.004) + eps
  C13 net_recompute                net == gross - entry fee - exit fee (0.05%)
  C14 entry_fill_slippage          entry price == tick price * (1 + 0.0002)
  C15 no_cross_day_leak            entry and exit on the same trading day
  C16 deterministic_replay         fresh replay of 3 days reproduces stored trades
  C17 csv_aggregation_consistent   daily CSV sums == summary CSV == trades re-aggregation

Outputs: reports/vkco_signal_accumulation/validity/validity_checks.csv (+ .json)
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import MSK, record_corrected_stream, make_context  # noqa: E402
from run_vkco_accum_backtest import ACC_CONFIGS, run_config_on_stream  # noqa: E402
from vkco_strategy_tester_v3 import load_config  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"
RERUN = OUT / "stage3_rerun"
VAL = OUT / "validity"

TZ_EXPECT = {
    "be_activation_pct": 0.0050, "be_stop_level_pct": 0.0014,
    "trail_activation_pct": 0.0050, "trail_step_pct": 0.0100,
    "trail_offset_pct": 0.0040, "commission_buy": 0.0005,
    "commission_sell": 0.0005, "slippage_buy": 0.0002,
    "slippage_sell": 0.0002, "session_end": "22:59", "warmup_bars": 150,
    "pullback_timeout_sec": 300, "entry_e_max_dist_pct": 0.0010,
}


def read_csv(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def read_jsonl(path: Path) -> List[dict]:
    rows = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows


class Checks:
    def __init__(self):
        self.rows: List[dict] = []

    def add(self, cid: str, scope: str, n_checked: int, n_viol: int, details: str = "") -> None:
        self.rows.append({
            "check_id": cid, "scope": scope, "n_checked": n_checked,
            "n_violations": n_viol,
            "status": "PASS" if n_viol == 0 else "FAIL",
            "details": details,
        })
        print(f"  [{cid}] {scope}: checked={n_checked} violations={n_viol} "
              f"{'PASS' if n_viol == 0 else 'FAIL ' + details}")


def main() -> int:
    VAL.mkdir(parents=True, exist_ok=True)
    cfg = load_config(ROOT / "vkco_tester_v3_config.json")
    ctx = make_context()
    ch = Checks()

    # C01 ------------------------------------------------------------
    diffs = {k: (cfg.get(k), v) for k, v in TZ_EXPECT.items() if cfg.get(k) != v}
    ch.add("C01", "vkco_tester_v3_config.json + DEFAULT_CONFIG", len(TZ_EXPECT),
           len(diffs), json.dumps(diffs, ensure_ascii=False))

    # C02/C03 ----------------------------------------------------------
    streamcheck = read_csv(RERUN / "stream_integrity.csv")
    ch.add("C02", "all 129 days (corrected stream)", len(streamcheck),
           sum(1 - int(r["stream_rows_equal_unambiguous"]) for r in streamcheck))
    ch.add("C03", "all 129 days", len(streamcheck),
           sum(1 - int(r["loader_identical"]) for r in streamcheck))

    full_trades = read_jsonl(RERUN / "trades_full_new.jsonl")
    by_day: Dict[str, List[dict]] = defaultdict(list)
    for t in full_trades:
        by_day[t["date"]].append(t)

    # C04/C05/C15 (trade-level, no stream needed) -----------------------
    n = viol4 = viol5 = viol15 = 0
    for t in full_trades:
        n += 1
        sig = datetime.fromisoformat(t["signal_time"])
        ent = datetime.fromisoformat(t["entry_time"])
        if ent <= sig:
            viol4 += 1
        if ent.astimezone(MSK).time() >= datetime.strptime("23:00", "%H:%M").time() \
                or ent.astimezone(MSK).time() > cfg["_session_end_time"]:
            viol5 += 1
        if t.get("exit_time"):
            ex = datetime.fromisoformat(t["exit_time"])
            if ex.date() != ent.date() or ent.date().isoformat() != t["date"]:
                viol15 += 1
        else:
            if ent.date().isoformat() != t["date"]:
                viol15 += 1
    ch.add("C04", f"{len(full_trades)} corrected trades", n, viol4)
    ch.add("C05", f"{len(full_trades)} corrected trades", n, viol5)
    ch.add("C15", f"{len(full_trades)} corrected trades", n, viol15)

    # C08 no overlapping positions - strict (V4 stage-0): no deduplication.
    # The AccumulationReplay double-append was FIXED in vkco_accum_core.py;
    # any duplicate row in a re-run output is now a violation, not a
    # "known accounting behaviour".
    def dedup(ts_list):
        seen = set()
        out = []
        for e, x, reason, sig, ep in ts_list:
            k = (e, x, reason, sig, ep)
            if k in seen:
                continue
            seen.add(k)
            out.append((e, x))
        return out

    viol8 = 0
    n8 = 0
    for day, trades in by_day.items():
        for variant, reset_mode in ACC_CONFIGS:
            ts_list = [(datetime.fromisoformat(t["entry_time"]),
                        datetime.fromisoformat(t["exit_time"]) if t.get("exit_time") else None,
                        t.get("exit_reason"), t["signal_time"], round(float(t["entry_price"]), 6))
                       for t in trades
                       if (t["variant"], t["reset_mode"]) == (variant, reset_mode)]
            # strict: duplicates themselves are counted by C18; overlap check
            # runs on the deduplicated timeline, and C08 fails if duplicates exist
            n_dups_cfg = len(ts_list) - len({(e, x, r, s, ep) for e, x, r, s, ep in ts_list})
            ts_list = sorted(dedup(ts_list))
            n8 += 1
            viol8 += n_dups_cfg
            for i in range(1, len(ts_list)):
                prev_ex = ts_list[i - 1][1]
                if prev_ex is not None and ts_list[i][0] <= prev_ex:
                    viol8 += 1
    ch.add("C08", f"{len(by_day)} days x 9 configs (strict, no dedup pass)", n8, viol8)

    # C18 duplicate trade rows - STRICT (V4 stage-0): the double-append bug was
    # fixed in vkco_accum_core.py; any duplicate row in a fresh re-run is a
    # violation. Historical note kept in the details text.
    dup_new = 0
    non_session_dups = 0
    seen = {}
    for t in full_trades:
        k = (t["date"], t["variant"], t["reset_mode"], t["signal_time"],
             t["entry_time"], t.get("exit_reason"), t.get("exit_time"),
             round(float(t["entry_price"]), 6))
        if k in seen:
            dup_new += 1
            if t.get("exit_reason") != "SESSION_END":
                non_session_dups += 1
        else:
            seen[k] = t
    ch.add("C18", "duplicate trade rows (strict)", len(full_trades),
           dup_new,
           f"duplicate rows: {dup_new}; до исправления V4 stage-0 их было 131 (все SESSION_END), "
           "причина - повторный trades.append() закрытой позиции в AccumulationReplay; "
           "исправлено: позиция добавляется в список один раз при открытии")

    # stream-backed checks per day (C06/C07/C09..C14) --------------------
    n6 = viol6 = n7 = viol7 = n9 = viol9 = n10 = viol10 = n11 = viol11 = 0
    n12 = viol12 = n13 = viol13 = n14 = viol14 = 0
    be_level = float(cfg["be_stop_level_pct"])
    act = float(cfg["be_activation_pct"])
    trail_off = float(cfg["trail_offset_pct"])
    slip_b = float(cfg["slippage_buy"])
    slip_s = float(cfg["slippage_sell"])
    c_b = float(cfg["commission_buy"])
    c_s = float(cfg["commission_sell"])

    for day in sorted(by_day.keys()):
        trades = by_day[day]
        if not trades:
            continue
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng = record_corrected_stream(ticks, cfg)
        stream = eng.stream
        idx_by_ts = {r[0].isoformat(): i for i, r in enumerate(stream)}

        for t in trades:
            sig_i = idx_by_ts.get(t["signal_time"])
            ent_i = idx_by_ts.get(t["entry_time"])
            if sig_i is not None:
                n6 += 1
                if not (stream[sig_i][11] == 1 and stream[sig_i][12] == 1):
                    viol6 += 1
            if ent_i is not None:
                n7 += 1
                bst_line = stream[ent_i][8]
                if abs(float(t["initial_stop_bst"]) - bst_line) > 1e-9 \
                        or float(t["initial_stop_bst"]) >= float(t["entry_price"]):
                    viol7 += 1
                if abs(float(t["entry_price"]) - float(t["entry_tick_price"]) * (1 + slip_b)) > 1e-9:
                    viol14 += 1
                n14 += 1
            if t.get("exit_time") and t.get("exit_price") is not None \
                    and t.get("exit_reason") not in ("SESSION_END_UNFILLED", "OPEN_AT_DATA_END"):
                ex_i = idx_by_ts.get(t["exit_time"])
                if ex_i is not None:
                    tick_price = stream[ex_i][1]
                    n9 += 1
                    if t.get("exit_reason") in ("INITIAL_BST_SL", "BREAKEVEN_STOP", "TRAILING_STOP"):
                        if tick_price > float(t["final_stop_price"]) + 1e-9:
                            viol9 += 1
                    if abs(float(t["exit_price"]) - tick_price * (1 - slip_s)) > 1e-9:
                        viol13 += 1
                    n13 += 1
                    gross = float(t["exit_price"]) - float(t["entry_price"])
                    net_expect = gross - float(t["entry_commission"]) \
                        - float(t["exit_price"]) * c_s
                    if abs(float(t["net_pnl_per_share"]) - net_expect) > 1e-9:
                        viol13 += 1
                    n13 += 1
                # BE/TS activation strictly before the exit tick
                if t.get("exit_reason") in ("BREAKEVEN_STOP", "TRAILING_STOP") \
                        and ent_i is not None and ex_i is not None:
                    n10 += 1
                    first_act = None
                    max_price = None
                    for k in range(ent_i + 1, ex_i):
                        p = stream[k][1]
                        max_price = p if max_price is None else max(max_price, p)
                        if first_act is None and p >= float(t["entry_price"]) * (1 + act):
                            first_act = k
                    if first_act is None or first_act >= ex_i:
                        viol10 += 1
                    if t.get("exit_reason") == "BREAKEVEN_STOP":
                        n11 += 1
                        if abs(float(t["be_stop_price"])
                               - float(t["entry_price"]) * (1 + be_level)) > 1e-9 \
                                or float(t["final_stop_price"]) < float(t["be_stop_price"]) - 1e-9:
                            viol11 += 1
                    if t.get("exit_reason") == "TRAILING_STOP" and max_price is not None:
                        n12 += 1
                        if float(t["final_stop_price"]) > max_price * (1 - trail_off) + 1e-6:
                            viol12 += 1
    ch.add("C06", "signal ticks (warmed & in-session)", n6, viol6)
    ch.add("C07", "entries (stop == BST line, stop < fill)", n7, viol7)
    ch.add("C14", "entries (fill == tick*(1+0.02%))", n14, viol14)
    ch.add("C09", "stop exits (tick price <= final stop)", n9, viol9)
    ch.add("C13", "closed trades (slippage + fees + net)", n13, viol13)
    ch.add("C10", "BE/TS exits (activation strictly before exit tick)", n10, viol10)
    ch.add("C11", "BE exits (level == entry*(1+0.14%))", n11, viol11)
    ch.add("C12", "TS exits (final stop <= peak*(1-0.40%))", n12, viol12)

    # C16 determinism: fresh replay of 3 days ---------------------------
    det_days = ["2026-12-09", "2026-07-15", "2026-12-25"]
    stored = defaultdict(list)
    for t in full_trades:
        if t["date"] in det_days:
            stored[(t["date"], t["variant"], t["reset_mode"])].append(t)
    viol16 = n16 = 0
    for day in det_days:
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng = record_corrected_stream(ticks, cfg)
        for variant, reset_mode in ACC_CONFIGS:
            res = run_config_on_stream(ctx, variant, reset_mode, eng.stream, day)
            fresh = [(t["signal_time"], t["entry_time"], t.get("exit_time"),
                      t.get("exit_reason"), round(t["entry_price"], 6))
                     for t in res["trades"]]
            old = [(t["signal_time"], t["entry_time"], t.get("exit_time"),
                    t.get("exit_reason"), round(float(t["entry_price"]), 6))
                   for t in sorted(stored[(day, variant, reset_mode)],
                                   key=lambda x: x["entry_time"])]
            n16 += 1
            if sorted(fresh) != sorted(old):
                viol16 += 1
    ch.add("C16", f"fresh replay of {det_days} x 9 configs", n16, viol16)

    # C17 CSV aggregation cross-check ------------------------------------
    daily = read_csv(RERUN / "accumulation_daily_results.csv")
    summary = read_csv(RERUN / "accumulation_summary.csv")
    trades = read_csv(RERUN / "accumulation_trades.csv")
    daily_sum = defaultdict(float)
    closed_sum = defaultdict(int)
    for r in daily:
        daily_sum[(r["sample"], r["variant"], r["reset_mode"])] += float(r["net"])
        closed_sum[(r["sample"], r["variant"], r["reset_mode"])] += int(r["closed"])
    trades_closed = defaultdict(int)
    trades_net = defaultdict(float)
    for t in trades:
        if t.get("exit_price") not in (None, "", "None"):
            trades_closed[(t["sample"], t["variant"], t["reset_mode"])] += 1
            trades_net[(t["sample"], t["variant"], t["reset_mode"])] += float(t["net_pnl_per_share"])
    viol17 = 0
    n17 = 0
    for s in summary:
        key = (s["sample"], s["variant"], s["reset_mode"])
        n17 += 1
        if abs(float(s["net_pnl"]) - daily_sum[key]) > 0.01 \
                or abs(float(s["net_pnl"]) - trades_net[key]) > 0.01 \
                or int(s["trades_closed"]) != trades_closed[key] \
                or int(s["trades_closed"]) != closed_sum[key]:
            viol17 += 1
    ch.add("C17", "summary vs daily vs trades (9 configs x 2 samples)", n17, viol17)

    fields = ["check_id", "scope", "n_checked", "n_violations", "status", "details"]
    with (VAL / "validity_checks.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(ch.rows)
    (VAL / "validity_checks.json").write_text(
        json.dumps({"checks": ch.rows,
                    "verdict": ("ALL_PASS" if all(r["status"] == "PASS" for r in ch.rows)
                                else "FAILURES_PRESENT")},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [r for r in ch.rows if r["status"] != "PASS"]
    print(f"[validity] {'ALL PASS' if not failed else 'FAILURES: ' + str([r['check_id'] for r in failed])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

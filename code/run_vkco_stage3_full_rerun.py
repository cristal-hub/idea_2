"""Full control re-run of stage 3 (signal accumulation) over ALL full trading
days with tick data: 121-day independent sample + 8 diagnostic days.

Per ТЗ section 6 the ONLY difference vs the previous control study is the
corrected RecorderEngine event stream (CorrectedRecorder). To make the
old-vs-new comparison exact, each day is processed twice in one pass:

  * corrected stream  = record_corrected_stream(ticks, cfg)  (post-M9-fix)
  * old stream        = plain RecorderEngine run (pre-fix semantics, V3 file
                        untouched); replayed through the same AccumulationReplay

Everything else is bit-for-bit the previous study: same ACC_CONFIGS (A-E x
R1/R2), same full_days()/independent_days() split, same day_metrics(), same
strong-move definition, same movement matrix. Costs/BE/TS/session come from
the unchanged V3 config.

Outputs (reports/vkco_signal_accumulation/stage3_rerun/):
  accumulation_daily_results.csv    fresh daily rows, corrected stream
  accumulation_trades.csv           fresh trades, corrected stream
  accumulation_events.csv           fresh event log, corrected stream
  accumulation_summary.csv          per-sample x config summary (fresh)
  movement_variant_matrix.csv       fresh (diagnostic days), corrected stream
  missed_moves_by_day.csv           fresh strong-move coverage
  old_stream_replay_daily.csv       old RecorderEngine stream replay (metrics)
  old_stream_replay_trades.csv      old stream replay trades
  stream_event_diff.csv             per day x config event multiset diff old->new
  baseline_provenance.csv           saved baseline vs old-stream replay check
  stream_integrity.csv              per-day loader/ambiguous-batch/stream checks
  stage3_rerun_checkpoint.json      resume checkpoint
  stage3_rerun_errors.log           traceback log

Checkpointed per day: interruption never restarts the whole calculation.
"""
from __future__ import annotations

import csv
import json
import sys
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, build_plain_candles, record_corrected_stream,
    make_context, DIAG_DAYS,
)
from run_vkco_accum_backtest import (  # noqa: E402
    ACC_CONFIGS, MOVEMENTS, day_metrics, strong_moves_for_day,
    run_config_on_stream, full_days, independent_days,
)
from vkco_strategy_tester_v3 import RecorderEngine, load_config  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"
RERUN = OUT / "stage3_rerun"
BASELINE = OUT / "pre_m9_fix_stage3_baseline"
CKPT = RERUN / "stage3_rerun_checkpoint.json"
ERRLOG = RERUN / "stage3_rerun_errors.log"

STRONG_MOVE_WINDOW_MIN = 30

JSONL_FILES = {
    "daily_new": "daily_new.jsonl",
    "daily_old": "daily_old.jsonl",
    "trades_new": "trades_new.jsonl",
    "trades_old": "trades_old.jsonl",
    "trades_full_new": "trades_full_new.jsonl",
    "trades_full_old": "trades_full_old.jsonl",
    "events_new": "events_new.jsonl",
    "eventdiff": "eventdiff.jsonl",
    "baseline_check": "baseline_check.jsonl",
    "movement": "movement.jsonl",
    "missed": "missed.jsonl",
    "streamcheck": "streamcheck.jsonl",
}


def save_ckpt(state: Dict) -> None:
    state["updated"] = datetime.now(MSK).isoformat()
    RERUN.mkdir(parents=True, exist_ok=True)
    CKPT.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(exc: BaseException, state: Dict) -> None:
    RERUN.mkdir(parents=True, exist_ok=True)
    with ERRLOG.open("a", encoding="utf-8") as f:
        f.write(f"\n==== {datetime.now(MSK).isoformat()} stage={state.get('stage')} "
                f"last_day={state.get('last_day')} ====\n")
        f.write("".join(traceback.format_exception(exc)))
    save_ckpt(state)


def read_saved_csv(path: Path) -> List[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def trade_key(t: dict) -> tuple:
    return (t["signal_time"], t["entry_time"], t.get("exit_reason"),
            t.get("exit_time"), round(float(t.get("entry_price") or 0), 6))


def load_baseline() -> tuple:
    daily = read_saved_csv(BASELINE / "accumulation_daily_results.csv")
    trades = read_saved_csv(BASELINE / "accumulation_trades.csv")
    daily_k = {(r["date"], r["variant"], r["reset_mode"]): r for r in daily}
    trades_k: Dict[tuple, List[dict]] = {}
    for t in trades:
        trades_k.setdefault((t["date"], t["variant"], t["reset_mode"]), []).append(t)
    return daily_k, trades_k


def events_multiset(events: List[dict]) -> Counter:
    c = Counter()
    for ev in events:
        extra = {k: v for k, v in ev.items() if k not in ("time", "event")}
        c[(ev["time"].isoformat(), ev["event"], json.dumps(extra, sort_keys=True,
                                                          ensure_ascii=False))] += 1
    return c


def process_day(day: str, sample: str, cfg, ctx, baseline_daily, baseline_trades) -> Dict[str, list]:
    """Full workload for one day; returns JSONL row batches."""
    out: Dict[str, list] = {k: [] for k in JSONL_FILES}

    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
    fixed = record_corrected_stream(ticks, cfg)
    old = RecorderEngine(
        warmup_bars=int(cfg["warmup_bars"]),
        commission_rate=float(cfg["commission_sell"]),
        slippage_rate=float(cfg["slippage_sell"]),
        session_end=cfg["_session_end_time"],
    )
    old.run(ticks)
    rows = load_day_rows(day)
    candles = build_plain_candles(rows)
    strong = strong_moves_for_day(candles)

    # stream integrity (ТЗ section 8: ambiguous batches never become stream rows)
    n_batches = 0
    n_unambig = 0
    i, n = 0, len(ticks)
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        n_batches += 1
        if len({t.price for t in ticks[i:j]}) == 1:
            n_unambig += 1
        i = j
    loader_identical = [(t.ts, t.price) for t in ticks] == [(r[0], r[1]) for r in rows]
    out["streamcheck"].append({
        "date": day, "sample": sample, "n_ticks": len(ticks), "n_ts_batches": n_batches,
        "n_unambiguous_batches": n_unambig, "n_stream_rows_old": len(old.stream),
        "n_stream_rows_corrected": len(fixed.stream),
        "stream_rows_equal_unambiguous": int(len(fixed.stream) == n_unambig
                                             and len(old.stream) == n_unambig),
        "loader_identical": int(loader_identical),
        "last_tick_utc": ticks[-1].ts.isoformat() if ticks else "",
    })

    for variant, reset_mode in ACC_CONFIGS:
        res_new = run_config_on_stream(ctx, variant, reset_mode, fixed.stream, day)
        res_old = run_config_on_stream(ctx, variant, reset_mode, old.stream, day)
        met_new = day_metrics(res_new)
        met_old = day_metrics(res_old)

        out["daily_new"].append({"sample": sample, "date": day,
                                 "variant": variant, "reset_mode": reset_mode, **met_new})
        out["daily_old"].append({"sample": sample, "date": day,
                                 "variant": variant, "reset_mode": reset_mode, **met_old})

        for t in res_new["trades"]:
            out["trades_new"].append({
                "sample": sample, "date": day, "variant": variant, "reset_mode": reset_mode,
                "signal_time": t["signal_time"], "entry_time": t["entry_time"],
                "entry_price": round(t["entry_price"], 4),
                "initial_stop": round(t["initial_stop_bst"], 4),
                "exit_time": t.get("exit_time"), "exit_price": t.get("exit_price"),
                "exit_reason": t.get("exit_reason"),
                "net_pnl_per_share": t.get("net_pnl_per_share")})
            out["trades_full_new"].append({"date": day, "variant": variant,
                                           "reset_mode": reset_mode, **t})
        for t in res_old["trades"]:
            out["trades_old"].append({
                "sample": sample, "date": day, "variant": variant, "reset_mode": reset_mode,
                "signal_time": t["signal_time"], "entry_time": t["entry_time"],
                "entry_price": round(t["entry_price"], 4),
                "initial_stop": round(t["initial_stop_bst"], 4),
                "exit_time": t.get("exit_time"), "exit_price": t.get("exit_price"),
                "exit_reason": t.get("exit_reason"),
                "net_pnl_per_share": t.get("net_pnl_per_share")})
            out["trades_full_old"].append({"date": day, "variant": variant,
                                           "reset_mode": reset_mode, **t})

        for ev in res_new["events"]:
            extra = {k: v for k, v in ev.items() if k not in ("time", "event")}
            out["events_new"].append({
                "sample": sample, "date": day, "variant": variant, "reset_mode": reset_mode,
                "time": ev["time"].isoformat(), "event": ev["event"],
                "detail": json.dumps(extra, ensure_ascii=False, sort_keys=True)})

        # event multiset diff old -> new
        c_old = events_multiset(res_old["events"])
        c_new = events_multiset(res_new["events"])
        added = c_new - c_old      # recovered (missed by old stream)
        removed = c_old - c_new    # phantom (only in old stream)
        out["eventdiff"].append({
            "date": day, "variant": variant, "reset_mode": reset_mode,
            "n_events_old": sum(c_old.values()), "n_events_new": sum(c_new.values()),
            "events_recovered": sum(added.values()), "events_phantom": sum(removed.values()),
            "recovered_by_type": json.dumps(Counter(k[1] for k in added.elements()),
                                            ensure_ascii=False),
            "phantom_by_type": json.dumps(Counter(k[1] for k in removed.elements()),
                                          ensure_ascii=False),
        })

        # baseline provenance: saved baseline vs old-stream replay (and vs new)
        key = (day, variant, reset_mode)
        base = baseline_daily.get(key)
        base_tr = sorted(trade_key(t) for t in baseline_trades.get(key, []))
        old_tr = sorted(trade_key(t) for t in res_old["trades"])
        new_tr = sorted(trade_key(t) for t in res_new["trades"])
        out["baseline_check"].append({
            "date": day, "variant": variant, "reset_mode": reset_mode,
            "baseline_found": int(base is not None),
            "old_replay_metrics_match_baseline": int(
                base is not None
                and int(base["signals"]) == met_old["signals"]
                and int(base["entries"]) == met_old["entries"]
                and int(base["closed"]) == met_old["closed"]
                and abs(float(base["net"]) - met_old["net"]) < 1e-6),
            "old_replay_trades_match_baseline": int(base is not None and base_tr == old_tr),
            "corrected_metrics_match_baseline": int(
                base is not None
                and int(base["signals"]) == met_new["signals"]
                and int(base["entries"]) == met_new["entries"]
                and int(base["closed"]) == met_new["closed"]
                and abs(float(base["net"]) - met_new["net"]) < 1e-6),
            "corrected_trades_match_baseline": int(base is not None and base_tr == new_tr),
            "net_baseline": float(base["net"]) if base else None,
            "net_old_replay": met_old["net"], "net_corrected": met_new["net"],
        })

        # strong-move coverage (same as the original stage)
        entry_mins = []
        for t in res_new["trades"]:
            try:
                entry_mins.append(msk(datetime.fromisoformat(t["entry_time"])).replace(
                    second=0, microsecond=0))
            except Exception:
                pass
        caught = missed = 0
        for s in strong:
            lo = s["start_minute"]
            hi = lo + timedelta(minutes=STRONG_MOVE_WINDOW_MIN)
            if any(lo <= e <= hi for e in entry_mins):
                caught += 1
            else:
                missed += 1
        out["missed"].append({"sample": sample, "date": day, "variant": variant,
                              "reset_mode": reset_mode, "strong_moves": len(strong),
                              "caught": caught, "missed": missed})

    # movement x variant matrix (diagnostic days only, corrected stream) —
    # identical construction to run_backtest_stage
    if sample == "diagnostic":
        moves = [mv for mv in MOVEMENTS if mv[1] == day]
        for mv_id, mday, et, xt, ep in moves:
            lo = datetime.fromisoformat(f"{mday}T{et}").replace(tzinfo=MSK) - timedelta(minutes=15)
            hi = datetime.fromisoformat(f"{mday}T{xt}").replace(tzinfo=MSK)
            for variant, reset_mode in ACC_CONFIGS:
                res = run_config_on_stream(ctx, variant, reset_mode, fixed.stream, day)
                armed_in = [a for a in res["armed"] if lo <= msk(a[0]) <= hi]
                fills_in = [t for t in res["trades"]
                            if lo <= msk(datetime.fromisoformat(t["entry_time"])) <= hi]
                arm_s = "; ".join(f"{msk(a[0]).strftime('%H:%M:%S')}({a[1]})" for a in armed_in[:6])
                fill_s = "; ".join(
                    f"{msk(datetime.fromisoformat(t['entry_time'])).strftime('%H:%M:%S')}@"
                    f"{t['entry_price']:.2f}" for t in fills_in[:4])
                out["movement"].append({
                    "movement_id": mv_id, "date": mday, "manual_entry": et,
                    "manual_price": ep, "variant": variant, "reset_mode": reset_mode,
                    "armed_in_window": len(armed_in), "armed_times": arm_s,
                    "filled_in_window": len(fills_in), "fill_times_prices": fill_s,
                    "first_fill_price": round(fills_in[0]["entry_price"], 2) if fills_in else "",
                    "fill_vs_manual": round(fills_in[0]["entry_price"] - ep, 2) if fills_in else "",
                })
    return out


def write_jsonl_batch(name: str, rows: List[dict]) -> None:
    with (RERUN / JSONL_FILES[name]).open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def load_jsonl_filtered(name: str, completed: set) -> List[dict]:
    rows = []
    path = RERUN / JSONL_FILES[name]
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            day = rec.get("date") or rec.get("day")
            if day in completed:
                rows.append(rec)
    return rows


def finalize() -> None:
    completed = set()
    if CKPT.exists():
        try:
            completed = set(json.loads(CKPT.read_text(encoding="utf-8")).get("completed", []))
        except Exception:
            pass

    def rows_of(name: str) -> List[dict]:
        return load_jsonl_filtered(name, completed)

    daily_new = rows_of("daily_new")
    daily_old = rows_of("daily_old")
    trades_new = rows_of("trades_new")
    trades_old = rows_of("trades_old")
    events_new = rows_of("events_new")
    eventdiff = rows_of("eventdiff")
    baseline_check = rows_of("baseline_check")
    movement = rows_of("movement")
    missed = rows_of("missed")
    streamcheck = rows_of("streamcheck")

    def write_csv(name: str, rows: List[dict]) -> None:
        if not rows:
            return
        fields = []
        for r in rows:
            for k in r.keys():
                if k not in fields:
                    fields.append(k)
        with (RERUN / name).open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)

    write_csv("accumulation_daily_results.csv", daily_new)
    write_csv("accumulation_trades.csv", trades_new)
    write_csv("accumulation_events.csv", events_new)
    write_csv("old_stream_replay_daily.csv", daily_old)
    write_csv("old_stream_replay_trades.csv", trades_old)
    write_csv("stream_event_diff.csv", eventdiff)
    write_csv("baseline_provenance.csv", baseline_check)
    write_csv("movement_variant_matrix.csv", movement)
    write_csv("missed_moves_by_day.csv", missed)
    write_csv("stream_integrity.csv", streamcheck)

    # per-sample x config summary (same aggregation as the original stage 3)
    agg: Dict[tuple, List[dict]] = {}
    for r in daily_new:
        agg.setdefault((r["sample"], r["variant"], r["reset_mode"]), []).append(r)
    missed_idx: Dict[tuple, List[dict]] = {}
    for r in missed:
        missed_idx.setdefault((r["sample"], r["variant"], r["reset_mode"]), []).append(r)
    summary_rows = []
    for (sample, variant, reset_mode), rows_ in sorted(agg.items()):
        net = sum(r["net"] for r in rows_)
        trades = sum(r["closed"] for r in rows_)
        wins = sum(r["wins"] for r in rows_)
        gw = sum(r["gross_win"] for r in rows_)
        gl = sum(r["gross_loss"] for r in rows_)
        signals = sum(r["signals"] for r in rows_)
        entries = sum(r["entries"] for r in rows_)
        days_with_trades = sum(1 for r in rows_ if r["closed"] > 0)
        rows_sorted = sorted(rows_, key=lambda r: r["date"])
        cum = peak = cdd = 0.0
        for r in rows_sorted:
            cum += r["net"]
            peak = max(peak, cum)
            cdd = max(cdd, peak - cum)
        mrows = missed_idx.get((sample, variant, reset_mode), [])
        sm_caught = sum(rr["caught"] for rr in mrows)
        sm_total = sum(rr["strong_moves"] for rr in mrows)
        summary_rows.append({
            "sample": sample, "variant": variant, "reset_mode": reset_mode,
            "days": len(rows_), "days_with_trades": days_with_trades,
            "signals": signals, "entries": entries, "trades_closed": trades,
            "wins": wins, "losses": trades - wins,
            "winrate": round(wins / trades, 4) if trades else None,
            "net_pnl": round(net, 4),
            "profit_factor": round(gw / gl, 4) if gl > 0 else None,
            "max_drawdown": round(cdd, 4),
            "avg_net_per_trade": round(net / trades, 4) if trades else None,
            "strong_moves_total": sm_total, "strong_moves_caught": sm_caught,
            "strong_moves_caught_pct": round(sm_caught / sm_total, 4) if sm_total else None,
        })
    write_csv("accumulation_summary.csv", summary_rows)
    print(f"[finalize] CSVs written to {RERUN}")
    print(f"  daily={len(daily_new)} trades={len(trades_new)} events={len(events_new)} "
          f"summary={len(summary_rows)} movement={len(movement)} baseline_checks={len(baseline_check)}")


def main() -> int:
    RERUN.mkdir(parents=True, exist_ok=True)
    cfg = load_config(ROOT / "vkco_tester_v3_config.json")
    ctx = make_context()
    baseline_daily, baseline_trades = load_baseline()

    all_full = full_days()
    indep = independent_days(all_full)
    diag = [d for d in all_full if d in DIAG_DAYS]
    plan = [("diagnostic", d) for d in diag] + [("independent", d) for d in indep]
    print(f"[plan] diagnostic days: {len(diag)}  independent days: {len(indep)}  "
          f"total: {len(plan)}  configs per day: {len(ACC_CONFIGS)}")

    state: Dict = {"stage": "run", "completed": [], "last_day": None,
                   "last_ts": None, "n_errors": 0}
    if CKPT.exists():
        try:
            saved = json.loads(CKPT.read_text(encoding="utf-8"))
            if saved.get("stage") == "done":
                print("[resume] checkpoint says done; finalizing only")
                finalize()
                return 0
            state.update({k: saved[k] for k in ("completed", "last_day", "last_ts", "n_errors")
                          if k in saved})
        except Exception:
            pass
    completed = list(state.get("completed", []))
    completed_set = set(completed)

    STATE_TS = {"v": state}

    for sample, day in plan:
        if day in completed_set:
            continue
        STATE_TS["v"]["stage"] = f"day:{day}"
        save_ckpt(STATE_TS["v"])
        batches = process_day(day, sample, cfg, ctx, baseline_daily, baseline_trades)
        for name in JSONL_FILES:
            if batches.get(name):
                write_jsonl_batch(name, batches[name])
        completed.append(day)
        completed_set.add(day)
        STATE_TS["v"]["completed"] = completed
        STATE_TS["v"]["last_day"] = day
        STATE_TS["v"]["last_ts"] = batches["streamcheck"][-1]["last_tick_utc"]
        save_ckpt(STATE_TS["v"])
        sc = batches["streamcheck"][0]
        print(f"  [{len(completed)}/{len(plan)}] {sample} {day}: "
              f"ticks={sc['n_ticks']} stream={sc['n_stream_rows_corrected']} "
              f"ok={sc['stream_rows_equal_unambiguous']} loader={sc['loader_identical']}")

    STATE_TS["v"]["stage"] = "done"
    save_ckpt(STATE_TS["v"])
    finalize()
    print("[done] full re-run complete")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit as e:
        rc = e.code
    except BaseException as e:  # noqa: BLE001
        st = {"stage": "error", "last_day": None}
        try:
            st = json.loads(CKPT.read_text(encoding="utf-8"))
        except Exception:
            pass
        fail(e, st)
        rc = 1
    sys.exit(rc)

"""M9 (2026-12-09) tick-level diagnostic: RecorderEngine stream vs the real
engine semantics.

Isolated per user request — ONLY day 2026-12-09 is replayed (no full 121-day
pass). Everything is checked around movement M9 (19:54 MSK), window
19:40-20:00 MSK is dumped as a per-tick table.

FINDING (2026-12-27):
  * IntrabarEngine state in TickFlipReplay vs RecorderEngine is identical at
    every one of the 26492 unambiguous ticks (committed directions, event
    baselines, MACD EMAs, lines) - the formula and the ambiguous-batch /
    new-candle reset rules are the same everywhere.
  * The RecorderEngine STREAM, however, re-derives the per-tick flags from
    the baselines captured BEFORE the tick. On a tick that starts a new
    candle right after a discarded bar (ambiguous batch -> close unknown ->
    commit skipped) the engine resets the baselines to the committed values
    (_start_bar) and computes its flags from the RESET baseline. The stream
    flags therefore miss real engine events and can add phantom ones:
    on Dec 9 - 8 missed (5x PERMISSION_RESET macd_down, 3x MACD_CROSS_UP)
    + 1 phantom, first at 10:12:00.106977 MSK.
  * TickFlipReplay (duplicate implementation) matched the real engine; the
    recorded stream did not. Fix: CorrectedRecorder (vkco_accum_core.py)
    re-derives stream flags from the effective baseline. This script verifies
    the corrected stream against IntrabarEngine.events itself.

SuperTrend formula is NOT touched. Checkpointing: m9_diag_checkpoint.json is
updated after every stage (last processed timestamp), tracebacks go to
m9_diag_errors.log.

Outputs (reports/vkco_signal_accumulation/):
  m9_tick_diagnostic.csv        per-tick table for 19:40-20:00 MSK
  m9_ambiguous_batches.csv      all ambiguous batches of the day
  m9_full_day_equivalence.json  verdict + divergent stream rows
  m9_diag_checkpoint.json       checkpoint
  m9_diag_errors.log            traceback (only on error)

Research only; no changes to V3 files or main. Python 3.11, stdlib only.
"""
from __future__ import annotations

import csv
import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, record_corrected_stream,
)
from vkco_engine import load_ticks, IntrabarEngine  # noqa: E402
from vkco_strategy_tester_v3 import RecorderEngine, load_config  # noqa: E402

DAY = "2026-12-09"
WINDOW_LO = datetime(2026, 12, 9, 19, 40, tzinfo=MSK)
WINDOW_HI = datetime(2026, 12, 9, 20, 0, 0, tzinfo=MSK)
OUT = ROOT / "reports" / "vkco_signal_accumulation"
CKPT = OUT / "m9_diag_checkpoint.json"
ERRLOG = OUT / "m9_diag_errors.log"
EQJSON = OUT / "m9_full_day_equivalence.json"

STATE: Dict = {"stage": "init", "last_ts": None,
               "updated": datetime.now(MSK).isoformat()}


def save_ckpt() -> None:
    STATE["updated"] = datetime.now(MSK).isoformat()
    OUT.mkdir(parents=True, exist_ok=True)
    CKPT.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(exc: BaseException) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with ERRLOG.open("a", encoding="utf-8") as f:
        f.write(f"\n==== {datetime.now(MSK).isoformat()} stage={STATE['stage']} "
                f"last_ts={STATE['last_ts']} ====\n")
        f.write("".join(traceback.format_exception(exc)))
    save_ckpt()
    print(f"ERROR at stage={STATE['stage']} last_ts={STATE['last_ts']}; "
          f"traceback -> {ERRLOG}", file=sys.stderr)


class EngineProbe(IntrabarEngine):
    """IntrabarEngine that never opens a position, so its own events log the
    complete tick-level decision stream (warmup=0, before_session_end gated
    only by the engine's own rules). This is the reference: events are those
    the engine ACTUALLY used for its decisions, no re-derivation."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.probe_ticks = 0

    def _one_price(self, ts: datetime, price: float) -> None:
        super()._one_price(ts, price)
        self.probe_ticks += 1
        # block the pullback entry: the candidate stays armed but never fills,
        # so the engine's position is always None and its event log stays
        # complete for every tick
        self.pending_entry = False


def engine_event_view(eng: EngineProbe) -> Dict[datetime, Dict[str, dict]]:
    """Group engine.events by timestamp into the flag view of that tick."""
    view: Dict[datetime, Dict[str, dict]] = {}
    for ev in eng.events:
        ts = datetime.fromisoformat(ev["time"])
        d = view.setdefault(ts, {})
        name = ev["event"]
        if name == "PERMISSION_RESET":
            d["mst_down"] = bool(ev.get("mst_down"))
            d["macd_down"] = bool(ev.get("macd_down"))
        elif name == "MST_UP":
            d["mst_up"] = True
        elif name == "MACD_CROSS_UP":
            d["macd_up"] = True
        elif name in ("BST_UP_IGNORED", "ENTRY_ARMED"):
            d["bst_up"] = True
        # SESSION_*/EXIT_*/BE/TS events are position-related; the probe never
        # holds a position, so they do not occur.
    return view


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)

    STATE["stage"] = "load_ticks"
    save_ckpt()
    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{DAY}.csv"])
    print(f"[1] loaded {len(ticks)} exchange ticks for {DAY}")
    STATE["n_ticks"] = len(ticks)
    STATE["last_ts"] = ticks[-1].ts.isoformat() if ticks else None
    save_ckpt()

    rows_alt = load_day_rows(DAY)
    loaders_equal = [(t.ts, t.price) for t in ticks] == [(t[0], t[1]) for t in rows_alt]
    print(f"[1a] loader check load_ticks vs load_day_rows: "
          f"{'IDENTICAL' if loaders_equal else 'DIFFERENT'}")

    cfg = load_config(ROOT / "vkco_tester_v3_config.json")

    STATE["stage"] = "run_recorders"
    save_ckpt()
    old = RecorderEngine(
        warmup_bars=int(cfg["warmup_bars"]),
        commission_rate=float(cfg["commission_sell"]),
        slippage_rate=float(cfg["slippage_sell"]),
        session_end=cfg["_session_end_time"],
    )
    old.run(ticks)
    fixed = record_corrected_stream(ticks, cfg)
    probe = EngineProbe(
        warmup_bars=0,  # the reference must see every tick as a decision tick
        commission_rate=float(cfg["commission_sell"]),
        slippage_rate=float(cfg["slippage_sell"]),
        session_end=cfg["_session_end_time"],
    )
    probe.run(ticks)
    print(f"[2] RecorderEngine rows: {len(old.stream)}  "
          f"CorrectedRecorder rows: {len(fixed.stream)}  "
          f"EngineProbe events: {len(probe.events)} (ticks seen: {probe.probe_ticks})")
    assert len(old.stream) == len(fixed.stream)

    STATE["stage"] = "stream_flag_diff"
    save_ckpt()
    divergent_rows = []
    for i, (ro, rn) in enumerate(zip(old.stream, fixed.stream)):
        if ro[2:7] != rn[2:7]:
            divergent_rows.append({
                "idx": i,
                "ts_utc": ro[0].isoformat(),
                "msk": ro[0].astimezone(MSK).strftime("%H:%M:%S.%f")[:-3],
                "price": ro[1],
                "old": {"mst_up": ro[2], "mst_down": ro[3], "macd_up": ro[4],
                        "macd_down": ro[5], "bst_up": ro[6]},
                "new": {"mst_up": rn[2], "mst_down": rn[3], "macd_up": rn[4],
                        "macd_down": rn[5], "bst_up": rn[6]},
                "engine_effect": None,  # filled below
            })
    ev_view = engine_event_view(probe)
    for d in divergent_rows:
        ts = datetime.fromisoformat(d["ts_utc"])
        d["engine_effect"] = ("PERMISSION_RESET(mst_down=%s, macd_down=%s)"
                              % (ev_view[ts]["mst_down"], ev_view[ts]["macd_down"])
                              if ts in ev_view and "mst_down" in ev_view[ts]
                              else ("MACD_CROSS_UP" if ts in ev_view and ev_view[ts].get("macd_up")
                                    else "see ev_view"))
    print(f"[3] stream rows where old flags != corrected flags: {len(divergent_rows)}")
    for d in divergent_rows:
        print(f"    row {d['idx']} {d['msk']} @ {d['price']}: "
              f"old={{mst_up:{d['old']['mst_up']}, mst_dn:{d['old']['mst_down']}, "
              f"macd_up:{d['old']['macd_up']}, macd_dn:{d['old']['macd_down']}, "
              f"bst_up:{d['old']['bst_up']}}} -> "
              f"new={{mst_up:{d['new']['mst_up']}, mst_dn:{d['new']['mst_down']}, "
              f"macd_up:{d['new']['macd_up']}, macd_dn:{d['new']['macd_down']}, "
              f"bst_up:{d['new']['bst_up']}}}")
    STATE["n_divergent_stream_rows"] = len(divergent_rows)
    if divergent_rows:
        STATE["first_stream_divergence"] = divergent_rows[0]["msk"]
    save_ckpt()

    # verify the corrected stream against the engine's own events
    STATE["stage"] = "verify_against_engine"
    save_ckpt()
    mismatches = []
    checked = 0
    for i, row in enumerate(fixed.stream):
        (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up,
         bst_dir, bst_line, bar_open, bar_low, warmed, before_se, local) = row
        eng_ev = ev_view.get(ts, {})
        checked += 1
        if mst_down or macd_down:
            ok = (eng_ev.get("mst_down") is mst_down
                  and eng_ev.get("macd_down") is macd_down
                  and "mst_down" in eng_ev)  # PERMISSION_RESET was logged
            if not ok:
                mismatches.append({"idx": i, "ts": ts.isoformat(), "kind": "reset",
                                   "stream": {"mst_down": mst_down, "macd_down": macd_down},
                                   "engine": eng_ev})
            continue
        if not before_se:
            # engine logs no arm/permission events after session end
            if eng_ev:
                mismatches.append({"idx": i, "ts": ts.isoformat(),
                                   "kind": "unexpected-after-session-end",
                                   "engine": eng_ev})
            continue
        ok = (eng_ev.get("mst_up", False) == mst_up
              and eng_ev.get("macd_up", False) == macd_up
              and eng_ev.get("bst_up", False) == bst_up)
        if not ok:
            mismatches.append({"idx": i, "ts": ts.isoformat(), "kind": "flags",
                               "stream": {"mst_up": mst_up, "macd_up": macd_up,
                                          "bst_up": bst_up},
                               "engine": eng_ev})
    print(f"[4] corrected stream vs engine events: {checked} ticks checked, "
          f"{len(mismatches)} mismatches")
    STATE["engine_verification_ticks"] = checked
    STATE["engine_verification_mismatches"] = len(mismatches)
    save_ckpt()

    # ambiguous batches (full day) + window table from the corrected stream
    STATE["stage"] = "write_outputs"
    save_ckpt()
    amb_rows = []
    window_rows = []
    i, n = 0, len(ticks)
    batch_no = 0
    stream_idx = 0
    amb_total = 0
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        prices = [t.price for t in ticks[i:j]]
        amb = len(set(prices)) > 1
        lt = ticks[i].ts.astimezone(MSK)
        if amb:
            amb_total += 1
            nxt = ticks[j].ts if j < n else None
            row = fixed.stream[stream_idx] if stream_idx < len(fixed.stream) else None
            amb_rows.append({
                "idx": batch_no, "ts": ticks[i].ts.isoformat(),
                "msk": lt.strftime("%H:%M:%S.%f")[:-3],
                "n_ticks": len(prices), "n_distinct": len(set(prices)),
                "pmin": min(prices), "pmax": max(prices),
                "next_unambiguous_msk": nxt.astimezone(MSK).strftime("%H:%M:%S.%f")[:-3]
                                        if nxt else "",
                "next_tick_state": ("mst_dir=%s mst_ev=%s bst_dir=%s macd_ev=%s bc=%s"
                                    % (row[2], "", row[7],
                                       "" if fixed.eff_pre[stream_idx]["macd"] is None else "set",
                                       row[10])) if row is not None else "",
            })
        else:
            row = fixed.stream[stream_idx]
            old_row = old.stream[stream_idx]
            stream_idx += 1
            if WINDOW_LO <= lt <= WINDOW_HI:
                diff = row[2:7] != old_row[2:7]
                window_rows.append({
                    "idx": batch_no, "time_msk": lt.strftime("%H:%M:%S.%f")[:-3],
                    "price": prices[0], "ambiguous": 0,
                    "eff_mst_baseline": ("" if fixed.eff_pre[stream_idx - 1]["mst"] is None
                                         else fixed.eff_pre[stream_idx - 1]["mst"]),
                    "mst_event_before": fixed.eff_pre[stream_idx - 1]["mst"],
                    "mst_preview_after": row[7],
                    "mst_event_after": ("UP" if row[2] else "DOWN" if row[3]
                                        else {1: "up", -1: "down", None: "none"}[row[7]]),
                    "mst_up": int(row[2]), "mst_down": int(row[3]),
                    "macd_up": int(row[4]), "macd_down": int(row[5]),
                    "bst_up": int(row[6]), "bst_dir_after": row[7],
                    "bst_line": round(row[8], 4) if row[8] is not None else "",
                    "warmed": int(row[11]), "bar_count": row[10],
                    "before_session_end": int(row[12]),
                    "old_stream_differs": int(diff),
                    "state": ("eff_baseline mst=%s bst=%s macd=%s" % (
                        fixed.eff_pre[stream_idx - 1]["mst"],
                        fixed.eff_pre[stream_idx - 1]["bst"],
                        "None" if fixed.eff_pre[stream_idx - 1]["macd"] is None
                        else "(%.6f, %.6f)" % tuple(fixed.eff_pre[stream_idx - 1]["macd"]))),
                })
        batch_no += 1
        i = j
        STATE["last_ts"] = ticks[min(j, n - 1)].ts.isoformat()
        if batch_no % 5000 == 0:
            save_ckpt()
    print(f"[5] batches={batch_no} ambiguous={amb_total} window rows={len(window_rows)}")

    with (OUT / "m9_ambiguous_batches.csv").open("w", newline="", encoding="utf-8-sig") as f:
        if amb_rows:
            w = csv.DictWriter(f, fieldnames=list(amb_rows[0].keys()))
            w.writeheader()
            w.writerows(amb_rows)

    fields = ["idx", "time_msk", "price", "ambiguous", "eff_mst_baseline",
              "mst_event_before", "mst_preview_after", "mst_event_after",
              "mst_up", "mst_down", "macd_up", "macd_down", "bst_up",
              "bst_dir_after", "bst_line", "warmed", "bar_count",
              "before_session_end", "old_stream_differs", "state"]
    with (OUT / "m9_tick_diagnostic.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(window_rows)

    # MST_UP / event analysis in the M9 window (corrected stream)
    lo = datetime(2026, 12, 9, 19, 35, tzinfo=MSK)
    hi = datetime(2026, 12, 9, 21, 17, tzinfo=MSK)
    ev_win = []
    for row in fixed.stream:
        t = row[0].astimezone(MSK)
        if lo <= t <= hi:
            for name, cond in (("MST_UP", row[2]), ("MST_DOWN", row[3]),
                               ("MACD_UP", row[4]), ("MACD_DOWN", row[5]),
                               ("BST_UP", row[6])):
                if cond:
                    ev_win.append((name, t, row[1]))
    print(f"[6] corrected-stream events in M9 window 19:35-21:17 MSK: {len(ev_win)}")
    for name, t, p in ev_win:
        print(f"     {t.strftime('%H:%M:%S.%f')[:-3]}  {name:9s} @ {p}")

    eq = {
        "day": DAY,
        "loaders_identical": loaders_equal,
        "n_ticks": len(ticks),
        "n_stream_rows": len(fixed.stream),
        "n_ambiguous_batches": amb_total,
        "n_stream_flag_divergences_old_vs_fixed": len(divergent_rows),
        "first_stream_divergence": divergent_rows[0] if divergent_rows else None,
        "engine_verification_ticks": checked,
        "engine_verification_mismatches": len(mismatches),
        "engine_mismatches_sample": mismatches[:5],
        "events_in_m9_window": len(ev_win),
        "verdict": ("FIXED_STREAM_MATCHES_ENGINE"
                    if not mismatches and checked == len(fixed.stream)
                    else "MISMATCH"),
    }
    EQJSON.write_text(json.dumps(eq, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[7] verdict={eq['verdict']}  -> {EQJSON.name}")
    STATE["stage"] = "done"
    STATE["last_ts"] = ticks[-1].ts.isoformat()
    save_ckpt()
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit as e:  # normal exit path
        rc = e.code
    except BaseException as e:  # noqa: BLE001
        fail(e)
        rc = 1
    sys.exit(rc)

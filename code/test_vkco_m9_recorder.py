# -*- coding: utf-8 -*-
"""M9 regression tests: the recorded event stream must match the real engine.

Bug fixed on 2026-12-27 (found while isolating the M9 2026-12-09 19:54 MSK
analysis): RecorderEngine re-derived the per-tick flags (mst_up/mst_down/
macd_up/macd_down/bst_up) from the baselines captured BEFORE the tick. When a
tick starts a new candle right after a discarded bar (ambiguous timestamp
batch -> close unknown -> commit skipped), IntrabarEngine resets the event
baselines to the committed values (_start_bar) and computes its internal
flags from the RESET baseline, so the recorded stream missed real engine
events (on 2026-12-09: 8 missed + 1 phantom, first at 10:12:00.106977 MSK).

Fix: CorrectedRecorder (vkco_accum_core.py) - research-layer subclass; V3
files are NOT modified. These tests pin the corrected behaviour so the bug
cannot return:

  1. synthetic discarded-bar scenario: the engine sees the event, the
     corrected stream records it, the old stream misses it;
  2. full 2026-12-09 day: corrected stream flags == IntrabarEngine.events
     (the engine's own decision log), every tick checked;
  3. golden events in the M9 window 19:40-20:00 MSK;
  4. non-flag stream fields identical old vs corrected (formula untouched).

Only stdlib. Real-day tests skip when the tick file is absent.
Run: py -3.11 -m unittest test_vkco_m9_recorder.py -v
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, time, timezone, timedelta
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from vkco_accum_core import MSK, CorrectedRecorder, record_corrected_stream
from vkco_engine import IntrabarEngine, Tick, load_ticks
from vkco_strategy_tester_v3 import RecorderEngine, load_config
from run_vkco_m9_tick_diagnostic import EngineProbe, engine_event_view

ROOT = Path(_HERE)
M9_FILE = ROOT / "data" / "ticks_tbank" / "VKCO_ticks_2026-12-09.csv"
CONFIG_PATH = ROOT / "vkco_tester_v3_config.json"

KW = dict(warmup_bars=0, commission_rate=0.0005, slippage_rate=0.0002,
          session_end=time(23, 59))


def tick(h: int, m: int, s: int, us: int, price: float) -> Tick:
    ts = datetime(2026, 12, 9, h, m, s, us, tzinfo=MSK)
    return Tick(ts, price, 1, "BUY", "EXCHANGE", 0)


def build_discarded_bar_sequence(top: float) -> list:
    """Ramp up to `top` (30 one-tick bars), then bar 10:30 with an ambiguous
    batch (close unknown), then the 10:31 tick that discards the bar and
    resets the event baselines to the committed values."""
    ticks = []
    for m in range(30):
        p = 100 + m * (top - 100) / 29.0
        ticks.append(tick(10, m, 0, 100000, round(p, 4)))
    ticks.append(tick(10, 30, 0, 100000, 100.0))   # commits bar 10:29
    ticks.append(tick(10, 30, 5, 100000, 100.0))   # last unambiguous (stale baseline)
    ticks.append(tick(10, 30, 10, 100000, 100.5))
    ticks.append(tick(10, 30, 10, 100000, 99.5))   # ambiguous batch -> close unknown
    ticks.append(tick(10, 31, 0, 100000, 100.0))   # discarded bar -> reset baseline
    return ticks


def stream_flag_view(eng) -> dict:
    """(event, iso-time, price) records from a recorder stream, flags only."""
    out = []
    for row in eng.stream:
        (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up, *_rest) = row
        for name, cond in (("MST_UP", mst_up), ("MST_DOWN", mst_down),
                           ("MACD_UP", macd_up), ("MACD_DOWN", macd_down),
                           ("BST_UP", bst_up)):
            if cond:
                out.append((name, ts, price))
    return out


def compare_stream_with_engine(fixed, probe) -> list:
    """Every corrected-stream flag tick must equal the engine's own decision
    log (PERMISSION_RESET for mst_down/macd_down, MST_UP, MACD_CROSS_UP,
    BST_UP_IGNORED/ENTRY_ARMED for bst_up). Returns mismatch list."""
    ev_view = engine_event_view(probe)
    mismatches = []
    for row in fixed.stream:
        (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up,
         bst_dir, bst_line, bar_open, bar_low, warmed, before_se, local) = row
        eng_ev = ev_view.get(ts, {})
        if mst_down or macd_down:
            if not (eng_ev.get("mst_down") is mst_down
                    and eng_ev.get("macd_down") is macd_down
                    and "mst_down" in eng_ev):
                mismatches.append({"ts": ts.isoformat(), "kind": "reset",
                                   "stream": (mst_down, macd_down),
                                   "engine": eng_ev})
            continue
        if not before_se:
            continue  # the engine logs no arm events after session end
        if (eng_ev.get("mst_up", False) != mst_up
                or eng_ev.get("macd_up", False) != macd_up
                or eng_ev.get("bst_up", False) != bst_up):
            mismatches.append({"ts": ts.isoformat(), "kind": "flags",
                               "stream": (mst_up, macd_up, bst_up),
                               "engine": eng_ev})
    return mismatches


class TestSyntheticDiscardedBar(unittest.TestCase):
    """The core regression: baseline reset after a discarded bar."""

    def setUp(self):
        self.ticks = build_discarded_bar_sequence(top=150.0)
        self.old = RecorderEngine(**KW)
        self.old.run(self.ticks)
        self.fixed = CorrectedRecorder(**KW)
        self.fixed.run(self.ticks)
        self.probe = EngineProbe(**KW)
        self.probe.run(self.ticks)

    def test_ambiguous_batch_has_no_stream_row_and_discards_bar(self):
        amb_ts = datetime(2026, 12, 9, 10, 30, 10, 100000, tzinfo=MSK)
        rows_at_amb = [r for r in self.fixed.stream if r[0] == amb_ts]
        self.assertEqual(rows_at_amb, [],
                         "ambiguous batch must not produce a tick row")
        # bar 10:30 was discarded: it is NOT committed. Total committed bars
        # = 30 ramp bars (10:00..10:29) + the final 10:31 bar committed at day
        # end = 31; had the ambiguous-close bar been committed, it would be 32.
        self.assertEqual(self.fixed.bar_count, 31)

    def test_engine_and_corrected_stream_see_reset_old_stream_misses(self):
        trig = datetime(2026, 12, 9, 10, 31, 0, 100000, tzinfo=MSK)
        old_row = [r for r in self.old.stream if r[0] == trig][0]
        new_row = [r for r in self.fixed.stream if r[0] == trig][0]
        # the engine's own log: PERMISSION_RESET with macd_down at the trigger
        ev_view = engine_event_view(self.probe)
        self.assertIn(trig, ev_view, "engine must log an event at the trigger tick")
        self.assertTrue(ev_view[trig].get("macd_down"),
                        "engine must see MACD_DOWN after the baseline reset")
        # corrected stream matches the engine
        self.assertTrue(new_row[5], "corrected stream must record macd_down")
        # the old (buggy) stream missed it
        self.assertFalse(old_row[5], "old stream missed the event (documented bug)")
        self.assertFalse(old_row[4] and new_row[4],
                         "sanity: no macd_up expected here")

    def test_corrected_stream_equals_engine_on_every_tick(self):
        mismatches = compare_stream_with_engine(self.fixed, self.probe)
        self.assertEqual(mismatches, [])

    def test_only_the_trigger_tick_differs_old_vs_corrected(self):
        div = [i for i, (ro, rn) in enumerate(zip(self.old.stream, self.fixed.stream))
               if ro[2:7] != rn[2:7]]
        self.assertEqual(div, [32], "only the post-discard trigger tick differs")


@unittest.skipUnless(M9_FILE.exists(), "tick file for 2026-12-09 not present")
class TestM9RealDay(unittest.TestCase):
    """Full-day 2026-12-09 (movement M9 = 19:54 MSK): corrected stream must
    match the engine's own events; golden window events pinned."""

    @classmethod
    def setUpClass(cls):
        cls.ticks = load_ticks([M9_FILE])
        cls.cfg = load_config(CONFIG_PATH)
        kw = dict(warmup_bars=int(cls.cfg["warmup_bars"]),
                  commission_rate=float(cls.cfg["commission_sell"]),
                  slippage_rate=float(cls.cfg["slippage_sell"]),
                  session_end=cls.cfg["_session_end_time"])
        cls.old = RecorderEngine(**kw)
        cls.old.run(cls.ticks)
        cls.fixed = record_corrected_stream(cls.ticks, cls.cfg)
        probe_kw = dict(kw)
        probe_kw.pop("warmup_bars")
        cls.probe = EngineProbe(warmup_bars=0, **probe_kw)
        cls.probe.run(cls.ticks)

    def test_corrected_stream_matches_engine_events_full_day(self):
        mismatches = compare_stream_with_engine(self.fixed, self.probe)
        self.assertEqual(mismatches[:3], [],
                         f"stream/engine mismatches: {mismatches[:3]}")
        self.assertEqual(len(mismatches), 0)

    def test_old_stream_divergent_rows_are_exactly_the_nine_documented(self):
        div = [(i, ro[0]) for i, (ro, rn) in enumerate(zip(self.old.stream, self.fixed.stream))
               if ro[2:7] != rn[2:7]]
        self.assertEqual(len(div), 9,
                         f"expected 9 documented divergences, got {len(div)}: "
                         f"{[d[1].isoformat() for d in div]}")
        first_msk = div[0][1].astimezone(MSK).strftime("%H:%M:%S.%f")[:-3]
        self.assertEqual(first_msk, "10:12:00.106")
        self.assertEqual({i for i, _ in div},
                         {5375, 6770, 7116, 11495, 24533, 25735, 25841, 25916, 26310})

    def test_golden_events_in_m9_window(self):
        lo = datetime(2026, 12, 9, 19, 40, tzinfo=MSK)
        hi = datetime(2026, 12, 9, 20, 0, 0, tzinfo=MSK)
        got = []
        for row in self.fixed.stream:
            t = row[0].astimezone(MSK)
            if lo <= t <= hi:
                for name, cond in (("MST_UP", row[2]), ("MST_DOWN", row[3]),
                                   ("MACD_UP", row[4]), ("MACD_DOWN", row[5]),
                                   ("BST_UP", row[6])):
                    if cond:
                        got.append((name, t.strftime("%H:%M:%S.%f")[:-3], row[1]))
        self.assertEqual(got, [
            ("MACD_DOWN", "19:41:06.977", 217.7),
            ("BST_UP", "19:47:46.009", 217.4),
            ("MACD_UP", "19:54:48.546", 218.3),
            ("BST_UP", "19:54:48.546", 218.3),
        ])

    def test_no_mst_up_in_window_mst_already_up(self):
        """Answers the user's M9 question: no MST_UP fires at the movement
        start because MST flipped UP earlier the same day (19:29:08 MSK) and
        stayed up; the spike tick has eff mst baseline == 1 (up)."""
        lo = datetime(2026, 12, 9, 19, 40, tzinfo=MSK)
        hi = datetime(2026, 12, 9, 20, 0, 0, tzinfo=MSK)
        mst_up_in_window = [r for r in self.fixed.stream
                            if lo <= r[0].astimezone(MSK) <= hi and r[2]]
        self.assertEqual(mst_up_in_window, [])
        spike = datetime(2026, 12, 9, 16, 54, 48, 546560, tzinfo=timezone.utc)
        idx = next(i for i, r in enumerate(self.fixed.stream) if r[0] == spike)
        self.assertEqual(self.fixed.eff_pre[idx]["mst"], 1)
        last_up = max(r[0] for r in self.fixed.stream
                      if r[2] and r[0].astimezone(MSK) < lo)
        self.assertEqual(last_up.astimezone(MSK).strftime("%H:%M:%S.%f")[:-3],
                         "19:29:08.868")

    def test_non_flag_fields_identical_old_vs_corrected(self):
        """The fix touches only flag re-derivation; every other stream field
        (formula outputs, candles, warmup) must stay bit-identical."""
        for i, (ro, rn) in enumerate(zip(self.old.stream, self.fixed.stream)):
            self.assertEqual(ro[:2], rn[:2], f"row {i}: ts/price changed")
            self.assertEqual(ro[7:], rn[7:], f"row {i}: non-flag fields changed")
            self.assertIs(ro[11], rn[11])


if __name__ == "__main__":
    unittest.main(verbosity=2)

import unittest
from datetime import datetime, timedelta, timezone

from vkco_engine import IntrabarEngine


class FixedIndicator:
    def __init__(self, direction=1, line=95.0):
        self.direction = direction
        self.line = line

    def preview(self, high, low, close):
        return {"direction": self.direction, "line": self.line, "atr": 1.0,
                "upper": 110.0, "lower": 90.0, "tr": 1.0}


class FixedMacd:
    def __init__(self):
        self.signal_ema = 1.0
        self.ema_fast = 3.0
        self.ema_slow = 1.0

    def preview(self, close):
        return {"macd": 2.0, "signal": 1.0, "hist": 1.0}


class ConfirmationTests(unittest.TestCase):
    def make_pending_engine(self, seconds):
        engine = IntrabarEngine(warmup_bars=0, confirm_seconds=seconds)
        engine.mst = FixedIndicator(1, 90.0)
        engine.bst = FixedIndicator(1, 95.0)
        engine.macd = FixedMacd()
        engine.mst_event = 1
        engine.bst_event = 1
        engine.macd_event = (2.0, 1.0)
        engine.mst_ready = True
        engine.macd_ready = True
        engine.pending_entry = True
        engine.pending_signal_time = "2026-12-21T10:00:00+00:00"
        engine.pending_since = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
        return engine

    def test_entry_waits_for_configured_confirmation_seconds(self):
        engine = self.make_pending_engine(2)
        t0 = engine.pending_since
        engine._one_price(t0 + timedelta(seconds=1), 100.0)
        self.assertEqual(engine.trades, [])
        self.assertTrue(engine.pending_entry)

        engine._one_price(t0 + timedelta(seconds=2), 100.0)
        self.assertEqual(len(engine.trades), 1)
        self.assertEqual(engine.trades[0]["confirm_seconds"], 2)
        self.assertEqual(engine.trades[0]["entry_time"], (t0 + timedelta(seconds=2)).isoformat())

    def test_zero_seconds_still_waits_for_next_unique_tick(self):
        engine = self.make_pending_engine(0)
        t0 = engine.pending_since
        engine._one_price(t0, 100.0)
        self.assertEqual(engine.trades, [])
        self.assertTrue(engine.pending_entry)

        engine._one_price(t0 + timedelta(milliseconds=1), 100.0)
        self.assertEqual(len(engine.trades), 1)
        self.assertEqual(engine.trades[0]["entry_time"],
                         (t0 + timedelta(milliseconds=1)).isoformat())

    def test_pending_entry_is_cancelled_when_bst_turns_down(self):
        engine = self.make_pending_engine(2)
        engine.bst = FixedIndicator(-1, 105.0)
        t0 = engine.pending_since
        engine._one_price(t0 + timedelta(seconds=1), 100.0)
        self.assertEqual(engine.trades, [])
        self.assertFalse(engine.pending_entry)
        self.assertIn("PENDING_ENTRY_CANCELLED_CONFIRMATION",
                      [event["event"] for event in engine.events])


if __name__ == "__main__":
    unittest.main()

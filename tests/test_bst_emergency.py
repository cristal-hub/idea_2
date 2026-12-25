import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from vkco_emergency_bst import EmergencyBSTEngine

TS = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


def position():
    return dict(entry_price=100., entry_commission=.05, stop_price=95.,
                stop_type="INITIAL_BST_SL", be_active=False, ts_active=False,
                trail_peak_price=None)


class EmergencyTests(unittest.TestCase):
    def setUp(self):
        self.e = EmergencyBSTEngine()
        self.e.position = position()
        self.e.trades = [self.e.position.copy()]
        self.e.current = SimpleNamespace(high=101., low=98., close=99.)

    def tick(self, direction, price):
        with patch.object(self.e.bst, "preview", return_value={"direction": direction}):
            self.e._manage_position_tick(TS, price)

    def test_down_arms_then_next_tick_exits(self):
        self.tick(-1, 99.)
        self.assertIsNotNone(self.e.position)
        self.assertTrue(self.e.position["emergency_pending"])
        self.tick(1, 98.5)
        self.assertIsNone(self.e.position)
        self.assertEqual(self.e.trades[0]["exit_reason"], "EMERGENCY_BST_REVERSAL")
        self.assertAlmostEqual(self.e.trades[0]["exit_price"], 98.5 * .9998)

    def test_up_does_not_arm(self):
        self.tick(1, 99.)
        self.assertFalse(self.e.position.get("emergency_pending", False))

    def test_active_stop_has_priority(self):
        self.tick(-1, 99.)
        self.tick(-1, 94.)
        self.assertEqual(self.e.trades[0]["exit_reason"], "INITIAL_BST_SL")

    def test_no_same_tick_exit(self):
        self.tick(-1, 99.)
        self.assertNotIn("exit_reason", self.e.trades[0])

    def test_baseline_default_unchanged(self):
        from vkco_engine import IntrabarEngine
        self.assertFalse(hasattr(IntrabarEngine(), "emergency_pending"))
        self.assertEqual(self.e.bst.factor, 3.)

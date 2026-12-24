import unittest

from vkco_engine import IntrabarEngine


class BstFactorConfigurationTests(unittest.TestCase):
    def test_default_bst_remains_10_3(self):
        engine = IntrabarEngine()
        self.assertEqual(engine.bst.period, 10)
        self.assertEqual(engine.bst.factor, 3.0)

    def test_bst_10_2_configuration(self):
        engine = IntrabarEngine(bst_factor=2.0)
        self.assertEqual(engine.bst.period, 10)
        self.assertEqual(engine.bst.factor, 2.0)

    def test_bst_10_1_configuration(self):
        engine = IntrabarEngine(bst_factor=1.0)
        self.assertEqual(engine.bst.period, 10)
        self.assertEqual(engine.bst.factor, 1.0)

    def test_other_indicator_and_execution_defaults_are_unchanged(self):
        engine = IntrabarEngine(bst_factor=2.0)
        self.assertEqual(engine.mst.period, 20)
        self.assertEqual(engine.mst.factor, 4.0)
        self.assertEqual((engine.macd.fast, engine.macd.slow, engine.macd.signal_period), (12, 26, 9))
        self.assertEqual(engine.be_activation_pct, 0.0030)
        self.assertEqual(engine.be_stop_level_pct, 0.0014)
        self.assertEqual(engine.trail_activation_pct, 0.0040)
        self.assertEqual(engine.trail_step_pct, 0.0050)
        self.assertEqual(engine.trail_offset_pct, 0.0040)
        self.assertEqual(engine.commission_rate, 0.0005)
        self.assertEqual(engine.slippage_rate, 0.0002)


if __name__ == "__main__":
    unittest.main()

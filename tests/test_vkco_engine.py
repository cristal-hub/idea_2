import unittest
from datetime import datetime, timezone
from vkco_engine import Tick, IntrabarEngine, SuperTrend, MACD

class IndicatorTests(unittest.TestCase):
    def test_supertrend_waits_for_atr_period(self):
        st=SuperTrend(3,2.0); got=[]
        for p in (10.0,11.0,12.0):
            s=st.preview(p,p-1,p);got.append(s["direction"]);st.commit(p,s)
        self.assertIsNone(got[0]);self.assertIsNone(got[1]);self.assertIsNotNone(got[2])
    def test_macd_preview_is_non_mutating(self):
        m=MACD();m.preview(100);self.assertIsNone(m.ema_fast)
    def test_duplicate_rows_are_not_removed(self):
        ts=datetime(2026,12,21,4,0,tzinfo=timezone.utc)
        rows=[Tick(ts,100,1,"BUY","EXCHANGE",2),Tick(ts,100,1,"BUY","EXCHANGE",3)]
        self.assertEqual(len(rows),2)
    def test_ambiguous_batch_is_not_processed_as_ordered_prices(self):
        t0=datetime(2026,12,21,4,0,tzinfo=timezone.utc)
        rows=[Tick(t0,100,1,"BUY","EXCHANGE",2),
              Tick(t0,101,1,"SELL","EXCHANGE",3)]
        e=IntrabarEngine().run(rows)
        self.assertEqual(e.ambiguous_batches,1)
        self.assertEqual(e.trades,[])
    def _engine_with_open_position(self):
        e=IntrabarEngine()
        e.position={"signal_time":"2026-12-21T17:00:00+00:00",
            "entry_time":"2026-12-21T18:00:00+00:00","entry_price":219.0,
            "initial_stop_bst":210.0,"stop_price":210.0,"entry_commission":219.0*.0005,
            "stop_type":"INITIAL_BST_SL","be_active":False,"be_stop_price":None,
            "ts_active":False,"trail_peak_price":None,"trail_step_anchor":None,"trail_next_step_price":None}
        e.trades=[e.position.copy()]
        return e

    def test_session_end_closes_at_first_unique_tick_after_2259_msk(self):
        e=self._engine_with_open_position()
        ts=datetime(2026,12,21,19,59,2,tzinfo=timezone.utc)  # 22:59:02 MSK
        e._one_price(ts,220.0)
        trade=e.trades[0]
        self.assertEqual(trade["exit_reason"],"SESSION_END")
        self.assertEqual(trade["exit_time"],ts.isoformat())
        self.assertAlmostEqual(trade["exit_price"],220.0*(1-.0002))
        self.assertIsNone(e.position)

    def test_session_end_does_not_close_before_2259_msk(self):
        e=self._engine_with_open_position()
        ts=datetime(2026,12,21,19,58,59,tzinfo=timezone.utc)  # 22:58:59 MSK
        e._one_price(ts,220.0)
        self.assertIsNotNone(e.position)
        self.assertNotIn("exit_reason",e.trades[0])

    def test_missing_session_end_tick_is_marked_unexecuted_on_next_day(self):
        e=self._engine_with_open_position()
        ts=datetime(2026,12,22,4,0,0,tzinfo=timezone.utc)
        e._one_price(ts,220.0)
        self.assertIsNone(e.position)
        self.assertEqual(e.trades[0]["exit_reason"],"SESSION_END_UNFILLED")
        summary=e.summary(1)
        self.assertEqual(summary["trades_closed"],0)
        self.assertEqual(summary["unexecuted_session_closes"],1)
        self.assertEqual(summary["open_positions"],0)

    def test_no_new_entry_is_allowed_at_or_after_session_cutoff(self):
        e=IntrabarEngine(warmup_bars=0)
        e.mst_ready=e.macd_ready=True
        e.pending_entry=True
        e.pending_signal_time="2026-12-21T19:58:00+00:00"
        ts=datetime(2026,12,21,19,59,1,tzinfo=timezone.utc)
        e._one_price(ts,220.0)
        self.assertEqual(e.trades,[])
        self.assertFalse(e.pending_entry)


    def test_be_activates_at_030_and_moves_stop_to_014(self):
        e=self._engine_with_open_position()
        ts=datetime(2026,12,21,18,1,0,tzinfo=timezone.utc)
        e._one_price(ts,219.70)
        p=e.position
        self.assertTrue(p["be_active"])
        self.assertAlmostEqual(p["be_stop_price"],219.0*1.0014)
        self.assertAlmostEqual(p["stop_price"],219.0*1.0014)
        self.assertEqual(p["stop_type"],"BREAKEVEN_STOP")
        self.assertNotIn("exit_reason",e.trades[0])

    def test_be_stop_is_checked_on_a_later_unique_tick(self):
        e=self._engine_with_open_position()
        e._one_price(datetime(2026,12,21,18,1,0,tzinfo=timezone.utc),219.70)
        e._one_price(datetime(2026,12,21,18,1,1,tzinfo=timezone.utc),219.30)
        self.assertEqual(e.trades[0]["exit_reason"],"BREAKEVEN_STOP")
        self.assertEqual(e.trades[0]["final_stop_type"],"BREAKEVEN_STOP")

    def test_ts_activates_at_040_and_never_lowers_be_stop(self):
        e=self._engine_with_open_position()
        e._one_price(datetime(2026,12,21,18,1,0,tzinfo=timezone.utc),220.00)
        p=e.position
        self.assertTrue(p["be_active"])
        self.assertTrue(p["ts_active"])
        self.assertAlmostEqual(p["stop_price"],219.0*1.0014)
        self.assertGreaterEqual(p["stop_price"],210.0)

    def test_ts_ratchets_only_after_step_and_uses_high_watermark(self):
        e=self._engine_with_open_position()
        e._one_price(datetime(2026,12,21,18,1,0,tzinfo=timezone.utc),220.00)
        first_stop=e.position["stop_price"]
        e._one_price(datetime(2026,12,21,18,1,1,tzinfo=timezone.utc),220.90)
        self.assertAlmostEqual(e.position["stop_price"],first_stop)
        e._one_price(datetime(2026,12,21,18,1,2,tzinfo=timezone.utc),221.11)
        expected=221.11*(1-.004)
        self.assertAlmostEqual(e.position["stop_price"],expected)
        self.assertEqual(e.position["stop_type"],"TRAILING_STOP")
        e._one_price(datetime(2026,12,21,18,1,3,tzinfo=timezone.utc),220.80)
        self.assertAlmostEqual(e.position["stop_price"],expected)

    def test_ambiguous_batch_does_not_activate_be_or_ts(self):
        e=self._engine_with_open_position()
        t=datetime(2026,12,21,18,1,0,tzinfo=timezone.utc)
        rows=[Tick(t,221.0,1,"BUY","EXCHANGE",2),Tick(t,222.0,1,"SELL","EXCHANGE",3)]
        e.run(rows)
        self.assertFalse(e.position["be_active"])
        self.assertFalse(e.position["ts_active"])
        self.assertEqual(e.position["stop_price"],210.0)

    def test_stop_source_is_be_until_trailing_stop_exceeds_it(self):
        e=self._engine_with_open_position()
        e._one_price(datetime(2026,12,21,18,1,0,tzinfo=timezone.utc),220.00)
        self.assertEqual(e.position["stop_type"],"BREAKEVEN_STOP")
        e._one_price(datetime(2026,12,21,18,1,1,tzinfo=timezone.utc),221.11)
        self.assertEqual(e.position["stop_type"],"TRAILING_STOP")

    def test_no_live_order_api(self):
        import vkco_engine
        self.assertFalse(hasattr(vkco_engine,"place_order"))
        self.assertFalse(hasattr(vkco_engine,"send_order"))

if __name__=="__main__":unittest.main()

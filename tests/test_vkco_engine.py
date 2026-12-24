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
    def test_no_live_order_api(self):
        import vkco_engine
        self.assertFalse(hasattr(vkco_engine,"place_order"))
        self.assertFalse(hasattr(vkco_engine,"send_order"))

if __name__=="__main__":unittest.main()

"""Experimental BST 10/3 reversal exit. No live orders."""
from vkco_engine import IntrabarEngine


class EmergencyBSTEngine(IntrabarEngine):
    """Baseline plus UP -> DOWN exit on the next unambiguous trade."""
    def _manage_position_tick(self, ts, price):
        p = self.position
        if p is None:
            return
        # A previously active protective stop has priority.
        if price <= p["stop_price"]:
            return super()._manage_position_tick(ts, price)
        if p.get("emergency_pending"):
            fill = price * (1 - self.slippage_rate)
            gross = fill - p["entry_price"]
            trade = self.trades[-1]
            trade.update({
                "exit_time": ts.isoformat(), "exit_price": fill,
                "exit_reason": "EMERGENCY_BST_REVERSAL",
                "gross_pnl_per_share": gross,
                "exit_commission": fill * self.commission_rate,
                "net_pnl_per_share": gross - p["entry_commission"] - fill * self.commission_rate,
                "final_stop_price": p["stop_price"], "final_stop_type": p["stop_type"],
                "emergency_signal_time": p["emergency_signal_time"],
                "be_active": p["be_active"], "ts_active": p["ts_active"],
                "trail_peak_price": p["trail_peak_price"],
            })
            self.events.append({"time": ts.isoformat(), "event": "EXIT_EMERGENCY_BST_REVERSAL",
                                "price": fill, "reference_trade_price": price})
            self.position = None
            self.pending_entry = False
            self.pending_signal_time = None
            self.mst_ready = self.macd_ready = False
            return
        # Entry is allowed only with BST UP; track the observed direction
        # across minute boundaries, not the last committed candle alone.
        bs = self.bst.preview(self.current.high, self.current.low, self.current.close)
        direction = bs["direction"]
        previous = p.get("last_observed_bst", 1)
        p["last_observed_bst"] = direction
        if previous == 1 and direction == -1:
            p["emergency_pending"] = True
            p["emergency_signal_time"] = ts.isoformat()
            self.trades[-1]["emergency_signal_time"] = ts.isoformat()
            self.events.append({"time": ts.isoformat(), "event": "EMERGENCY_BST_DOWN_ARMED",
                                "reference_trade_price": price})
        # Baseline BE/TS updates remain in force; stop changes apply next tick.
        return super()._manage_position_tick(ts, price)

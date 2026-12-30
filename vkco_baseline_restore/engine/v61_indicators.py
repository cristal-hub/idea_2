"""V6.2.2 — verbatim copy of the V6.1 indicator math (SuperTrend, MACD, EMA).

Source: vkco_robust_research_v6_1/engine/v61_engine.py lines 68-153,
commit 333db42 (classes extracted byte-for-byte; provenance documented in
AUDIT_V6_2_2.md).  Reason: the delivered V6.2.1 layout
(vkco_robust_research_v6_2_1_delivery/...) does NOT contain
vkco_robust_research_v6_1/engine, so `sim.py` could not import
SuperTrend/MACD/EMA there (defect #1 of V6.2.2 audit).  V6.2.2 must be
self-contained at any nesting depth.  NO logic changed.

`sim.py` prefers the ORIGINAL v61_engine module when it is importable
(repo-root layouts) and falls back to this copy otherwise; both are
numerically identical (certified by tests/test_v622.py::test_indicator_fallback_parity).
"""
from __future__ import annotations

from typing import Optional

class SuperTrend:
    def __init__(self, period: int, factor: float):
        self.period, self.factor = period, factor
        self.prev_close = self.atr = None
        self.final_upper = self.final_lower = None
        self.tr_values: list = []
        self.direction: Optional[int] = None

    def _tr(self, high, low):
        if self.prev_close is None:
            return high - low
        return max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))

    def preview(self, high, low, close):
        tr = self._tr(high, low)
        if self.atr is None:
            trs = self.tr_values + [tr]
            atr = sum(trs) / len(trs)
            ready = len(trs) >= self.period
        else:
            atr = (self.atr * (self.period - 1) + tr) / self.period
            ready = True
        mid = (high + low) / 2.0
        bu, bl = mid + self.factor * atr, mid - self.factor * atr
        fu = bu if (self.final_upper is None or bu < self.final_upper or
                    (self.prev_close is not None and self.prev_close > self.final_upper)) else self.final_upper
        fl = bl if (self.final_lower is None or bl > self.final_lower or
                    (self.prev_close is not None and self.prev_close < self.final_lower)) else self.final_lower
        if not ready:
            direction = None
        elif self.direction is None:
            direction = 1 if close >= mid else -1
        elif self.direction == 1:
            direction = -1 if close < fl else 1
        else:
            direction = 1 if close > fu else -1
        line = fl if direction == 1 else (fu if direction == -1 else None)
        return {"atr": atr, "upper": fu, "lower": fl, "direction": direction,
                "line": line, "tr": tr, "ready": ready}

    def commit(self, close, state):
        if self.atr is None:
            self.tr_values.append(state["tr"])
            if len(self.tr_values) >= self.period:
                self.atr = sum(self.tr_values[-self.period:]) / self.period
        else:
            self.atr = state["atr"]
        self.prev_close = close
        self.final_upper, self.final_lower = state["upper"], state["lower"]
        self.direction = state["direction"]


class MACD:
    def __init__(self, fast=12, slow=26, signal=9):
        self.fast, self.slow, self.sp = fast, slow, signal
        self.ema_fast = self.ema_slow = self.signal_ema = None

    @staticmethod
    def _ema(prev, value, period):
        a = 2.0 / (period + 1)
        return value if prev is None else prev + a * (value - prev)

    def preview(self, close):
        ef = self._ema(self.ema_fast, close, self.fast)
        es = self._ema(self.ema_slow, close, self.slow)
        line = ef - es
        sig = self._ema(self.signal_ema, line, self.sp)
        return {"macd": line, "signal": sig, "hist": line - sig}

    def commit(self, close):
        self.ema_fast = self._ema(self.ema_fast, close, self.fast)
        self.ema_slow = self._ema(self.ema_slow, close, self.slow)
        self.signal_ema = self._ema(self.signal_ema, self.ema_fast - self.ema_slow, self.sp)


class EMA:
    def __init__(self, period: int):
        self.period = period
        self.value = None

    def update(self, close):
        self.value = close if self.value is None else \
            self.value + (2.0 / (self.period + 1)) * (close - self.value)
        return self.value


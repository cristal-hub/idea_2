"""V6.1 indicator math — verbatim port (SuperTrend, MACD, EMA).

Source of truth: vkco_robust_research_v6_2_2/engine/v61_indicators.py
(commit-frozen copy of v61_engine.py lines 68-153).  Ported here WITHOUT
any numeric change: on M1 the previous research used these classes on 1m
bars; on higher timeframes the SAME periods are applied to TF bars
(period counted in TF bars — horizon changes, parameters do not; ТЗ §6).

Extra research indicators (causal, vectorized) live at the bottom.
"""
from __future__ import annotations

from typing import Optional

import numpy as np


class SuperTrend:
    """Verbatim V6.1 SuperTrend (final bands + direction, ATR = Wilder-style
    recursive average of TR over `period` bars)."""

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


# =====================================================================
# Extra causal indicators for research hypotheses (vectorized, no lookahead:
# row i uses rows <= i only).
# =====================================================================

def ema_series(x: np.ndarray, period: int) -> np.ndarray:
    a = 2.0 / (period + 1)
    out = np.empty_like(x, dtype=float)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = out[i - 1] + a * (x[i] - out[i - 1])
    return out


def rsi_series(close: np.ndarray, period: int = 14) -> np.ndarray:
    """Wilder RSI, causal; NaN until `period` deltas exist."""
    d = np.diff(close, prepend=close[0])
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    au = np.empty(len(close)); ad = np.empty(len(close))
    au[0] = up[0]; ad[0] = dn[0]
    for i in range(1, len(close)):
        au[i] = (au[i - 1] * (period - 1) + up[i]) / period
        ad[i] = (ad[i - 1] * (period - 1) + dn[i]) / period
    rs = np.divide(au, ad, out=np.full(len(close), np.nan), where=ad != 0)
    out = 100 - 100 / (1 + rs)
    out[:period + 1] = np.nan
    return out


def atr_series(high: np.ndarray, low: np.ndarray, close: np.ndarray,
               period: int = 10) -> np.ndarray:
    """Wilder ATR over bars; TR_0 = high-low (V6.1 parity)."""
    n = len(close)
    tr = np.empty(n)
    tr[0] = high[0] - low[0]
    for i in range(1, n):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]),
                    abs(low[i] - close[i - 1]))
    out = np.empty(n)
    csum = np.cumsum(tr)
    for i in range(n):
        if i + 1 < period:
            out[i] = csum[i] / (i + 1)
        elif i + 1 == period:
            out[i] = csum[i] / period
        else:
            out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def bollinger(close: np.ndarray, period: int = 20, ndev: float = 2.0):
    mid = np.convolve(close, np.ones(period) / period, mode="valid")
    # causal rolling std over the last `period` closes (ddof=0)
    c = np.cumsum(np.insert(close, 0, 0.0))
    c2 = np.cumsum(np.insert(close ** 2, 0, 0.0))
    n = len(close)
    std = np.empty(n)
    for i in range(period - 1, n):
        s = c[i + 1] - c[i + 1 - period]
        s2 = c2[i + 1] - c2[i + 1 - period]
        std[i] = np.sqrt(max((s2 - s * s / period) / period, 0.0))
    mid_full = np.full(n, np.nan); mid_full[period - 1:] = mid
    return mid_full, mid_full - ndev * std, mid_full + ndev * std

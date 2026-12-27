"""V5 research engine: intrabar tick replay with terminal-style bar building.

Design decisions (documented, each verified by tests):
1. Ticks: rows with TRADE_SOURCE == EXCHANGE only (matches V3 load_ticks).
2. Bar building: one minute bar per calendar minute. All ticks of the minute
   update OHLC; the LAST tick price in the tape order is the provisional close.
   Unlike V3 we do NOT discard minutes that contain same-timestamp multi-price
   batches ("ambiguous batches"): the terminal shows one candle per minute
   built from all trades, so dropping them diverges from the terminal.
3. Indicators: SuperTrend (Wilder ATR via RMA) 20/4 and 10/3, MACD 12/26/9,
   evaluated intrabar on the provisional bar (high/low/close as known so far).
   Preview is side-effect free; state advances only on bar commit.
4. No look-ahead: at tick t only ticks <= t have influenced OHLC/indicators.
5. Execution: entry/exit fills on the tick itself with slippage; stop tested
   against the stop that was active BEFORE the current tick's stop updates.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Optional

MSK = timezone(timedelta(hours=3))


# ---------------------------------------------------------------- data loading

@dataclass
class Tick:
    ts: datetime          # tz-aware UTC
    price: float
    quantity: int
    direction: str
    row_number: int

    @property
    def msk(self) -> datetime:
        return self.ts.astimezone(MSK)


def load_ticks(paths) -> list:
    """Load EXCHANGE ticks; stable sort by ts (ties keep file order).

    Duplicate rows are preserved deliberately: without proof they are
    technical duplicates, removal would alter volume/vwap style stats.
    """
    rows = []
    for path in paths:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for n, r in enumerate(csv.DictReader(f), 2):
                if r.get("TRADE_SOURCE") != "EXCHANGE":
                    continue
                ts = datetime.fromisoformat(r["TRADE_TS"].replace("Z", "+00:00"))
                rows.append(Tick(ts, float(r["PRICE"]), int(r["QUANTITY"]),
                                 r["DIRECTION"], n))
    rows.sort(key=lambda x: x.ts)  # stable
    return rows


# ---------------------------------------------------------------- indicators

class SuperTrend:
    """Classic SuperTrend with Wilder ATR (RMA), intrabar preview.

    - ATR: RMA(period) of TR; seeded with SMA of first `period` TRs.
    - bands: mid +/- factor*ATR; final bands carried per standard rules
      (upper band only falls, lower band only rises; reset when price
      crosses the opposite band).
    - direction on the *provisional* bar is evaluated with the same
      final-band state left by the last COMMITTED bar (no double update).
    """

    def __init__(self, period: int, factor: float):
        self.period = period
        self.factor = factor
        self.prev_close: Optional[float] = None
        self.atr: Optional[float] = None
        self.tr_values: list = []
        self.final_upper: Optional[float] = None
        self.final_lower: Optional[float] = None
        self.direction: Optional[int] = None  # 1 up, -1 down, None warmup

    def _tr(self, high, low, close):
        if self.prev_close is None:
            return high - low
        return max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))

    def preview(self, high, low, close):
        """Stateless preview on the provisional bar."""
        tr = self._tr(high, low, close)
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
        return {"atr": atr, "upper": fu, "lower": fl,
                "direction": direction, "line": line, "tr": tr, "ready": ready}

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
        self.fast, self.slow, self.signal_period = fast, slow, signal
        self.ema_fast = self.ema_slow = self.signal_ema = None

    @staticmethod
    def _ema(prev, value, period):
        a = 2.0 / (period + 1)
        return value if prev is None else prev + a * (value - prev)

    def preview(self, close):
        ef = self._ema(self.ema_fast, close, self.fast)
        es = self._ema(self.ema_slow, close, self.slow)
        line = ef - es
        sig = self._ema(self.signal_ema, line, self.signal_period)
        return {"macd": line, "signal": sig, "hist": line - sig}

    def commit(self, close):
        self.ema_fast = self._ema(self.ema_fast, close, self.fast)
        self.ema_slow = self._ema(self.ema_slow, close, self.slow)
        self.signal_ema = self._ema(self.signal_ema, self.ema_fast - self.ema_slow,
                                   self.signal_period)


# ---------------------------------------------------------------- bars

@dataclass
class Bar:
    minute: datetime                 # naive MSK minute
    open: float
    high: float
    low: float
    close: float
    last_tick: Tick = field(repr=False, default=None)

    @property
    def mid_hl(self):
        return (self.high + self.low) / 2.0

    @property
    def mid_body(self):
        return (self.open + self.close) / 2.0


class BarBuilder:
    """Builds 1-minute bars from the full tick stream (terminal semantics)."""

    def __init__(self):
        self.current: Optional[Bar] = None
        self.bars: list = []

    def add_tick(self, t: Tick):
        m = t.msk.replace(second=0, microsecond=0, tzinfo=None)
        if self.current is None or m != self.current.minute:
            if self.current is not None:
                self.bars.append(self.current)
            self.current = Bar(m, t.price, t.price, t.price, t.price, t)
        else:
            b = self.current
            b.high = max(b.high, t.price)
            b.low = min(b.low, t.price)
            b.close = t.price
            b.last_tick = t
        return self.current

    def finalize(self):
        if self.current is not None:
            self.bars.append(self.current)
            self.current = None


# ---------------------------------------------------------------- replay core

class ReplayEngine:
    """Intrabar replay: indicators previewed on every unique-price tick batch.

    - One event per unique timestamp batch (all prices of the batch merged
      into the provisional bar BEFORE the batch is processed as a decision
      point, matching how a terminal paints a candle from all prints).
    - To stay causal with intrabatch ordering we treat the batch as a unit:
      OHLC of the batch is applied, then the decision runs at the batch's
      last price. This is the same convention the V3 "one price" path uses
      for unambiguous batches; for multi-price batches we take the tape's
      last price of the batch as decision price (documented assumption).
    - Indicator previews use the provisional bar INCLUDING the batch.
    """

    def __init__(self):
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        self.builder = BarBuilder()
        self.bar_count = 0
        # snapshot of committed indicator state for flip detection
        self._last_committed_mst_dir = None
        self._last_committed_bst_dir = None
        self.events = []  # diagnostic stream (optional use)
        self.enable_events = False

    # -- bar / indicator plumbing ------------------------------------

    def _commit_bar(self):
        b = self.builder.current
        if b is None:
            return
        ms = self.mst.preview(b.high, b.low, b.close)
        bs = self.bst.preview(b.high, b.low, b.close)
        self.macd.preview(b.close)
        self.mst.commit(b.close, ms)
        self.bst.commit(b.close, bs)
        self.macd.commit(b.close)
        self.bar_count += 1
        self._last_committed_mst_dir = ms["direction"]
        self._last_committed_bst_dir = bs["direction"]

    def state_at_tick(self):
        """Current provisional bar state for decisions."""
        b = self.builder.current
        ms = self.mst.preview(b.high, b.low, b.close)
        bs = self.bst.preview(b.high, b.low, b.close)
        mc = self.macd.preview(b.close)
        return b, ms, bs, mc

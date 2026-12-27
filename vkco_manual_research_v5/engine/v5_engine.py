"""V5 intraday research engine with terminal-parity semantics.

Key differences from V3 (each documented and tested):
- Indicators carry state across days: warmed with prior days' 1-minute candles
  (as a terminal does), NOT reset daily. Warmup uses real candle history.
- Bars built from the full trade tape; multi-price same-timestamp batches are
  NOT dropped. Decision price of a batch = last tape price in the batch.
- Indicator preview on the provisional bar; commit on minute close.
- Entry logic (recovered manual logic): state permissions MST UP + MACD above
  signal (not fresh cross), trigger = BST flips UP intrabar, plus optional
  price > mid of current BST-flip candle (variants A-F).
- Execution: fill on the decision price of the trigger batch with slippage;
  initial SL = BST line at trigger; position management identical to V3
  (BE/TS ratchet) with session end close 22:59 MSK.

No look-ahead: all decisions use only ticks processed so far.
"""
from __future__ import annotations

import csv
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, Bar, BarBuilder, MACD, SuperTrend, Tick, load_ticks  # noqa: E402


def load_candle_rows(day: str):
    path = ROOT / "data" / "candles" / f"VKCO_1m_{day}.csv"
    if not path.exists():
        return None
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append({"begin": r["begin"],
                         "open": float(r["open"]), "high": float(r["high"]),
                         "low": float(r["low"]), "close": float(r["close"]),
                         "volume": float(r["volume"])})
    return rows


def warm_with_candles(days, mst, bst, macd, max_bars=None):
    """Feed prior days' minute candles to indicators (multi-day terminal state)."""
    fed = 0
    for d in days:
        rows = load_candle_rows(d)
        if rows is None:
            continue
        for r in rows:
            ms = mst.preview(r["high"], r["low"], r["close"])
            bs = bst.preview(r["high"], r["low"], r["close"])
            macd.preview(r["close"])
            mst.commit(r["close"], ms)
            bst.commit(r["close"], bs)
            macd.commit(r["close"])
            fed += 1
            if max_bars and fed >= max_bars:
                return fed
    return fed


@dataclass
class Position:
    trade_id: str
    entry_time: str
    entry_price: float
    initial_stop: float
    stop_price: float
    stop_type: str
    entry_commission: float
    be_active: bool = False
    be_stop_price: Optional[float] = None
    ts_active: bool = False
    trail_peak: Optional[float] = None
    step_anchor: Optional[float] = None
    next_step: Optional[float] = None
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    mfe_pct: float = 0.0
    mae_pct: float = 0.0
    extra: dict = field(default_factory=dict)


class V5Engine:
    """One trading day replay with terminal-parity indicators and entry logic."""

    def __init__(self, params: dict, warmup_days: list):
        self.p = params
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        warm_with_candles(warmup_days, self.mst, self.bst, self.macd)
        self.bb = BarBuilder()
        self.position: Optional[Position] = None
        self.trades: list = []
        self.events: list = []
        self.warmed_bars = self.mst.tr_values and (self.mst.atr is not None)
        self.session_end = dtime(22, 59)
        # trigger-candle memory for variants C/D
        self.flip_candle_minute: Optional[datetime] = None
        self.flip_candle_mid: Optional[float] = None
        self.flip_candle_low: Optional[float] = None
        # permission states
        self.mst_up_state = self.mst.direction == 1
        self.macd_bull_state = None  # unknown until signal ema exists
        self.pending_wait = False  # variant B: BST up, waiting for mid cross
        self.pending_since = None
        self.trade_seq = 0
        self.last_decision_ts = None
        self._last_committed_bst = self.bst.direction  # committed BST dir (flip baseline)

    # ------------------------------------------------------------ helpers
    def _emit(self, ts, event, **kw):
        rec = {"time": ts.isoformat(), "event": event}
        rec.update(kw)
        self.events.append(rec)

    def _close_trade(self, ts, price, reason):
        pos = self.position
        exit_fill = price * (1 - self.p["slippage_rate"])
        gross = exit_fill - pos.entry_price
        net = gross - pos.entry_commission - exit_fill * self.p["commission_rate"]
        pos.exit_time = ts.isoformat()
        pos.exit_price = exit_fill
        pos.exit_reason = reason
        pos.extra.update({"gross": gross, "net": net,
                          "final_stop": pos.stop_price})
        self.trades.append(pos)
        self._emit(ts, "EXIT", reason=reason, price=exit_fill, net=round(net, 4))

    def _try_entry(self, ts, price, bst_line, context):
        """Execute entry at current decision price."""
        self.trade_seq += 1
        fill = price * (1 + self.p["slippage_rate"])
        stop = bst_line
        pos = Position(
            trade_id=f"{ts.astimezone(MSK).date().isoformat()}-{self.trade_seq:04d}",
            entry_time=ts.isoformat(), entry_price=fill,
            initial_stop=stop, stop_price=stop,
            stop_type="INITIAL_BST_SL",
            entry_commission=fill * self.p["commission_rate"],
        )
        self.position = pos
        extra = {k: v for k, v in context.items()
                 if isinstance(v, (int, float, str)) and k not in ("price",)}
        self._emit(ts, "ENTRY", price=fill, stop=stop, **extra)

    # ------------------------------------------------------------ main loop
    def run_day(self, ticks):
        p = self.p
        i, n = 0, len(ticks)
        while i < n:
            j = i + 1
            while j < n and ticks[j].ts == ticks[i].ts:
                j += 1
            batch = ticks[i:j]
            for t in batch:
                self.bb.add_tick(t)
            bar = self.bb.current
            last = batch[-1]
            ts, price = last.ts, last.price

            # ---- session-end close check (before bar mgmt, V3 semantics)
            loc = ts.astimezone(MSK)
            if self.position is not None and loc.time().replace(tzinfo=None) >= self.session_end:
                self._close_trade(ts, price, "SESSION_END")
                self.position = None

            ms = self.mst.preview(bar.high, bar.low, bar.close)
            bs = self.bst.preview(bar.high, bar.low, bar.close)
            mc = self.macd.preview(bar.close)
            mst_dir, bst_dir = ms["direction"], bs["direction"]
            macd_bull = (mc["macd"] > mc["signal"]) if self.macd.signal_ema is not None else None

            prev_mst_up = self.mst_up_state
            prev_bst_dir = self._last_committed_bst
            # permission state update (intrabar)
            if mst_dir is not None:
                self.mst_up_state = mst_dir == 1
            if macd_bull is not None:
                self.macd_bull_state = macd_bull

            warmed = self.mst.atr is not None and self.macd.signal_ema is not None
            in_session = loc.time().replace(tzinfo=None) < self.session_end

            # ---- entry evaluation (only when flat)
            if self.position is None and warmed and in_session:
                bst_flip_up = prev_bst_dir is not None and prev_bst_dir == -1 and bst_dir == 1
                mid_now = (bar.high + bar.low) / 2.0
                above_mid_now = price > mid_now
                # remember flip candle (the candle where BST flipped up)
                if bst_flip_up:
                    self.flip_candle_minute = bar.minute
                    self.flip_candle_mid = mid_now
                    self._emit(ts, "BST_FLIP_UP", line=bs["line"], mid=mid_now, price=price)
                ctx = {"mst_dir": mst_dir, "bst_dir": bst_dir,
                       "macd_bull": bool(macd_bull) if macd_bull is not None else "",
                       "mid": mid_now, "price": price}

                variant = p.get("variant", "A")
                trig = False
                if self.mst_up_state and self.macd_bull_state:
                    if variant in ("A", "B"):
                        # trigger: BST flips up AND price above current provisional mid
                        trig = bst_flip_up and above_mid_now
                        if variant == "B" and not trig and bst_dir == 1:
                            # already flipped earlier, waiting for mid cross
                            if self.flip_candle_minute == bar.minute and price > (bar.high + bar.low) / 2:
                                trig = True
                    elif variant == "C":
                        # fixed flip candle mid (values as known at decision time)
                        if bst_flip_up and above_mid_now:
                            trig = True
                    elif variant == "D":
                        # return above mid after dipping below
                        if bst_flip_up:
                            trig = above_mid_now  # immediate if above
                        elif bst_dir == 1 and self.flip_candle_minute is not None:
                            trig = above_mid_now
                    elif variant == "E":
                        margin = p.get("mid_margin_steps", 0) * 0.05
                        trig = bst_flip_up and price > mid_now + margin
                        if not trig and bst_dir == 1 and p.get("allow_later", False):
                            trig = price > mid_now + margin
                    elif variant == "F":
                        # no new BST flip needed: all three aligned + price above mid
                        trig = bst_dir == 1 and above_mid_now and (prev_mst_up or self.mst_up_state) and self.macd_bull_state
                if trig:
                    if bs["line"] is not None and bs["line"] < price * (1 + p["slippage_rate"]):
                        self._try_entry(ts, price, bs["line"], ctx)
                    else:
                        self._emit(ts, "ENTRY_REJECTED_INVALID_BST_STOP", bst_line=bs["line"], price=price)

            # ---- position management
            if self.position is not None:
                self._manage(ts, price)

            # ---- commit bar if next batch starts a new minute
            if j < n:
                nxt_min = ticks[j].msk.replace(second=0, microsecond=0, tzinfo=None)
                if nxt_min != bar.minute:
                    ms2 = self.mst.preview(bar.high, bar.low, bar.close)
                    bs2 = self.bst.preview(bar.high, bar.low, bar.close)
                    self.mst.commit(bar.close, ms2)
                    self.bst.commit(bar.close, bs2)
                    self.macd.commit(bar.close)
                    self._last_committed_bst = bs2["direction"]
                else:
                    self._last_committed_bst = bst_dir if hasattr(self, "_last_committed_bst") else None
                    self._last_committed_bst = bst_dir
            else:
                ms2 = self.mst.preview(bar.high, bar.low, bar.close)
                bs2 = self.bst.preview(bar.high, bar.low, bar.close)
                self.mst.commit(bar.close, ms2)
                self.bst.commit(bar.close, bs2)
                self.macd.commit(bar.close)
            self._last_committed_bst = bs["direction"]
            i = j

        # end-of-day: close any open position at last price (data end)
        if self.position is not None:
            last = ticks[-1]
            self._close_trade(last.ts, last.price, "SESSION_END")
            self.position = None
        return self

    def _manage(self, ts, price):
        p = self.p
        pos = self.position
        if pos is None:
            return
        # stop test against the ACTIVE stop (before this tick's updates)
        if price <= pos.stop_price:
            self._close_trade(ts, price, pos.stop_type)
            self.position = None
            return
        # MFE/MAE tracking (percent vs entry)
        up = (price - pos.entry_price) / pos.entry_price
        pos.mfe_pct = max(pos.mfe_pct, up)
        pos.mae_pct = min(pos.mae_pct, up)
        # BE ratchet
        if not pos.be_active and price >= pos.entry_price * (1 + p["be_activation_pct"]):
            be_stop = pos.entry_price * (1 + p["be_stop_level_pct"])
            if be_stop > pos.stop_price:
                pos.stop_price = be_stop
                pos.stop_type = "BREAKEVEN_STOP"
            pos.be_active = True
            pos.be_stop_price = be_stop
            self._emit(ts, "BE_ACTIVATED", stop=pos.stop_price)
        # TS ratchet
        if not pos.ts_active and price >= pos.entry_price * (1 + p["trail_activation_pct"]):
            pos.ts_active = True
            pos.trail_peak = price
            pos.step_anchor = price
            pos.next_step = price * (1 + p["trail_step_pct"])
            cand = price * (1 - p["trail_offset_pct"])
            if cand > pos.stop_price:
                pos.stop_price = cand
                pos.stop_type = "TRAILING_STOP"
            self._emit(ts, "TS_ACTIVATED", stop=pos.stop_price, peak=pos.trail_peak)
        elif pos.ts_active:
            if price > pos.trail_peak:
                pos.trail_peak = price
            if price >= pos.next_step:
                cand = pos.trail_peak * (1 - p["trail_offset_pct"])
                if cand > pos.stop_price:
                    pos.stop_price = cand
                    pos.stop_type = "TRAILING_STOP"
                pos.step_anchor = pos.trail_peak
                pos.next_step = pos.step_anchor * (1 + p["trail_step_pct"])
                self._emit(ts, "TS_STEP", stop=pos.stop_price, peak=pos.trail_peak)

    def summary(self):
        closed = [t for t in self.trades]
        return {
            "trades": len(closed),
            "net": round(sum(t.extra["net"] for t in closed), 4),
            "wins": sum(1 for t in closed if t.extra["net"] > 0),
            "losses": sum(1 for t in closed if t.extra["net"] <= 0),
        }


def default_params():
    return {
        "variant": "A",
        "mid_margin_steps": 0,
        "allow_later": False,
        "be_activation_pct": 0.0050,
        "be_stop_level_pct": 0.0014,
        "trail_activation_pct": 0.0050,
        "trail_step_pct": 0.0100,
        "trail_offset_pct": 0.0040,
        "commission_rate": 0.0005,
        "slippage_rate": 0.0002,
        "session_end": "22:59",
    }

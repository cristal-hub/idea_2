"""V6 engine: conservative-batch terminal-parity simulator.

Batch semantics (protocol §2):
- batch = all ticks with identical timestamp; decision price = batch close
  (last tape price); indicators updated once per batch on the provisional bar;
- long stop fires if batch LOW <= active stop (worst case, order-agnostic);
- fills: entry = decision price*(1+slip) (if the batch itself armed the
  signal, entry at batch close; conservative because close <= high);
  exit on stop = min(active_stop, batch_low)*(1-slip) (never better than
  available); session-end exit = batch close*(1-slip).
- preview never mutates committed state; commit once per completed minute;
- warmup strictly from past days' candles; MSK; session end 22:59; no
  overnight; single long position; no leverage.

Entry families F1..F8 per protocol §4; exits X0 (V3) and X1 (neutral).
"""
from __future__ import annotations

import csv
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
MSK = timezone(timedelta(hours=3))
SESSION_END = dtime(22, 59)
PRICE_STEP = 0.05


# ---------------------------------------------------------------- indicators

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

    def update(self, close):  # on committed bars only
        self.value = close if self.value is None else \
            self.value + (2.0 / (self.period + 1)) * (close - self.value)
        return self.value


class VWAPSession:
    """Cumulative session VWAP from committed bars (price=close of bar,
    volume from candle csv not available in tick stream: use tick volume)."""

    def __init__(self):
        self.pv = 0.0
        self.v = 0.0

    def add_batch(self, price_sum_vol_pairs):
        for price, vol in price_sum_vol_pairs:
            self.pv += price * vol
            self.v += vol

    @property
    def value(self):
        return self.pv / self.v if self.v > 0 else None

    def reset(self):
        self.pv = self.v = 0.0


# ---------------------------------------------------------------- data

@dataclass
class Tick:
    ts: datetime
    price: float
    quantity: int


def load_ticks(path) -> list:
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ts = datetime.fromisoformat(r["TRADE_TS"].replace("Z", "+00:00"))
            rows.append(Tick(ts, float(r["PRICE"]), int(r["QUANTITY"])))
    rows.sort(key=lambda x: x.ts)  # stable
    return rows


def load_candle_rows(day: str):
    p = ROOT / "data" / "candles" / f"VKCO_1m_{day}.csv"
    if not p.exists():
        return None
    out = []
    with open(p, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out.append({"begin": r["begin"], "open": float(r["open"]),
                        "high": float(r["high"]), "low": float(r["low"]),
                        "close": float(r["close"]), "volume": float(r["volume"])})
    return out


def prior_trading_days(day, k=10):
    d = datetime.fromisoformat(day).date()
    out = []
    earliest = datetime.fromisoformat("2026-08-01").date()
    while len(out) < k and d > earliest:
        d -= timedelta(days=1)
        if (ROOT / "data" / "candles" / f"VKCO_1m_{d.isoformat()}.csv").exists():
            out.append(d.isoformat())
    return out


# ---------------------------------------------------------------- position

@dataclass
class Position:
    entry_time: str
    entry_price: float
    initial_stop: float
    stop: float
    stop_type: str
    entry_commission: float
    exit_time: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    mfe: float = 0.0
    mae: float = 0.0
    peak: float = 0.0
    be_active: bool = False
    ts_active: bool = False
    trail_anchor: Optional[float] = None
    next_step: Optional[float] = None
    exit_commission: float = 0.0

    def close_out(self, ts, price, reason, commission_rate, slippage_rate):
        self.exit_time = ts.isoformat()
        self.exit_price = price * (1 - slippage_rate)
        self.exit_reason = reason
        self.exit_commission = self.exit_price * commission_rate

    @property
    def gross(self):
        return self.exit_price - self.entry_price

    @property
    def net(self):
        return self.gross - self.entry_commission - self.exit_commission


# ---------------------------------------------------------------- engine

class V6Engine:
    def __init__(self, entry_cfg: dict, exit_cfg: dict, warmup_days: list,
                 cost_mult: float = 1.0):
        self.e = entry_cfg
        self.x = exit_cfg
        self.commission = 0.0005 * cost_mult
        self.slip = 0.0002 * cost_mult
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        self.ema50 = EMA(50)
        self.vwap = VWAPSession()
        for d in warmup_days:
            rows = load_candle_rows(d)
            if rows is None:
                continue
            for r in rows:
                ms = self.mst.preview(r["high"], r["low"], r["close"])
                bs = self.bst.preview(r["high"], r["low"], r["close"])
                self.macd.preview(r["close"])
                self.mst.commit(r["close"], ms)
                self.bst.commit(r["close"], bs)
                self.macd.commit(r["close"])
                self.ema50.update(r["close"])
        # bar state
        self.cur_minute: Optional[datetime] = None
        self.cur_open = self.cur_high = self.cur_low = self.cur_close = None
        # committed-bar history for breakout/pullback
        self.bar_highs: list = []   # committed bar highs
        self.bar_lows: list = []
        self.bar_closes: list = []
        self.bst_lines: list = []   # committed BST line per bar (direction-aware)
        self.position: Optional[Position] = None
        self.trades: list = []
        # signal state
        self.prev_bst_dir = self.bst.direction
        self.mst_up_since: Optional[datetime] = None
        self.bst_up_since: Optional[datetime] = None
        self.cur_date = None
        self.last_trade_date = None
        # re-entry cooldown (protocol: same signal cannot fire immediately)
        self.last_exit_ts: Optional[datetime] = None

    # -- bar helpers ------------------------------------------------------
    def _update_bar(self, tick: Tick):
        m = tick.msk().replace(second=0, microsecond=0, tzinfo=None) \
            if hasattr(tick, "msk") else self._msk_minute(tick.ts)
        if self.cur_minute is None or m != self.cur_minute:
            if self.cur_minute is not None:
                self._commit_bar()
            self.cur_minute = m
            self.cur_open = self.cur_high = self.cur_low = self.cur_close = tick.price
        else:
            self.cur_high = max(self.cur_high, tick.price)
            self.cur_low = min(self.cur_low, tick.price)
            self.cur_close = tick.price

    @staticmethod
    def _msk_minute(ts):
        return ts.astimezone(MSK).replace(second=0, microsecond=0, tzinfo=None)

    def _commit_bar(self):
        ms = self.mst.preview(self.cur_high, self.cur_low, self.cur_close)
        bs = self.bst.preview(self.cur_high, self.cur_low, self.cur_close)
        self.macd.preview(self.cur_close)
        self.mst.commit(self.cur_close, ms)
        self.bst.commit(self.cur_close, bs)
        self.macd.commit(self.cur_close)
        self.ema50.update(self.cur_close)
        self.bar_highs.append(self.cur_high)
        self.bar_lows.append(self.cur_low)
        self.bar_closes.append(self.cur_close)
        self.bst_lines.append(bs["line"])
        self.prev_bst_dir = bs["direction"]
        # keep memory bounded
        if len(self.bar_highs) > 400:
            self.bar_highs = self.bar_highs[-400:]
            self.bar_lows = self.bar_lows[-400:]
            self.bar_closes = self.bar_closes[-400:]
            self.bst_lines = self.bst_lines[-400:]

    # -- main --------------------------------------------------------------
    def run_day(self, ticks: list):
        i, n = 0, len(ticks)
        while i < n:
            j = i + 1
            while j < n and ticks[j].ts == ticks[i].ts:
                j += 1
            batch = ticks[i:j]
            prices = [t.price for t in batch]
            vols = [t.quantity for t in batch]
            self._process_batch(batch, prices, vols)
            i = j
        if self.cur_minute is not None:
            self._commit_bar()
        if self.position is not None:
            last = ticks[-1]
            loc = last.ts.astimezone(MSK)
            if self.position.exit_time is None:
                # close at data end at last price (documented rule)
                self.position.close_out(last.ts, last.price, "SESSION_END",
                                       self.commission, self.slip)
                self.trades.append(self.position)
                self.position = None
        return self

    def _process_batch(self, batch, prices, vols):
        first = batch[0]
        last = batch[-1]
        ts = last.ts
        loc = ts.astimezone(MSK)
        b_low, b_high = min(prices), max(prices)
        b_close = prices[-1]
        for t in batch:
            self._update_bar(t)
        # session VWAP update
        if self.cur_date is None or loc.date().isoformat() != self.cur_date:
            self.cur_date = loc.date().isoformat()
            self.vwap.reset()
        self.vwap.add_batch(zip(prices, vols))
        t_local = loc.time().replace(tzinfo=None)

        # session end close (first batch at/after 22:59)
        if self.position is not None and t_local >= SESSION_END:
            self.position.close_out(ts, b_close, "SESSION_END", self.commission, self.slip)
            self.trades.append(self.position)
            self.position = None
            self.last_exit_ts = ts

        # indicators on provisional bar (single preview per batch)
        ms = self.mst.preview(self.cur_high, self.cur_low, self.cur_close)
        bs = self.bst.preview(self.cur_high, self.cur_low, self.cur_close)
        mc = self.macd.preview(self.cur_close)
        mst_dir, bst_dir = ms["direction"], bs["direction"]
        macd_bull = (mc["macd"] > mc["signal"]) if self.macd.signal_ema is not None else None
        warmed = self.mst.atr is not None and self.macd.signal_ema is not None and len(self.bar_closes) >= 26
        bst_flip_up = bst_dir == 1 and self.prev_bst_dir == -1

        # track "since" states
        if mst_dir == 1 and self.mst_up_since is None:
            self.mst_up_since = ts
        elif mst_dir != 1:
            self.mst_up_since = None
        if bst_dir == 1 and self.bst_up_since is None:
            self.bst_up_since = ts
        elif bst_dir != 1:
            self.bst_up_since = None

        in_session = t_local < SESSION_END

        # ---- stop management (uses batch low; active stop BEFORE updates)
        if self.position is not None:
            pos = self.position
            if b_low <= pos.stop:
                fill = min(pos.stop, b_low) * (1 - self.slip)
                pos.close_out(ts, fill / (1 - self.slip), pos.stop_type,
                              self.commission, 0.0)  # price already slipped
                # simpler: close_out applies slip; do manual:
                pos.exit_price = fill
                pos.exit_time = ts.isoformat()
                pos.exit_reason = pos.stop_type
                pos.exit_commission = fill * self.commission
                self.trades.append(pos)
                self.position = None
                self.last_exit_ts = ts
            else:
                up = (b_close - pos.entry_price) / pos.entry_price
                pos.mfe = max(pos.mfe, (b_high - pos.entry_price) / pos.entry_price)
                pos.mae = min(pos.mae, (b_low - pos.entry_price) / pos.entry_price)
                pos.peak = max(pos.peak, b_high)
                self._manage_exits(pos, b_close, b_high)

        # ---- entry decision (flat only)
        if self.position is None and warmed and in_session:
            self._maybe_enter(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                              mst_dir, bst_dir, macd_bull, bst_flip_up)

        # ---- commit bar when next batch starts a new minute
        # handled lazily in _update_bar on next batch; final commit in run_day

    def _manage_exits(self, pos, b_close, b_high):
        x = self.x
        if x["kind"] == "X0":
            if not pos.be_active and b_close >= pos.entry_price * (1 + x["be_act"]):
                be = pos.entry_price * (1 + x["be_level"])
                if be > pos.stop:
                    pos.stop = be
                    pos.stop_type = "BREAKEVEN_STOP"
                pos.be_active = True
            if not pos.ts_active and b_close >= pos.entry_price * (1 + x["ts_act"]):
                pos.ts_active = True
                pos.peak = max(pos.peak, b_close)
                pos.trail_anchor = b_close
                pos.next_step = b_close * (1 + x["ts_step"])
                cand = pos.peak * (1 - x["ts_off"])
                if cand > pos.stop:
                    pos.stop = cand
                    pos.stop_type = "TRAILING_STOP"
            elif pos.ts_active:
                pos.peak = max(pos.peak, b_close)
                if b_close >= pos.next_step:
                    cand = pos.peak * (1 - x["ts_off"])
                    if cand > pos.stop:
                        pos.stop = cand
                        pos.stop_type = "TRAILING_STOP"
                    pos.trail_anchor = pos.peak
                    pos.next_step = pos.trail_anchor * (1 + x["ts_step"])
        # X1: fixed stop only; nothing else

    # -- entries ------------------------------------------------------------
    def _maybe_enter(self, ts, loc, b_close, b_high, b_low, ms, bs, mc,
                     mst_dir, bst_dir, macd_bull, bst_flip_up):
        e = self.e
        fam = e["family"]
        mid_prov = (self.cur_high + self.cur_low) / 2.0
        vwap_v = self.vwap.value
        ema_v = self.ema50.value
        sig = False
        if fam == "F1":
            sig = (bst_flip_up and mst_dir == 1 and macd_bull
                   and (b_close > mid_prov if e.get("mid", "prov") == "prov" else True))
        elif fam == "F2":
            sig = (bst_flip_up and mst_dir == 1
                   and (b_close > mid_prov if e.get("mid", True) else True)
                   and (macd_bull if e.get("macd", False) else True))
        elif fam == "F3":
            # reclaim: BST already UP (not fresh), previous batch close <= bst line,
            # this batch close > bst line, MST UP
            if bst_dir == 1 and not bst_flip_up and mst_dir == 1:
                prev_below = getattr(self, "_prev_close_below_bst", False)
                sig = prev_below and b_close > bs["line"]
                if sig and e.get("macd", False):
                    sig = bool(macd_bull)
        elif fam == "F4":
            N = e.get("lookback", 20)
            if mst_dir == 1 and len(self.bar_highs) >= N:
                hh = max(self.bar_highs[-N:])
                sig = b_close > hh
        elif fam == "F5":
            if (mst_dir == 1 and self.mst_up_since is not None
                    and (ts - self.mst_up_since).total_seconds() >= 1800
                    and bst_dir == 1):
                sig = b_low <= bs["line"] and b_close > bs["line"]
                if sig and e.get("macd", False):
                    sig = bool(macd_bull)
        elif fam == "F6":
            base = e.get("base", "F1")
            ok_vwap = vwap_v is not None and b_close > vwap_v
            if base == "F1":
                sig = (bst_flip_up and mst_dir == 1 and macd_bull
                       and b_close > mid_prov and ok_vwap)
            else:  # F3 base
                prev_below = getattr(self, "_prev_close_below_bst", False)
                sig = (bst_dir == 1 and not bst_flip_up and mst_dir == 1
                       and prev_below and b_close > bs["line"] and ok_vwap)
        elif fam == "F7":
            sig = (bst_flip_up and mst_dir == 1 and macd_bull
                   and b_close > mid_prov and ema_v is not None and b_close > ema_v)
        elif fam == "F8_v3":
            # V3 baseline imitation: fresh crosses of all three simultaneously
            sig = (bst_flip_up and mst_dir == 1 and macd_bull)
        elif fam == "CONTROL_ALWAYS":
            sig = (loc.hour == 10 and loc.minute == 0
                   and getattr(self, "_control_fired_date", None) != self.cur_date)
            if sig:
                self._control_fired_date = self.cur_date
        if not sig:
            # remember whether this batch closed below BST (for F3/F6 reclaim)
            self._prev_close_below_bst = (bst_dir is not None and b_close < bs["line"]) if bs["line"] else False
            return
        # re-entry cooldown: no entry within `cooldown_sec` after exit
        cd = e.get("cooldown_sec", 60)
        if self.last_exit_ts is not None and (ts - self.last_exit_ts).total_seconds() < cd:
            self._prev_close_below_bst = (bst_dir is not None and b_close < bs["line"]) if bs["line"] else False
            return
        # stop must be valid (below price)
        if fam == "CONTROL_ALWAYS":
            stop = b_close * (1 - 0.008)
        else:
            stop = bs["line"]
        if stop is None or stop >= b_close * (1 + self.slip):
            self._prev_close_below_bst = (bst_dir is not None and b_close < bs["line"]) if bs["line"] else False
            return
        fill = b_close * (1 + self.slip)
        pos = Position(entry_time=ts.isoformat(), entry_price=fill,
                       initial_stop=stop, stop=stop, stop_type="INITIAL_BST_SL",
                       entry_commission=fill * self.commission)
        pos.peak = b_high
        self.position = pos
        self._prev_close_below_bst = False

    # -- results ------------------------------------------------------------
    def trades_list(self):
        return [{
            "entry_time": t.entry_time, "entry_price": round(t.entry_price, 4),
            "exit_time": t.exit_time, "exit_price": round(t.exit_price, 4),
            "exit_reason": t.exit_reason,
            "initial_stop": round(t.initial_stop, 4),
            "final_stop": round(t.stop, 4),
            "gross": round(t.gross, 5), "net": round(t.net, 5),
            "mfe_pct": round(t.mfe * 100, 4), "mae_pct": round(t.mae * 100, 4),
            "duration_sec": ((datetime.fromisoformat(t.exit_time) -
                              datetime.fromisoformat(t.entry_time)).total_seconds()
                             if t.exit_time else None),
        } for t in self.trades]


def default_exit(kind="X0"):
    if kind == "X0":
        return {"kind": "X0", "be_act": 0.0050, "be_level": 0.0014,
                "ts_act": 0.0050, "ts_step": 0.0100, "ts_off": 0.0040}
    return {"kind": "X1", "sl_pct": 0.008}

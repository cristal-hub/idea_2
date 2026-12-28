"""V6.1 engine — audited copy of the V6 conservative-batch simulator with
SWITCHABLE FIXES for the findings of the implementation audit (§1 ТЗ).

Flags (constructor):
  x1_fix : bool  — X1 exit now uses the PROTOCOL stop 0.8% fixed from the
      actual entry fill price (rounded DOWN to the 0.05 price step), for
      every family incl. F1..F8. Old code (v6_engine.py:501-504) gave
      BST-line stop to all families except CONTROL_ALWAYS.
  entry_base_fix : bool — stop/entry-price base = actual entry fill
      (= decision price*(1+slip)); old code compared stop to b_close.
  peak_fix : bool — position peak/MFE starts from the entry batch close,
      not from the batch high that may have printed BEFORE the position
      existed (old v6_engine.py:512 pos.peak=b_high).
  mid_fix : bool — F1/F2 mid variants use the mid of the CLOSED previous
      bar for "closed", and no mid test for "none" (old code: "closed"
      fell into the same `else True` branch as "none" → identical configs).
  warmup_hist_fix : bool — warmup days also fill bar_highs/lows/closes
      history (old code left them empty → F4 could not trade during the
      first ~N minutes of the session because it required len(bar_highs)>=N
      from same-day bars only).
  reclaim_fix : bool — F3/F6 "was below BST" state is tracked continuously
      on every batch (old code only updated the flag when sig==False path
      returned, and reset it at entry, but did not distinguish "same
      minute already above" vs "previous batch below" properly: within one
      minute, prev_below updates every batch, so a below-tick followed by
      an above-tick in the same minute armed reclaim from a below PRINT
      that was never a batch close; fix: compare the PREVIOUS BATCH close
      (ts-order) instead of a boolean mutated in-place).
  f4_prev_high_fix : bool — F4 lookback excludes the current provisional
      bar (it already does: bar_highs are committed bars — KEPT, verified),
      plus entry requires the batch close strictly above the prior N-bar
      high where N bars are COMMITTED (with warmup history this now also
      spans the session start).
  f8_note — documented: F8_v3 is an IMITATION of V3 logic, not a certified
      reproduction (no ambiguous-batch candle skipping of V3, no per-day
      indicator reset). Family label in results says "F8_V3_IMITATION".
  batch_close_policy : {"last","conservative"} — no sequence ID exists in
      the tick export (columns: TRADE_TS, TICKER_CC, DIRECTION, PRICE,
      QUANTITY, TRADE_SOURCE, INSTRUMENT_UID). "last" preserves V6 file
      order (stable sort). "conservative" = min price of the batch as the
      decision close for LONG entries/exits (documented worst case);
      permutations measured separately in perm sensitivity study.

Everything else (costs, 22:59 close, one-share long, conservative stop
execution by batch LOW, preview/commit, walk-forward) is per V6 protocol.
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


def round_step_down(p: float) -> float:
    """Round a stop to the exchange price grid, never above (conservative)."""
    import math
    return math.floor(p / PRICE_STEP + 1e-12) * PRICE_STEP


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


class VWAPSession:
    def __init__(self):
        self.pv = 0.0
        self.v = 0.0

    def add_batch(self, pairs):
        for price, vol in pairs:
            self.pv += price * vol
            self.v += vol

    @property
    def value(self):
        return self.pv / self.v if self.v > 0 else None

    def reset(self):
        self.pv = self.v = 0.0


class Tick:
    __slots__ = ("ts", "price", "quantity")

    def __init__(self, ts, price, quantity):
        self.ts = ts
        self.price = price
        self.quantity = quantity


def load_ticks(path) -> list:
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ts = datetime.fromisoformat(r["TRADE_TS"].replace("Z", "+00:00"))
            rows.append(Tick(ts, float(r["PRICE"]), int(r["QUANTITY"])))
    rows.sort(key=lambda x: x.ts)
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


class V61Engine:
    def __init__(self, entry_cfg: dict, exit_cfg: dict, warmup_days: list,
                 cost_mult: float = 1.0, *,
                 x1_fix: bool = True, entry_base_fix: bool = True,
                 peak_fix: bool = True, mid_fix: bool = True,
                 warmup_hist_fix: bool = True, reclaim_fix: bool = True,
                 batch_close_policy: str = "last"):
        self.e = entry_cfg
        self.x = exit_cfg
        self.commission = 0.0005 * cost_mult
        self.slip = 0.0002 * cost_mult
        self.x1_fix = x1_fix
        self.entry_base_fix = entry_base_fix
        self.peak_fix = peak_fix
        self.mid_fix = mid_fix
        self.warmup_hist_fix = warmup_hist_fix
        self.reclaim_fix = reclaim_fix
        self.batch_close_policy = batch_close_policy
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        self.ema50 = EMA(50)
        self.vwap = VWAPSession()
        self.cur_minute: Optional[datetime] = None
        self.cur_open = self.cur_high = self.cur_low = self.cur_close = None
        self.bar_highs: list = []
        self.bar_lows: list = []
        self.bar_closes: list = []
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
                if self.warmup_hist_fix:
                    self.bar_highs.append(r["high"])
                    self.bar_lows.append(r["low"])
                    self.bar_closes.append(r["close"])
        self.position: Optional[Position] = None
        self.trades: list = []
        self.prev_bst_dir = self.bst.direction
        self.mst_up_since: Optional[datetime] = None
        self.cur_date = None
        self.last_exit_ts: Optional[datetime] = None
        self._prev_batch_close_below_bst = False   # reclaim state (previous BATCH close)
        self._control_fired_date = None

    # -- bar helpers ------------------------------------------------------
    def _update_bar(self, tick: Tick):
        m = self._msk_minute(tick.ts)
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
        self.prev_bst_dir = bs["direction"]
        if len(self.bar_highs) > 400:
            self.bar_highs = self.bar_highs[-400:]
            self.bar_lows = self.bar_lows[-400:]
            self.bar_closes = self.bar_closes[-400:]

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
            self.position.close_out(last.ts, last.price, "SESSION_END",
                                    self.commission, self.slip)
            self.trades.append(self.position)
            self.position = None
        return self

    def _process_batch(self, batch, prices, vols):
        last = batch[-1]
        ts = last.ts
        loc = ts.astimezone(MSK)
        b_low, b_high = min(prices), max(prices)
        b_close = prices[-1] if self.batch_close_policy == "last" else min(prices)
        for t in batch:
            self._update_bar(t)
        if self.cur_date is None or loc.date().isoformat() != self.cur_date:
            self.cur_date = loc.date().isoformat()
            self.vwap.reset()
        self.vwap.add_batch(zip(prices, vols))
        t_local = loc.time().replace(tzinfo=None)

        if self.position is not None and t_local >= SESSION_END:
            self.position.close_out(ts, b_close, "SESSION_END", self.commission, self.slip)
            self.trades.append(self.position)
            self.position = None
            self.last_exit_ts = ts

        ms = self.mst.preview(self.cur_high, self.cur_low, self.cur_close)
        bs = self.bst.preview(self.cur_high, self.cur_low, self.cur_close)
        mc = self.macd.preview(self.cur_close)
        mst_dir, bst_dir = ms["direction"], bs["direction"]
        macd_bull = (mc["macd"] > mc["signal"]) if self.macd.signal_ema is not None else None
        warmed = self.mst.atr is not None and self.macd.signal_ema is not None and len(self.bar_closes) >= 26
        bst_flip_up = bst_dir == 1 and self.prev_bst_dir == -1

        if mst_dir == 1 and self.mst_up_since is None:
            self.mst_up_since = ts
        elif mst_dir != 1:
            self.mst_up_since = None

        in_session = t_local < SESSION_END

        # ---- stop management (batch LOW vs active stop BEFORE any update)
        if self.position is not None:
            pos = self.position
            if b_low <= pos.stop:
                fill = min(pos.stop, b_low) * (1 - self.slip)
                pos.exit_price = fill
                pos.exit_time = ts.isoformat()
                pos.exit_reason = pos.stop_type
                pos.exit_commission = fill * self.commission
                self.trades.append(pos)
                self.position = None
                self.last_exit_ts = ts
            else:
                pos.mfe = max(pos.mfe, (b_high - pos.entry_price) / pos.entry_price)
                pos.mae = min(pos.mae, (b_low - pos.entry_price) / pos.entry_price)
                pos.peak = max(pos.peak, b_high)
                self._manage_exits(pos, b_close, b_high)

        # ---- entry decision (flat only)
        entered_this_batch = False
        if self.position is None and warmed and in_session:
            entered_this_batch = self._maybe_enter(ts, loc, b_close, b_high, b_low,
                                                   ms, bs, mc, mst_dir, bst_dir,
                                                   macd_bull, bst_flip_up)

        # reclaim state tracks the PREVIOUS batch close vs BST line
        self._prev_batch_close_below_bst = bool(
            bst_dir is not None and bs["line"] is not None and b_close < bs["line"])
        # MFE/MAE for a position opened THIS batch must not include the
        # pre-entry extremes of the batch
        if entered_this_batch and self.peak_fix:
            # entry happened at the batch close; pre-entry extremes of the
            # same batch never belonged to this position
            pos = self.position
            pos.peak = max(pos.entry_price, b_close)
            pos.mfe = max(0.0, (pos.peak - pos.entry_price) / pos.entry_price)
            pos.mae = 0.0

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

    def _maybe_enter(self, ts, loc, b_close, b_high, b_low, ms, bs, mc,
                     mst_dir, bst_dir, macd_bull, bst_flip_up) -> bool:
        e = self.e
        fam = e["family"]
        mid_prov = (self.cur_high + self.cur_low) / 2.0
        vwap_v = self.vwap.value
        ema_v = self.ema50.value
        sig = False
        if fam == "F1":
            if self.mid_fix:
                mid_mode = e.get("mid", "prov")
                if mid_mode == "prov":
                    sig = (bst_flip_up and mst_dir == 1 and macd_bull and b_close > mid_prov)
                elif mid_mode == "closed":
                    # mid of the last COMMITTED bar, strictly causal
                    if self.bar_highs:
                        midc = (self.bar_highs[-1] + self.bar_lows[-1]) / 2.0
                        sig = (bst_flip_up and mst_dir == 1 and macd_bull and b_close > midc)
                    else:
                        sig = False
                else:  # "none"
                    sig = (bst_flip_up and mst_dir == 1 and macd_bull)
            else:
                sig = (bst_flip_up and mst_dir == 1 and macd_bull
                       and (b_close > mid_prov if e.get("mid", "prov") == "prov" else True))
        elif fam == "F2":
            mid_on = e.get("mid", True)
            macd_on = e.get("macd", False)
            sig = (bst_flip_up and mst_dir == 1
                   and (b_close > mid_prov if mid_on else True)
                   and (macd_bull if macd_on else True))
        elif fam == "F3":
            if bst_dir == 1 and not bst_flip_up and mst_dir == 1:
                prev_below = (self._prev_batch_close_below_bst if self.reclaim_fix
                              else getattr(self, "_prev_close_below_bst", False))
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
            else:
                prev_below = (self._prev_batch_close_below_bst if self.reclaim_fix
                              else getattr(self, "_prev_close_below_bst", False))
                sig = (bst_dir == 1 and not bst_flip_up and mst_dir == 1
                       and prev_below and b_close > bs["line"] and ok_vwap)
        elif fam == "F7":
            sig = (bst_flip_up and mst_dir == 1 and macd_bull
                   and b_close > mid_prov and ema_v is not None and b_close > ema_v)
        elif fam == "F8_v3":
            sig = (bst_flip_up and mst_dir == 1 and macd_bull)
        elif fam == "CONTROL_ALWAYS":
            sig = (loc.hour == 10 and loc.minute == 0
                   and self._control_fired_date != self.cur_date)
            if sig:
                self._control_fired_date = self.cur_date
        if not sig:
            # legacy flag semantics (V6): updated when no signal this batch
            self._prev_close_below_bst = bool(
                bst_dir is not None and bs["line"] is not None and b_close < bs["line"])
            return False
        cd = e.get("cooldown_sec", 60)
        if self.last_exit_ts is not None and (ts - self.last_exit_ts).total_seconds() < cd:
            if not self.reclaim_fix:
                self._prev_close_below_bst = bool(
                    bst_dir is not None and bs["line"] is not None and b_close < bs["line"])
            return False
        # ---- stop selection
        if self.x["kind"] == "X1" and self.x1_fix:
            base_px = b_close * (1 + self.slip) if self.entry_base_fix else b_close
            stop = round_step_down(base_px * (1 - self.x.get("sl_pct", 0.008)))
            stop_type = "FIXED_SL_X1"
        elif fam == "CONTROL_ALWAYS":
            stop = round_step_down(b_close * (1 + self.slip) * (1 - 0.008)) if self.entry_base_fix else b_close * (1 - 0.008)
            stop_type = "FIXED_SL_X1" if self.entry_base_fix else "INITIAL_BST_SL"
        else:
            stop = bs["line"]
            stop_type = "INITIAL_BST_SL"
        # V6 validity: stop must be below the slipped entry price (both modes)
        base_cmp = b_close * (1 + self.slip)
        if stop is None or stop >= base_cmp:
            if not self.reclaim_fix:
                self._prev_close_below_bst = bool(
                    bst_dir is not None and bs["line"] is not None and b_close < bs["line"])
            return False
        fill = b_close * (1 + self.slip)
        pos = Position(entry_time=ts.isoformat(), entry_price=fill,
                       initial_stop=stop, stop=stop, stop_type=stop_type,
                       entry_commission=fill * self.commission)
        # V6 bug reproduced in ORIG mode: peak seeded from the batch high that
        # may predate the entry; fixed mode seeds from the entry fill.
        pos.peak = pos.entry_price if self.peak_fix else b_high
        pos.mfe = 0.0
        pos.mae = 0.0
        if not self.reclaim_fix:
            self._prev_close_below_bst = False   # V6 reset at entry
        self.position = pos
        return True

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

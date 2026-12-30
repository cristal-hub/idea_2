"""H1 Research V1 — engine.

Hourly-bar (H1) LONG research engine on tick data.  Built for the ТЗ
«H1 Research V1»: audit of the 13.02.2025 08:00 entry, filter tests,
ATR trailing, overnight hold, entry comparison.

Design (documented decisions, no silent choices):

* Indicators are VERBATIM copies of vkco_robust_research_v6_1/engine/
  v61_engine.py SuperTrend / MACD classes (frozen V6.1 math).  On H1 bars
  MST = SuperTrend(20, 4.0), BST = SuperTrend(10, 3.0), MACD(12, 26, 9).
* H1 bars are built from TICKS (source of truth), bucketed by MSK clock
  hour; candle-derived H1 bars are used only for cross-checks and warmup
  where ticks are absent (equality verified by 01_data_quality.py).
* Decision timing = ON H1 BAR CLOSE (causal): the signal for a bar is
  evaluated once, on its completed OHLC, and the entry executes on the
  FIRST 1-second batch of the NEXT hour (the batch right after the bar
  closes).  Fill = batch close * (1+slippage).  This reproduces the
  audited "вход 13.02.2025 08:00" pattern (decision on the 07:00-07:59
  bar, fill at 08:00:xx).
* F4 signal: mst_dir == 1 AND bar_close > max(high of the N bars BEFORE
  the decision bar)  — the decision bar itself is excluded from the
  lookback (its own high cannot be below its own close; including it
  would make the signal impossible, see tests).
* Exits at 1-second batch granularity (same as V6.2): batch LOW vs the
  active stop, fill = min(stop, batch_low) * (1-slippage).  The entry
  batch is never stop-tested (pre-entry extremes excluded, V6.1
  peak_fix semantics).
* Stop policies: FIX08 (fill*(1-0.008) rounded down to the 0.05 grid),
  BST (BST line previewed at the entry batch), BST_ATR (BST line minus
  ATR(10) of committed H1 bars, rounded down).  Stops never increase
  backwards; X1 = static initial stop only; A1/A2/A3 = ATR(10)-trailing
  ratchet (distance = mult * ATR10 below running peak, activates at
  close >= +0.50% of fill — ported from V6.2 variant A1/A2/A3).
* Session end 22:59 MSK: forced close at batch close (V6.2 parity) in
  intraday mode; in overnight mode the position carries to the next
  session (stop resumes with the first batch of the next day).
* Costs: commission 0.0005/side, slippage 0.0002/side (V6.2 base),
  1 share, P&L in RUB.
* No future data: decisions use only committed bars; stops/fills use
  only the current batch; warmup uses strictly prior session days.
"""
from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

UTC = timezone.utc
MSK_OFF = 3 * 3600            # MSK = UTC+3 (fixed offset, no DST)
MSK = timezone(timedelta(hours=3))
SESSION_END = (22 * 60 + 59) * 60          # 22:59:00 MSK in seconds-of-day
PRICE_STEP = 0.05
COMMISSION = 0.0005
SLIPPAGE = 0.0002


def round_step_down(p: float) -> float:
    return math.floor(p / PRICE_STEP + 1e-12) * PRICE_STEP


# --------------------------------------------------------------- repo paths
def repo_root() -> Path:
    """Walk up from this file to the directory containing data/ticks_tbank."""
    here = Path(__file__).resolve()
    for cand in [here, *here.parents]:
        if (cand / "data" / "ticks_tbank").is_dir():
            return cand
    env = os.environ.get("VKCO_REPO_ROOT")
    if env and (Path(env) / "data" / "ticks_tbank").is_dir():
        return Path(env)
    raise FileNotFoundError("data/ticks_tbank not found; set VKCO_REPO_ROOT")


# =========================================================================
# Verbatim indicator copies (V6.1 math, frozen)
# =========================================================================
class SuperTrend:
    """Verbatim copy of v61_engine.SuperTrend."""

    def __init__(self, period: int, factor: float):
        self.period, self.factor = period, factor
        self.prev_close = self.atr = None
        self.final_upper = self.final_lower = None
        self.tr_values: list = []
        self.direction: Optional[int] = None

    def _tr(self, high, low):
        if self.prev_close is None:
            return high - low
        return max(high - low, abs(high - self.prev_close),
                   abs(low - self.prev_close))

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
                    (self.prev_close is not None and
                     self.prev_close > self.final_upper)) else self.final_upper
        fl = bl if (self.final_lower is None or bl > self.final_lower or
                    (self.prev_close is not None and
                     self.prev_close < self.final_lower)) else self.final_lower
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
    """Verbatim copy of v61_engine.MACD."""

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
        self.signal_ema = self._ema(self.signal_ema,
                                    self.ema_fast - self.ema_slow, self.sp)


# =========================================================================
# Data loading
# =========================================================================
DATA = repo_root()


def tick_path(day: str) -> Path:
    return DATA / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"


def candle_path(day: str) -> Path:
    return DATA / "data" / "candles" / f"VKCO_1m_{day}.csv"


def list_days_with_ticks(start: str, end: str) -> list:
    days = sorted(p.stem.replace("VKCO_ticks_", "")
                  for p in (DATA / "data" / "ticks_tbank").glob("VKCO_ticks_*.csv")
                  if ".partial" not in p.name)      # download artifacts, not days
    return [d for d in days if start <= d <= end]


def prior_days(day: str, k: int, source: str = "ticks") -> list:
    """k session days strictly before `day`, chronological (oldest first)."""
    folder = "ticks_tbank" if source == "ticks" else "candles"
    pre = "VKCO_ticks_" if source == "ticks" else "VKCO_1m_"
    days = sorted(p.stem.replace(pre, "")
                  for p in (DATA / "data" / folder).glob(f"{pre}*.csv"))
    return [d for d in days if d < day][-k:]


def load_batches(day: str):
    """Load a tick day -> (ts_us int64[µs] per tick, price, qty) in file order."""
    df = pd.read_csv(tick_path(day),
                     usecols=["TRADE_TS", "PRICE", "QUANTITY"],
                     parse_dates=["TRADE_TS"])
    df.sort_values("TRADE_TS", kind="stable", inplace=True)   # chronology guard
    ts_ns = df["TRADE_TS"].values.astype("datetime64[ns]").astype("int64")
    ts_us = ts_ns // 1000
    return ts_us, df["PRICE"].to_numpy(float), df["QUANTITY"].to_numpy(float)


def batches_from_ticks(ts_us, price):
    """Aggregate ticks -> 1-second batches (V6.2 granularity).
    Returns dict of arrays: b_ts (first tick ts µs in batch), b_low, b_high,
    b_close (last tick in file order), b_open (first tick)."""
    sec = ts_us // 1_000_000
    # first/last occurrence index of each second
    starts = np.flatnonzero(np.r_[True, sec[1:] != sec[:-1]])
    ends = np.r_[starts[1:], len(sec)] - 1
    return {
        "b_ts": ts_us[starts],
        "b_low": np.minimum.reduceat(price, starts),
        "b_high": np.maximum.reduceat(price, starts),
        "b_close": price[ends],
        "b_open": price[starts],
    }


def h1_bars_from_batches(bt: dict, day: str):
    """1-second batches -> H1 bars bucketed by MSK clock hour.
    Returns list of dicts: h ('YYYY-MM-DD HH'), day, o,h_,l,c, vol (ticks),
    n_ticks, close_ts_us (last batch ts of the hour), first_batch_idx,
    end_batch_idx (exclusive)."""
    b_ts, lo, hi, cl = bt["b_ts"], bt["b_low"], bt["b_high"], bt["b_close"]
    hour = ((b_ts // 1_000_000 + MSK_OFF) % 86400) // 3600
    day_num = (b_ts // 1_000_000 + MSK_OFF) // 86400     # MSK day index
    key = day_num * 100 + hour
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], len(key)] - 1
    bars = []
    for s, e in zip(starts, ends):
        hnum = int(key[s]) % 100
        dnum = int(key[s]) // 100
        msk_day = (datetime(1970, 1, 1, tzinfo=UTC)
                   + timedelta(days=dnum)).strftime("%Y-%m-%d")
        bars.append({
            "h": f"{msk_day} {hnum:02d}", "day": msk_day, "hour": hnum,
            "o": float(bt["b_open"][s]), "high": float(hi[s:e + 1].max()),
            "low": float(lo[s:e + 1].min()), "close": float(cl[e]),
            "n_ticks": int(e - s + 1),
            "close_ts_us": int(b_ts[e]),
            "first_batch_idx": int(s), "end_batch_idx": int(e + 1),
        })
    return bars


def h1_bars_from_candles(day: str):
    """Broker 1m candles -> H1 bars (MSK hour buckets) for warmup/cross-check."""
    df = pd.read_csv(candle_path(day), parse_dates=["begin"])
    df.sort_values("begin", kind="stable", inplace=True)
    out = []
    if df.empty:
        return out
    begin_ns = df["begin"].values.astype("datetime64[ns]").astype("int64")
    begin_us = begin_ns // 1000            # candle begin, MSK wall time as if UTC
    hour_key = (begin_us // 1_000_000) // 3600          # MSK hour index
    o = df["open"].to_numpy(float); c = df["close"].to_numpy(float)
    hi = df["high"].to_numpy(float); lo = df["low"].to_numpy(float)
    starts = np.flatnonzero(np.r_[True, hour_key[1:] != hour_key[:-1]])
    ends = np.r_[starts[1:], len(hour_key)] - 1
    for s, e in zip(starts, ends):
        hkey = int(hour_key[s])
        msk_dt = (datetime(1970, 1, 1) + timedelta(hours=hkey))
        out.append({
            "h": msk_dt.strftime("%Y-%m-%d %H"), "day": msk_dt.strftime("%Y-%m-%d"),
            "hour": msk_dt.hour,
            "o": float(o[s]), "high": float(hi[s:e + 1].max()),
            "low": float(lo[s:e + 1].min()), "close": float(c[e]),
            "n_ticks": int(e - s + 1),
            "close_ts_us": int(begin_us[e]) + 60 * 1_000_000,  # last 1m close
            "first_batch_idx": -1, "end_batch_idx": -1,
        })
    return out


# =========================================================================
# Position / trade bookkeeping
# =========================================================================
@dataclass
class Pos:
    signal_ts: str
    signal_bar: str
    entry_ts: str
    entry_ts_us: int
    entry_price: float            # slipped fill
    entry_decision_price: float   # raw batch close
    initial_stop: float
    stop: float
    stop_type: str = "INITIAL_SL"
    mfe: float = 0.0
    mae: float = 0.0
    peak: float = 0.0
    ts_active: bool = False
    signal_mode: str = "bar_close"
    mfe_ts: Optional[str] = None
    mae_ts: Optional[str] = None
    first_stop_activation_ts: Optional[str] = None
    stop_path: list = field(default_factory=list)


def us_to_msk_iso(ts_us: int) -> str:
    return datetime.fromtimestamp(ts_us / 1e6, tz=UTC).astimezone(MSK).isoformat()


def sec_of_day_msk(ts_us: int) -> int:
    return int((ts_us // 1_000_000 + MSK_OFF) % 86400)


# =========================================================================
# The simulator
# =========================================================================
class H1Sim:
    """Sequential single-position H1 simulator on tick data.

    family: "F4" (lookback N)  |  "F1" (reserved for later stages)
    stop_policy: FIX08 | BST | BST_ATR
    variant: X1 (static stop) | A1/A2/A3 (ATR trailing ratchet)
    overnight: True -> skip session-end close, carry across days
    """

    def __init__(self, family="F4", lookback=60, stop_policy="FIX08",
                 variant="X1", overnight=False, warmup_days=None,
                 warmup_source="candles", cost_mult=1.0,
                 entry_cutoff_sec=None, audit_hook=None,
                 filters=None, entry_mode="bar_close"):
        assert family in ("F4", "F1")
        assert stop_policy in ("FIX08", "BST", "BST_ATR")
        assert variant in ("X1", "A1", "A2", "A3")
        assert entry_mode in ("bar_close", "intrabar_breakout")
        self.family = family
        self.lookback = lookback
        self.stop_policy = stop_policy
        self.variant = variant
        self.overnight = overnight
        self.entry_cutoff_sec = entry_cutoff_sec      # e.g. 20*3600: decision bar close hour gate
        self.audit_hook = audit_hook                  # callable(event_dict)
        # filters: dict name -> threshold, canonical set:
        #   adx_min        — Wilder ADX(14) on H1 >= th
        #   ema50          — close > EMA(50) on H1
        #   atr_pct_min    — ATR10(H1)/close >= th
        #   er_min         — Kaufman Efficiency Ratio(10) >= th
        #   chopp_max      — Choppiness Index(14) <= th
        self.filters = dict(filters or {})
        self.entry_mode = entry_mode
        # Wilder ADX(14) running state (causal, updated per committed bar)
        self._adx_prev_tr = self._adx_prev_pdm = self._adx_prev_mdm = None
        self._adx = None
        self._adx_hist: list = []
        self.commission = COMMISSION * cost_mult
        self.slippage = SLIPPAGE * cost_mult
        # indicators
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        self.bar_highs: list = []
        self.bar_lows: list = []
        self.bar_closes: list = []
        self.bar_keys: list = []
        # state
        self.prev_bst_dir = self.bst.direction
        self.pos: Optional[Pos] = None
        self.trades: list = []
        self.rejected: list = []
        self.last_exit_us: Optional[int] = None
        self.cur_bar: Optional[dict] = None           # in-progress H1 bar
        self.cur_bar_level: Optional[float] = None    # intrabar breakout level
        self.cur_bar_gate: bool = False               # intrabar gate (MST up + warmed + filters)
        self.decisions: list = []                     # every bar-close decision record
        self._all_bars_meta: list = []                # committed bars (for audit)
        # warmup
        for d in (warmup_days or []):
            if warmup_source == "candles":
                bars = h1_bars_from_candles(d)
            else:
                ts, price, _ = load_batches(d)
                bars = h1_bars_from_batches(batches_from_ticks(ts, price), d)
            for b in bars:
                self._feed_bar(b)

    # ------------------------------------------------------------- indicators
    def _feed_bar(self, b: dict):
        ms = self.mst.preview(b["high"], b["low"], b["close"])
        bs = self.bst.preview(b["high"], b["low"], b["close"])
        self.macd.preview(b["close"])
        self.mst.commit(b["close"], ms)
        self.bst.commit(b["close"], bs)
        self.macd.commit(b["close"])
        self.bar_highs.append(b["high"])
        self.bar_lows.append(b["low"])
        self.bar_closes.append(b["close"])
        self.bar_keys.append(b["h"])
        self._update_adx(b)
        self.prev_bst_dir = bs["direction"]
        if len(self.bar_highs) > 400:
            self.bar_highs = self.bar_highs[-400:]
            self.bar_lows = self.bar_lows[-400:]
            self.bar_closes = self.bar_closes[-400:]
            self.bar_keys = self.bar_keys[-400:]
            self._adx_hist = self._adx_hist[-400:]

    def _update_adx(self, b: dict):
        """Wilder ADX(14), causal incremental (standard formulation)."""
        p = 14
        pc = self.bar_closes[-2] if len(self.bar_closes) >= 2 else None
        tr = (b["high"] - b["low"]) if pc is None else max(
            b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc))
        up = b["high"] - (self.bar_highs[-2] if len(self.bar_highs) >= 2
                          else b["high"])
        dn = (self.bar_lows[-2] if len(self.bar_lows) >= 2 else b["low"]) \
            - b["low"]
        pdm = up if (up > dn and up > 0) else 0.0
        mdm = dn if (dn > up and dn > 0) else 0.0
        if self._adx_prev_tr is None:
            self._adx_prev_tr, self._adx_prev_pdm, self._adx_prev_mdm = \
                tr, pdm, mdm
            self._adx_sum_tr = tr
            self._adx_sum_pdm = pdm
            self._adx_sum_mdm = mdm
            self._dxs: list = []
            return
        # Wilder smoothing
        self._adx_sum_tr = self._adx_sum_tr - self._adx_sum_tr / p + tr
        self._adx_sum_pdm = self._adx_sum_pdm - self._adx_sum_pdm / p + pdm
        self._adx_sum_mdm = self._adx_sum_mdm - self._adx_sum_mdm / p + mdm
        s = self._adx_sum_tr
        if s > 0:
            pdi, mdi = 100 * self._adx_sum_pdm / s, 100 * self._adx_sum_mdm / s
            dx = 100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        else:
            dx = 0.0
        self._dxs.append(dx)
        if len(self._dxs) >= p:
            self._adx = (sum(self._dxs[:p]) / p if self._adx is None
                         else (self._adx * (p - 1) + dx) / p)
            self._dxs = self._dxs[-p:]
        self._adx_hist.append(self._adx)

    # ------------------------------------------------------- filter values
    def _filter_values(self, bar: dict) -> dict:
        """Causal filter metrics on committed bars (INCLUDING the decision
        bar)."""
        closes, highs, lows = self.bar_closes, self.bar_highs, self.bar_lows
        n = len(closes)
        out = {"adx14": self._adx_hist[-1] if self._adx_hist else None}
        # EMA(50) — recomputed over committed history (<= 400 bars)
        ema = None
        a = 2.0 / (50 + 1)
        for c in closes:
            ema = c if ema is None else ema + a * (c - ema)
        out["ema50"] = ema
        # ATR10 / close
        atr10 = self._atr10_h1()
        out["atr_pct"] = (atr10 / closes[-1]) if (atr10 is not None and n) \
            else None
        # Kaufman ER(10)
        N = 10
        if n >= N + 1:
            num = abs(closes[-1] - closes[-1 - N])
            den = sum(abs(closes[-i] - closes[-i - 1]) for i in range(1, N + 1))
            out["er10"] = num / den if den > 0 else 0.0
        else:
            out["er10"] = None
        # Choppiness Index(14)
        P = 14
        if n >= P + 1:
            trs = []
            for k in range(n - P, n):
                h, l = highs[k], lows[k]
                pc = closes[k - 1] if k > 0 else None
                trs.append(h - l if pc is None else
                           max(h - l, abs(h - pc), abs(l - pc)))
            rng = max(highs[n - P:]) - min(lows[n - P:])
            import math as _m
            out["chopp14"] = (100 * _m.log10(sum(trs) / rng) / _m.log10(P)
                              if rng > 0 and sum(trs) > 0 else None)
        else:
            out["chopp14"] = None
        return out

    def _filters_pass(self, fv: dict) -> (bool, list):
        f = self.filters
        failed = []
        if "adx_min" in f:
            if fv["adx14"] is None or fv["adx14"] < f["adx_min"]:
                failed.append("adx_min")
        if "ema50" in f:
            if fv["ema50"] is None or not (fv["close"] > fv["ema50"]):
                failed.append("ema50")
        if "atr_pct_min" in f:
            if fv["atr_pct"] is None or fv["atr_pct"] < f["atr_pct_min"]:
                failed.append("atr_pct_min")
        if "er_min" in f:
            if fv["er10"] is None or fv["er10"] < f["er_min"]:
                failed.append("er_min")
        if "chopp_max" in f:
            if fv["chopp14"] is None or fv["chopp14"] > f["chopp_max"]:
                failed.append("chopp_max")
        return (len(failed) == 0, failed)

    def _atr10_h1(self):
        n = len(self.bar_closes)
        if n < 10:
            return None
        trs = []
        for k in range(n - 10, n):
            h, l = self.bar_highs[k], self.bar_lows[k]
            pc = self.bar_closes[k - 1] if k > 0 else None
            trs.append(h - l if pc is None else
                       max(h - l, abs(h - pc), abs(l - pc)))
        return sum(trs) / 10.0

    # ------------------------------------------------------------ costs/trades
    def _open(self, signal_ts_us, signal_bar, batch_ts_us, dec_price, bst_line,
              bst_atr10, bar_snapshot, signal_mode="bar_close"):
        fill = dec_price * (1 + self.slippage)
        if self.stop_policy == "FIX08":
            stop = round_step_down(fill * (1 - 0.008))
        elif self.stop_policy == "BST":
            if bst_line is None:
                self.rejected.append({"reason": "no_bst_line", "ts": batch_ts_us})
                return
            stop = bst_line
        else:  # BST_ATR
            if bst_line is None:
                self.rejected.append({"reason": "no_bst_line", "ts": batch_ts_us})
                return
            atr = bst_atr10 if bst_atr10 is not None else 0.0
            stop = round_step_down(bst_line - atr)
        if stop is None or stop >= fill:
            self.rejected.append({"reason": "invalid_stop",
                                  "ts": batch_ts_us,
                                  "stop": stop, "fill": fill})
            return
        self.pos = Pos(
            signal_ts=us_to_msk_iso(signal_ts_us),
            signal_bar=signal_bar,
            entry_ts=us_to_msk_iso(batch_ts_us),
            entry_ts_us=batch_ts_us,
            entry_price=fill,
            entry_decision_price=dec_price,
            initial_stop=stop, stop=stop,
            peak=fill,
            stop_path=[(batch_ts_us, stop, "INITIAL_SL")],
            signal_mode=signal_mode,
        )
        self.pos._bar_snapshot = bar_snapshot          # audit payload (not exported by default)
        self._audit({"ev": "ENTRY", "ts": self.pos.entry_ts, "bar": signal_bar,
                     "fill": fill, "stop": stop,
                     "policy": self.stop_policy, "variant": self.variant,
                     "snapshot": bar_snapshot})

    def _close(self, ts_us, raw_price, reason):
        p = self.pos
        exit_price = raw_price * (1 - self.slippage)
        gross = exit_price - p.entry_price
        entry_commission = p.entry_price * self.commission
        exit_commission = exit_price * self.commission
        net = gross - entry_commission - exit_commission
        t = {
            "signal_ts": p.signal_ts, "signal_bar": p.signal_bar,
            "signal_mode": p.signal_mode,
            "entry_ts": p.entry_ts, "entry_ts_us": p.entry_ts_us,
            "entry_price": p.entry_price,
            "entry_decision_price": p.entry_decision_price,
            "initial_stop": p.initial_stop,
            "final_stop": p.stop, "stop_type": p.stop_type,
            "exit_ts": us_to_msk_iso(ts_us), "exit_ts_us": ts_us,
            "exit_raw_price": raw_price, "exit_price": exit_price,
            "exit_reason": reason,
            "mfe_pct": p.mfe, "mae_pct": p.mae,
            "mfe_ts": p.mfe_ts, "mae_ts": p.mae_ts,
            "first_stop_activation_ts": p.first_stop_activation_ts,
            "duration_sec": (ts_us - p.entry_ts_us) / 1e6,
            "gross": gross, "net": net,
            "entry_commission": entry_commission,
            "exit_commission": exit_commission,
            "entry_slip": p.entry_price - p.entry_decision_price,
            "exit_slip": raw_price - exit_price,
            "overnight": self.overnight,
            "stop_path": list(p.stop_path),
        }
        self.trades.append(t)
        self._audit({"ev": "EXIT", "ts": t["exit_ts"], "bar": p.signal_bar,
                     "reason": reason, "net": net, "raw": raw_price,
                     "mfe": p.mfe, "mae": p.mae})
        self.last_exit_us = ts_us
        self.pos = None

    def _audit(self, ev):
        if self.audit_hook:
            self.audit_hook(ev)

    # ------------------------------------------------------------- decisions
    def _bar_decision(self, bar: dict, bars_before: int):
        """Evaluate the entry signal ON THE COMPLETED bar (excluded from
        lookback).  Returns (fire, record)."""
        N = self.lookback
        prev_highs = self.bar_highs[:-1][-N:] if bars_before >= 1 else []
        n_prev = len(prev_highs)
        hh = max(prev_highs) if prev_highs else None
        mst_dir = self.mst.direction
        macd = self.macd.preview(bar["close"])
        warmed = (self.mst.atr is not None
                  and self.macd.signal_ema is not None
                  and len(self.bar_closes) >= 26)
        # committed-state lines (a second preview() of the same bar would
        # advance the ATR EMA one extra step — use the committed finals)
        rec = {
            "bar": bar["h"], "day": bar["day"],
            "close_ts": us_to_msk_iso(bar["close_ts_us"]),
            "close": bar["close"], "high": bar["high"], "low": bar["low"],
            "mst_dir": mst_dir,
            "mst_line": (self.mst.final_lower if mst_dir == 1
                         else self.mst.final_upper),
            "bst_dir": self.bst.direction,
            "bst_line": (self.bst.final_lower if self.bst.direction == 1
                         else self.bst.final_upper),
            "macd_hist": macd["hist"], "prev_max_high_N": hh,
            "n_prev_bars": n_prev, "warmed": warmed,
        }
        fire = False
        if self.family == "F4":
            fire = bool(warmed and mst_dir == 1 and hh is not None
                        and bar["close"] > hh)
        elif self.family == "F1":
            mid_prov = (bar["high"] + bar["low"]) / 2.0
            fire = bool(warmed and self.prev_bst_dir == 1 and mst_dir == 1
                        and macd["macd"] > macd["signal"]
                        and bar["close"] > mid_prov)
        rec["fire"] = fire
        # ---- filters (computed for EVERY decision so records share keys)
        fv = self._filter_values(bar)
        rec.update({f"flt_{k}": v for k, v in fv.items()})
        if fire:
            ok, failed = self._filters_pass({**fv, "close": bar["close"]})
            rec["filters_failed"] = ";".join(failed)
            fire = fire and ok
        else:
            rec["filters_failed"] = None
        rec["fire_after_filters"] = fire
        self.decisions.append(rec)
        return fire, rec

    # ---------------------------------------------------------------- day run
    def run_day(self, day: str):
        """Process one session day (ticks).  The sim keeps indicator and
        position state across days (warmup once, positions carry if
        overnight=True)."""
        ts_us, price, _qty = load_batches(day)
        bt = batches_from_ticks(ts_us, price)
        n = len(bt["b_ts"])
        bl, bh, bc = bt["b_low"], bt["b_high"], bt["b_close"]
        bts = bt["b_ts"]
        i = 0
        while i < n:
            # ---- hour boundary: first batch of a new hour completes the
            #      previous bar -> commit + decision on it, then entry on
            #      THIS batch (the first batch after bar close).
            ts_us_i = int(bts[i])
            hour_i = (ts_us_i // 1_000_000 + MSK_OFF) // 3600
            if self.cur_bar is not None and hour_i != self.cur_bar["hour_num"]:
                bar = self.cur_bar
                self._feed_bar(bar)
                self._all_bars_meta.append(bar)
                fire, rec = self._bar_decision(bar, len(self.bar_keys) - 1)
                self.cur_bar = None
                sod = sec_of_day_msk(ts_us_i)
                cutoff_ok = (self.entry_cutoff_sec is None
                             or sod <= self.entry_cutoff_sec)
                if fire and self.pos is None and sod < SESSION_END and cutoff_ok:
                    if self.last_exit_us is None or \
                            (ts_us_i - self.last_exit_us) / 1e6 >= 60:
                        # V6.2-faithful: BST initial stop uses the ENTRY
                        # batch preview (in-progress new-hour bar, batch i)
                        bs = self.bst.preview(float(bh[i]), float(bl[i]),
                                              float(bc[i]))
                        atr10 = self._atr10_h1()
                        self._open(int(bar["close_ts_us"]), bar["h"],
                                   ts_us_i, float(bc[i]), bs["line"], atr10,
                                   rec, signal_mode="bar_close")
                    else:
                        self.rejected.append({"reason": "cooldown",
                                              "ts": ts_us_i})
                elif fire and not cutoff_ok:
                    self.rejected.append({"reason": "entry_cutoff",
                                          "ts": ts_us_i})
                elif fire and self.pos is not None:
                    self.rejected.append({"reason": "position_open",
                                          "ts": ts_us_i})
                elif fire and sod >= SESSION_END:
                    self.rejected.append({"reason": "after_session_end",
                                          "ts": ts_us_i})
            # ---- start new in-progress bar
            if self.cur_bar is None:
                self.cur_bar = {"h": f"{day} {hour_i % 24:02d}",
                                "day": day, "hour_num": hour_i,
                                "o": float(bc[i]), "high": float(bh[i]),
                                "low": float(bl[i]), "close": float(bc[i]),
                                "close_ts_us": ts_us_i, "n_ticks": 0,
                                "first_batch_idx": i}
                # intrabar gate/level frozen at bar start (causal: only
                # committed bars BEFORE this bar are used)
                N = self.lookback
                prev_highs = self.bar_highs[-N:]
                self.cur_bar_level = max(prev_highs) \
                    if len(prev_highs) >= N else None
                self.cur_bar_gate = bool(
                    self.mst.atr is not None
                    and self.macd.signal_ema is not None
                    and len(self.bar_closes) >= 26
                    and self.mst.direction == 1)
                if self.cur_bar_gate and self.filters:
                    fv = self._filter_values({
                        "close": self.bar_closes[-1],
                        "high": self.bar_highs[-1], "low": self.bar_lows[-1]})
                    ok, _ = self._filters_pass({**fv,
                                                "close": self.bar_closes[-1]})
                    self.cur_bar_gate = ok
            else:
                if bh[i] > self.cur_bar["high"]:
                    self.cur_bar["high"] = float(bh[i])
                if bl[i] < self.cur_bar["low"]:
                    self.cur_bar["low"] = float(bl[i])
                self.cur_bar["close"] = float(bc[i])
            self.cur_bar["close_ts_us"] = ts_us_i
            self.cur_bar["n_ticks"] += 1
            # ---- session-end close (intraday mode only), before stop test
            sod_i = sec_of_day_msk(ts_us_i)
            if not self.overnight and self.pos is not None and sod_i >= SESSION_END:
                self._close(ts_us_i, float(bc[i]), "SESSION_END")
            # ---- stop test vs the previously active stop (entry batch of a
            #      fresh position is never tested)
            if self.pos is not None and self.pos.entry_ts_us != ts_us_i:
                p = self.pos
                if bl[i] <= p.stop:
                    raw_fill = min(p.stop, float(bl[i]))
                    self._close(ts_us_i, raw_fill, p.stop_type)
                else:
                    new_mfe = max(p.mfe, (bh[i] - p.entry_price) / p.entry_price)
                    new_mae = min(p.mae, (bl[i] - p.entry_price) / p.entry_price)
                    if new_mfe > p.mfe:
                        p.mfe_ts = us_to_msk_iso(ts_us_i)
                    if new_mae < p.mae:
                        p.mae_ts = us_to_msk_iso(ts_us_i)
                    p.mfe, p.mae = new_mfe, new_mae
                    p.peak = max(p.peak, float(bh[i]))
                    self._trailing_update(ts_us_i, float(bc[i]))
            # ---- intrabar breakout entry (entry_mode="intrabar_breakout"):
            #      gate state frozen at bar start (MST dir + level from
            #      committed bars BEFORE the in-progress bar); the first
            #      batch whose HIGH crosses the level triggers the entry at
            #      that batch close (market order after the print).  The
            #      entry batch is not stop-tested (handled above by the
            #      entry_ts_us check on the NEXT batch).
            elif (self.entry_mode == "intrabar_breakout"
                  and self.cur_bar_gate and self.pos is None
                  and sod_i < SESSION_END and self.cur_bar_level is not None):
                cutoff_ok2 = (self.entry_cutoff_sec is None
                              or sod_i <= self.entry_cutoff_sec)
                cd_ok = (self.last_exit_us is None or
                         (ts_us_i - self.last_exit_us) / 1e6 >= 60)
                if cutoff_ok2 and cd_ok and float(bh[i]) > self.cur_bar_level:
                    bs = self.bst.preview(float(bh[i]), float(bl[i]),
                                          float(bc[i]))
                    atr10 = self._atr10_h1()
                    self._open(int(ts_us_i), self.cur_bar["h"],
                               ts_us_i, float(bc[i]), bs["line"], atr10,
                               {"mode": "intrabar_breakout",
                                "level": self.cur_bar_level,
                                "bar": self.cur_bar["h"]},
                               signal_mode="intrabar_breakout")
            i += 1
        # day end: in overnight mode the in-progress bar is committed when the
        # next day's first batch arrives (handled by hour change); nothing to
        # do here.  Intraday positions were already closed at SESSION_END.

    def _trailing_update(self, ts_us, b_close):
        """A1/A2/A3 ATR-trailing ratchet — VERBATIM port of V6.2 exit_manager
        k in (A1,A2,A3): activation on batch CLOSE >= entry*(1+0.0050);
        candidate stop = peak - atr_mult * ATR10(H1) (absolute distance);
        ratchet-only (never decreases)."""
        if self.variant == "X1" or self.pos is None:
            return
        p = self.pos
        if not p.ts_active and b_close >= p.entry_price * (1 + 0.0050):
            p.ts_active = True
            p.first_stop_activation_ts = us_to_msk_iso(ts_us)
        if p.ts_active:
            atr10 = self._atr10_h1()
            if atr10 is not None:
                mult = {"A1": 1.5, "A2": 2.0, "A3": 2.5}[self.variant]
                cand = p.peak - mult * atr10
                if cand > p.stop:
                    p.stop = cand
                    p.stop_type = "ATR_TRAILING_STOP"
                    p.stop_path.append((ts_us, cand, p.stop_type))

    # --------------------------------------------------------------- finish
    def finish(self, last_day: str):
        """Force-close any open position at the last tick of the last day
        (end of research window) — booked as WINDOW_END."""
        if self.pos is None:
            return
        ts_us, price, _ = load_batches(last_day)
        self._close(int(ts_us[-1]), float(price[-1]), "WINDOW_END")


# =========================================================================
# Metrics
# =========================================================================
def metrics_from_trades(trades: list) -> dict:
    if not trades:
        return {"trades": 0, "net_pnl": 0.0, "gross_pnl": 0.0, "pf": None,
                "winrate": None, "expectancy": None, "max_dd": 0.0,
                "max_losing_streak": 0, "avg_duration_h": None,
                "overnight_share": 0.0}
    nets = np.array([t["net"] for t in trades], float)
    wins = nets[nets > 0]
    losses = nets[nets <= 0]
    gross_w = float(wins.sum())
    gross_l = float(-losses.sum())
    cum = np.cumsum(nets)
    dd = cum - np.maximum.accumulate(np.r_[0.0, cum])[:-1] if len(cum) else np.array([0.0])
    streak = best = 0
    for x in nets:
        streak = streak + 1 if x <= 0 else 0
        best = max(best, streak)
    return {
        "trades": len(trades),
        "net_pnl": float(nets.sum()),
        "gross_pnl": float(sum(t["gross"] for t in trades)),
        "pf": (gross_w / gross_l) if gross_l > 0 else None,
        "winrate": float((nets > 0).mean()),
        "expectancy": float(nets.mean()),
        "max_dd": float(-dd.min()) if len(dd) else 0.0,
        "max_losing_streak": best,
        "avg_duration_h": float(np.mean([t["duration_sec"] for t in trades]) / 3600),
        "overnight_share": float(np.mean([t["overnight"] for t in trades])),
    }


def trades_to_dicts(sim: H1Sim) -> list:
    out = []
    for t in sim.trades:
        d = dict(t)
        d.pop("stop_path", None)
        out.append(d)
    return out

"""V6.2 day simulator — entry rules imported VERBATIM from V6.1 (frozen),
exit management pluggable (ExitManager), full batch-order parity with
v61_engine._process_batch (certified by tests/test_v62.py::Certification).

Order of batch processing (ТЗ §12 and V6.1 parity):
  1. take the batch (equal-timestamp tick group, file order preserved)
  2. bar bookkeeping (minute change -> commit bar)
  3. session-end forced close (>= 22:59 MSK) at batch close
  4. indicator previews on the current (partial) bar
  5. stop test: batch LOW vs the PREVIOUSLY active stop (entry batch of an
     open position is never tested; a NEW stop never applies retroactively)
  6. if survived: MFE/MAE/peak update, then exit management update
  7. entry decision if flat (signal + validity + cooldown)
  8. entry-batch MFE reset (pre-entry extremes excluded)

Modes:
  run_day(dd)          — sequential single-position trading (Mode B)
  record_signals(dd)   — signal stream freezing (Mode A): every batch's
                         family signal recorded (exit-independent) with
                         spacing >= cooldown_sec between recorded signals;
                         invalid-stop signals recorded as rejections.

Families supported (exact V6.1 ALL-fix semantics):
  F1 (mid=prov)  — BST flip up + MST up + MACD bull + close>bar-mid
  F4 (lookback)  — MST up + close > max(high of last N committed bars)
  F5             — MST up >= 30min + BST up + pullback touch & reclaim
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np

from data_io import (MSK, SESSION_END, DayData, load_candles, prior_trading_days)
from exit_manager import (ExitManager, Position, VARIANTS, initial_stop,
                          protocol_stop, round_step_down)

UTC = timezone.utc
# V6.2.2 FIX (defect #1): the delivered V6.2.1 layout has NO
# vkco_robust_research_v6_1/engine, so the hardcoded parents[2] path import
# failed there.  Import the ORIGINAL v61_engine when it is available
# (repo-root layouts); otherwise fall back to engine/v61_indicators.py —
# a verbatim copy of the same classes (parity is tested).
try:  # pragma: no cover - branch depends on layout
    from v61_engine import SuperTrend, MACD, EMA  # type: ignore  # noqa: E402
    V61_INDICATORS_SOURCE = "v61_engine"
except ImportError:  # delivered/nested layout
    from v61_indicators import SuperTrend, MACD, EMA  # type: ignore  # noqa: E402
    V61_INDICATORS_SOURCE = "v61_indicators"

ENTRY_FAMILIES = {
    "F1_a":      {"family": "F1", "mid": "prov", "exit_kind": "X0",
                  "cooldown_sec": 60},
    "F4_n60_x1": {"family": "F4", "lookback": 60, "exit_kind": "X1",
                  "cooldown_sec": 60},
    "F5_a_x1":   {"family": "F5", "exit_kind": "X1", "cooldown_sec": 60},
}


class DaySim:
    """Sequential single-position simulator with pluggable exits."""

    def __init__(self, family_cfg: dict, stop_policy: str, variant_name: str,
                 cost_mult: float = 1.0, warmup_days: Optional[list] = None,
                 variant_params: Optional[dict] = None):
        self.fam = family_cfg
        self.stop_policy = stop_policy
        self.variant = variant_name
        # merge: canonical variant defaults + explicit overrides (the
        # candidate-space params carry only tuned knobs, not 'kind')
        self.params = dict(VARIANTS[variant_name])
        if variant_params:
            self.params.update(variant_params)
        self.commission = 0.0005 * cost_mult
        self.slippage = 0.0002 * cost_mult
        self.mgr = ExitManager(self.params, self.commission, self.slippage)
        warm = warmup_days or []
        # --- indicator state (V6.1 objects, warmup from candles)
        self.mst = SuperTrend(20, 4.0)
        self.bst = SuperTrend(10, 3.0)
        self.macd = MACD(12, 26, 9)
        # bar history from warmup (warmup_hist_fix semantics)
        self.bar_highs: list = []
        self.bar_lows: list = []
        self.bar_closes: list = []
        for d in warm:
            rows = load_candles(d)
            if rows is None:
                continue
            for r in rows:
                ms = self.mst.preview(r["high"], r["low"], r["close"])
                bs = self.bst.preview(r["high"], r["low"], r["close"])
                self.macd.preview(r["close"])
                self.mst.commit(r["close"], ms)
                self.bst.commit(r["close"], bs)
                self.macd.commit(r["close"])
                self.bar_highs.append(r["high"])
                self.bar_lows.append(r["low"])
                self.bar_closes.append(r["close"])
        # live state
        self.prev_bst_dir = self.bst.direction
        self.mst_up_since: Optional[datetime] = None
        self.position: Optional[Position] = None
        self.trades: list = []
        self.last_exit_ts: Optional[datetime] = None
        self.rejected_entries: list = []
        self.signals: list = []
        self._cur_minute = None
        self._cur_high = self._cur_low = self._cur_close = None
        self._prev_batch_close_below_bst = False   # reclaim state (V6.1 fix)

    # ---------------------------------------------------------------- helpers
    def _commit_bar(self):
        ms = self.mst.preview(self._cur_high, self._cur_low, self._cur_close)
        bs = self.bst.preview(self._cur_high, self._cur_low, self._cur_close)
        self.macd.preview(self._cur_close)
        self.mst.commit(self._cur_close, ms)
        self.bst.commit(self._cur_close, bs)
        self.macd.commit(self._cur_close)
        self.bar_highs.append(self._cur_high)
        self.bar_lows.append(self._cur_low)
        self.bar_closes.append(self._cur_close)
        self.prev_bst_dir = bs["direction"]
        if len(self.bar_highs) > 400:
            self.bar_highs = self.bar_highs[-400:]
            self.bar_lows = self.bar_lows[-400:]
            self.bar_closes = self.bar_closes[-400:]

    def _current_atr10(self):
        """ATR(10) over the last 10 COMMITTED 1m bars (causal)."""
        n = len(self.bar_closes)
        if n < 10:
            return None
        trs = []
        for k in range(n - 10, n):
            h, l = self.bar_highs[k], self.bar_lows[k]
            pc = self.bar_closes[k - 1] if k > 0 else None
            trs.append(h - l if pc is None else max(h - l, abs(h - pc), abs(l - pc)))
        return sum(trs) / 10.0

    def _swing_low(self, nbars=5):
        if len(self.bar_lows) < nbars:
            return None
        return min(self.bar_lows[-nbars:])

    # ------------------------------------------------------------- signal core
    def _signal(self, ts: datetime, b_close, b_high, b_low, bs,
                mst_dir, bst_dir, macd_bull, bst_flip_up) -> bool:
        fam = self.fam["family"]
        if fam == "F1":
            mid_prov = (self._cur_high + self._cur_low) / 2.0
            return bool(bst_flip_up and mst_dir == 1 and macd_bull
                        and b_close > mid_prov)
        if fam == "F2":
            mid_on = self.fam.get("mid", True)
            macd_on = self.fam.get("macd", False)
            mid_prov = (self._cur_high + self._cur_low) / 2.0
            return bool(bst_flip_up and mst_dir == 1
                        and (b_close > mid_prov if mid_on else True)
                        and (macd_bull if macd_on else True))
        if fam == "F3":
            if bst_dir == 1 and not bst_flip_up and mst_dir == 1:
                prev_below = self._prev_batch_close_below_bst
                sig = prev_below and b_close > bs["line"]
                if sig and self.fam.get("macd", False):
                    sig = bool(macd_bull)
                return bool(sig)
            return False
        if fam == "F4":
            N = self.fam.get("lookback", 20)
            if mst_dir == 1 and len(self.bar_highs) >= N:
                hh = max(self.bar_highs[-N:])
                return b_close > hh
            return False
        if fam == "F5":
            if (mst_dir == 1 and self.mst_up_since is not None
                    and (ts - self.mst_up_since).total_seconds() >= 1800
                    and bst_dir == 1):
                return bool(b_low <= bs["line"] and b_close > bs["line"])
            return False
        if fam == "F8_v3":
            return bool(bst_flip_up and mst_dir == 1 and macd_bull)
        raise ValueError(f"family {fam} not supported in V6.2 sim")

    # ------------------------------------------------------- common day driver
    def _iterate(self, dd: DayData, mode: str):
        """Shared batch loop; mode 'seq' trades, mode 'record' freezes signals."""
        nb = dd.n_batches
        spacing = self.fam.get("cooldown_sec", 60)
        last_recorded_ts: Optional[datetime] = None
        for i in range(nb):
            ts_us = int(dd.b_ts[i])
            ts = datetime.fromtimestamp(ts_us / 1_000_000.0, tz=UTC)
            loc = ts.astimezone(MSK)
            b_low = float(dd.b_low[i])
            b_high = float(dd.b_high[i])
            b_close = float(dd.b_close[i])
            ts_iso = ts.isoformat()
            # 1-2. bar bookkeeping (a batch never spans minutes)
            m = loc.replace(second=0, microsecond=0, tzinfo=None)
            if self._cur_minute is None or m != self._cur_minute:
                if self._cur_minute is not None:
                    self._commit_bar()
                self._cur_minute = m
                self._cur_high, self._cur_low, self._cur_close = b_high, b_low, b_close
            else:
                if b_high > self._cur_high:
                    self._cur_high = b_high
                if b_low < self._cur_low:
                    self._cur_low = b_low
                self._cur_close = b_close
            t_local = loc.time().replace(tzinfo=None)
            # 3. session-end forced close (before stop test — V6.1 parity)
            if mode == "seq" and self.position is not None and t_local >= SESSION_END:
                self._close_position(ts_us, ts_iso, b_close, "SESSION_END")
            # 4. previews
            ms = self.mst.preview(self._cur_high, self._cur_low, self._cur_close)
            bs = self.bst.preview(self._cur_high, self._cur_low, self._cur_close)
            mc = self.macd.preview(self._cur_close)
            mst_dir, bst_dir = ms["direction"], bs["direction"]
            macd_bull = ((mc["macd"] > mc["signal"])
                         if self.macd.signal_ema is not None else None)
            warmed = (self.mst.atr is not None and self.macd.signal_ema is not None
                      and len(self.bar_closes) >= 26)
            bst_flip_up = bst_dir == 1 and self.prev_bst_dir == -1
            if mst_dir == 1 and self.mst_up_since is None:
                self.mst_up_since = ts
            elif mst_dir != 1:
                self.mst_up_since = None
            in_session = t_local < SESSION_END
            if mode == "seq":
                # 5. stop test against the previously active stop
                if self.position is not None:
                    pos = self.position
                    if b_low <= pos.stop:
                        raw_fill = min(pos.stop, b_low)
                        self._close_position(ts_us, ts_iso, raw_fill, pos.stop_type)
                    else:
                        new_mfe = max(pos.mfe, (b_high - pos.entry_price) / pos.entry_price)
                        new_mae = min(pos.mae, (b_low - pos.entry_price) / pos.entry_price)
                        if new_mfe > pos.mfe:
                            pos.mfe_ts = ts_iso
                        if new_mae < pos.mae:
                            pos.mae_ts = ts_iso
                        pos.mfe, pos.mae = new_mfe, new_mae
                        pos.peak = max(pos.peak, b_high)
                        self.mgr.on_batch(pos, ts_us, ts_iso, b_close, b_high, b_low,
                                          atr10=self._current_atr10(),
                                          swing_low=self._swing_low())
                # 6-7. entry decision
                if self.position is None and warmed and in_session:
                    self._maybe_enter(i, ts_us, ts, ts_iso, b_close, b_high, b_low,
                                      bs, mst_dir, bst_dir, macd_bull, bst_flip_up)
            else:  # record mode: exit-independent signal stream (no stop policy!)
                if warmed and in_session:
                    sig = self._signal(ts, b_close, b_high, b_low, bs,
                                       mst_dir, bst_dir, macd_bull, bst_flip_up)
                    if sig:
                        spaced = (last_recorded_ts is None or
                                  (ts - last_recorded_ts).total_seconds() >= spacing)
                        if spaced:
                            last_recorded_ts = ts
                            self.signals.append({
                                "batch_idx": i, "ts": ts_iso, "ts_us": ts_us,
                                "signal_price": b_close,
                                "bst_line": bs["line"], "bst_atr10": bs.get("atr"),
                                "mst_atr20": ms.get("atr"),
                            })
            # 8. reclaim state tracks the PREVIOUS batch close vs BST (V6.1)
            self._prev_batch_close_below_bst = bool(
                bst_dir is not None and bs["line"] is not None
                and b_close < bs["line"])
        # day end: commit final partial bar; force-close at the last tick
        if self._cur_minute is not None:
            self._commit_bar()
        if mode == "seq" and self.position is not None:
            self._close_position(int(dd.ts_us[-1]), us_iso(int(dd.ts_us[-1])),
                                 float(dd.price[-1]), "SESSION_END")
        return self

    def run_day(self, dd: DayData) -> list:
        self._iterate(dd, "seq")
        return self.trades

    def record_signals(self, dd: DayData) -> list:
        self._iterate(dd, "record")
        return self.signals

    # ---------------------------------------------------------------- entries
    def _maybe_enter(self, batch_idx, ts_us, ts, ts_iso, b_close, b_high, b_low,
                     bs, mst_dir, bst_dir, macd_bull, bst_flip_up):
        sig = self._signal(ts, b_close, b_high, b_low, bs,
                           mst_dir, bst_dir, macd_bull, bst_flip_up)
        if not sig:
            return False
        cd = self.fam.get("cooldown_sec", 60)
        if self.last_exit_ts is not None \
                and (ts - self.last_exit_ts).total_seconds() < cd:
            return False
        fill = b_close * (1 + self.slippage)
        if self.stop_policy == "PROTOCOL":
            stop, defined = protocol_stop(self.fam.get("exit_kind", "X0"), fill,
                                          bs["line"])
            stop_type = ("FIXED_SL_X1" if self.fam.get("exit_kind") == "X1"
                         else "INITIAL_BST_SL")
        else:
            stop, defined = initial_stop(self.stop_policy, fill, b_close,
                                         bs["line"], bs.get("atr"))
            stop_type = {"BST": "INITIAL_BST_SL", "BST_ATR": "INITIAL_BST_ATR_SL",
                         "FIX08": "FIXED_SL_X1"}[self.stop_policy]
        if not defined or stop is None or stop >= fill:
            self.rejected_entries.append({
                "batch_idx": batch_idx, "ts": ts_iso, "policy": self.stop_policy,
                "reason": "invalid_stop", "stop": None if stop is None else round(stop, 4),
                "fill": round(fill, 4)})
            return False
        pos = Position(signal_ts=ts_iso, signal_batch_idx=batch_idx,
                       entry_ts=ts_iso, entry_batch_idx=batch_idx,
                       entry_price=fill, entry_decision_price=b_close,
                       initial_stop=stop, stop=stop, stop_type=stop_type,
                       entry_commission=fill * self.commission)
        pos.stop_path[0] = (ts_us, stop, stop_type)
        # V6.1 peak_fix: pre-entry extremes of the entry batch excluded
        pos.peak = max(pos.entry_price, b_close)
        pos.mfe = max(0.0, (pos.peak - pos.entry_price) / pos.entry_price)
        pos.mae = 0.0
        self.position = pos
        return True

    def _close_position(self, ts_us, ts_iso, raw_price, reason):
        pos = self.position
        pos.close_out(ts_us, ts_iso, raw_price, reason, self.commission, self.slippage)
        self.trades.append(pos)
        self.position = None
        self.last_exit_ts = datetime.fromisoformat(ts_iso)


def us_iso(us) -> str:
    return datetime.fromtimestamp(us / 1_000_000.0, tz=UTC).isoformat()


def trades_to_dicts(trades: list, keep_path: bool = False) -> list:
    out = []
    for t in trades:
        d = {
            "signal_ts": t.signal_ts, "entry_ts": t.entry_ts,
            "entry_price": round(t.entry_price, 4),
            "entry_decision_price": round(t.entry_decision_price, 4),
            "initial_stop": round(t.initial_stop, 4),
            "final_stop": round(t.stop, 4),
            "exit_ts": t.exit_ts, "exit_price": round(t.exit_price, 4),
            "exit_raw_price": (round(t.exit_raw_price, 4)
                               if t.exit_raw_price is not None else None),
            "exit_reason": t.exit_reason,
            "first_stop_activation_ts": t.first_stop_activation_ts,
            "be_ts": t.be_ts, "trail_ts": t.trail_ts,
            "mfe_pct": round(t.mfe * 100, 4), "mae_pct": round(t.mae * 100, 4),
            "mfe_ts": t.mfe_ts, "mae_ts": t.mae_ts,
            "gross": round(t.gross, 5), "net": round(t.net, 5),
            "commission": round(t.entry_commission + t.exit_commission, 5),
            "entry_commission": round(t.entry_commission, 5),
            "exit_commission": round(t.exit_commission, 5),
            "entry_slip": round(t.entry_slip_cost, 5),
            "exit_slip": round(t.exit_slip_cost, 5),
            "duration_sec": t.duration_sec,
        }
        if keep_path:
            d["stop_path"] = t.stop_path
        out.append(d)
    return out

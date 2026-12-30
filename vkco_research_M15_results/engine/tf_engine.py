"""Multi-timeframe sequential simulator (Mode B) + signal freezer (Mode A).

Causality contract (ТЗ §3, §7 — enforced by tests/):
  * indicators are computed on CLOSED TF bars only; the current (partial)
    TF bar is NEVER used for signals before it closes;
  * a signal becomes known when the FIRST batch of the next TF bucket arrives
    (that batch triggers the commit of the just-closed bar);
  * entry fill = price of the FIRST tick of that trigger batch (file order
    within the batch) x (1+slip) for LONG / (1-slip) for SHORT —
    "первый доступный тик после формирования сигнала";
  * the entry batch is never stop-tested (V6.1 peak_fix parity);
  * stop tested against the PREVIOUSLY active stop (a new stop applies from
    the next batch, never retroactively);
  * stop fill = min(stop, batch_low)*(1-slip) LONG / max(stop, batch_high)
    *(1+slip) SHORT — gap-through filled at the market extreme (conservative);
  * same-timestamp batches keep (stable-sorted) file order; no invented order;
  * no overnight positions: force close at/after 22:59 MSK and at the last
    tick of the day;
  * cooldown between exit and the next entry (family param, V6.1: 60s).

Trading window: 07:00:00..22:59:59 MSK. Ticks before 07:00 (opening auction)
build bars but never generate signals/entries/fills.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import COOLDOWN_SEC_DEFAULT, COMMISSION_PER_SIDE, SLIPPAGE_PER_SIDE
from exits import ExitManager, Position, VARIANTS, initial_stop
from indicators import SuperTrend, MACD
from tf_data import build_batches, load_day_ticks

UTC = dt.timezone.utc
MSK = dt.timezone(dt.timedelta(hours=3))
SESSION_START_MIN = 7 * 60          # 07:00 MSK minute-of-day
SESSION_END_MIN = 22 * 60 + 59      # 22:59 MSK
TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60}


def us_iso(us: int) -> str:
    return dt.datetime.fromtimestamp(us / 1e6, tz=UTC).isoformat()


def us_iso_msk(us: int) -> str:
    return dt.datetime.fromtimestamp(us / 1e6, tz=MSK).isoformat()


def iso_to_msk(iso: str):
    """Human-facing journals use MSK wall time (data is MSK-labelled)."""
    if iso is None:
        return None
    return dt.datetime.fromisoformat(iso).astimezone(MSK).isoformat()


def _minute_of_day(ts_us: int) -> int:
    return int((ts_us // 1_000_000 // 60 + 180) % 1440)


class TFState:
    """Cross-day indicator + bar history state (TF bars, closed only)."""

    def __init__(self, mst_period=20, mst_factor=4.0, bst_period=10, bst_factor=3.0):
        self.mst = SuperTrend(mst_period, mst_factor)
        self.bst = SuperTrend(bst_period, bst_factor)
        self.macd = MACD(12, 26, 9)
        self.bar_highs: list = []
        self.bar_lows: list = []
        self.bar_closes: list = []
        self.prev_bst_dir = self.bst.direction
        self.mst_up_since: Optional[int] = None   # ts_us when MST became +1
        self.mst_down_since: Optional[int] = None  # ts_us when MST became -1
        self.atr10: Optional[float] = None        # causal ATR(10) over closed bars
        self._tr_list: list = []
        self.swing5: Optional[float] = None
        # per-day session vwap accumulators (from 07:00 MSK)
        self.day_pv = 0.0
        self.day_vol = 0
        self.day = None
        self.day_bars = 0
        self.tf_minutes = 5          # set by TFSim
        self.open_fired = False

    def commit_bar(self, high, low, close, end_ts_us):
        prev_bst_dir = self.bst.direction       # direction as of PREVIOUS bar
        self.mst.commit(close, self.mst.preview(high, low, close))
        self.bst.commit(close, self.bst.preview(high, low, close))
        self.macd.commit(close)
        self.bar_highs.append(high)
        self.bar_lows.append(low)
        self.bar_closes.append(close)
        if len(self.bar_highs) > 500:
            self.bar_highs = self.bar_highs[-500:]
            self.bar_lows = self.bar_lows[-500:]
            self.bar_closes = self.bar_closes[-500:]
        n = len(self.bar_closes)
        pc = self.bar_closes[-2] if n >= 2 else None
        tr = high - low if pc is None else max(high - low, abs(high - pc), abs(low - pc))
        self._tr_list.append(tr)
        if len(self._tr_list) > 30:
            self._tr_list = self._tr_list[-30:]
        if n >= 10:
            self.atr10 = sum(self._tr_list[-10:]) / 10.0
        if n >= 5:
            self.swing5 = min(self.bar_lows[-5:])
        self.prev_bst_dir = prev_bst_dir
        if self.mst.direction == 1 and self.mst_up_since is None:
            self.mst_up_since = end_ts_us
        elif self.mst.direction != 1:
            self.mst_up_since = None
        if self.mst.direction == -1 and self.mst_down_since is None:
            self.mst_down_since = end_ts_us
        elif self.mst.direction != -1:
            self.mst_down_since = None

    def warmed(self) -> bool:
        return (self.mst.atr is not None and self.macd.signal_ema is not None
                and len(self.bar_closes) >= 26)


def family_signal(state: TFState, fam: str, bar: dict, params: dict,
                  side: int = 1) -> bool:
    """Family rule evaluated on a JUST-CLOSED TF bar (all info closed).
    LONG (side=1) per V6.1; SHORT (side=-1) is the documented mirror
    (ТЗ §13: stops mirrored, trends mirrored)."""
    b_close, b_high, b_low = float(bar["close"]), float(bar["high"]), float(bar["low"])
    mst_dir = state.mst.direction
    bst_dir = state.bst.direction
    if fam == "F4":
        # V6.1 semantics: signal close beyond the extreme of the previous N
        # bars in the trend direction (LONG: max high, SHORT: min low).
        N = params.get("lookback", 60)
        if side == 1:
            if mst_dir == 1 and len(state.bar_highs) >= N + 1:
                hh = max(state.bar_highs[-N - 1:-1])
                return b_close > hh
            return False
        else:
            if mst_dir == -1 and len(state.bar_lows) >= N + 1:
                ll = min(state.bar_lows[-N - 1:-1])
                return b_close < ll
            return False
    if fam == "F5":
        if side == 1:
            if (mst_dir == 1 and state.mst_up_since is not None
                    and (int(bar["last_ts"]) - state.mst_up_since) >= 1800
                    and bst_dir == 1):
                line = state.bst.final_lower  # BST line (dir==1)
                return bool(b_low <= line and b_close > line)
            return False
        else:
            if (mst_dir == -1 and state.mst_down_since is not None
                    and (int(bar["last_ts"]) - state.mst_down_since) >= 1800
                    and bst_dir == -1):
                line = state.bst.final_upper  # BST line (dir==-1)
                return bool(b_high >= line and b_close < line)
            return False
    if fam == "F1":
        mid = (b_high + b_low) / 2.0
        mc = state.macd
        macd_bull = (mc.ema_fast - mc.ema_slow) > mc.signal_ema
        flip_up = (state.prev_bst_dir == -1 and bst_dir == 1)
        flip_dn = (state.prev_bst_dir == 1 and bst_dir == -1)
        if side == 1:
            return bool(flip_up and mst_dir == 1 and macd_bull and b_close > mid)
        return bool(flip_dn and mst_dir == -1 and not macd_bull and b_close < mid)
    if fam == "F2":   # control: BST flip + MST up (no MACD, no mid)
        flip_up = (state.prev_bst_dir == -1 and bst_dir == 1)
        flip_dn = (state.prev_bst_dir == 1 and bst_dir == -1)
        if side == 1:
            return bool(flip_up and mst_dir == 1)
        return bool(flip_dn and mst_dir == -1)
    if fam == "OPEN":
        # deterministic session-entry hypothesis (H-OPEN): the first TF bar
        # whose CLOSE is at/after 10:00 MSK — no indicator condition; tests
        # the generic stop+session-end structure (ТЗ §10, §12)
        if getattr(state, "open_fired", False):
            return False
        if bar["bar_minute"] + state.tf_minutes >= 600:
            state.open_fired = True
            return True
        return False
    raise ValueError(f"unknown family {fam}")


class TFSim:
    """Sequential single-position simulator on a chosen timeframe (Mode B)."""

    def __init__(self, tf: str, family_cfg: dict, cost_mult: float = 1.0,
                 side: int = 1, variant_params: Optional[dict] = None,
                 mst_period=20, mst_factor=4.0, bst_period=10, bst_factor=3.0,
                 forced_signal_bars=None, filter_tf: Optional[str] = None):
        assert side in (1, -1)
        self.forced_signal_bars = forced_signal_bars
        # Optional higher-timeframe filter (ТЗ §26 q18: старший ТФ — фильтр,
        # младший — вход).  Filter bars built from the SAME tick stream;
        # its MST direction must match the trade side at the LTF bar commit.
        self.filter_tf = filter_tf
        self.filter_state = TFState(mst_period, mst_factor, bst_period, bst_factor) \
            if filter_tf else None
        self._f_cur_bar_id = None
        self._f_cur = None
        self.tf = tf
        self.side = side
        self.fam = family_cfg
        self.stop_policy = family_cfg.get("stop_policy", "FIX08")
        self.variant = family_cfg.get("exit_kind", "X1")
        self.params = dict(VARIANTS[self.variant])
        if variant_params:
            self.params.update(variant_params)
        self.commission = COMMISSION_PER_SIDE * cost_mult
        self.slippage = SLIPPAGE_PER_SIDE * cost_mult
        self.mgr = ExitManager(self.params, self.commission, self.slippage)
        self.state = TFState(mst_period, mst_factor, bst_period, bst_factor)
        self.state.tf_minutes = TF_MIN[tf]
        self.cooldown_sec = family_cfg.get("cooldown_sec", COOLDOWN_SEC_DEFAULT)
        self.position: Optional[Position] = None
        self.trades: list = []
        self.signals: list = []       # frozen signals (record_only mode)
        self.rejected: list = []
        self.cooldown_until: Optional[int] = None
        self._cur_bar_id: Optional[int] = None
        self._cur: Optional[dict] = None
        self._pending_signal: Optional[dict] = None
        self.last_signal_bar_end: Optional[int] = None

    # ------------------------------------------------------------ bars
    def _start_bar(self, bar_id, b_ts, o, h, l, c, q, pv):
        self._cur_bar_id = bar_id
        self._cur = dict(bar_id=bar_id, open=o, high=h, low=l, close=c,
                         qty=q, pv=pv, first_ts=int(b_ts), last_ts=int(b_ts))

    def _update_bar(self, b_ts, o, h, l, c, q, pv):
        cur = self._cur
        if h > cur["high"]:
            cur["high"] = h
        if l < cur["low"]:
            cur["low"] = l
        cur["close"] = c
        cur["qty"] += q
        cur["pv"] += pv
        cur["last_ts"] = int(b_ts)

    def _commit_current_bar(self) -> dict:
        cur = self._cur
        bar = dict(bar_id=cur["bar_id"],
                   bar_minute=cur["bar_id"] * TF_MIN[self.tf],
                   open=cur["open"], high=cur["high"],
                   low=cur["low"], close=cur["close"], qty=cur["qty"],
                   pv=cur["pv"], first_ts=cur["first_ts"], last_ts=cur["last_ts"])
        self._cur = None
        self._cur_bar_id = None
        return bar

    def _eval_signal(self, bar: dict, batch_idx: int = -1, date: str = None):
        """Commit indicators on the closed bar; evaluate the family rule;
        schedule the entry at the NEXT batch (the caller's current batch)."""
        st = self.state
        st.commit_bar(bar["high"], bar["low"], bar["close"], bar["last_ts"])
        st.day_bars += 1
        fam = self.fam["family"]
        if fam == "RAND":
            sig = (self.forced_signal_bars is not None and date is not None
                   and bar["bar_id"] in self.forced_signal_bars.get(date, set()))
        else:
            sig = family_signal(st, fam, bar, self.fam, side=self.side)
            if sig and self.filter_tf is not None:
                # filter: HTF MST direction must match the trade side
                sig = (self.filter_state.mst.direction == self.side)
        # always freeze the evaluated bar state (exit-independent stream)
        line = st.bst.final_lower if st.bst.direction == 1 else st.bst.final_upper
        self.signals.append(dict(
            day=date, bar_id=int(bar["bar_id"]), commit_batch_idx=batch_idx,
            bar_last_ts=int(bar["last_ts"]), ts_iso=us_iso(int(bar["last_ts"])),
            bar_minute=int(bar["bar_id"]), signal_price=float(bar["close"]),
            bst_line=line, bst_atr=st.bst.atr, mst_atr=st.mst.atr,
            atr10=st.atr10, swing5=st.swing5, sig=int(bool(sig)),
            mst_dir=st.mst.direction, bst_dir=st.bst.direction,
            day_pv=st.day_pv, day_vol=st.day_vol,
        ))
        if not sig:
            return
        self._pending_signal = dict(
            side=self.side, ts_iso=us_iso(int(bar["last_ts"])),
            bar_last_ts=int(bar["last_ts"]), bst_line=line, bst_atr=st.bst.atr)
        self.last_signal_bar_end = int(bar["last_ts"])

    # ------------------------------------------------------------ trades
    def _close_position(self, ts_us: int, raw_price: float, reason: str):
        pos = self.position
        pos.close_out(ts_us, us_iso(ts_us), raw_price, reason,
                      self.commission, self.slippage)
        self.trades.append(pos)
        self.position = None
        self.cooldown_until = ts_us + self.cooldown_sec * 1_000_000

    def _try_enter(self, i, ts_us, b_open):
        side = self.side
        fill = b_open * (1 + self.slippage * side)
        ps = self._pending_signal
        stop, defined = initial_stop(self.stop_policy, side, fill,
                                     ps.get("bst_line"), ps.get("bst_atr"))
        self._pending_signal = None
        if not defined or stop is None:
            self.rejected.append(dict(ts=us_iso(ts_us), reason="stop_undefined"))
            return
        valid = (stop < fill) if side == 1 else (stop > fill)
        if not valid:
            self.rejected.append(dict(ts=us_iso(ts_us), reason="invalid_stop"))
            return
        self.position = Position(
            side=side, signal_ts=ps["ts_iso"],
            signal_batch_idx=ps.get("bar_last_batch", -1),
            entry_ts=us_iso(ts_us), entry_batch_idx=i,
            entry_price=fill, entry_decision_price=b_open,
            initial_stop=stop, stop=stop,
            stop_type={"BST": "INITIAL_BST_SL", "BST_ATR": "INITIAL_BST_ATR_SL",
                       "FIX08": "FIXED_SL"}[self.stop_policy],
            entry_commission=fill * self.commission)

    # ------------------------------------------------------------ day loop
    def run_day(self, date: str) -> list:
        d = load_day_ticks(date)
        if d is None or len(d[0]) == 0:
            return self.trades
        ts, price, qty, _ = d
        b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv = build_batches(ts, price, qty)
        tfm = TF_MIN[self.tf]
        nb = len(b_ts)
        st = self.state
        if st.day != date:
            st.day = date
            st.day_pv = 0.0
            st.day_vol = 0
            st.day_bars = 0
            st.open_fired = False
        self._pending_signal = None

        for i in range(nb):
            ts_us = int(b_ts[i])
            mod = _minute_of_day(ts_us)
            bar_id = mod // tfm
            in_window = SESSION_START_MIN <= mod <= SESSION_END_MIN
            # session vwap accumulates only from 07:00 MSK
            if mod >= SESSION_START_MIN:
                st.day_pv += float(b_pv[i])
                st.day_vol += int(b_qty[i])

            # 1. bar bookkeeping: new bucket -> commit previous bar + signal
            if self._cur_bar_id is None or bar_id != self._cur_bar_id:
                if self._cur is not None:
                    bar = self._commit_current_bar()
                    self._eval_signal(bar, batch_idx=i, date=date)
                self._start_bar(bar_id, ts_us, float(b_open[i]), float(b_high[i]),
                                float(b_low[i]), float(b_close[i]),
                                int(b_qty[i]), float(b_pv[i]))
            else:
                self._update_bar(ts_us, float(b_open[i]), float(b_high[i]),
                                 float(b_low[i]), float(b_close[i]),
                                 int(b_qty[i]), float(b_pv[i]))
            # filter-TF bookkeeping (same batches, larger buckets)
            if self.filter_tf is not None:
                fb_id = mod // TF_MIN[self.filter_tf]
                if self._f_cur_bar_id is None or fb_id != self._f_cur_bar_id:
                    if self._f_cur is not None:
                        fbar = self._f_cur
                        self.filter_state.commit_bar(fbar["high"], fbar["low"],
                                                     fbar["close"], fbar["last_ts"])
                    self._f_cur_bar_id = fb_id
                    self._f_cur = dict(open=float(b_open[i]), high=float(b_high[i]),
                                       low=float(b_low[i]), close=float(b_close[i]),
                                       last_ts=ts_us)
                else:
                    f = self._f_cur
                    if b_high[i] > f["high"]:
                        f["high"] = float(b_high[i])
                    if b_low[i] < f["low"]:
                        f["low"] = float(b_low[i])
                    f["close"] = float(b_close[i])
                    f["last_ts"] = ts_us

            # 2. session-end force close (before stop test — V6.1 parity)
            if self.position is not None and mod >= SESSION_END_MIN:
                self._close_position(ts_us, float(b_close[i]), "SESSION_END")

            # 3. stop test against the previously active stop
            if self.position is not None and i != self.position.entry_batch_idx:
                pos = self.position
                hit = (b_low[i] <= pos.stop) if pos.side == 1 else (b_high[i] >= pos.stop)
                if hit:
                    raw = min(pos.stop, b_low[i]) if pos.side == 1 \
                        else max(pos.stop, b_high[i])
                    self._close_position(ts_us, float(raw), pos.stop_type)
                else:
                    fav = b_high[i] if pos.side == 1 else b_low[i]
                    unf = b_low[i] if pos.side == 1 else b_high[i]
                    new_mfe = max(pos.mfe, pos.side * (fav - pos.entry_price) / pos.entry_price)
                    new_mae = min(pos.mae, pos.side * (unf - pos.entry_price) / pos.entry_price)
                    if new_mfe > pos.mfe:
                        pos.mfe_ts = us_iso(ts_us)
                    if new_mae < pos.mae:
                        pos.mae_ts = us_iso(ts_us)
                    pos.mfe, pos.mae = new_mfe, new_mae
                    if pos.side == 1:
                        pos.peak = max(pos.peak, fav)
                    else:
                        pos.peak = min(pos.peak, fav)
                    self.mgr.on_batch(pos, ts_us, us_iso(ts_us), float(b_close[i]),
                                      float(fav), atr10=st.atr10, swing_level=st.swing5)

            # 4. entry on pending signal: this batch is the first batch after
            #    the signal bar closed; fill = its first tick (b_open)
            if (self._pending_signal is not None and self.position is None
                    and in_window and st.warmed()):
                if self.cooldown_until is None or ts_us >= self.cooldown_until:
                    self._try_enter(i, ts_us, float(b_open[i]))
                else:
                    self._pending_signal = None
            elif self._pending_signal is not None and self.position is not None:
                self._pending_signal = None
            # a signal is valid ONLY for the batch right after the bar close:
            # clear it at the end of every batch (no stale entries)
            self._pending_signal = None
        # day end: commit the final partial bar (indicators see it before the
        # next day, V6.1 parity); its signal can never be traded today
        if self._cur is not None:
            bar = self._commit_current_bar()
            self._eval_signal(bar, batch_idx=-1, date=date)
            self._pending_signal = None     # no next batch today
        if self.filter_tf is not None and self._f_cur is not None:
            fbar = self._f_cur
            self.filter_state.commit_bar(fbar["high"], fbar["low"],
                                         fbar["close"], fbar["last_ts"])
            self._f_cur = None
            self._f_cur_bar_id = None
        if self.position is not None:
            self._close_position(int(ts[-1]), float(price[-1]), "SESSION_END")
        return self.trades


def run_days(tf: str, dates: list, family_cfg: dict, cost_mult: float = 1.0,
             side: int = 1, variant_params: Optional[dict] = None,
             mst_period=20, mst_factor=4.0, bst_period=10, bst_factor=3.0,
             filter_tf: Optional[str] = None) -> TFSim:
    sim = TFSim(tf, family_cfg, cost_mult=cost_mult, side=side,
                variant_params=variant_params, mst_period=mst_period,
                mst_factor=mst_factor, bst_period=bst_period, bst_factor=bst_factor,
                filter_tf=filter_tf)
    for date in dates:
        sim.run_day(date)
    return sim


def trades_to_rows(sim: TFSim, tf: str, family_id: str, dataset: str,
                   cost_mult: float) -> list:
    rows = []
    for t in sim.trades:
        dur = None
        if t.exit_ts and t.entry_ts:
            e0 = dt.datetime.fromisoformat(t.entry_ts)
            e1 = dt.datetime.fromisoformat(t.exit_ts)
            dur = int((e1 - e0).total_seconds())
        rows.append(dict(
            tf=tf, family=family_id, dataset=dataset, cost_mult=cost_mult,
            side=t.side,
            signal_ts=iso_to_msk(t.signal_ts), entry_ts=iso_to_msk(t.entry_ts),
            exit_ts=iso_to_msk(t.exit_ts),
            entry_price=round(t.entry_price, 6),
            entry_decision_price=round(t.entry_decision_price, 6),
            exit_price=round(t.exit_price, 6),
            exit_raw_price=round(t.exit_raw_price, 6),
            initial_stop=round(t.initial_stop, 6),
            final_stop=round(t.stop, 6),
            stop_type=t.stop_type, exit_reason=t.exit_reason,
            duration_sec=dur,
            mfe=round(t.mfe, 6), mae=round(t.mae, 6),
            mfe_ts=iso_to_msk(t.mfe_ts), mae_ts=iso_to_msk(t.mae_ts),
            gross=round(t.gross, 6), entry_commission=round(t.entry_commission, 6),
            exit_commission=round(t.exit_commission, 6),
            entry_slip=round(t.entry_slip_cost, 6), exit_slip=round(t.exit_slip_cost, 6),
            net=round(t.net, 6),
        ))
    return rows

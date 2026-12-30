"""V9 diagnostic engine wrappers (ТЗ §2.3: engine itself is NOT modified).

JournalSim — DaySim subclass that records a per-batch event journal while
trading IDENTICALLY to the engine (parity is asserted by the caller):
  * indicator direction flips (MST/BST preview, batch granularity),
  * MACD bull flips,
  * raw family signals (evaluated every batch when warmed & in-session,
    regardless of position),
  * entry decisions with blocker reasons (cooldown / invalid stop).

CandleSimData/CandleDayData adapters allow candle-resolution diagnostics
on days without ticks (clearly labeled, never used for baseline).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import ENGINE_DIR, REPO  # noqa: E402

if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from sim import DaySim, ENTRY_FAMILIES, us_iso  # noqa: E402
from data_io import MSK, SESSION_END, DayData   # noqa: E402
from datetime import datetime, timezone         # noqa: E402

UTC = timezone.utc


class JournalSim(DaySim):
    """DaySim + event journal. Trading behaviour byte-identical.
    record_only=True: never opens positions, records the raw signal stream
    (evaluated every batch when warmed & in-session) - used for C5/C4
    coverage analysis independent of position state."""

    def __init__(self, *a, record_only: bool = False, no_trades: bool = False,
                 **kw):
        super().__init__(*a, **kw)
        self.record_only = record_only
        self.no_trades = no_trades
        self.journal: list = []
        self._ev_now: list = []
        self._ctx_now: dict = {}
        self._prev_mst_dir = None
        self._prev_bst_dir_j = None
        self._prev_macd_bull = None

    def _iterate(self, dd, mode):
        nb = dd.n_batches
        spacing = self.fam.get("cooldown_sec", 60)
        for i in range(nb):
            ts_us = int(dd.b_ts[i])
            ts = datetime.fromtimestamp(ts_us / 1_000_000.0, tz=UTC)
            loc = ts.astimezone(MSK)
            b_low = float(dd.b_low[i])
            b_high = float(dd.b_high[i])
            b_close = float(dd.b_close[i])
            ts_iso = ts.isoformat()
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
            if mode == "seq" and self.position is not None and t_local >= SESSION_END:
                self._close_position(ts_us, ts_iso, b_close, "SESSION_END")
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

            # ---- V9 journal: indicator events (batch granularity) ----
            j = self.journal
            ev_start = len(j)
            if mst_dir is not None and mst_dir != self._prev_mst_dir:
                j.append((ts_us, "mst_up" if mst_dir == 1 else "mst_down",
                          round(b_close, 4), self._hhmm(loc)))
                self._prev_mst_dir = mst_dir
            if bst_dir is not None and bst_dir != self._prev_bst_dir_j:
                j.append((ts_us, "bst_up" if bst_dir == 1 else "bst_down",
                          round(b_close, 4),
                          None if bs["line"] is None else round(bs["line"], 4)))
                self._prev_bst_dir_j = bst_dir
            if macd_bull is not None and macd_bull != self._prev_macd_bull:
                j.append((ts_us, "macd_bull_on" if macd_bull else "macd_bull_off",
                          round(b_close, 4), None))
                self._prev_macd_bull = macd_bull
            self._ev_now = j[ev_start:]
            self._ctx_now = dict(mst_dir=mst_dir, bst_dir=bst_dir,
                                 macd_bull=macd_bull, bs_line=bs["line"],
                                 bs_atr=bs.get("atr"), b_close=b_close,
                                 b_low=b_low, b_high=b_high, ts_us=ts_us,
                                 ts_iso=ts_iso, ts=ts)

            if mode == "seq":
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
                if self.position is None and warmed and in_session:
                    self._maybe_enter_j(i, ts_us, ts, ts_iso, b_close, b_high,
                                        b_low, bs, mst_dir, bst_dir, macd_bull,
                                        bst_flip_up, warmed, in_session)
                elif self.record_only and warmed and in_session and self.position is not None:
                    # signal stream independent of position (C5 analysis)
                    sig = self._signal(ts, b_close, b_high, b_low, bs,
                                       mst_dir, bst_dir, macd_bull, bst_flip_up)
                    if sig:
                        self.journal.append((ts_us, "signal_in_position",
                                             round(b_close, 4), None))
            self._prev_batch_close_below_bst = bool(
                bst_dir is not None and bs["line"] is not None
                and b_close < bs["line"])
        if self._cur_minute is not None:
            self._commit_bar()
        if mode == "seq" and self.position is not None:
            self._close_position(int(dd.ts_us[-1]), us_iso(int(dd.ts_us[-1])),
                                 float(dd.price[-1]), "SESSION_END")
        return self

    @staticmethod
    def _hhmm(loc) -> str:
        return loc.strftime("%H:%M:%S")

    def _maybe_enter_j(self, batch_idx, ts_us, ts, ts_iso, b_close, b_high,
                       b_low, bs, mst_dir, bst_dir, macd_bull, bst_flip_up,
                       warmed, in_session):
        """Record raw signal + entry decision, trading exactly like engine."""
        sig = self._signal(ts, b_close, b_high, b_low, bs,
                           mst_dir, bst_dir, macd_bull, bst_flip_up)
        if sig:
            self.journal.append((ts_us, "signal", round(b_close, 4),
                                 round(bs["line"], 4) if bs["line"] is not None else None))
        if not sig:
            return False
        if self.no_trades:
            self.journal.append((ts_us, "signal", round(b_close, 4),
                                 round(bs["line"], 4)
                                 if bs["line"] is not None else None))
            return False
        cd = self.fam.get("cooldown_sec", 60)
        if self.last_exit_ts is not None \
                and (ts - self.last_exit_ts).total_seconds() < cd:
            self.journal.append((ts_us, "blocked_cooldown", round(b_close, 4), None))
            return False
        fill = b_close * (1 + self.slippage)
        if self.stop_policy == "PROTOCOL":
            from exit_manager import protocol_stop
            stop, defined = protocol_stop(self.fam.get("exit_kind", "X1"), fill,
                                          bs["line"])
        else:
            from exit_manager import initial_stop
            stop, defined = initial_stop(self.stop_policy, fill, b_close,
                                         bs["line"], bs.get("atr"))
        if not defined or stop is None or stop >= fill:
            self.journal.append((ts_us, "blocked_invalid_stop",
                                 round(b_close, 4),
                                 None if stop is None else round(stop, 4)))
            return False
        pos = self._open_position_like_engine(batch_idx, ts_us, ts_iso, b_close,
                                              fill, stop, bs)
        self.journal.append((ts_us, "entry", round(fill, 4),
                             round(stop, 4)))
        return True

    def _open_position_like_engine(self, batch_idx, ts_us, ts_iso, b_close,
                                   fill, stop, bs):
        """Exact copy of the engine's Position construction (sim.py)."""
        from exit_manager import Position
        stop_type = {"BST": "INITIAL_BST_SL", "BST_ATR": "INITIAL_BST_ATR_SL",
                     "FIX08": "FIXED_SL_X1"}.get(
                         self.stop_policy,
                         "FIXED_SL_X1" if self.fam.get("exit_kind") == "X1"
                         else "INITIAL_BST_SL")
        pos = Position(signal_ts=ts_iso, signal_batch_idx=batch_idx,
                       entry_ts=ts_iso, entry_batch_idx=batch_idx,
                       entry_price=fill, entry_decision_price=b_close,
                       initial_stop=stop, stop=stop, stop_type=stop_type,
                       entry_commission=fill * self.commission)
        pos.stop_path[0] = (ts_us, stop, stop_type)
        pos.peak = max(pos.entry_price, b_close)
        pos.mfe = max(0.0, (pos.peak - pos.entry_price) / pos.entry_price)
        pos.mae = 0.0
        self.position = pos
        return pos


def journal_and_trades(family_id: str, stop_policy: str, variant: str,
                       day: str, warmup: "list[str]", cost_mult: float = 1.0,
                       record_only: bool = False, dd=None):
    """Run one day with the journaling sim. Returns (trades, journal)."""
    from data_io import DayData
    from sim import trades_to_dicts
    dd = DayData(day) if dd is None else dd
    js = JournalSim(ENTRY_FAMILIES[family_id], stop_policy, variant,
                    cost_mult=cost_mult, warmup_days=warmup,
                    record_only=record_only)
    js.run_day(dd)
    return (trades_to_dicts(js.trades, keep_path=True), js.journal)


def plain_trades(family_id: str, stop_policy: str, variant: str,
                 day: str, warmup: "list[str]", cost_mult: float = 1.0,
                 dd=None):
    """Engine-exact run (reference path, run_two_year_f1fix semantics)."""
    from data_io import DayData
    from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
    dd = DayData(day) if dd is None else dd
    sim = DaySim(ENTRY_FAMILIES[family_id], stop_policy, variant,
                 cost_mult=cost_mult, warmup_days=warmup)
    sim.run_day(dd)
    return trades_to_dicts(sim.trades)

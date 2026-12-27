"""VKCO signal accumulation research - core data layer (phase 1+2 support).

Builds:
  - plain tick-built 1-minute candles per day (close = last trade of the minute)
  - continuous multi-day SuperTrend/BST/MST flip candles (T-Bank chart equivalent)
  - per-day V3-style tick-level flip events (IntrabarEngine semantics)

Python 3.11, stdlib only. Runs on Windows PowerShell as well as Linux.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_engine import SuperTrend  # exact V3 indicator class (imported, not copied)
from vkco_strategy_tester_v3 import RecorderEngine  # exact V3 stream recorder

MSK = timezone(timedelta(hours=3))
DATA = ROOT / "data" / "ticks_tbank"

DIAG_DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07",
             "2026-12-08", "2026-12-09", "2026-12-10"]


def msk(dt: datetime) -> datetime:
    return dt.astimezone(MSK)


def load_day_rows(date: str) -> List[Tuple[datetime, float, int]]:
    """EXCHANGE trades of one day as (utc_ts, price, qty)."""
    path = DATA / f"VKCO_ticks_{date}.csv"
    rows: List[Tuple[datetime, float, int]] = []
    if not path.exists():
        return rows
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ts = datetime.fromisoformat(r["TRADE_TS"].replace("Z", "+00:00"))
            rows.append((ts, float(r["PRICE"]), int(r["QUANTITY"])))
    rows.sort(key=lambda x: x[0])  # stable, duplicates preserved (V3 convention)
    return rows


def build_plain_candles(rows) -> List[dict]:
    """1-minute candles from trades: close = last trade price of the minute.
    Every minute with >=1 trade becomes a candle (T-Bank chart draws the same)."""
    mins: Dict[datetime, dict] = {}
    for ts, price, qty in rows:
        key = msk(ts).replace(second=0, microsecond=0)
        c = mins.get(key)
        if c is None:
            mins[key] = {"minute": key, "open": price, "high": price,
                         "low": price, "close": price, "volume": qty, "ticks": 1}
        else:
            c["high"] = max(c["high"], price)
            c["low"] = min(c["low"], price)
            c["close"] = price
            c["volume"] += qty
            c["ticks"] += 1
    return [mins[k] for k in sorted(mins)]


def supertrend_over_candles(candles, period: int, factor: float):
    """Run the exact V3 SuperTrend over closed candles.
    Returns per-candle (direction, line) + list of flip candles."""
    st = SuperTrend(period, factor)
    out = []
    for c in candles:
        d, line = st_state(st, c)
        out.append((d, line))
    flips = []
    for i in range(1, len(out)):
        if out[i][0] is not None and out[i - 1][0] is not None and out[i][0] != out[i - 1][0]:
            flips.append(i)
    return out, flips


def st_state(st: SuperTrend, c: dict) -> Tuple[Optional[int], Optional[float]]:
    prev_close = st.prev_close
    state = st.preview(c["high"], c["low"], c["close"])
    st.commit(c["close"], state)
    return state["direction"], state["line"]


def continuous_days() -> List[str]:
    """All days with tick files, sorted."""
    return sorted(p.stem.replace("VKCO_ticks_", "") for p in DATA.glob("VKCO_ticks_*.csv")
                  if "partial" not in p.stem)


def full_day_registry(min_rows: int = 5000) -> Dict[str, dict]:
    """Days passing the extended-test full-day criterion."""
    out = {}
    for d in continuous_days():
        rows = load_day_rows(d)
        if not rows:
            continue
        first = msk(rows[0][0]).strftime("%H:%M:%S")
        last = msk(rows[-1][0]).strftime("%H:%M:%S")
        out[d] = {"rows": len(rows), "first": first, "last": last,
                  "full": len(rows) >= min_rows}
    return out


class CorrectedRecorder(RecorderEngine):
    """RecorderEngine with the event-baseline bug fixed (M9 diagnostic finding).

    BUG (found on 2026-12-09 19:40-20:00 MSK, tick 19:54... 10:12:00.106977
    MSK and 7 more ticks): RecorderEngine._one_price re-derived the per-tick
    flags (mst_up/mst_down/macd_up/macd_down/bst_up) from the baselines
    captured BEFORE super()._one_price(). When a tick starts a new candle
    right after a DISCARDED bar (ambiguous batch -> close unknown -> commit
    skipped), IntrabarEngine resets the event baselines to the committed
    values inside _start_bar and computes its internal flags from the RESET
    baseline - which differs from the stale one. The recorded stream therefore
    missed real engine events (verified against IntrabarEngine.events:
    5x PERMISSION_RESET(macd_down) + 3x MACD_CROSS_UP missed on Dec 9) and
    recorded one phantom event. TickFlipReplay (the duplicate implementation)
    matched the real engine; the Recorder stream did not.

    FIX: after super()._one_price(), detect whether this tick started a new
    candle (current was None, or the candle minute changed). If so, the
    effective pre-baseline the engine actually used is the COMMITTED state
    (post-commit), which is still available after super() because preview()
    is side-effect free and only commit() changes it. Flags are then derived
    exactly like IntrabarEngine does. Stream tuple layout is unchanged
    (14 fields), so AccumulationReplay/event_indices keep working.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.eff_pre: List[dict] = []  # effective pre-baseline per stream row

    def _one_price(self, ts: datetime, price: float) -> None:
        cur = self.current
        pre_minute = cur.minute if cur is not None else None
        had_current = cur is not None
        pre_mst = self.mst_event
        pre_bst = self.bst_event
        pre_macd = self.macd_event
        super()._one_price(ts, price)  # RecorderEngine._one_price appends the row
        post = self.stream[-1]
        post_mst = self.mst_event
        post_bst = self.bst_event
        post_macd = self.macd_event
        started_new_candle = (not had_current) or (pre_minute != self.current.minute)
        if started_new_candle:
            # baseline IntrabarEngine actually used for this tick's flags
            eff_mst = self.mst.direction
            eff_bst = self.bst.direction
            eff_macd = (None if self.macd.signal_ema is None
                        else (self.macd.ema_fast - self.macd.ema_slow,
                              self.macd.signal_ema))
        else:
            eff_mst, eff_bst, eff_macd = pre_mst, pre_bst, pre_macd
        self.eff_pre.append({"mst": eff_mst, "bst": eff_bst, "macd": eff_macd})
        # re-derive flags exactly as IntrabarEngine._one_price does
        row = list(post)
        row[2] = eff_mst != 1 and post_mst == 1            # mst_up
        row[3] = eff_mst == 1 and post_mst == -1           # mst_down
        row[4] = eff_macd is not None and eff_macd[0] <= eff_macd[1] and post_macd[0] > post_macd[1]
        row[5] = eff_macd is not None and eff_macd[0] >= eff_macd[1] and post_macd[0] < post_macd[1]
        row[6] = eff_bst != 1 and post_bst == 1            # bst_up
        self.stream[-1] = tuple(row)

    def eff_bst_down(self, idx: int) -> bool:
        """True when stream row idx flipped BST down (engine bst_down semantics)."""
        eff = self.eff_pre[idx]
        post = self.stream[idx][7]
        return eff["bst"] == 1 and post == -1


def recorder_flips(eng) -> List[dict]:
    """Flip-event records derived from a (Corrected)RecorderEngine stream.

    One dict per tick-level event, same shape TickFlipReplay produced:
    time (aware MSK), event, price, line, bar_count, minute.
    """
    flips: List[dict] = []
    for i, row in enumerate(eng.stream):
        (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up,
         bst_dir, bst_line, bar_open, bar_low, warmed, before_se, local) = row
        eff = eng.eff_pre[i]
        events = []
        if mst_up:
            events.append(("MST_UP", None))
        if mst_down:
            events.append(("MST_DOWN", None))
        if bst_up:
            events.append(("BST_UP", bst_line))
        if eng.eff_bst_down(i):
            events.append(("BST_DOWN", bst_line))
        if macd_up:
            events.append(("MACD_UP", None))
        if macd_down:
            events.append(("MACD_DOWN", None))
        if not events:
            continue
        minute = (local.replace(second=0, microsecond=0, tzinfo=MSK)
                  if local.tzinfo is None
                  else msk(local).replace(second=0, microsecond=0))
        for name, line in events:
            flips.append({"time": local.replace(tzinfo=MSK) if local.tzinfo is None
                          else local.astimezone(MSK),
                          "event": name, "price": price, "line": line,
                          "bar_count": eng.bar_count, "minute": minute})
    return flips


def record_corrected_stream(ticks, cfg) -> CorrectedRecorder:
    eng = CorrectedRecorder(
        warmup_bars=int(cfg["warmup_bars"]),
        commission_rate=float(cfg["commission_sell"]),
        slippage_rate=float(cfg["slippage_sell"]),
        session_end=cfg["_session_end_time"],
    )
    eng.run(ticks)
    return eng


# ---------------------------------------------------------------------------
# Signal-accumulation architectures A-E (research layer over the V3 stream).
#
# Uses the recorded V3 tick stream (RecorderEngine) and the V3 candidate
# lifecycle classes imported from vkco_strategy_tester_v3, so the tick-level
# semantics, pullback execution, stops and position management are bit-for-bit
# identical to the baseline. Only the CONFIRMATION ORDER differs.
# ---------------------------------------------------------------------------

from vkco_strategy_tester_v3 import (
    WaitState, PositionGuard, EngineContext, stop_for_mode, load_config,
    R_PERMISSION_RESET, R_SECOND_SIGNAL, R_BST_DOWN, R_SESSION_END,
    R_UNKNOWN_SIGNAL_OPEN, R_INVALID_STOP, R_INVALID_STOP_UNKNOWN,
    EXIT_INITIAL_BST_SL, EXIT_SESSION_END, EXIT_SESSION_END_UNFILLED,
    EXIT_OPEN_AT_DATA_END,
)

ACC_VARIANTS = ("A", "B", "C", "D", "E")


class AccumulationReplay:
    """Entry-architecture replay over the recorded V3 stream.

    Variant triggers (arm = create WaitState, execution identical to V3):
      A  bst_up and mst_ready and macd_ready                    (exact V3)
      B  (mst_up or macd_up) while bst_ready and mst_ready and macd_ready
      C  macd_up while bst_ready and mst_ready
      D  mst_up while bst_ready and macd_ready
      E  (bst_up or mst_up or macd_up) while all three flags ready

    Reset modes:
      R1  V3 coupled: MST_DOWN or MACD_DOWN clears BOTH mst_ready and
          macd_ready and cancels a waiting candidate (PERMISSION_RESET).
      R2  decoupled: each flag cleared by its own opposite event; a waiting
          candidate is cancelled by any opposite event of a required flag.

    bst_ready (B-E) is event-based like the other permissions: set on a
    BST_UP tick, cleared when BST flips down, full-clear after a position
    exit or session close. Position protection (SL/BE/TS) is never blocked
    by accumulation logic.
    """

    def __init__(self, ctx: EngineContext, variant: str = "A", reset_mode: str = "R1",
                 stop_mode: str = "BST", date: str = ""):
        if variant not in ACC_VARIANTS:
            raise ValueError("unknown variant: %r" % variant)
        if reset_mode not in ("R1", "R2"):
            raise ValueError("unknown reset_mode: %r" % reset_mode)
        self.ctx = ctx
        self.variant = variant
        self.reset_mode = reset_mode
        self.stop_mode = stop_mode
        self.date = date
        self.guard = PositionGuard(ctx)
        self.signals = 0
        self.rejects: List[dict] = []
        self.trades: List[dict] = []
        self.events: List[dict] = []
        self.reject_counts: Dict[str, int] = {}

    def _reject(self, wait, ts, price, reasons, bst_line, entry_would=None, stop_would=None):
        row = {"date": self.date, "variant": self.variant, "reset_mode": self.reset_mode,
               "time": ts.isoformat(), "price": price, "reasons": list(reasons),
               "bst_line": bst_line}
        if wait is not None:
            row["signal_time"] = wait.ts.isoformat()
        if entry_would is not None:
            row["entry_would"] = entry_would
        if stop_would is not None:
            row["stop_would"] = stop_would
        self.rejects.append(row)
        for r in reasons:
            self.reject_counts[r] = self.reject_counts.get(r, 0) + 1

    def run(self, stream: Sequence[Tuple]) -> Dict:
        ctx = self.ctx
        session_end = ctx.session_end
        timeout_sec = ctx.timeout_sec
        e_dist = ctx.e_dist
        slip_buy = ctx.slippage_buy
        variant = self.variant
        r1 = self.reset_mode == "R1"

        trades = self.trades
        mst_ready = False
        macd_ready = False
        bst_ready = False
        wait: Optional[WaitState] = None
        position: Optional[Dict] = None
        last_local: Optional[datetime] = None
        armed_log = []

        n = len(stream)
        for i in range(n):
            rec = stream[i]
            (ts, price, mst_up, mst_down, macd_up, macd_down,
             bst_up, bst_dir, bst_line, bar_open, bar_low,
             warmed, bse, local_naive) = rec
            last_local = local_naive
            entered_this_tick = False

            # 1. session-end close. NOTE (V4 stage-0 fix): the position dict is
            # appended to trades exactly ONCE, at open time. close_session_end
            # mutates that same dict in place, so no second append is needed.
            # The previous second append produced byte-identical SESSION_END
            # duplicate rows and inflated closed-trade counts.
            if position is not None and local_naive.time() >= session_end:
                self.guard.close_session_end(position, ts, price)
                self._finalize(position)
                position = None
                mst_ready = macd_ready = bst_ready = False

            # 2. permissions
            if position is None:
                if r1:
                    if mst_down or macd_down:
                        mst_ready = False
                        macd_ready = False
                        if wait is not None:
                            self._reject(wait, ts, price, [R_PERMISSION_RESET], bst_line)
                            wait = None
                            self.events.append({"time": ts, "event": "WAIT_CANCEL_PERMISSION_RESET"})
                        else:
                            self.events.append({"time": ts, "event": "PERMISSION_RESET"})
                    elif warmed and bse:
                        if mst_up:
                            mst_ready = True
                        if macd_up:
                            macd_ready = True
                else:
                    cancelled = False
                    if mst_down:
                        mst_ready = False
                        cancelled = True
                    if macd_down:
                        macd_ready = False
                        cancelled = True
                    if cancelled and wait is not None:
                        self._reject(wait, ts, price, [R_PERMISSION_RESET], bst_line)
                        wait = None
                    if warmed and bse and position is None:
                        if mst_up:
                            mst_ready = True
                        if macd_up:
                            macd_ready = True
                # BST permission (variants B-E): set on BST_UP, cleared on flip down
                if variant != "A":
                    if bst_down_flag(stream, i):
                        bst_ready = False
                    if bst_up and warmed and position is None:
                        bst_ready = True

            # 3. arming
            if position is None and warmed and bse:
                trig = None
                if variant == "A":
                    if bst_up and mst_ready and macd_ready:
                        trig = "A"
                elif bst_ready:
                    if variant == "B":
                        if (mst_up or macd_up) and mst_ready and macd_ready:
                            trig = "B"
                    elif variant == "C":
                        if macd_up and mst_ready:
                            trig = "C"
                    elif variant == "D":
                        if mst_up and macd_ready:
                            trig = "D"
                    elif variant == "E":
                        if (bst_up or mst_up or macd_up) and mst_ready and macd_ready:
                            trig = "E"
                if trig:
                    self.signals += 1
                    if wait is None:
                        if self.stop_mode != "BST" and bar_open is None:
                            self._reject(None, ts, price, [R_UNKNOWN_SIGNAL_OPEN], bst_line)
                        else:
                            wait = WaitState(ts, price, bar_open, bar_low)
                            armed_log.append((ts, trig, price))
                            self.events.append({"time": ts, "event": "ENTRY_ARMED", "variant": trig})
                    else:
                        self._reject(wait, ts, price, [R_SECOND_SIGNAL], bst_line)
                        self.events.append({"time": ts, "event": "SECOND_SIGNAL", "variant": trig})

            # 4. wait processing (ticks strictly after the signal tick)
            if wait is not None and ts > wait.ts:
                if bst_dir != 1:
                    self._reject(wait, ts, price, [R_BST_DOWN], bst_line)
                    wait = None
                elif local_naive.time() >= session_end:
                    self._reject(wait, ts, price, [R_SESSION_END], bst_line)
                    wait = None
                else:
                    decision, reason = wait.on_entry_tick("D", ts, price, e_dist, timeout_sec)
                    if decision == "cancel":
                        self._reject(wait, ts, price, [reason], bst_line)
                        wait = None
                    elif decision == "enter":
                        fill = price * (1.0 + slip_buy)
                        stop, stop_reason = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                        if stop is None:
                            self._reject(wait, ts, price, [stop_reason or R_INVALID_STOP_UNKNOWN],
                                         bst_line, entry_would=fill)
                        elif stop >= fill:
                            self._reject(wait, ts, price, [R_INVALID_STOP], bst_line,
                                         entry_would=fill, stop_would=stop)
                        else:
                            position = self._open(wait, ts, price, fill, stop, bst_line)
                            trades.append(position)
                            wait = None
                            entered_this_tick = True
                            self.events.append({"time": ts, "event": "ENTRY", "price": fill})

            # 5. position management
            if position is not None and not entered_this_tick:
                reason = self.guard.manage(position, ts, price)
                if reason is not None:
                    self._finalize(position)
                    position = None
                    mst_ready = macd_ready = bst_ready = False

        if position is not None:
            # Same stage-0 fix: the dict is already in trades (appended at open);
            # only mutate it, never append again.
            if last_local is not None and last_local.time() >= session_end:
                self.guard.mark_unfilled(position, datetime.combine(
                    last_local.date(), session_end).isoformat(),
                    "NO_UNAMBIGUOUS_TICK_BEFORE_DATA_END")
            else:
                position["exit_reason"] = EXIT_OPEN_AT_DATA_END
            self._finalize(position)
            position = None

        return {"signals": self.signals, "trades": trades, "rejects": self.rejects,
                "reject_counts": dict(self.reject_counts), "events": self.events,
                "armed": armed_log}

    def _open(self, wait, ts, price, fill, stop, bst_line):
        risk_pct = (fill - stop) / fill * 100.0 if fill else None
        return {
            "date": self.date, "variant": self.variant, "reset_mode": self.reset_mode,
            "signal_time": wait.ts.isoformat(), "entry_time": ts.isoformat(),
            "entry_tick_price": price, "entry_price": fill,
            "initial_stop_bst": stop, "stop_price": stop, "stop_type": EXIT_INITIAL_BST_SL,
            "entry_commission": fill * self.ctx.commission_buy,
            "risk_pct": risk_pct, "be_active": False, "be_stop_price": None,
            "ts_active": False, "trail_peak_price": None,
        }

    def _finalize(self, position):
        if position.get("exit_commission") is None and position.get("exit_price") is not None:
            position["exit_commission"] = position["exit_price"] * self.ctx.commission_sell


def bst_down_flag(stream, i):
    """True when the record at index i is a BST flip-down tick (prev dir 1 -> now -1)."""
    rec = stream[i]
    if rec[7] != -1:
        return False
    if i == 0:
        return False
    prev = stream[i - 1]
    return prev[7] == 1


def make_context(cfg_path: str = "vkco_tester_v3_config.json") -> EngineContext:
    cfg = load_config(ROOT / cfg_path)
    return EngineContext(cfg)


# ---------------------------------------------------------------------------
# Day-level indicator reconstruction (T-Bank chart equivalents) used by the
# screenshot anchor audit. Everything is computed from tick-built candles.
# ---------------------------------------------------------------------------

def ema_series(values: List[float], period: int) -> List[float]:
    a = 2 / (period + 1)
    out: List[float] = []
    prev = None
    for v in values:
        prev = v if prev is None else prev + a * (v - prev)
        out.append(prev)
    return out


def rsi_series(closes: List[float], period: int = 14) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(closes)
    gains = losses = 0.0
    ag: Optional[float] = None
    al: Optional[float] = None
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        g, l = max(ch, 0.0), max(-ch, 0.0)
        if i <= period:
            gains += g
            losses += l
            if i == period:
                ag = gains / period
                al = losses / period
                out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
        else:
            ag = (ag * (period - 1) + g) / period
            al = (al * (period - 1) + l) / period
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def adx_series(candles: List[dict], period: int = 14):
    n = len(candles)
    trs = [None] + [max(candles[i]["high"] - candles[i]["low"],
                        abs(candles[i]["high"] - candles[i - 1]["close"]),
                        abs(candles[i]["low"] - candles[i - 1]["close"])) for i in range(1, n)]
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up = candles[i]["high"] - candles[i - 1]["high"]
        dn = candles[i - 1]["low"] - candles[i]["low"]
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
    dxs: List[Optional[float]] = [None] * n
    pdi_out: List[Optional[float]] = [None] * n
    mdi_out: List[Optional[float]] = [None] * n
    atr = pdm = mdm = None
    for i in range(1, n):
        if i < period:
            continue
        if atr is None:
            atr = sum(trs[1:period + 1])
            pdm = sum(plus_dm[1:period + 1])
            mdm = sum(minus_dm[1:period + 1])
        else:
            atr = atr - atr / period + trs[i]
            pdm = pdm - pdm / period + plus_dm[i]
            mdm = mdm - mdm / period + minus_dm[i]
        pdi = 100 * pdm / atr if atr else 0.0
        mdi = 100 * mdm / atr if atr else 0.0
        pdi_out[i] = pdi
        mdi_out[i] = mdi
        dxs[i] = 100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0
    adx: List[Optional[float]] = [None] * n
    vals = [v for v in dxs if v is not None]
    if len(vals) >= period:
        a = sum(vals[:period]) / period
        started = False
        for i in range(n):
            if dxs[i] is None:
                continue
            if not started:
                started = True
                adx[i] = a
            else:
                a = (a * (period - 1) + dxs[i]) / period
                adx[i] = a
    return adx, pdi_out, mdi_out


def session_vwap_series(candles: List[dict]) -> Dict[datetime, float]:
    out: Dict[datetime, float] = {}
    cv = vv = 0.0
    day = None
    for c in candles:
        if c["minute"].date() != day:
            day = c["minute"].date()
            cv = vv = 0.0
        typical = (c["high"] + c["low"] + c["close"]) / 3
        cv += typical * c["volume"]
        vv += c["volume"]
        out[c["minute"]] = cv / vv if vv else None
    return out


class DayIndicators:
    """Plain-candle indicator set for one trading day (close = last trade)."""

    def __init__(self, day: str):
        rows = load_day_rows(day)
        self.candles = build_plain_candles(rows)
        closes = [c["close"] for c in self.candles]
        bst = SuperTrend(10, 3.0)
        mst = SuperTrend(20, 4.0)
        self.bst_dir = []
        self.bst_line = []
        self.mst_dir = []
        self.mst_line = []
        for c in self.candles:
            s = bst.preview(c["high"], c["low"], c["close"])
            bst.commit(c["close"], s)
            self.bst_dir.append(s["direction"])
            self.bst_line.append(s["line"])
            s = mst.preview(c["high"], c["low"], c["close"])
            mst.commit(c["close"], s)
            self.mst_dir.append(s["direction"])
            self.mst_line.append(s["line"])
        ef = ema_series(closes, 12)
        es = ema_series(closes, 26)
        self.macd = [a - b for a, b in zip(ef, es)]
        self.macd_sig = ema_series(self.macd, 9)
        self.macd_hist = [a - b for a, b in zip(self.macd, self.macd_sig)]
        self.rsi = rsi_series(closes)
        self.adx, self.pdi, self.mdi = adx_series(self.candles)
        self.vwap = session_vwap_series(self.candles)
        self.by_minute = {c["minute"].strftime("%H:%M"): i for i, c in enumerate(self.candles)}

    def at(self, hhmm: str) -> Optional[dict]:
        i = self.by_minute.get(hhmm)
        if i is None:
            return None
        c = self.candles[i]
        return {"candle": hhmm, "o": c["open"], "h": c["high"], "l": c["low"],
                "c": c["close"], "volume": c["volume"],
                "bst_dir": self.bst_dir[i], "bst_line": self.bst_line[i],
                "mst_dir": self.mst_dir[i], "mst_line": self.mst_line[i],
                "macd": self.macd[i], "macd_sig": self.macd_sig[i],
                "macd_hist": self.macd_hist[i], "rsi": self.rsi[i],
                "adx": self.adx[i], "vwap": self.vwap.get(c["minute"])}

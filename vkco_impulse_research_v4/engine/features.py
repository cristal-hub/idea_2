"""V4 causal feature stream for one trading day.

Builds, in ONE pass over real ticks:
  1. the corrected V3 tick stream (CorrectedRecorder, M9 fix inherited) -
     intrabar SuperTrend/MACD events exactly like the V3 engine sees them;
  2. committed 1-minute candles with engine semantics (a candle is committed
     only when its last timestamp batch was unambiguous; ambiguous-close
     candles are discarded exactly like IntrabarEngine._commit_bar does);
  3. per-tick (per stream row) feature arrays:
       - which candle was last COMMITTED at decision time (closed-bar info),
       - intrabar indicator previews (SuperTrend/MACD/RSI/ADX/EMA on the
         forming candle - side-effect-free previews of the same classes),
       - tick-weighted session VWAP including all ticks up to this timestamp,
       - forming-candle running volume.
  4. per-candle closed indicator series and local structure
     (rolling highs/lows N=3..20, range compression percentile, volume MA).

NO future data can leak: closed-bar values are captured at commit time only;
intrabar previews use the forming candle state of the current tick only.
"""
from __future__ import annotations

import sys
from bisect import bisect_right
from typing import Dict, List, Optional, Tuple

import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from vkco_accum_core import CorrectedRecorder, MSK, msk, load_day_rows  # noqa: E402
from vkco_strategy_tester_v3 import EMAIndicator  # noqa: E402
from vkco_engine import load_ticks  # noqa: E402

from common import REPO_ROOT  # noqa: E402,F401  (common also sets sys.path)

EMA_ALPHAS = {20: 2.0 / 21.0, 50: 2.0 / 51.0, 200: 2.0 / 201.0}


class RsiV4:
    """RSI(Wilder) with side-effect-free preview on the forming candle.

    Commit semantics identical to vkco_strategy_tester_v3.RSIWilder."""

    def __init__(self, period: int = 14):
        self.period = int(period)
        self.prev: Optional[float] = None
        self.avg_gain: Optional[float] = None
        self.avg_loss: Optional[float] = None
        self._gains: List[float] = []
        self._losses: List[float] = []
        self.value: Optional[float] = None

    @staticmethod
    def _rsi(ag: float, al: float) -> float:
        if al == 0.0:
            return 100.0 if ag > 0.0 else 50.0
        return 100.0 - 100.0 / (1.0 + ag / al)

    def update(self, close: float) -> Optional[float]:
        if self.prev is None:
            self.prev = close
            return None
        change = close - self.prev
        self.prev = close
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0
        if self.avg_gain is None:
            self._gains.append(gain)
            self._losses.append(loss)
            if len(self._gains) >= self.period:
                self.avg_gain = sum(self._gains) / self.period
                self.avg_loss = sum(self._losses) / self.period
                self._gains = []
                self._losses = []
                self.value = self._rsi(self.avg_gain, self.avg_loss)
            return self.value
        self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
        self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period
        self.value = self._rsi(self.avg_gain, self.avg_loss)
        return self.value

    def preview(self, close: Optional[float]) -> Optional[float]:
        if self.prev is None or close is None:
            return None
        change = close - self.prev
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0
        if self.avg_gain is None:
            tg = self._gains + [gain]
            tl = self._losses + [loss]
            if len(tg) >= self.period:
                return self._rsi(sum(tg) / self.period, sum(tl) / self.period)
            return None
        ag = (self.avg_gain * (self.period - 1) + gain) / self.period
        al = (self.avg_loss * (self.period - 1) + loss) / self.period
        return self._rsi(ag, al)


class AdxV4:
    """ADX/+DI/-DI (Wilder) with side-effect-free preview.

    Commit semantics identical to vkco_strategy_tester_v3.ADXWilder."""

    def __init__(self, period: int = 14):
        self.period = int(period)
        self.prev_high = self.prev_low = self.prev_close = None
        self._trs: List[float] = []
        self._pdms: List[float] = []
        self._ndms: List[float] = []
        self.atr: Optional[float] = None
        self.pdm_s: Optional[float] = None
        self.ndm_s: Optional[float] = None
        self.pdi: Optional[float] = None
        self.ndi: Optional[float] = None
        self._dxs: List[float] = []
        self.adx: Optional[float] = None

    def _di(self) -> Tuple[float, float]:
        if self.atr == 0.0:
            return 0.0, 0.0
        return 100.0 * self.pdm_s / self.atr, 100.0 * self.ndm_s / self.atr

    def update(self, high: float, low: float, close: float):
        if self.prev_high is None:
            self.prev_high, self.prev_low, self.prev_close = high, low, close
            return None, None, None
        up_move = high - self.prev_high
        down_move = self.prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr = max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        self.prev_high, self.prev_low, self.prev_close = high, low, close
        if self.atr is None:
            self._trs.append(tr)
            self._pdms.append(plus_dm)
            self._ndms.append(minus_dm)
            if len(self._trs) >= self.period:
                self.atr = sum(self._trs)
                self.pdm_s = sum(self._pdms)
                self.ndm_s = sum(self._ndms)
                self.pdi, self.ndi = self._di()
                self._trs = []
                self._pdms = []
                self._ndms = []
            return self.adx, self.pdi, self.ndi
        self.atr = self.atr - self.atr / self.period + tr
        self.pdm_s = self.pdm_s - self.pdm_s / self.period + plus_dm
        self.ndm_s = self.ndm_s - self.ndm_s / self.period + minus_dm
        self.pdi, self.ndi = self._di()
        denom = self.pdi + self.ndi
        dx = 100.0 * abs(self.pdi - self.ndi) / denom if denom > 0.0 else 0.0
        if self.adx is None:
            self._dxs.append(dx)
            if len(self._dxs) >= self.period:
                self.adx = sum(self._dxs) / self.period
                self._dxs = []
            return self.adx, self.pdi, self.ndi
        self.adx = (self.adx * (self.period - 1) + dx) / self.period
        return self.adx, self.pdi, self.ndi

    def preview(self, high: Optional[float], low: Optional[float],
                close: Optional[float]):
        """ADX state as if the forming candle closed now (no mutation)."""
        if self.prev_high is None or high is None or low is None or close is None:
            return None, None, None
        up_move = high - self.prev_high
        down_move = self.prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr = max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        if self.atr is None:
            tg = self._trs + [tr]
            if len(tg) >= self.period:
                atr = sum(tg)
                pdm = sum(self._pdms + [plus_dm])
                ndm = sum(self._ndms + [minus_dm])
                pdi = 100.0 * pdm / atr if atr else 0.0
                ndi = 100.0 * ndm / atr if atr else 0.0
                return None, pdi, ndi  # ADX itself not ready
            return None, None, None
        atr = self.atr - self.atr / self.period + tr
        pdm_s = self.pdm_s - self.pdm_s / self.period + plus_dm
        ndm_s = self.ndm_s - self.ndm_s / self.period + minus_dm
        pdi = 100.0 * pdm_s / atr if atr else 0.0
        ndi = 100.0 * ndm_s / atr if atr else 0.0
        denom = pdi + ndi
        dx = 100.0 * abs(pdi - ndi) / denom if denom > 0.0 else 0.0
        if self.adx is None:
            tg = self._dxs + [dx]
            if len(tg) >= self.period:
                return sum(tg) / self.period, pdi, ndi
            return None, pdi, ndi
        return (self.adx * (self.period - 1) + dx) / self.period, pdi, ndi


class EmaV4:
    """EMA with SMA seed (same as V3 EMAIndicator) + side-effect-free preview."""

    def __init__(self, period: int):
        self.period = int(period)
        self.inner = EMAIndicator(self.period)

    def update(self, close: float) -> Optional[float]:
        return self.inner.update(close)

    def preview(self, close: Optional[float]) -> Optional[float]:
        v = self.inner.value
        if v is None or close is None:
            return None
        return v + (2.0 / (self.period + 1.0)) * (close - v)


class V4Recorder(CorrectedRecorder):
    """CorrectedRecorder + V4 causal feature capture.

    Everything captured here is available to a decision maker AT that tick:
      - committed-candle state is captured only at commit (minute change);
      - intrabar previews use the forming candle of the current tick;
      - VWAP/running volume include only ticks with ts <= current tick ts.
    """

    ROW_FLOATS = (
        "last_closed", "bar_open", "bar_high", "bar_low", "bar_close",
        "minute_vol", "vwap",
        "mst_dir_i", "mst_line_i", "bst_dir_i", "bst_line_i",
        "macd_i", "macd_sig_i", "hist_i",
        "macd_c", "macd_sig_c", "hist_c",
        "mst_dir_c", "bst_dir_c", "mst_line_c", "bst_line_c",
        "rsi_c", "rsi_i",
        "adx_c", "pdi_c", "ndi_c", "adx_i", "pdi_i", "ndi_i",
        "ema20_c", "ema50_c", "ema200_c", "ema20_i", "ema50_i", "ema200_i",
        "bar_count_c",
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.f = {k: [] for k in self.ROW_FLOATS}
        self.f["minute_change"] = []         # 1 when this tick starts a new minute
        self.candles: List[dict] = []        # committed candles (engine semantics)
        self.candle_volumes: List[float] = []
        self._rsi = RsiV4(14)
        self._adx = AdxV4(14)
        self._ema20 = EmaV4(20)
        self._ema50 = EmaV4(50)
        self._ema200 = EmaV4(200)
        # per-candle closed values captured at commit
        self.c_mst_dir, self.c_mst_line = [], []
        self.c_bst_dir, self.c_bst_line = [], []
        self.c_macd, self.c_macd_sig, self.c_hist = [], [], []
        self.c_rsi, self.c_adx, self.c_pdi, self.c_ndi = [], [], [], []
        self.c_ema20, self.c_ema50, self.c_ema200 = [], [], []
        self.c_bar_count = []
        self._last_closed = -1
        self._last_mst_line_c = None
        self._last_bst_line_c = None

    def _one_price(self, ts, price):
        cur = self.current
        pre_minute = cur.minute if cur is not None else None
        had_current = cur is not None
        super()._one_price(ts, price)  # engine commit/start + stream row + eff_pre
        # a new FORMING candle was started by this tick (row-level flag)
        started_new = (not had_current) or (pre_minute != self.current.minute)

        # --- per-row features ------------------------------------------------
        # NOTE: commit capture happens in the overridden _commit_bar (the
        # engine commits bars BOTH from _one_price at unambiguous minute
        # changes AND from run() at ambiguous-batch minute changes and at the
        # end of the day; capturing there covers all three paths).
        c = self.current
        post = self.stream[-1]
        row = self.f
        row["last_closed"].append(self._last_closed)
        row["minute_change"].append(1 if started_new else 0)
        row["bar_open"].append(c.open if c else None)
        row["bar_high"].append(c.high if c else None)
        row["bar_low"].append(c.low if c else None)
        row["bar_close"].append(c.close if c else None)
        row["minute_vol"].append(None)  # filled by DayFeatures (all-tick volume)
        # closed (committed) indicator state AFTER possible commit
        macd_c = None if self.macd.signal_ema is None else (
            self.macd.ema_fast - self.macd.ema_slow)
        row["macd_c"].append(macd_c)
        row["macd_sig_c"].append(self.macd.signal_ema)
        row["hist_c"].append(None if macd_c is None else macd_c - self.macd.signal_ema)
        row["mst_dir_c"].append(self.mst.direction)
        row["bst_dir_c"].append(self.bst.direction)
        row["mst_line_c"].append(self._last_mst_line_c)
        row["bst_line_c"].append(self._last_bst_line_c)
        row["rsi_c"].append(self._rsi.value)
        row["adx_c"].append(self._adx.adx)
        row["pdi_c"].append(self._adx.pdi)
        row["ndi_c"].append(self._adx.ndi)
        row["ema20_c"].append(self._ema20.inner.value)
        row["ema50_c"].append(self._ema50.inner.value)
        row["ema200_c"].append(self._ema200.inner.value)
        row["bar_count_c"].append(self.bar_count)
        # intrabar previews on the forming candle (side-effect free)
        if c is not None and c.close is not None:
            ms = self.mst.preview(c.high, c.low, c.close)
            bs = self.bst.preview(c.high, c.low, c.close)
            # MACD preview mirrors vkco_engine.MACD.preview
            if self.macd.ema_fast is None:
                mc = (None, None, None)
            else:
                ef = self.macd.ema(self.macd.ema_fast, c.close, self.macd.fast)
                es = self.macd.ema(self.macd.ema_slow, c.close, self.macd.slow)
                line = ef - es
                sig = self.macd.ema(self.macd.signal_ema, line, self.macd.signal_period)
                mc = (line, sig, line - sig)
            rsi_i = self._rsi.preview(c.close)
            adx_i, pdi_i, ndi_i = self._adx.preview(c.high, c.low, c.close)
            row["mst_dir_i"].append(ms["direction"])
            row["mst_line_i"].append(ms["line"])
            row["bst_dir_i"].append(bs["direction"])
            row["bst_line_i"].append(bs["line"])
            row["macd_i"].append(mc[0])
            row["macd_sig_i"].append(mc[1])
            row["hist_i"].append(mc[2])
            row["rsi_i"].append(rsi_i)
            row["adx_i"].append(adx_i)
            row["pdi_i"].append(pdi_i)
            row["ndi_i"].append(ndi_i)
            row["ema20_i"].append(self._ema20.preview(c.close))
            row["ema50_i"].append(self._ema50.preview(c.close))
            row["ema200_i"].append(self._ema200.preview(c.close))
        else:
            row["mst_dir_i"].append(None)
            row["mst_line_i"].append(None)
            row["bst_dir_i"].append(None)
            row["bst_line_i"].append(None)
            row["macd_i"].append(None)
            row["macd_sig_i"].append(None)
            row["hist_i"].append(None)
            row["rsi_i"].append(None)
            row["adx_i"].append(None)
            row["pdi_i"].append(None)
            row["ndi_i"].append(None)
            row["ema20_i"].append(None)
            row["ema50_i"].append(None)
            row["ema200_i"].append(None)

    def _commit_bar(self):
        """Capture the committed candle exactly like the engine commits it.

        vkco_engine.IntrabarEngine._commit_bar previews the candle BEFORE
        commit (side-effect free) and commits only when the close is known;
        otherwise it silently discards the candle. We recompute that same
        preview BEFORE super() and, when a real commit happened, append the
        candle and advance the closed-candle research indicators (RSI/ADX/EMA
        - the SuperTrend/MACD state is advanced by the engine itself)."""
        cur = self.current
        pre_commit = None
        if cur is not None and cur.close_known and cur.close is not None:
            ms_pre = self.mst.preview(cur.high, cur.low, cur.close)
            bs_pre = self.bst.preview(cur.high, cur.low, cur.close)
            pre_commit = (ms_pre, bs_pre)
        super()._commit_bar()
        if pre_commit is not None:
            self._commit_candle(cur, pre_commit)

    def _commit_candle(self, c, pre_commit):
        """Advance closed-candle indicator state exactly like the engine did.

        pre_commit carries the SuperTrend previews the engine committed with
        (direction + line of the LAST CLOSED candle)."""
        self.candles.append({
            "idx": len(self.candles),
            "minute": c.minute,
            "open": c.open, "high": c.high, "low": c.low, "close": c.close,
        })
        self._last_closed = len(self.candles) - 1
        close = c.close
        ms_pre, bs_pre = pre_commit
        self._last_mst_line_c = ms_pre["line"]
        self._last_bst_line_c = bs_pre["line"]
        macd_c = None if self.macd.signal_ema is None else (self.macd.ema_fast - self.macd.ema_slow)
        self.c_mst_dir.append(ms_pre["direction"])
        self.c_mst_line.append(ms_pre["line"])
        self.c_bst_dir.append(bs_pre["direction"])
        self.c_bst_line.append(bs_pre["line"])
        self.c_macd.append(macd_c)
        self.c_macd_sig.append(self.macd.signal_ema)
        self.c_hist.append(None if macd_c is None else macd_c - self.macd.signal_ema)
        self.c_rsi.append(self._rsi.update(close))
        a, p, n = self._adx.update(c.high, c.low, close)
        self.c_adx.append(a)
        self.c_pdi.append(p)
        self.c_ndi.append(n)
        self.c_ema20.append(self._ema20.update(close))
        self.c_ema50.append(self._ema50.update(close))
        self.c_ema200.append(self._ema200.update(close))
        self.c_bar_count.append(self.bar_count)


class DayFeatures:
    """All causal features for one day; indexed by stream row and by candle."""

    def __init__(self, day: str, cfg: Dict):
        from vkco_accum_core import DATA
        path = DATA / f"VKCO_ticks_{day}.csv"
        ticks = load_ticks([path])
        rows = load_day_rows(day)

        # tick-weighted session VWAP (same definition as V3 VwapDay filter)
        times: List[datetime] = []
        cum_pv: List[float] = []
        cum_q: List[float] = []
        pv = q = 0.0
        for ts, price, qty in rows:
            pv += price * qty
            q += qty
            times.append(ts)
            cum_pv.append(pv)
            cum_q.append(q)

        # batch qty per unique timestamp (for per-row running volume)
        batch_qty: Dict[datetime, int] = {}
        for ts, price, qty in rows:
            batch_qty[ts] = batch_qty.get(ts, 0) + qty
        self._vwap_times = times
        self._vwap_cum_pv = cum_pv
        self._vwap_cum_q = cum_q

        eng = V4Recorder(
            warmup_bars=int(cfg["warmup_bars"]),
            commission_rate=float(cfg["commission_sell"]),
            slippage_rate=float(cfg["slippage_sell"]),
            session_end=cfg["_session_end_time"],
        )
        eng.run(ticks)
        f = eng.f
        n = len(eng.stream)

        # per-row session VWAP (tick-weighted, all ticks with ts <= row ts)
        # and per-row running minute volume (all ticks of the minute up to
        # and including this timestamp batch)
        vwap_col: List[Optional[float]] = []
        vol_col: List[float] = []
        cur_min = None
        cur_min_cum = 0.0
        for i in range(n):
            rec = eng.stream[i]
            ts = rec[0]
            minute = msk(ts).replace(second=0, microsecond=0, tzinfo=None)
            if minute != cur_min:
                cur_min = minute
                cur_min_cum = 0.0
            cur_min_cum += batch_qty.get(ts, 0)
            vol_col.append(cur_min_cum)
            k = bisect_right(times, ts)
            vwap_col.append(cum_pv[k - 1] / cum_q[k - 1] if k > 0 and cum_q[k - 1] > 0 else None)

        self.day = day
        self.cfg = cfg
        self.eng = eng
        self.stream = eng.stream
        self.eff_pre = eng.eff_pre
        self.f = f
        self.n_rows = n
        self.vwap = vwap_col
        self.minute_vol = vol_col
        self._postprocess()

    # ------------------------------------------------------------------
    def _postprocess(self) -> None:
        eng = self.eng
        candles = eng.candles
        nc = len(candles)
        self.ncandles = nc
        # pass-through per-candle closed indicator arrays (captured at commit)
        self.c_mst_dir = eng.c_mst_dir
        self.c_mst_line = eng.c_mst_line
        self.c_bst_dir = eng.c_bst_dir
        self.c_bst_line = eng.c_bst_line
        self.c_macd = eng.c_macd
        self.c_macd_sig = eng.c_macd_sig
        self.c_rsi = eng.c_rsi
        self.c_adx = eng.c_adx
        self.c_pdi = eng.c_pdi
        self.c_ndi = eng.c_ndi
        self.c_ema20 = eng.c_ema20
        self.c_ema50 = eng.c_ema50
        self.c_ema200 = eng.c_ema200
        self.c_bar_count = eng.c_bar_count

        # per-candle volume from raw ticks (all trades of the minute)
        minute_vol_total: Dict[datetime, float] = {}
        minute_last_ts: Dict[datetime, datetime] = {}
        rows = load_day_rows(self.day)
        for ts, price, qty in rows:
            m = msk(ts).replace(second=0, microsecond=0, tzinfo=None)
            minute_vol_total[m] = minute_vol_total.get(m, 0.0) + qty
            if m not in minute_last_ts or ts > minute_last_ts[m]:
                minute_last_ts[m] = ts
        self.c_vol = [minute_vol_total.get(c["minute"], 0.0) for c in candles]
        # VWAP at candle end (tick-weighted session VWAP at minute end)
        vwap_at = self._vwap_lookup()
        self.c_vwap_end = [vwap_at(minute_last_ts.get(c["minute"])) for c in candles]

        # volume MA5/MA20 over committed candles
        c_vol = self.c_vol
        self.c_vol_ma5 = [None] * nc
        self.c_vol_ma20 = [None] * nc
        for j in range(nc):
            if j >= 4:
                self.c_vol_ma5[j] = sum(c_vol[j - 4:j + 1]) / 5.0
            if j >= 19:
                self.c_vol_ma20[j] = sum(c_vol[j - 19:j + 1]) / 20.0

        # rolling structure per candle: high/low of last N closed candles
        # (window INCLUDES candle j; replay uses value at last_closed)
        highs = [c["high"] for c in candles]
        lows = [c["low"] for c in candles]
        closes = [c["close"] for c in candles]
        self.c_local_high = {}
        self.c_local_low = {}
        for N in (1, 3, 5, 10, 15, 20):
            lh = [None] * nc
            ll = [None] * nc
            for j in range(nc):
                lo_i = max(0, j - N + 1)
                lh[j] = max(highs[lo_i:j + 1])
                ll[j] = min(lows[lo_i:j + 1])
            self.c_local_high[N] = lh
            self.c_local_low[N] = ll

        # range compression: width of last-20 window / close, with a
        # percentile vs the previous 100 candles (causal)
        w20 = [None] * nc
        w20_pct = [None] * nc
        for j in range(nc):
            lo_i = max(0, j - 19)
            w = (max(highs[lo_i:j + 1]) - min(lows[lo_i:j + 1])) / closes[j]
            w20[j] = w
            lo_p = max(0, j - 100)
            hist = [x for x in w20[lo_p:j] if x is not None]
            if hist:
                w20_pct[j] = sum(1 for x in hist if x < w) / len(hist)
        self.c_w20 = w20
        self.c_w20_pct = w20_pct

        # minutes since last flip event per row (causal)
        self.since = self._compute_since()

        # MACD histogram two-candles-ago (for "rising twice" filter)
        self.c_hist = self.eng.c_hist
        self.c_hist_prev = [None] + self.c_hist[:-1]

    def _vwap_lookup(self):
        times = self._vwap_times
        cum_pv = self._vwap_cum_pv
        cum_q = self._vwap_cum_q

        def at(ts):
            if ts is None:
                return None
            k = bisect_right(times, ts)
            if k == 0 or cum_q[k - 1] <= 0:
                return None
            return cum_pv[k - 1] / cum_q[k - 1]
        return at

    def _compute_since(self) -> Dict[str, List[Optional[float]]]:
        """Seconds since last flip event of each type, per row (causal)."""
        out = {"mst_up": [None] * self.n_rows, "macd_up": [None] * self.n_rows,
               "bst_up": [None] * self.n_rows,
               "mst_down": [None] * self.n_rows, "macd_down": [None] * self.n_rows}
        last = {"mst_up": None, "macd_up": None, "bst_up": None,
                "mst_down": None, "macd_down": None}
        for i, rec in enumerate(self.stream):
            ts = rec[0]
            if rec[2]:
                last["mst_up"] = ts
            if rec[3]:
                last["mst_down"] = ts
            if rec[4]:
                last["macd_up"] = ts
            if rec[5]:
                last["macd_down"] = ts
            if rec[6]:
                last["bst_up"] = ts
            for k, v in last.items():
                out[k][i] = (ts - v).total_seconds() if v is not None else None
        return out


def build_day_features(day: str, cfg: Dict) -> DayFeatures:
    return DayFeatures(day, cfg)

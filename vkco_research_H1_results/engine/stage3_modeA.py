"""Stage 3 — Mode A: frozen entries × exit variants (ТЗ §12-14) and
random-control baselines (ТЗ §12).

Mode A = independent virtual positions per frozen signal (overlap allowed).
Each signal is replayed identically under every exit variant; results are
NOT mixed with Mode B (sequential) statistics.

Implementation: per-day batch arrays are loaded ONCE; per-signal exit search
is VECTORIZED (numpy scans).  A scalar reference implementation
(`replay_signal_scalar`) is kept for equivalence tests
(tests/test_engine.py::test_vectorized_equals_scalar).

Causality (identical to Mode B):
  * entry fill = FIRST tick of the batch after the signal bar (b_open)
    x (1+slip*side);  the entry batch is never stop-tested/managed;
  * stop tested against the PREVIOUSLY active stop (new stop applies from
    the next batch — enforced via shifted stop paths);
  * same-batch stop & TP & session-end precedence: session end > stop > TP
    (conservative under intra-batch ambiguity);
  * stop fill = min(stop, low)*(1-slip) LONG / max(stop, high)*(1+slip) SHORT.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import COMMISSION_PER_SIDE, SLIPPAGE_PER_SIDE
from exits import VARIANTS, initial_stop, round_step_down
from tf_data import build_batches, load_day_ticks
from tf_engine import SESSION_END_MIN, SESSION_START_MIN, us_iso, iso_to_msk

MSK = dt.timezone(dt.timedelta(hours=3))

BE_ACT = 0.0050
BE_LVL = 0.0014


def _minute_of_day_arr(ts_us: np.ndarray) -> np.ndarray:
    return ((ts_us // 1_000_000 // 60 + 180) % 1440).astype(np.int64)


class DayBatches:
    """Cached batch arrays + per-day causal indicator lookups (loaded once)."""

    def __init__(self, date: str, bar_state: Optional[dict] = None):
        d = load_day_ticks(date)
        if d is None or len(d[0]) == 0:
            self.ok = False
            return
        self.ok = True
        self.date = date
        ts, price, qty, _ = d
        (self.b_ts, self.b_open, self.b_high, self.b_low, self.b_close,
         self.b_qty, self.b_pv) = build_batches(ts, price, qty)
        self.nb = len(self.b_ts)
        self.mod = _minute_of_day_arr(self.b_ts)
        sess = np.flatnonzero(self.mod >= SESSION_END_MIN)
        self.sess_idx = int(sess[0]) if len(sess) else self.nb
        # per-batch causal atr10 / swing5 / mst_dir from the freeze barlog
        st = bar_state or {}
        n = self.nb
        self.atr = np.full(n, np.nan)
        self.swing = np.full(n, np.nan)
        self.mst_dir = np.zeros(n, dtype=np.int64)
        if st.get("commits") is not None and len(st["commits"]):
            pos = np.searchsorted(st["commits"], np.arange(n), side="right") - 1
            valid = pos >= 0
            self.atr[valid] = st["atr10"][pos[valid]]
            self.swing[valid] = st["swing5"][pos[valid]]
            self.mst_dir[valid] = st["mst_dir"][pos[valid]]
        self.b_ts_i = self.b_ts.astype(np.int64)


def _first_true(mask: np.ndarray) -> int:
    """Index of first True in mask, or len(mask) if none."""
    idx = np.flatnonzero(mask)
    return int(idx[0]) if len(idx) else len(mask)


def _iso(ts_us: int) -> str:
    return dt.datetime.fromtimestamp(ts_us / 1e6, tz=MSK).isoformat()


def replay_signal(dd: DayBatches, sig: dict, stop_policy: str, variant: str,
                  side: int = 1, cost_mult: float = 1.0,
                  variant_params: Optional[dict] = None) -> Optional[dict]:
    """Vectorized replay of one frozen signal (independent virtual position)."""
    i0 = sig["commit_batch_idx"]
    if i0 is None or i0 < 0 or i0 + 1 >= dd.nb:
        return None                      # signal cannot be traded (day end)
    commission = COMMISSION_PER_SIDE * cost_mult
    slippage = SLIPPAGE_PER_SIDE * cost_mult
    e = i0 + 1
    # entry window guard (Mode B parity): no new entries at/after the
    # session force-close time (22:59 MSK) or before 07:00 MSK
    if int(dd.mod[e]) < SESSION_START_MIN or int(dd.mod[e]) > SESSION_END_MIN:
        return None
    b_open_e = float(dd.b_open[e])
    fill = b_open_e * (1 + slippage * side)
    stop0, defined = initial_stop(stop_policy, side, fill,
                                  sig.get("bst_line"), sig.get("bst_atr"))
    if not defined or stop0 is None:
        return dict(status="rejected", reason="stop_undefined", day=dd.date)
    valid = (stop0 < fill) if side == 1 else (stop0 > fill)
    if not valid:
        return dict(status="rejected", reason="invalid_stop", day=dd.date)

    n = dd.nb
    low = dd.b_low; high = dd.b_high; close = dd.b_close; ts = dd.b_ts_i
    params = dict(VARIANTS[variant]) if variant in VARIANTS else dict(kind=variant)
    if variant in ("TP1", "TP2", "REV"):
        params = dict(kind="X1")
    kind = params["kind"]

    # ------------- session end index (first batch at/after 22:59 MSK)
    sess = dd.sess_idx
    # scan horizon for exits: [e+1, n) but bounded by session end for closes
    lo_idx = e + 1

    exit_i = None
    exit_raw = None
    exit_reason = None
    exit_stop = stop0
    mfe_max = 0.0
    mae_min = 0.0
    mfe_end = e          # last batch included in MFE/MAE accounting
    tp_lvl = None
    if variant == "TP1":
        tp_lvl = 0.01
    elif variant == "TP2":
        tp_lvl = 0.02

    # ---------------- X1 / TP / REV (constant stop)
    if kind == "X1":
        stop_lvl = stop0
        hit = ((low[lo_idx:] <= stop_lvl) if side == 1
               else (high[lo_idx:] >= stop_lvl))
        k_stop = lo_idx + _first_true(hit)
        # exit precedence (scalar parity): session end > stop > TP > REV
        k_exit = sess if sess > lo_idx else n
        # TP/REV scans
        k_tp = n
        if tp_lvl is not None:
            tl = fill * (1 + tp_lvl * side)
            th = ((high[lo_idx:] >= tl) if side == 1 else (low[lo_idx:] <= tl))
            k_tp = lo_idx + _first_true(th)
        k_rev = n
        if variant == "REV":
            against = (dd.mst_dir[lo_idx:] != side) & (dd.mst_dir[lo_idx:] != 0)
            k_rev = lo_idx + _first_true(against)
        k_first = min(k_stop, k_tp, k_rev, k_exit)
        if k_first >= n:
            # no exit trigger inside the day: force close at last batch
            exit_i = n - 1
            exit_raw = float(close[n - 1])
            exit_reason = "SESSION_END"
            mfe_end = n - 1
        else:
            exit_i = k_first
            mfe_end = k_first - 1
            if k_first == k_stop and k_stop < k_exit \
                    and k_stop <= k_tp and k_stop <= k_rev:
                raw = min(stop_lvl, float(low[k_first])) if side == 1 \
                    else max(stop_lvl, float(high[k_first]))
                exit_raw = raw
                exit_reason = "INITIAL_SL" if stop_policy == "FIX08" \
                    else ("INITIAL_BST_SL" if stop_policy == "BST"
                          else "INITIAL_BST_ATR_SL")
                exit_stop = stop_lvl
            elif k_first == k_tp:
                tl = fill * (1 + tp_lvl * side)
                open_k = float(dd.b_open[k_first])
                raw = min(tl, open_k) if side == 1 else max(tl, open_k)
                exit_raw = raw
                exit_reason = "TAKE_PROFIT"
            elif k_first == k_rev:
                exit_raw = float(close[k_first])
                exit_reason = "REVERSE_SIGNAL"
            else:  # session end
                exit_raw = float(close[k_first])
                exit_reason = "SESSION_END"
                mfe_end = k_first - 1

    # ---------------- T5..T120 (fixed time exits)
    elif kind == "T1":
        minutes = int(params.get("minutes", 30))
        horizon_us = minutes * 60 * 1_000_000
        target = int(ts[e]) + horizon_us
        j = int(np.searchsorted(ts, target, side="left"))
        k_time = max(j, e + 1)
        k_exit = sess if sess > e else n
        stop_lvl = stop0
        hit = ((low[lo_idx:] <= stop_lvl) if side == 1
               else (high[lo_idx:] >= stop_lvl))
        k_stop = lo_idx + _first_true(hit)
        k_first = min(k_stop, k_time, k_exit)
        if k_first >= n:
            exit_i = n - 1
            exit_raw = float(close[n - 1])
            exit_reason = "SESSION_END"
            mfe_end = n - 1
        elif k_first == k_stop and k_stop <= k_time and k_stop < k_exit:
            exit_i = k_first
            raw = min(stop_lvl, float(low[k_first])) if side == 1 \
                else max(stop_lvl, float(high[k_first]))
            exit_raw = raw
            exit_reason = "INITIAL_SL" if stop_policy == "FIX08" \
                else ("INITIAL_BST_SL" if stop_policy == "BST"
                      else "INITIAL_BST_ATR_SL")
            mfe_end = k_first - 1
        else:
            exit_i = k_first
            exit_raw = float(close[k_first])
            exit_reason = "TIME_EXIT" if k_first == k_time else "SESSION_END"
            mfe_end = k_first - 1

    # ---------------- managed variants (BE + trailing families)
    else:
        act_lvl = fill * (1 + BE_ACT * side)
        crossed = ((close[lo_idx:] >= act_lvl) if side == 1
                   else (close[lo_idx:] <= act_lvl))
        act_pos = _first_true(crossed)
        act_idx = lo_idx + act_pos if act_pos < len(crossed) else n
        be_stop = fill * (1 + BE_LVL * side)
        # peak since entry (fav extreme), causal: peak[k] = max(high[e..k])
        fav = high if side == 1 else low
        peak_from_e = np.maximum.accumulate(fav[e:])
        # stop level AFTER each batch k (tested from k+1)
        stop_after = np.full(n, np.nan)
        # before activation: initial stop only (BE can fire ON the activation
        # batch — V6.1 X0 raises BE there; C*/A*/S1 also raise BE at act)
        if act_idx < n:
            k = act_idx
            if kind == "X0":
                # on activation batch: BE raise + trail to peak*(1-off)
                peak_k = peak_from_e[k - e]
                cand = peak_k * (1 - params["ts_off"] * side)
                stop_after[k] = max(stop0, be_stop, cand)
            else:
                stop_after[k] = max(stop0, be_stop)
        if kind == "X0":
            # initial stop is active from entry until the activation batch
            pre = np.flatnonzero(((low[e + 1:act_idx] <= stop0) if side == 1
                                  else (high[e + 1:act_idx] >= stop0))
                                 if act_idx < n else
                                 ((low[e + 1:] <= stop0) if side == 1
                                  else (high[e + 1:] >= stop0)))
            if len(pre):
                exit_i = e + 1 + int(pre[0])
                exit_stop = stop0
                exit_reason = "STOP_PRE_ACT"
            # step ladder handled EVENT-DRIVEN (numpy scans between events):
            # between management events the stop is constant, so each event
            # costs one O(n) numpy scan (V6.1 X0 semantics preserved)
            i = (act_idx + 1) if act_idx < n else n
            stop_now = stop_after[act_idx] if act_idx < n else stop0
            peak_now = peak_from_e[act_idx - e] if act_idx < n else fill
            next_step = (float(close[act_idx]) * (1 + params["ts_step"] * side)
                         if act_idx < n else None)
            ts_active = act_idx < n
            while i < n and i < sess and exit_i is None:
                seg_stop = ((low[i:sess] <= stop_now) if side == 1
                            else (high[i:sess] >= stop_now))
                k_stop = i + _first_true(seg_stop)
                k_step = n
                if ts_active and next_step is not None:
                    seg_step = ((close[i:sess] >= next_step) if side == 1
                                else (close[i:sess] <= next_step))
                    k_step = i + _first_true(seg_step)
                if k_stop < min(k_step, sess):
                    exit_i = k_stop
                    exit_stop = stop_now
                    break
                if k_step < sess:
                    peak_now = max(peak_now, float(high[k_step])) if side == 1 \
                        else min(peak_now, float(low[k_step]))
                    cand = peak_now * (1 - params["ts_off"] * side)
                    if (cand > stop_now) if side == 1 else (cand < stop_now):
                        stop_now = cand
                    next_step = peak_now * (1 + params["ts_step"] * side)
                    i = k_step + 1
                else:
                    break
            if exit_i is not None:
                raw = min(exit_stop, float(low[exit_i])) if side == 1 \
                    else max(exit_stop, float(high[exit_i]))
                exit_raw = raw
                exit_reason = exit_reason or "TRAILING_STOP"
            # fall through to session-end handling below
        elif kind in ("C1", "C2"):
            off = params["off"]
            # peak is monotone (cummax/cummin) -> cand is monotone; the
            # ratchet is just max(be_stop, cand) with no extra accumulate
            ks = np.arange(act_idx + 1, n)
            if len(ks):
                cand = peak_from_e[ks - e] * (1 - off * side)
                if side == 1:
                    stop_after[ks] = np.maximum(be_stop, cand)
                else:
                    stop_after[ks] = np.minimum(be_stop, cand)
        elif kind in ("A1", "A2", "A3"):
            mult = params["atr_mult"]
            ks = np.arange(act_idx + 1, n)
            if len(ks):
                atr = dd.atr[ks]
                cand = peak_from_e[ks - e] - mult * np.where(np.isnan(atr), 0.0, atr) * side
                if side == 1:
                    acc = np.maximum.accumulate(np.where(np.isnan(atr), -np.inf, cand))
                    stop_after[ks] = np.maximum(be_stop, acc)
                else:
                    acc = np.minimum.accumulate(np.where(np.isnan(atr), np.inf, cand))
                    stop_after[ks] = np.minimum(be_stop, acc)
        elif kind == "S1":
            buf = params["swing_buf"]
            ks = np.arange(act_idx + 1, n)
            if len(ks):
                sw = dd.swing[ks]
                cand = sw * (1 - buf * side)
                if side == 1:
                    acc = np.maximum.accumulate(np.where(np.isnan(sw), -np.inf, cand))
                    stop_after[ks] = np.maximum(be_stop, acc)
                else:
                    acc = np.minimum.accumulate(np.where(np.isnan(sw), np.inf, cand))
                    stop_after[ks] = np.minimum(be_stop, acc)
        else:
            raise ValueError(f"unknown exit kind {kind}")

        if kind != "X0":
            # test_stop[k] = stop after batch k-1 (shifted); test from e+1
            # stop0 applies at k=e+1
            hit = np.zeros(n, dtype=bool)
            test_stop = np.full(n, np.nan)
            if act_idx < n:
                # batches before activation keep stop0
                k0 = e + 1
                hit[k0:act_idx] = ((low[k0:act_idx] <= stop0) if side == 1
                                   else (high[k0:act_idx] >= stop0))
                # from act_idx: stop_after[k-1] (BE raised ON act applies from act+1)
                ks = np.arange(act_idx, n)
                prev_stop = np.empty(len(ks))
                # stop as of BEFORE the activation batch is still the initial
                # stop (no management happened before activation)
                prev_stop[0] = stop0
                if len(ks) > 1:
                    prev_stop[1:] = stop_after[ks[:-1]]
                test_stop[ks] = prev_stop
                hit[ks] = ((low[ks] <= test_stop[ks]) if side == 1
                           else (high[ks] >= test_stop[ks]))
                hit[ks] &= ~np.isnan(test_stop[ks])
            else:
                hit[e + 1:] = ((low[e + 1:] <= stop0) if side == 1
                               else (high[e + 1:] >= stop0))
            k_stop = e + 1 + _first_true(hit[e + 1:])
            k_exit = sess if sess > e else n
            k_first = min(k_stop, k_exit)
            if k_first >= n:
                exit_i = n - 1
                exit_raw = float(close[n - 1])
                exit_reason = "SESSION_END"
                mfe_end = n - 1
            elif k_first == k_stop and k_first < k_exit:
                exit_i = k_first
                ts_lvl = float(test_stop[k_first]) if not np.isnan(test_stop[k_first]) \
                    else stop0
                raw = min(ts_lvl, float(low[k_first])) if side == 1 \
                    else max(ts_lvl, float(high[k_first]))
                exit_stop = ts_lvl
                exit_raw = raw
                exit_reason = ("BREAKEVEN_STOP"
                               if abs(ts_lvl - be_stop) < 1e-9 or ts_lvl == stop0
                               else "TRAILING_STOP")
                mfe_end = k_first - 1
            else:
                exit_i = k_first
                exit_raw = float(close[k_first])
                exit_reason = "SESSION_END"
                mfe_end = k_first - 1

        # X0 session-end / no-exit handling
        if kind == "X0":
            k_exit = sess if sess > e else n
            if exit_i is None or exit_i >= k_exit:
                exit_i = k_exit if k_exit < n else n - 1
                exit_raw = float(close[exit_i])
                exit_reason = "SESSION_END"
                mfe_end = exit_i - 1
            else:
                mfe_end = exit_i - 1
                exit_stop = stop_now
                exit_reason = ("BREAKEVEN_STOP"
                               if abs(exit_stop - be_stop) < 1e-9 else "TRAILING_STOP")
        if exit_reason == "STOP_PRE_ACT":
            exit_reason = "INITIAL_SL" if stop_policy == "FIX08" \
                else ("INITIAL_BST_SL" if stop_policy == "BST"
                      else "INITIAL_BST_ATR_SL")

    # ---------------- MFE/MAE over survived batches (post-entry, exit batch
    # excluded from management — V6.1 parity)
    if mfe_end >= e + 1:
        fav = high[e + 1:mfe_end + 1]
        unf = low[e + 1:mfe_end + 1]
        if side == 1:
            mfe_max = max(0.0, float(np.max((fav - fill) / fill))) if len(fav) else 0.0
            mae_min = min(0.0, float(np.min((unf - fill) / fill))) if len(unf) else 0.0
        else:
            mfe_max = max(0.0, float(np.max((fill - unf) / fill))) if len(unf) else 0.0
            mae_min = min(0.0, float(np.min((fill - fav) / fill))) if len(fav) else 0.0

    exit_price = exit_raw * (1 - slippage) if side == 1 \
        else exit_raw * (1 + slippage)
    gross = side * (exit_price - fill)
    exit_commission = exit_price * commission
    net = gross - fill * commission - exit_commission
    e0 = _iso(int(ts[e]))
    e1 = _iso(int(ts[exit_i]))
    dur = int((dt.datetime.fromisoformat(e1) - dt.datetime.fromisoformat(e0))
              .total_seconds())
    return dict(
        day=dd.date, variant=variant, stop_policy=stop_policy,
        cost_mult=cost_mult, side=side,
        signal_ts=iso_to_msk(sig["ts_iso"]), entry_ts=iso_to_msk(e0),
        exit_ts=iso_to_msk(e1),
        entry_price=round(fill, 6), entry_decision_price=round(b_open_e, 6),
        exit_price=round(exit_price, 6), exit_raw_price=round(exit_raw, 6),
        initial_stop=round(stop0, 6), final_stop=round(float(exit_stop), 6),
        stop_type=exit_reason if exit_reason in (
            "BREAKEVEN_STOP", "TRAILING_STOP", "ATR_TRAILING_STOP",
            "STRUCTURAL_STOP") else ("INITIAL_SL" if stop_policy == "FIX08"
                                     else "INITIAL_BST_SL" if stop_policy == "BST"
                                     else "INITIAL_BST_ATR_SL"),
        exit_reason=exit_reason, duration_sec=dur,
        mfe=round(mfe_max, 6), mae=round(mae_min, 6),
        gross=round(gross, 6),
        entry_commission=round(fill * commission, 6),
        exit_commission=round(exit_commission, 6),
        entry_slip=round(fill - b_open_e, 6) if side == 1 else round(b_open_e - fill, 6),
        exit_slip=round(exit_raw - exit_price, 6) if side == 1
                  else round(exit_price - exit_raw, 6),
        net=round(net, 6),
        signal_price=round(float(sig["signal_price"]), 6),
        status="ok",
    )


def replay_signals_for_day(dd: DayBatches, sigs: list, stop_policy: str,
                           variant: str, side: int = 1,
                           cost_mult: float = 1.0) -> list:
    out = []
    for sig in sorted(sigs, key=lambda s: s["commit_batch_idx"] or 0):
        r = replay_signal(dd, sig, stop_policy, variant, side=side,
                          cost_mult=cost_mult)
        if r is not None:
            out.append(r)
    return out


# =====================================================================
# Scalar reference implementation — used ONLY by equivalence tests.
# Deliberately simple loop, mirrors V6.1 batch semantics directly.
# =====================================================================
def replay_signal_scalar(dd: DayBatches, sig: dict, stop_policy: str,
                         variant: str, side: int = 1,
                         cost_mult: float = 1.0) -> Optional[dict]:
    i0 = sig["commit_batch_idx"]
    if i0 is None or i0 < 0 or i0 + 1 >= dd.nb:
        return None
    commission = COMMISSION_PER_SIDE * cost_mult
    slippage = SLIPPAGE_PER_SIDE * cost_mult
    e = i0 + 1
    if int(dd.mod[e]) < SESSION_START_MIN or int(dd.mod[e]) > SESSION_END_MIN:
        return None
    fill = float(dd.b_open[e]) * (1 + slippage * side)
    stop0, defined = initial_stop(stop_policy, side, fill,
                                  sig.get("bst_line"), sig.get("bst_atr"))
    if not defined or stop0 is None:
        return dict(status="rejected", reason="stop_undefined", day=dd.date)
    if not ((stop0 < fill) if side == 1 else (stop0 > fill)):
        return dict(status="rejected", reason="invalid_stop", day=dd.date)
    params = dict(VARIANTS[variant]) if variant in VARIANTS else dict(kind=variant)
    if variant in ("TP1", "TP2", "REV"):
        params = dict(kind="X1")
    stop = stop0
    tp = {"TP1": 0.01, "TP2": 0.02}.get(variant)
    kind = params["kind"]
    be_stop = fill * (1 + BE_LVL * side)
    be_done = ts_done = False
    peak = fill
    next_step = None
    exit_i = None
    exit_raw = None
    exit_reason = None
    mfe = 0.0
    mae = 0.0
    for i in range(e + 1, dd.nb):
        if dd.mod[i] >= SESSION_END_MIN:
            exit_i, exit_raw, exit_reason = i, float(dd.b_close[i]), "SESSION_END"
            break
        hit = (dd.b_low[i] <= stop) if side == 1 else (dd.b_high[i] >= stop)
        if hit:
            exit_i = i
            exit_raw = min(stop, float(dd.b_low[i])) if side == 1 \
                else max(stop, float(dd.b_high[i]))
            exit_reason = "STOP"
            break
        if tp is not None:
            tl = fill * (1 + tp * side)
            if ((dd.b_high[i] >= tl) if side == 1 else (dd.b_low[i] <= tl)):
                o = float(dd.b_open[i])
                exit_i = i
                exit_raw = min(tl, o) if side == 1 else max(tl, o)
                exit_reason = "TAKE_PROFIT"
                break
        if variant == "REV" and dd.mst_dir[i] != 0 and dd.mst_dir[i] != side:
            exit_i = i
            exit_raw = float(dd.b_close[i])
            exit_reason = "REVERSE_SIGNAL"
            break
        if kind == "T1":
            horizon = int(params.get("minutes", 30)) * 60 * 1_000_000
            if int(dd.b_ts_i[i]) - int(dd.b_ts_i[e]) >= horizon:
                exit_i = i
                exit_raw = float(dd.b_close[i])
                exit_reason = "TIME_EXIT"
                break
        fav = float(dd.b_high[i]) if side == 1 else float(dd.b_low[i])
        unf = float(dd.b_low[i]) if side == 1 else float(dd.b_high[i])
        mfe = max(mfe, side * (fav - fill) / fill)
        mae = min(mae, side * (unf - fill) / fill)
        peak = max(peak, fav) if side == 1 else min(peak, fav)
        if kind not in ("X1", "T1") and tp is None:
            act = fill * (1 + BE_ACT * side)
            crossed = (dd.b_close[i] >= act) if side == 1 else (dd.b_close[i] <= act)
            if not be_done and crossed:
                be_done = True
                if (be_stop > stop) if side == 1 else (be_stop < stop):
                    stop = be_stop
            if kind == "X0":
                if not ts_done and crossed:
                    ts_done = True
                    next_step = float(dd.b_close[i]) * (1 + params["ts_step"] * side)
                    cand = peak * (1 - params["ts_off"] * side)
                    if (cand > stop) if side == 1 else (cand < stop):
                        stop = cand
                elif ts_done and next_step is not None and \
                        ((dd.b_close[i] >= next_step) if side == 1
                         else (dd.b_close[i] <= next_step)):
                    cand = peak * (1 - params["ts_off"] * side)
                    if (cand > stop) if side == 1 else (cand < stop):
                        stop = cand
                    next_step = peak * (1 + params["ts_step"] * side)
            elif kind in ("C1", "C2") and be_done:
                cand = peak * (1 - params["off"] * side)
                if (cand > stop) if side == 1 else (cand < stop):
                    stop = cand
            elif kind in ("A1", "A2", "A3") and be_done and not np.isnan(dd.atr[i]):
                cand = peak - params["atr_mult"] * float(dd.atr[i]) * side
                if (cand > stop) if side == 1 else (cand < stop):
                    stop = cand
            elif kind == "S1" and be_done and not np.isnan(dd.swing[i]):
                cand = float(dd.swing[i]) * (1 - params["swing_buf"] * side)
                if (cand > stop) if side == 1 else (cand < stop):
                    stop = cand
    if exit_i is None:
        exit_i = dd.nb - 1
        exit_raw = float(dd.b_close[dd.nb - 1])
        exit_reason = "SESSION_END"
        # MFE/MAE include all post-entry batches
        fav = dd.b_high[e + 1:] if side == 1 else dd.b_low[e + 1:]
        unf = dd.b_low[e + 1:] if side == 1 else dd.b_high[e + 1:]
        if len(fav):
            mfe = max(mfe, float(np.max(side * (fav - fill) / fill)))
            mae = min(mae, float(np.min(side * (unf - fill) / fill)))
    exit_price = exit_raw * (1 - slippage) if side == 1 \
        else exit_raw * (1 + slippage)
    gross = side * (exit_price - fill)
    net = gross - fill * commission - exit_price * commission
    e0 = _iso(int(dd.b_ts_i[e]))
    e1 = _iso(int(dd.b_ts_i[exit_i]))
    dur = int((dt.datetime.fromisoformat(e1) - dt.datetime.fromisoformat(e0)).total_seconds())
    return dict(day=dd.date, variant=variant, stop_policy=stop_policy,
                cost_mult=cost_mult, side=side, signal_ts=iso_to_msk(sig["ts_iso"]),
                entry_ts=iso_to_msk(e0), exit_ts=iso_to_msk(e1),
                entry_price=round(fill, 6),
                entry_decision_price=round(float(dd.b_open[e]), 6),
                exit_price=round(exit_price, 6), exit_raw_price=round(exit_raw, 6),
                initial_stop=round(stop0, 6), final_stop=round(float(stop), 6),
                stop_type="SCALAR", exit_reason=exit_reason, duration_sec=dur,
                mfe=round(mfe, 6), mae=round(mae, 6), gross=round(gross, 6),
                entry_commission=round(fill * commission, 6),
                exit_commission=round(exit_price * commission, 6),
                entry_slip=0.0, exit_slip=0.0, net=round(net, 6),
                signal_price=round(float(sig["signal_price"]), 6), status="ok")

"""V6.2 core studies: signal freezing (Mode A entries), exit replay (Mode A),
sequential trading (Mode B), parallel day-level driver.

Mode A (independent virtual positions):
  * the signal stream is recorded ONCE per family — it does not depend on
    any exit or stop policy (ТЗ: same entries for every exit variant);
  * per stop policy, entry validity (stop < slipped fill) is checked;
    invalid-stop signals are counted as registered rejections;
  * every valid signal is replayed independently under each
    (stop policy x exit variant) — virtual positions MAY overlap in time
    and are labelled as virtual (never presented as an executable
    single-position equity).

Mode B (sequential trading):
  * full single-position simulation: signals while a position is open are
    skipped; cooldown after exit applies; exits by the variant under test;
  * different variants legitimately lead to different taken entries — this
    is the honest executability test and is reported separately.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np

from data_io import (MSK, SESSION_END, DayData, get_day, load_candles,
                     prior_trading_days, full_session_days, make_folds,
                     all_days_seg)
from exit_manager import (ExitManager, Position, VARIANTS, initial_stop,
                          protocol_stop, round_step_down)
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts, us_iso

UTC = timezone.utc
V62 = Path(__file__).resolve().parents[1]
RESULTS = V62 / "results"

FAMILIES = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOP_POLICIES = ("BST", "BST_ATR", "FIX08")
VARIANT_NAMES = ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1")


# ------------------------------------------------------------------ BarContext
class BarContext:
    """Committed-bar lookups per batch index: ATR(10) and swing low (5 bars),
    over the warmup-extended bar history (V6.1 semantics: warmup candles in
    the SAME order V6.1 feeds them, then the day's own 1m bars)."""

    def __init__(self, dd: DayData, warmup_days: list):
        # --- day bars: group batches by MSK minute
        b_ts = dd.b_ts
        msk_min = ((b_ts // 60_000_000) * 60_000_000) + (3 * 3600 * 1_000_000)
        # NOTE: MSK minute index computed in UTC-microsecond space (UTC+3h);
        # batches sharing a minute share the value.
        change = np.flatnonzero(np.diff(msk_min)) + 1
        starts = np.concatenate([[0], change])
        ends = np.concatenate([change, [len(b_ts)]])
        bar_of_batch = np.zeros(len(b_ts), dtype=np.int64)
        for bi in range(len(starts)):
            bar_of_batch[starts[bi]:ends[bi]] = bi
        day_h = np.maximum.reduceat(dd.b_high, starts)
        day_l = np.minimum.reduceat(dd.b_low, starts)
        day_c = dd.b_close[ends - 1]
        # --- warmup bars (candles, order preserved as V6.1 feeds them)
        w_h, w_l, w_c = [], [], []
        for d in warmup_days:
            rows = load_candles(d)
            if rows is None:
                continue
            for r in rows:
                w_h.append(r["high"]); w_l.append(r["low"]); w_c.append(r["close"])
        h = np.array(list(w_h) + list(day_h), dtype=float)
        l = np.array(list(w_l) + list(day_l), dtype=float)
        c = np.array(list(w_c) + list(day_c), dtype=float)
        # --- true ranges (bridged across warmup -> day boundary)
        trs = np.empty(len(h))
        trs[0] = h[0] - l[0]
        if len(h) > 1:
            trs[1:] = np.maximum.reduce([
                h[1:] - l[1:], np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])])
        self.trs = trs
        self.lows = l
        self.warm_n = len(w_h)
        self.bar_of_batch = bar_of_batch
        self.n_day_bars = len(starts)
        # prefix sums for O(1) ATR
        self._tr_cumsum = np.concatenate([[0.0], np.cumsum(trs)])
        # rolling min for swing (window 5) over committed counts
        self._swing5 = _rolling_min(self.lows, 5)

    def committed(self, batch_idx: int) -> int:
        return int(self.warm_n + self.bar_of_batch[batch_idx])

    def atr10_at(self, batch_idx: int):
        k = self.committed(batch_idx)
        if k < 10:
            return None
        return float((self._tr_cumsum[k] - self._tr_cumsum[k - 10]) / 10.0)

    def swing_low_at(self, batch_idx: int, nbars: int = 5):
        k = self.committed(batch_idx)
        if k < nbars:
            return None
        if nbars == 5:
            return float(self._swing5[k - 1])
        return float(np.min(self.lows[k - nbars:k]))


def _rolling_min(a: np.ndarray, w: int) -> np.ndarray:
    """out[k] = min(a[k-w+1..k]) for k>=w-1, else inf (never used below w)."""
    out = np.full(len(a), np.inf)
    if len(a) == 0:
        return out
    for k in range(w - 1, len(a)):
        out[k] = a[k - w + 1:k + 1].min()
    return out


# ------------------------------------------------------------------ entry calc
def compute_entry(sig: dict, stop_policy: str, cost_mult: float):
    """(fill, stop, stop_type, defined) for a recorded signal under a policy."""
    slip = 0.0002 * cost_mult
    fill = sig["signal_price"] * (1 + slip)
    bst_line = sig.get("bst_line")
    bst_atr = sig.get("bst_atr10")
    if stop_policy == "PROTOCOL":
        raise ValueError("PROTOCOL needs family exit kind; use compute_entry_family")
    stop, defined = initial_stop(stop_policy, fill, sig["signal_price"],
                                  bst_line, bst_atr)
    stop_type = {"BST": "INITIAL_BST_SL", "BST_ATR": "INITIAL_BST_ATR_SL",
                 "FIX08": "FIXED_SL_X1"}[stop_policy]
    valid = defined and stop is not None and stop < fill
    return fill, stop, stop_type, valid


# ------------------------------------------------------------------ Mode A replay
def replay_signal(dd: DayData, ctx: BarContext, sig: dict, stop_policy: str,
                  variant_name: str, variant_params: dict,
                  cost_mult: float = 1.0, keep_path: bool = False) -> Optional[dict]:
    """Replay one frozen signal as an independent virtual position."""
    commission = 0.0005 * cost_mult
    slippage = 0.0002 * cost_mult
    fill, stop, stop_type, valid = compute_entry(sig, stop_policy, cost_mult)
    if not valid:
        return {"status": "rejected", "signal_ts": sig["ts"],
                "policy": stop_policy, "reason": "invalid_stop"}
    params = dict(VARIANTS[variant_name])
    params.update(variant_params or {})
    mgr = ExitManager(params, commission, slippage)
    pos = Position(signal_ts=sig["ts"], signal_batch_idx=int(sig["batch_idx"]),
                   entry_ts=sig["ts"], entry_batch_idx=int(sig["batch_idx"]),
                   entry_price=fill, entry_decision_price=sig["signal_price"],
                   initial_stop=stop, stop=stop, stop_type=stop_type,
                   entry_commission=fill * commission)
    pos.stop_path[0] = (int(sig["ts_us"]), stop, stop_type)
    pos.peak = max(pos.entry_price, sig["signal_price"])
    pos.mfe = max(0.0, (pos.peak - pos.entry_price) / pos.entry_price)
    nb = dd.n_batches
    i0 = int(sig["batch_idx"])
    closed = False
    for i in range(i0 + 1, nb):
        ts_us = int(dd.b_ts[i])
        ts = datetime.fromtimestamp(ts_us / 1_000_000.0, tz=UTC)
        loc = ts.astimezone(MSK)
        b_low = float(dd.b_low[i]); b_high = float(dd.b_high[i])
        b_close = float(dd.b_close[i])
        ts_iso = ts.isoformat()
        t_local = loc.time().replace(tzinfo=None)
        if t_local >= SESSION_END:
            pos.close_out(ts_us, ts_iso, b_close, "SESSION_END",
                          commission, slippage)
            closed = True
            break
        if b_low <= pos.stop:
            raw_fill = min(pos.stop, b_low)
            pos.close_out(ts_us, ts_iso, raw_fill, pos.stop_type,
                          commission, slippage)
            closed = True
            break
        new_mfe = max(pos.mfe, (b_high - pos.entry_price) / pos.entry_price)
        new_mae = min(pos.mae, (b_low - pos.entry_price) / pos.entry_price)
        if new_mfe > pos.mfe:
            pos.mfe_ts = ts_iso
        if new_mae < pos.mae:
            pos.mae_ts = ts_iso
        pos.mfe, pos.mae = new_mfe, new_mae
        pos.peak = max(pos.peak, b_high)
        mgr.on_batch(pos, ts_us, ts_iso, b_close, b_high, b_low,
                     atr10=ctx.atr10_at(i), swing_low=ctx.swing_low_at(i))
    if not closed:
        last_us = int(dd.ts_us[-1])
        pos.close_out(last_us, us_iso(last_us), float(dd.price[-1]),
                      "DATA_END", commission, slippage)
    d = trades_to_dicts([pos], keep_path=keep_path)[0]
    d["status"] = "ok"
    return d


# ------------------------------------------------------------------ freezing
def freeze_family(family_id: str, days: list) -> list:
    """Record the exit-independent signal stream of a family over days."""
    cfg = ENTRY_FAMILIES[family_id]
    out = []
    rejections = []   # structural: no signal possible? (kept empty; per-policy later)
    for day in days:
        warm = prior_trading_days(day, k=10)
        dd = get_day(day)
        sim = DaySim(cfg, "BST", "X1", warmup_days=warm)   # policy irrelevant in record mode
        sigs = sim.record_signals(dd)
        for s in sigs:
            s["day"] = day
            out.append(s)
    return out


def save_signals_csv(family_id: str, signals: list):
    d = RESULTS / "signals"
    d.mkdir(parents=True, exist_ok=True)
    fields = ["day", "batch_idx", "ts", "ts_us", "signal_price",
              "bst_line", "bst_atr10", "mst_atr20"]
    with (d / f"frozen_signals_{family_id}.csv").open("w", newline="",
                                                      encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(signals)


def load_signals_csv(family_id: str) -> list:
    d = RESULTS / "signals"
    with (d / f"frozen_signals_{family_id}.csv").open(newline="",
                                                      encoding="utf-8-sig") as f:
        rows = []
        for r in csv.DictReader(f):
            r["batch_idx"] = int(r["batch_idx"])
            r["ts_us"] = int(r["ts_us"])
            for k in ("signal_price", "bst_line", "bst_atr10", "mst_atr20"):
                r[k] = float(r[k]) if r[k] not in ("", "None") else None
            rows.append(r)
        return rows


# ------------------------------------------------------------------ Mode B runner
def run_sequential_day(family_id, stop_policy, variant_name, variant_params,
                       day, cost_mult=1.0):
    cfg = ENTRY_FAMILIES[family_id]
    warm = prior_trading_days(day, k=10)
    dd = get_day(day)
    sim = DaySim(cfg, stop_policy, variant_name, cost_mult=cost_mult,
                 warmup_days=warm, variant_params=variant_params)
    sim.run_day(dd)
    trades = trades_to_dicts(sim.trades)
    rejects = sim.rejected_entries
    return trades, rejects


# ------------------------------------------------------------------ parallel driver
def _mp_worker(task):
    (family_id, stop_policy, variant_name, variant_params, cost_mult, day) = task
    trades, _ = run_sequential_day(family_id, stop_policy, variant_name,
                                   variant_params, day, cost_mult)
    return task, trades


def run_mode_b_parallel(tasks, workers=2):
    """tasks: list of (family, stop, variant, params, cost_mult, day)."""
    from multiprocessing import Pool
    out = {}
    with Pool(workers) as pool:
        for task, trades in pool.imap_unordered(_mp_worker, tasks, chunksize=8):
            key = (task[0], task[1], task[2], json.dumps(task[3], sort_keys=True),
                   task[4])
            out.setdefault(key, {"task": task, "trades": []})["trades"].extend(trades)
    for v in out.values():
        v["trades"].sort(key=lambda t: t["entry_ts"])
    return list(out.values())

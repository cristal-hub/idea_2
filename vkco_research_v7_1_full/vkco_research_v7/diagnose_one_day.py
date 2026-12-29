"""V7.0.3 §1: one-day comparative diagnostic — ORIGINAL V6.2.2 execution
path vs the CURRENT V7 path on IDENTICAL inputs, with a stage-by-stage
funnel and an automatic FIRST-DIVERGENCE report.  Runs on Windows/Python
3.11 (pure stdlib subprocess + numpy/pandas, no POSIX-only calls).

Compared (ТЗ V7.0.3 §1):
  * source CSV vs NPZ: row counts, ARRAY CONTENT (sha256 + per-array deep
    diff: differing rows, first differing index, max price/ts delta),
    timestamps, price/volume stats;
  * actual imported module paths + indicator source (v61_engine vs
    v61_indicators);
  * ticks and batches processed;
  * indicator warmup;
  * SAMPLED VALUES of MST/BST/MACD (direction, line, macd/signal) at fixed
    session checkpoints (12:00/15:00/18:00 MSK) and at the first signal;
  * signal count; opened/closed positions.

The reference path runs in a SUBPROCESS whose sys.path contains ONLY the
engine directory (exactly how V6.2.2 ran; no V7 code involved).  The V7
path runs through v7.engine_adapter.  Both funnels are compared and the
first divergent stage is reported with concrete values into
first_divergence_report.{json,md}.

Usage (from the repository root):
  python vkco_research_v7\\diagnose_one_day.py --day 2026-08-25
  python vkco_research_v7\\diagnose_one_day.py --day 2026-08-25 --compare-manifest
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

V7 = Path(__file__).resolve().parent
sys.path.insert(0, str(V7))

from v7.paths import find_repo_root, find_engine_dir  # noqa: E402

CHECKPOINT_MINUTES = (12 * 60, 15 * 60, 18 * 60)     # 12:00/15:00/18:00 MSK

REF_SUBPROCESS = r'''
import json, sys, hashlib
from pathlib import Path
import numpy as np
import pandas as pd
engine_dir, v61_dir, data_root, day, out_path = (
    sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
sys.path.insert(0, v61_dir)      # v61_engine for the delivered V6.2.1 engine
sys.path.insert(0, engine_dir)   # engine dir LAST -> engine wins shared names
import data_io as dio
# V7.0.3: the data-root pointer fix (same as import_engine applies) — the
# delivered V6.2.1 engine derives ROOT from parents[2], which in a
# delivery layout points INSIDE the delivery dir; this is a data pointer,
# not trading logic.
if not (Path(dio.ROOT) / "data" / "ticks_tbank").is_dir():
    dio.ROOT = Path(data_root)
    if hasattr(dio, "NPZ_DIR"):
        dio.NPZ_DIR = Path(data_root) / "data" / "ticks_npz"
if not (Path(data_root) / "data" / "ticks_tbank").is_dir():
    raise SystemExit(f"bad data root passed to reference run: {data_root}")
import sim as simmod
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts

def sha(arrs):
    h = hashlib.sha256()
    for a in arrs:
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest()

class Counting:
    """Transparent delegation proxy that only COUNTS and SAMPLES."""
    def __init__(self, inner):
        self._inner = inner
        self.flips_up = self.flips_down = 0
        self.prev_dir = None
        self.previews = 0
        self.last_preview = None
    @property
    def direction(self): return self._inner.direction
    @property
    def atr(self): return self._inner.atr
    def preview(self, *a, **k):
        self.previews += 1
        out = self._inner.preview(*a, **k)
        self.last_preview = out
        d = self._inner.direction
        if self.prev_dir is not None:
            if d == 1 and self.prev_dir != 1: self.flips_up += 1
            if d != 1 and self.prev_dir == 1: self.flips_down += 1
        self.prev_dir = d
        return out
    def commit(self, *a, **k): return self._inner.commit(*a, **k)
    def __getattr__(self, name): return getattr(self._inner, name)

class MacdCounting:
    def __init__(self, inner):
        self._inner = inner
        self.crosses = 0
        self.prev_state = None
        self.last_preview = None
    @property
    def signal_ema(self): return self._inner.signal_ema
    def preview(self, *a, **k):
        out = self._inner.preview(*a, **k)
        self.last_preview = out
        st = out["macd"] > out["signal"]
        if self.prev_state is not None and st != self.prev_state:
            self.crosses += 1
        self.prev_state = st
        return out
    def commit(self, *a, **k): return self._inner.commit(*a, **k)
    def __getattr__(self, name): return getattr(self._inner, name)

fam_cfg = dict(ENTRY_FAMILIES["F5_a_x1"])
warm = dio.prior_trading_days(day, k=10)
warm_rows = 0
for d in warm:
    rows = dio.load_candles(d)
    warm_rows += len(rows) if rows else 0
csv_path = dio.ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
npz_path = dio.NPZ_DIR / f"VKCO_ticks_{day}.npz"
csv_rows = sum(1 for _ in open(csv_path, newline="", encoding="utf-8-sig")) - 1

# ---- deep CSV vs NPZ comparison (content, not just row counts)
df = pd.read_csv(csv_path, dtype={"TRADE_TS": str, "PRICE": float,
                                  "QUANTITY": int, "TRADE_SOURCE": str},
                 usecols=["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
ts_us = (ts.astype("int64") // 1000).to_numpy()
price = df["PRICE"].to_numpy(dtype=np.float64)
qty = df["QUANTITY"].to_numpy(dtype=np.int32)
order = np.argsort(ts_us, kind="stable")
ts_us, price, qty = ts_us[order], price[order], qty[order]
z = np.load(npz_path)
npz_rows = int(len(z["ts_us"]))
npz_sha = sha([z["ts_us"], z["price"], z["qty"]])
csv_sha = sha([ts_us, price, qty])
diff = {"rows_equal": npz_rows == len(ts_us),
        "sha_equal": npz_sha == csv_sha,
        "n_rows_diff": None, "first_diff_idx": None,
        "max_price_diff": None, "max_ts_diff_us": None}
if not diff["sha_equal"] and npz_rows == len(ts_us):
    neq_ts = z["ts_us"] != ts_us
    neq_p = ~np.isclose(z["price"], price, rtol=0, atol=0)
    bad = neq_ts | neq_p
    diff["n_rows_diff"] = int(bad.sum())
    diff["first_diff_idx"] = int(np.flatnonzero(bad)[0]) if bad.any() else None
    if bad.any():
        diff["max_price_diff"] = float(np.max(np.abs(z["price"] - price)[bad]))
        diff["max_ts_diff_us"] = int(np.max(np.abs(
            z["ts_us"][bad].astype(np.int64) -
            ts_us[bad].astype(np.int64))))
price_stats = {"min": float(np.min(price)) if len(price) else None,
               "max": float(np.max(price)) if len(price) else None,
               "mean": float(np.mean(price)) if len(price) else None,
               "qty_total": int(np.sum(qty)) if len(qty) else None}
dd = dio.get_day(day)

def msk_minute(ts):
    from datetime import datetime, timezone, timedelta
    loc = ts.astimezone(timezone(timedelta(hours=3)))
    return loc.hour * 60 + loc.minute

sim = DaySim(fam_cfg, "FIX08", "X1", warmup_days=warm)
mst, bst, macd = Counting(sim.mst), Counting(sim.bst), MacdCounting(sim.macd)
sim.mst, sim.bst, sim.macd = mst, bst, macd

cond = {"mst_up_30min": 0, "bst_up": 0, "touch": 0, "reclaim": 0,
        "all_four": 0}
samples = []
seen_cp = set()
first_signal_taken = {"v": False}
orig_signal = sim._signal
def counting_signal(ts, b_close, b_high, b_low, bs, mst_dir, bst_dir,
                    macd_bull, bst_flip_up):
    c_mst = (mst_dir == 1 and sim.mst_up_since is not None
             and (ts - sim.mst_up_since).total_seconds() >= 1800)
    c_bst = bst_dir == 1
    c_touch = (b_low <= bs["line"]) if bs.get("line") is not None else False
    c_rec = (b_close > bs["line"]) if bs.get("line") is not None else False
    if c_mst: cond["mst_up_30min"] += 1
    if c_bst: cond["bst_up"] += 1
    if c_touch: cond["touch"] += 1
    if c_rec: cond["reclaim"] += 1
    if c_mst and c_bst and c_touch and c_rec: cond["all_four"] += 1
    minute = msk_minute(ts)
    take = (not first_signal_taken["v"]) or \
           any(minute >= cp and cp not in seen_cp for cp in (720, 900, 1080))
    if take:
        entry = {"kind": "first_signal" if not first_signal_taken["v"]
                 else f"checkpoint_{minute//60:02d}:{minute%60:02d}",
                 "minute_msk": minute,
                 "mst_dir": mst_dir,
                 "mst_line": (sim.mst.last_preview or {}).get("line"),
                 "bst_dir": bst_dir,
                 "bst_line": (bs or {}).get("line"),
                 "macd": (sim.macd.last_preview or {}).get("macd"),
                 "macd_signal": (sim.macd.last_preview or {}).get("signal")}
        samples.append(entry)
        if not first_signal_taken["v"]:
            first_signal_taken["v"] = True
        for cp in (720, 900, 1080):
            if minute >= cp and cp not in seen_cp:
                seen_cp.add(cp)
    return orig_signal(ts, b_close, b_high, b_low, bs, mst_dir, bst_dir,
                       macd_bull, bst_flip_up)
sim._signal = counting_signal

signals = sim.record_signals(dd)
# seq pass on a FRESH sim (same construction as the V7 funnel): keeps the
# flip/cross counters aligned to the RECORD pass only
sim_seq = DaySim(fam_cfg, "FIX08", "X1", warmup_days=warm)
trades = trades_to_dicts(sim_seq.run_day(dd))
out = {
    "path": "original_v622_engine",
    "engine_dir": engine_dir,
    "data_io_file": dio.__file__,
    "sim_file": simmod.__file__,
    "indicator_source": getattr(simmod, "V61_INDICATORS_SOURCE", "v61_engine"),
    "data_io_ROOT": str(dio.ROOT),
    "npz_dir": str(dio.NPZ_DIR),
    "csv_path": str(csv_path), "csv_rows": csv_rows,
    "npz_path": str(npz_path), "npz_rows": npz_rows,
    "npz_sha": npz_sha, "csv_converted_sha": csv_sha,
    "csv_vs_npz": diff,
    "price_stats": price_stats,
    "candle_rows_warmup_total": warm_rows,
    "warmup_days": warm, "warmup_days_count": len(warm),
    "batches": int(dd.n_batches), "ticks": int(len(dd.ts_us)),
    "mst_up_flips": mst.flips_up, "mst_down_flips": mst.flips_down,
    "bst_up_flips": bst.flips_up, "bst_down_flips": bst.flips_down,
    "macd_crosses": macd.crosses,
    "f5_conditions": cond,
    "indicator_samples": samples,
    "signals": signals, "signal_count": len(signals),
    "trades": trades, "trade_count": len(trades),
    "opened": len(trades), "closed": len(trades),
    "unclosed_at_day_end": 1 if sim.position is not None else 0,
    "final_indicator_state": {
        "mst_dir": sim.mst.direction, "mst_atr": sim.mst.atr,
        "bst_dir": sim.bst.direction,
        "macd_signal_ema": sim.macd.signal_ema,
        "bar_closes": len(sim.bar_closes)},
    "seq_final_indicator_state": {
        "mst_dir": sim_seq.mst.direction, "mst_atr": sim_seq.mst.atr,
        "bst_dir": sim_seq.bst.direction,
        "macd_signal_ema": sim_seq.macd.signal_ema,
        "bar_closes": len(sim_seq.bar_closes)},
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1, default=str)
print("reference-path diagnostics written:", out_path)
'''


def _v7_path_funnel(repo_root: Path, eng, day: str) -> dict:
    """The same funnel through v7.engine_adapter (V7 path), with identical
    diagnostic instrumentation (delegation proxies only)."""
    from v7.engine_adapter import init_engine, make_sim
    init_engine(Path(repo_root))
    warm = list(eng.data_io.prior_trading_days(day, k=10))
    warm_rows = 0
    for d in warm:
        rows = eng.data_io.load_candles(d)
        warm_rows += len(rows) if rows else 0
    csv_p = Path(repo_root) / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    npz_p = Path(eng.data_io.NPZ_DIR) / f"VKCO_ticks_{day}.npz"
    with np.load(npz_p) as z:
        npz_rows = int(len(z["ts_us"]))
        h = hashlib.sha256()
        for a in (z["ts_us"], z["price"], z["qty"]):
            h.update(np.ascontiguousarray(a).tobytes())
        npz_sha = h.hexdigest()
    dd = eng.data_io.get_day(day)

    # deep CSV vs NPZ content diff (same procedure as the reference path)
    df = pd.read_csv(csv_p, dtype={"TRADE_TS": str, "PRICE": float,
                                   "QUANTITY": int, "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY",
                              "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    csv_ts = (ts.astype("int64") // 1000).to_numpy()
    csv_price = df["PRICE"].to_numpy(dtype=np.float64)
    csv_qty = df["QUANTITY"].to_numpy(dtype=np.int32)
    order = np.argsort(csv_ts, kind="stable")
    csv_ts, csv_price, csv_qty = (csv_ts[order], csv_price[order],
                                  csv_qty[order])
    with np.load(npz_p) as z2:
        csv_vs_npz = {"rows_equal": int(len(z2["ts_us"])) == len(csv_ts)}
        same_sha = True
        h2 = hashlib.sha256()
        for a, b in ((z2["ts_us"], csv_ts), (z2["price"], csv_price),
                     (z2["qty"], csv_qty)):
            h2.update(np.ascontiguousarray(a).tobytes())
            same_sha = same_sha and np.array_equal(a, b)
        csv_vs_npz["sha_equal"] = same_sha
        csv_vs_npz["n_rows_diff"] = None
        csv_vs_npz["first_diff_idx"] = None
        csv_vs_npz["max_price_diff"] = None
        csv_vs_npz["max_ts_diff_us"] = None
        if not same_sha and csv_vs_npz["rows_equal"]:
            bad = (z2["ts_us"] != csv_ts) | \
                (~np.isclose(z2["price"], csv_price, rtol=0, atol=0))
            csv_vs_npz["n_rows_diff"] = int(bad.sum())
            if bad.any():
                csv_vs_npz["first_diff_idx"] = int(np.flatnonzero(bad)[0])
                csv_vs_npz["max_price_diff"] = float(np.max(
                    np.abs(z2["price"] - csv_price)[bad]))

    from datetime import datetime, timezone, timedelta
    MSK = timezone(timedelta(hours=3))

    def msk_minute(ts):
        loc = ts.astimezone(MSK)
        return loc.hour * 60 + loc.minute

    class Counting:
        def __init__(self, inner):
            self._inner = inner
            self.flips_up = self.flips_down = 0
            self.prev_dir = None
            self.previews = 0
            self.last_preview = None
        @property
        def direction(self): return self._inner.direction
        @property
        def atr(self): return self._inner.atr
        def preview(self, *a, **k):
            self.previews += 1
            out = self._inner.preview(*a, **k)
            self.last_preview = out
            d = self._inner.direction
            if self.prev_dir is not None:
                if d == 1 and self.prev_dir != 1: self.flips_up += 1
                if d != 1 and self.prev_dir == 1: self.flips_down += 1
            self.prev_dir = d
            return out
        def commit(self, *a, **k): return self._inner.commit(*a, **k)
        def __getattr__(self, name): return getattr(self._inner, name)

    class MacdCounting:
        def __init__(self, inner):
            self._inner = inner
            self.crosses = 0
            self.prev_state = None
            self.last_preview = None
        @property
        def signal_ema(self): return self._inner.signal_ema
        def preview(self, *a, **k):
            out = self._inner.preview(*a, **k)
            self.last_preview = out
            st = out["macd"] > out["signal"]
            if self.prev_state is not None and st != self.prev_state:
                self.crosses += 1
            self.prev_state = st
            return out
        def commit(self, *a, **k): return self._inner.commit(*a, **k)
        def __getattr__(self, name): return getattr(self._inner, name)

    # record pass (fresh sim, instrumented)
    sim = make_sim(Path(repo_root), "F5_a_x1", "FIX08", "X1", warm)
    mst, bst, macd = Counting(sim.mst), Counting(sim.bst), MacdCounting(sim.macd)
    sim.mst, sim.bst, sim.macd = mst, bst, macd
    cond = {"mst_up_30min": 0, "bst_up": 0, "touch": 0, "reclaim": 0,
            "all_four": 0}
    samples = []
    seen_cp = set()
    first_signal_taken = {"v": False}
    orig_signal = sim._signal

    def counting_signal(ts, b_close, b_high, b_low, bs, mst_dir, bst_dir,
                        macd_bull, bst_flip_up):
        c_mst = (mst_dir == 1 and sim.mst_up_since is not None
                 and (ts - sim.mst_up_since).total_seconds() >= 1800)
        c_bst = bst_dir == 1
        c_touch = (b_low <= bs["line"]) if bs.get("line") is not None else False
        c_rec = (b_close > bs["line"]) if bs.get("line") is not None else False
        if c_mst: cond["mst_up_30min"] += 1
        if c_bst: cond["bst_up"] += 1
        if c_touch: cond["touch"] += 1
        if c_rec: cond["reclaim"] += 1
        if c_mst and c_bst and c_touch and c_rec: cond["all_four"] += 1
        minute = msk_minute(ts)
        take = (not first_signal_taken["v"]) or \
               any(minute >= cp and cp not in seen_cp for cp in CHECKPOINT_MINUTES)
        if take:
            entry = {"kind": "first_signal" if not first_signal_taken["v"]
                     else f"checkpoint_{minute//60:02d}:{minute%60:02d}",
                     "minute_msk": minute, "mst_dir": mst_dir,
                     "mst_line": (sim.mst.last_preview or {}).get("line"),
                     "bst_dir": bst_dir,
                     "bst_line": (bs or {}).get("line"),
                     "macd": (sim.macd.last_preview or {}).get("macd"),
                     "macd_signal": (sim.macd.last_preview or {}).get("signal")}
            samples.append(entry)
            if not first_signal_taken["v"]:
                first_signal_taken["v"] = True
            for cp in CHECKPOINT_MINUTES:
                if minute >= cp and cp not in seen_cp:
                    seen_cp.add(cp)
        return orig_signal(ts, b_close, b_high, b_low, bs, mst_dir, bst_dir,
                           macd_bull, bst_flip_up)

    sim._signal = counting_signal
    signals = sim.record_signals(eng.data_io.get_day(day))

    # seq pass (fresh sim, instrumented the same way)
    sim2 = make_sim(Path(repo_root), "F5_a_x1", "FIX08", "X1", warm)
    mst2, bst2, macd2 = Counting(sim2.mst), Counting(sim2.bst), \
        MacdCounting(sim2.macd)
    sim2.mst, sim2.bst, sim2.macd = mst2, bst2, macd2
    sim2.run_day(dd)
    trades = [{"entry_ts": t.entry_ts, "exit_ts": t.exit_ts,
               "entry_price": t.entry_price, "exit_price": t.exit_price,
               "exit_reason": t.exit_reason, "net": t.net}
              for t in sim2.trades]

    return {
        "path": "v7_engine_adapter",
        "engine_dir": str(eng.engine_dir),
        "data_io_file": eng.data_io.__file__,
        "sim_file": eng.sim.__file__,
        "indicator_source": getattr(eng.sim, "V61_INDICATORS_SOURCE",
                                    getattr(eng, "v61_source", "v61_engine")),
        "data_io_ROOT": str(eng.data_io.ROOT),
        "npz_dir": str(eng.data_io.NPZ_DIR),
        "csv_path": str(csv_p),
        "csv_rows": sum(1 for _ in open(csv_p, newline="",
                                        encoding="utf-8-sig")) - 1,
        "npz_path": str(npz_p), "npz_rows": npz_rows, "npz_sha": npz_sha,
        "csv_vs_npz": csv_vs_npz,
        "candle_rows_warmup_total": warm_rows,
        "warmup_days": warm, "warmup_days_count": len(warm),
        "batches": int(dd.n_batches), "ticks": int(len(dd.ts_us)),
        "mst_up_flips": mst.flips_up, "bst_up_flips": bst.flips_up,
        "macd_crosses": macd.crosses,
        "f5_conditions": cond,
        "indicator_samples": samples,
        "signals": signals, "signal_count": len(signals),
        "trades": trades, "trade_count": len(trades),
        "opened": len(trades), "closed": len(trades),
        "unclosed_at_day_end": 1 if sim2.position is not None else 0,
    }


def _first_divergence(ref: dict, v7: dict) -> dict:
    """Compare the two funnels stage by stage; return the first mismatch."""
    order = [("engine_dir", "engine identity"),
             ("data_io_file", "imported data_io module"),
             ("sim_file", "imported sim module"),
             ("indicator_source", "indicator source"),
             ("data_io_ROOT", "engine data root"),
             ("npz_dir", "npz dir"),
             ("csv_rows", "csv rows"),
             ("npz_rows", "npz rows"),
             ("npz_sha", "npz content hash"),
             ("candle_rows_warmup_total", "warmup candle rows"),
             ("warmup_days_count", "warmup days"),
             ("warmup_days", "warmup day list"),
             ("batches", "minute bars"),
             ("ticks", "ticks"),
             ("mst_up_flips", "MST up flips"),
             ("bst_up_flips", "BST up flips"),
             ("macd_crosses", "MACD crosses"),
             ("signal_count", "F5 signals"),
             ("trade_count", "F5_FIX08 trades"),
             ("opened", "opened positions"),
             ("closed", "closed positions")]
    for key, label in order:
        if key not in v7:
            continue                      # counters only in one funnel
        a, b = ref.get(key), v7.get(key)
        if a != b:
            return {"first_divergent_stage": label, "field": key,
                    "reference_v622": a, "actual_v7": b}
    for key, label in (("csv_vs_npz", "csv-vs-npz deep diff"),
                       ("indicator_samples", "indicator values at "
                        "checkpoints")):
        a, b = ref.get(key), v7.get(key)
        if a != b:
            return {"first_divergent_stage": label, "field": key,
                    "reference_v622": a, "actual_v7": b}
    if ref.get("signals") != v7.get("signals"):
        return {"first_divergent_stage": "signal timestamps",
                "field": "signals",
                "reference_v622": [s["ts"] for s in ref.get("signals", [])][:5],
                "actual_v7": [s["ts"] for s in v7.get("signals", [])][:5]}
    return {"first_divergent_stage": "none", "field": None,
            "reference_v622": None, "actual_v7": None}


def main():
    ap = argparse.ArgumentParser(description="V7.0.3 one-day diagnostic")
    ap.add_argument("--day", required=True)
    ap.add_argument("--tag", default="diag_one_day")
    ap.add_argument("--compare-manifest", action="store_true",
                    help="compare csv/npz row counts and content hashes "
                         "against the GLM reference dataset fingerprint "
                         "(55 signals / 42 trades were produced on THAT "
                         "dataset)")
    args = ap.parse_args()
    day = args.day
    repo = find_repo_root()
    eng_dir = find_engine_dir(repo)
    out_dir = V7.parent / "reports" / "vkco_research_v7" / args.tag
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---- reference path in a clean subprocess (engine code only)
    v61_dir = repo / "vkco_robust_research_v6_1" / "engine"
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "ref_run.py"
        script.write_text(REF_SUBPROCESS, encoding="utf-8")
        out_json = Path(td) / "ref_out.json"
        r = subprocess.run([sys.executable, str(script), str(eng_dir),
                            str(v61_dir), str(repo), day, str(out_json)],
                           capture_output=True, text=True, cwd=str(repo),
                           timeout=600)
        if r.returncode != 0:
            print(r.stdout[-2000:]); print(r.stderr[-2000:])
            raise RuntimeError("reference-path run failed — see output above")
        ref = json.loads(out_json.read_text(encoding="utf-8"))

    # ---- V7 path
    from v7.engine_adapter import init_engine
    eng = init_engine(Path(repo))
    v7f = _v7_path_funnel(repo, eng, day)

    # ---- comparison
    div = _first_divergence(ref, v7f)
    result = {
        "day": day,
        "reference_dataset_note": (
            "the V6.2.2 control (F5 signals=55, F5_FIX08 trades=42) was "
            "produced on the GLM sandbox dataset: ticks 36 HEAD blobs "
            "(fa7608f) + 59 restored from git history def02e9, candles 90 "
            "restored from def02e9; if the original path below does not "
            "reproduce the control on THIS machine, the local dataset or "
            "engine copy differs — compare reference_dataset_manifest.json"),
        "original_v622_path": ref,
        "v7_path": v7f,
        "first_divergence": div,
    }
    if args.compare_manifest:
        man = json.loads((V7 / "reference_dataset_manifest.json")
                         .read_text(encoding="utf-8"))
        m = man["days"].get(day)
        if m:
            # V7.0.3 fix (§2.1): candle rows MEASURED on this machine, not
            # copied from the manifest; every field compared individually
            candle_p = (Path(repo) / "data" / "candles" /
                        f"VKCO_1m_{day}.csv")
            candle_rows_local = (sum(1 for _ in open(candle_p,
                                                     encoding="utf-8-sig")) - 1
                                 if candle_p.exists() else None)
            fields = ["csv_exchange_rows", "npz_rows", "batches",
                      "candle_rows", "npz_arrays_sha256"]
            ref_vals = [m["csv_exchange_rows"], m["npz_rows"], m["batches"],
                        m["candle_rows"], m["npz_arrays_sha256"]]
            loc_vals = [ref["csv_rows"], ref["npz_rows"], ref["batches"],
                        candle_rows_local, ref["npz_sha"]]
            mismatches = [{"field": f, "reference_manifest": rv,
                           "this_machine": lv}
                          for f, rv, lv in zip(fields, ref_vals, loc_vals)
                          if rv != lv]
            result["reference_dataset_comparison"] = {
                "fields": fields,
                "reference_manifest": ref_vals,
                "this_machine": loc_vals,
                "mismatches": mismatches,
                "identical": not mismatches,
            }
    # ---- V7.0.3 §2.3: distinct validation levels.  "first divergence:
    # none" alone is NOT a pass — it only means both paths on THIS machine
    # agree (ENGINE MATCH).  Reference reproduction is judged against the
    # committed V6.2.2 control trades for THIS day; data identity against
    # the reference dataset manifest.
    engine_match = (div["first_divergent_stage"] == "none")
    comp = result.get("reference_dataset_comparison")
    data_match = bool(comp and comp["identical"]) if comp else None
    data_match_status = ("MATCH" if data_match else
                         "MISMATCH" if data_match is False else
                         "REFERENCE DATA UNAVAILABLE")
    # reference reproduction: compare the original-path trades of this day
    # with the committed V6.2.2 control CSV for the same config/day
    ref_repro = None
    ref_repro_detail = None
    try:
        import csv as _csv
        from v7.repro import find_reference
        ctrl_p = find_reference(Path(repo), {"repro_reference":
            ["vkco_robust_research_v6_2_2/results/modeB",
             "vkco_robust_research_v6_2_1_delivery/vkco_robust_research_v6_2_1/results/modeB"]},
            "F5_a_x1", "FIX08", "X1")
        if ctrl_p is None:
            ref_repro_status = "REFERENCE DATA UNAVAILABLE"
        else:
            with open(ctrl_p, newline="", encoding="utf-8-sig") as f:
                ctrl = [r for r in _csv.DictReader(f)
                        if r["entry_ts"][:10] == day]
            got = [{"entry_ts": t["entry_ts"], "exit_ts": t["exit_ts"],
                    "entry_price": t["entry_price"],
                    "exit_price": t["exit_price"],
                    "exit_reason": t["exit_reason"], "net": t["net"]}
                   for t in ref["trades"]]
            exp = [{"entry_ts": r["entry_ts"], "exit_ts": r["exit_ts"],
                    "entry_price": r["entry_price"],
                    "exit_price": r["exit_price"],
                    "exit_reason": r["exit_reason"], "net": r["net"]}
                   for r in ctrl]
            # control CSV prices/nets are rounded (4-5 decimals); compare
            # with the same rounding budget as repro.py
            TOL = 1e-4
            ref_repro = (len(got) == len(exp))
            diffs = []
            for i, (g, e) in enumerate(zip(got, exp)):
                for k in ("entry_ts", "exit_ts", "exit_reason"):
                    if str(g[k]) != str(e[k]):
                        ref_repro = False
                        diffs.append(f"trade#{i} {k}: {e[k]} vs {g[k]}")
                for k in ("entry_price", "exit_price", "net"):
                    try:
                        if abs(float(g[k]) - float(e[k])) > TOL:
                            ref_repro = False
                            diffs.append(f"trade#{i} {k}: {e[k]} vs {g[k]}")
                    except (TypeError, ValueError):
                        pass
            ref_repro_status = "MATCH" if ref_repro else "MISMATCH"
            ref_repro_detail = {"control_trades": len(exp),
                                "this_machine_trades": len(got),
                                "diffs": diffs[:5]}
    except Exception as e:
        ref_repro_status = f"ERROR: {type(e).__name__}: {e}"
    result["validation_levels"] = {
        "engine_match": {"status": "MATCH" if engine_match else "MISMATCH",
                         "note": "V7 path == original V6.2.2 path on this "
                                 "machine (same data); not independent "
                                 "evidence by itself"},
        "data_match": {"status": data_match_status,
                       "note": "this machine's dataset vs the reference "
                               "dataset fingerprint"},
        "reference_reproduction": {"status": ref_repro_status,
                                   "detail": ref_repro_detail,
                                   "note": "original-path trades vs the "
                                           "committed V6.2.2 control CSV"},
        "full_validation": {"status":
                            ("PASS" if engine_match and data_match
                             and ref_repro is True else
                             "FAIL" if engine_match is False or
                             ref_repro is False else
                             "PARTIAL — see levels above")},
    }
    (out_dir / "first_divergence_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8")

    # ---- human-readable report
    L = []
    A = L.append
    A(f"# first_divergence_report — day {day}")
    A("")
    A(f"- engine dir: `{eng_dir}`")
    A(f"- indicator source: ref=`{ref.get('indicator_source')}` "
      f"v7=`{v7f.get('indicator_source')}`")
    A(f"- reference path sim: `{ref['sim_file']}`")
    A(f"- v7 path sim: `{v7f['sim_file']}`")
    A(f"- **FIRST DIVERGENCE: {div['first_divergent_stage']}** "
      f"(`{div['field']}`)")
    vl = result["validation_levels"]
    A(f"- ENGINE MATCH: **{vl['engine_match']['status']}**")
    A(f"- DATA MATCH: **{vl['data_match']['status']}**")
    A(f"- REFERENCE REPRODUCTION: **{vl['reference_reproduction']['status']}**"
      f" {vl['reference_reproduction'].get('detail') or ''}")
    A(f"- FULL VALIDATION: **{vl['full_validation']['status']}**")
    A(f"  - reference V6.2.2: `{div['reference_v622']}`")
    A(f"  - actual V7: `{div['actual_v7']}`")
    A("")
    A("| Stage | original V6.2.2 path | V7 path | match |")
    A("|---|---:|---:|---|")
    for key in ("csv_rows", "npz_rows", "batches", "ticks",
                "candle_rows_warmup_total", "warmup_days_count",
                "mst_up_flips", "bst_up_flips", "macd_crosses",
                "signal_count", "trade_count", "opened", "closed"):
        a, b = ref.get(key), v7f.get(key)
        A(f"| {key} | {a} | {b} | {'OK' if a == b else '**DIFF**'} |")
    A("")
    A("csv_vs_npz (original path): `" + json.dumps(ref.get("csv_vs_npz"))
      + "`")
    A("price_stats (original path): `" + json.dumps(ref.get("price_stats"))
      + "`")
    A("F5 condition tallies (original path): "
      f"`{ref.get('f5_conditions')}`")
    A("npz content sha (original path): `" + str(ref.get("npz_sha")) + "`")
    A("npz content sha (v7 path): `" + str(v7f.get("npz_sha")) + "`")
    A("")
    A("Indicator samples (original path, 12:00/15:00/18:00 MSK + first "
      "signal):")
    for smp in ref.get("indicator_samples", []):
        A(f"- {json.dumps(smp)}")
    if ref.get("trade_count"):
        A("")
        A("Trades (original path):")
        for t in ref["trades"]:
            A(f"- {t['entry_ts']} -> {t['exit_ts']} @ "
              f"{t['entry_price']}->{t['exit_price']} {t['exit_reason']} "
              f"net={t['net']}")
    (out_dir / "first_divergence_report.md").write_text(
        "\n".join(L), encoding="utf-8")
    print(f"[diag] first divergence: {div['first_divergent_stage']} "
          f"({div['field']})")
    print(f"[diag] reports: {out_dir}/first_divergence_report.md")


if __name__ == "__main__":
    main()

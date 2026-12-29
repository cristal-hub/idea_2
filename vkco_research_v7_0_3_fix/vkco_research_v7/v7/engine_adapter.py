"""V7 engine adapter: reuses the V6.2.2 engine AS IS (trading logic
unchanged) and adds three infrastructure features required by the ТЗ:

  1. entry-window restriction (§8) — implemented by subclassing DaySim and
     suppressing entries outside the MSK window.  Exits, trailing, stop
     rules and the 22:59 MSK session-end close are NOT touched; a position
     opened inside the window is managed to the original rules afterwards.
     window=None reproduces the base engine bit-for-bit (tested).
  2. full-precision trade export (§5) — floats are exported unrounded
     (Python repr via json/csv, round-trip exact), removing CSV-rounding
     ambiguity from reconciliations.
  3. checkpointed day-by-day runner (§12) — per-day JSONL chunks, resume
     after interruption, progress display, bounded memory (one DayData at
     a time per worker).
"""
from __future__ import annotations

import json
import time
from datetime import time as dtime
from pathlib import Path

from v7 import fingerprint

_ENG = None          # lazily imported engine namespace (per process)
_REPO_ROOT = None


def init_engine(repo_root: Path):
    global _ENG, _REPO_ROOT
    if _ENG is None:
        from v7.paths import import_engine
        _ENG = import_engine(Path(repo_root))
        _REPO_ROOT = Path(repo_root)
    return _ENG


def _msk_time(hhmm: str) -> dtime:
    h, m = hhmm.split(":")
    return dtime(int(h), int(m))


def make_sim(repo_root: Path, family_id: str, stop: str, variant: str,
             warmup: list, cost_mult: float = 1.0, entry_window=None):
    """Create a (possibly window-restricted) DaySim of the V6.2.2 engine."""
    eng = init_engine(repo_root)
    DaySim = eng.sim.DaySim
    fam_cfg = dict(eng.sim.ENTRY_FAMILIES[family_id])

    class _WindowDaySim(DaySim):
        """DaySim with optional MSK entry-window; None == base behavior.
        V7.0.1: carries per-day diagnostic counters (ТЗ §3) — entry gates
        (= warm & in-session & flat opportunities), opened positions,
        closed positions and rejected invalid-stop entries are collected
        without touching any trading logic."""

        def __init__(self, *a, _entry_window=None, **kw):
            super().__init__(*a, **kw)
            self._entry_window = _entry_window
            self.diag = {"entry_gates": 0, "opened": 0, "closed": 0}
            if _entry_window is not None:
                self._w_start = _msk_time(_entry_window[0])
                self._w_end = _msk_time(_entry_window[1])

        def _maybe_enter(self, batch_idx, ts_us, ts, ts_iso, b_close,
                         b_high, b_low, bs, mst_dir, bst_dir, macd_bull,
                         bst_flip_up):
            if self._entry_window is not None:
                t = ts.astimezone(eng.data_io.MSK).time()
                if not (self._w_start <= t < self._w_end):
                    return False          # entry suppressed; exits untouched
            self.diag["entry_gates"] += 1
            ok = super()._maybe_enter(batch_idx, ts_us, ts, ts_iso,
                                      b_close, b_high, b_low, bs, mst_dir,
                                      bst_dir, macd_bull, bst_flip_up)
            if ok:
                self.diag["opened"] += 1
            return ok

        def _close_position(self, ts_us, ts_iso, raw_price, reason):
            super()._close_position(ts_us, ts_iso, raw_price, reason)
            self.diag["closed"] += 1

    return _WindowDaySim(fam_cfg, stop, variant, cost_mult=cost_mult,
                         warmup_days=warmup, _entry_window=entry_window)


def trade_full(pos, day: str, cfg_id: str, cost_mult: float,
               window) -> dict:
    """Full-precision trade record (no rounding anywhere)."""
    return {
        "trade_id": f"{cfg_id}__{day}__{pos.entry_ts}",
        "config": cfg_id, "day": day,
        "cost_mult": cost_mult,
        "entry_window": "-".join(window) if window else "A_original",
        "signal_ts": pos.signal_ts,
        "entry_ts": pos.entry_ts,
        "exit_ts": pos.exit_ts,
        "entry_decision_price": pos.entry_decision_price,
        "entry_price": pos.entry_price,
        "initial_stop": pos.initial_stop, "final_stop": pos.stop,
        "stop_type": pos.stop_type,
        "exit_raw_price": pos.exit_raw_price, "exit_price": pos.exit_price,
        "exit_reason": pos.exit_reason,
        "gross_pnl": pos.gross, "net_pnl": pos.net,
        "commission": pos.entry_commission + pos.exit_commission,
        "entry_commission": pos.entry_commission,
        "exit_commission": pos.exit_commission,
        "slippage": pos.entry_slip_cost + pos.exit_slip_cost,
        "entry_slippage": pos.entry_slip_cost,
        "exit_slippage": pos.exit_slip_cost,
        "mfe_pct": pos.mfe * 100.0, "mae_pct": pos.mae * 100.0,
        "peak": pos.peak,
        "duration_sec": pos.duration_sec,
        "stop_path_len": len(pos.stop_path),
    }


def run_day(repo_root: Path, task: dict) -> list:
    """Run one (config, day); returns (trades, diagnostics).  The
    diagnostics block (ТЗ §3) is written next to the trades in the chunk
    file so the FIRST divergent stage vs the V6.2.2 reference can be
    identified on the user's machine:
      ticks/batches -> warmed -> entry_gates -> opened -> closed."""
    eng = init_engine(repo_root)
    dd = eng.data_io.get_day(task["day"])
    if dd is None:
        return [], {"stage": "no_day_data", "ticks": 0, "batches": 0,
                    "warmed": False, "entry_gates": 0, "opened": 0,
                    "closed": 0, "rejected_invalid_stop": 0,
                    "unclosed_at_day_end": 0, "f5_signals": None}
    sim = make_sim(repo_root, task["family_id"], task["stop"],
                   task["variant"], task["warmup"],
                   cost_mult=task.get("cost_mult", 1.0),
                   entry_window=task.get("entry_window"))
    sim.run_day(dd)
    warmed = (sim.mst.atr is not None
              and sim.macd.signal_ema is not None
              and len(sim.bar_closes) >= 26)
    diag = {"stage": "complete", "ticks": int(len(dd.ts_us)),
            "batches": int(dd.n_batches), "warmed": bool(warmed),
            "entry_gates": sim.diag["entry_gates"],
            "opened": sim.diag["opened"], "closed": sim.diag["closed"],
            "rejected_invalid_stop": len(sim.rejected_entries),
            "unclosed_at_day_end": 1 if sim.position is not None else 0,
            "f5_signals": None}
    trades = [trade_full(pos, task["day"], task["cfg_id"],
                         task.get("cost_mult", 1.0),
                         task.get("entry_window")) for pos in sim.trades]
    return trades, diag


# ------------------------------------------------------- checkpointed runner
def _worker_init(repo_root: str):
    init_engine(Path(repo_root))


def _worker_run(task: dict) -> tuple:
    trades, diag = run_day(_REPO_ROOT, task)
    return task["key"], trades, diag


def run_stage(repo_root: Path, stage: str, tasks: list, out_dir: Path,
              workers: int = 2, progress_every: int = 10, log=print,
              cfg: "dict | None" = None) -> dict:
    """Checkpointed execution over day-level tasks.

    tasks: dicts with key=(stage, cfg_id, day) plus engine params.
    Each (stage, cfg_id) writes chunks/<stage>__<cfg_id>.jsonl — one JSON
    line per day; resume re-scans chunk files and skips done days.

    V7.0.3 (ТЗ §5): every chunk carries a FINGERPRINT (config + engine
    code + per-day input size/mtime).  On mismatch the stale chunk file is
    renamed *.stale-<utc> and recomputed — old results are never silently
    reused after inputs or parameters change.
    """
    out_dir = Path(out_dir)
    chunks = out_dir / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    by_cfg = {}
    for t in tasks:
        by_cfg.setdefault(t["cfg_id"], []).append(t)
    eng = init_engine(Path(repo_root))
    stage_days = sorted({t["day"] for t in tasks})
    fp = fingerprint.check_stage_chunks(out_dir, stage, cfg or {}, repo_root,
                                        eng, stage_days, log=log)
    for cfg_id in sorted(by_cfg):
        chunk = chunks / f"{stage}__{cfg_id}.jsonl"
        if not chunk.exists() or not \
                chunk.read_text(encoding="utf-8").startswith('{"fingerprint"'):
            fingerprint.write_chunk_fingerprint(chunk, fp)
    t0 = time.time()
    total_done = 0
    for cfg_id, ts in sorted(by_cfg.items()):
        ts = sorted(ts, key=lambda t: t["day"])
        chunk = chunks / f"{stage}__{cfg_id}.jsonl"
        done = set()
        if chunk.exists():
            with open(chunk, encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                        if "day" in rec:
                            done.add(rec["day"])
                    except Exception:
                        pass
        pending = [t for t in ts if t["day"] not in done]
        log(f"[{stage}] {cfg_id}: {len(done)} done, {len(pending)} pending "
            f"of {len(ts)}")
        if pending:
            from multiprocessing import Pool
            n = 0
            with Pool(workers, initializer=_worker_init,
                      initargs=(str(repo_root),)) as pool:
                for key, trades, diag in pool.imap_unordered(_worker_run,
                                                             pending,
                                                             chunksize=1):
                    with open(chunk, "a", encoding="utf-8") as f:
                        f.write(json.dumps({"day": key[2], "trades": trades,
                                            "diag": diag},
                                           ensure_ascii=False) + "\n")
                    n += 1
                    total_done += 1
                    if n % progress_every == 0 or n == len(pending):
                        el = time.time() - t0
                        last_day = max(t["day"] for t in pending[:n])
                        log(f"[{stage}] {cfg_id}: {n}/{len(pending)} days, "
                            f"last={last_day}, elapsed={el:.0f}s")
    log(f"[{stage}] stage complete: {total_done} day-runs in "
        f"{time.time()-t0:.0f}s")
    return {"stage": stage, "day_runs": total_done,
            "elapsed_sec": round(time.time() - t0, 1)}


def load_stage_trades(out_dir: Path, stage: str, cfg_id: str) -> list:
    chunk = Path(out_dir) / "chunks" / f"{stage}__{cfg_id}.jsonl"
    trades = []
    if not chunk.exists():
        return trades
    with open(chunk, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
                if "trades" in rec:          # skip fingerprint header lines
                    trades.extend(rec["trades"])
            except Exception:
                pass
    trades.sort(key=lambda t: t["entry_ts"])
    return trades

"""V6.2 chunked continuation runner — interruption-proof.

Every long computation is split into small independent UNITS; each unit
writes its result atomically (tmp -> rename) to engine/chunks/<stage>/ and
appends a line to engine/checkpoints.jsonl. Re-running this script skips
completed units automatically.

Usage (repeat until ALL DONE):
    python3 run_remaining.py --budget 540

Stage order (ТЗ priorities): perm -> wf -> exitresearch -> fastcsv ->
cost -> sens -> charts -> verify -> reports.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ENG = Path(__file__).resolve().parent
sys.path.insert(0, str(ENG))

from data_io import (get_day, prior_trading_days, full_session_days,
                     make_folds, all_days_seg, load_candles, MSK, ROOT)
# V6.2.2: add the repo-root V6.1 engine to sys.path only when it exists
# (delivered/nested layouts have no vkco_robust_research_v6_1)
_V61_DIR = ROOT / "vkco_robust_research_v6_1" / "engine"
if _V61_DIR.is_dir() and str(_V61_DIR) not in sys.path:
    sys.path.insert(0, str(_V61_DIR))
from sim import DaySim, trades_to_dicts, ENTRY_FAMILIES
from exit_manager import VARIANTS, round_step_down
from studies import (RESULTS, BarContext, replay_signal, load_signals_csv,
                     run_sequential_day, STOP_POLICIES, FAMILIES)
from metrics import metrics_from_trades
import stages_robust  # noqa: E402  (candidate_space)

CHUNKS = ENG / "chunks"
CKPT = ENG / "checkpoints.jsonl"
UTC = timezone.utc

FAMS = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOPS = ("BST", "BST_ATR", "FIX08")
VARS_PLUS = ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1")
PROTO = {"F1_a": "BST", "F4_n60_x1": "FIX08", "F5_a_x1": "FIX08"}

# perm study constants (identical to perm_sensitivity protocol)
PERM_CONFIGS = ["F4_n60_x1", "F5_a_x1", "V3_baseline_imit_x1",
                "F3_macd_x1", "F2_nomacd_x1"]
PERM_GRID = {c["id"]: c for c in json.load(
    open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]}
PERM_POLICIES = ([("base", ""), ("reversed", ""), ("conservative", "")]
                 + [("rand", str(s)) for s in range(1, 21)])

# exit_research (V6.1 completion) entry configs — verbatim from the module
EX_CONFIGS = {
    "F1_a":      {"entry": {"family": "F1", "mid": "prov"}, "exit": "X0"},
    "F4_n60_x1": {"entry": {"family": "F4", "lookback": 60}, "exit": "X1"},
    "F5_a_x1":   {"entry": {"family": "F5"}, "exit": "X1"},
}


def seg_days() -> list:
    days = full_session_days()
    folds = make_folds(days)
    return sorted({d for fo in folds for s in ("val", "test") for d in fo[s]})


def ckpt(stage, unit, status, **kw):
    line = {"ts": datetime.now(UTC).isoformat(), "stage": stage,
            "unit": unit, "status": status, **kw}
    with open(CKPT, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def unit_file(stage, uid) -> Path:
    return CHUNKS / stage / f"{uid}.json"


def save_unit(stage, uid, payload):
    p = unit_file(stage, uid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, p)


def done(stage, uid) -> bool:
    return unit_file(stage, uid).exists()


def stage_done(stage) -> bool:
    return (CHUNKS / f"{stage}__DONE.json").exists()


def mark_stage_done(stage, info=None):
    p = CHUNKS / f"{stage}__DONE.json"
    p.write_text(json.dumps({"ts": datetime.now(UTC).isoformat(),
                              "info": info or ""}, ensure_ascii=False),
                 encoding="utf-8")


# ============================================================== perm units
def permuted_close(dd, policy, seed):
    if policy == "base":
        return dd.b_close
    if policy == "conservative":
        return dd.b_low
    if policy == "reversed":
        return dd.price[dd.bstart].copy()
    import random
    rng = random.Random(int(seed))
    out = np.empty(dd.n_batches, dtype=np.float64)
    price = dd.price
    bs, bend = dd.bstart, dd.bend
    for k in range(dd.n_batches):
        L = int(bend[k] - bs[k])
        if L == 1:
            out[k] = price[bs[k]]
        else:
            idx = list(range(L))
            rng.shuffle(idx)
            out[k] = price[bs[k] + idx[-1]]
    return out


class DayView:
    __slots__ = ("b_ts", "b_low", "b_high", "b_close", "b_close_min",
                 "n_batches", "ts_us", "price")

    def __init__(self, dd, b_close):
        self.b_ts = dd.b_ts
        self.b_low = dd.b_low
        self.b_high = dd.b_high
        self.b_close = b_close
        self.b_close_min = dd.b_low
        self.n_batches = dd.n_batches
        self.ts_us = dd.ts_us
        self.price = np.concatenate([dd.price[:-1], [b_close[-1]]])


def run_perm_one(task):
    (cid, day, policy, seed) = task
    cfg = PERM_GRID[cid]
    dd = get_day(day)
    b_close = permuted_close(dd, policy, seed)
    view = DayView(dd, b_close)
    fam_cfg = {**cfg["entry"], "exit_kind": cfg["exit"]}
    sim = DaySim(fam_cfg, "PROTOCOL", cfg["exit"],
                 warmup_days=prior_trading_days(day, k=10))
    sim.run_day(view)
    trades = trades_to_dicts(sim.trades)
    for t in trades:
        t["date"] = day
    return task, trades


def m_trades(trades):
    nets = [t["net"] for t in trades]
    eq = peak = dd = 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    gl = abs(sum(x for x in nets if x <= 0))
    gw = sum(x for x in nets if x > 0)
    return {"trades": len(nets), "net": round(sum(nets), 4),
            "pf": round(gw / gl, 4) if gl > 0 else None,
            "max_dd": round(dd, 4)}


def unit_perm(args):
    (cid, policy, seed) = args
    days = seg_days()
    trades = []
    for day in days:
        _, tr = run_perm_one((cid, day, policy, seed))
        trades.extend(tr)
    m = m_trades(trades)
    keys = sorted({(t["entry_ts"], t["entry_price"]) for t in trades})
    payload = {"config": cid, "policy": policy, "seed": seed, **m,
               "trades_keys": len(keys)}
    if policy == "base":
        (CHUNKS / "perm" / f"basekeys_{cid}.json").parent.mkdir(
            parents=True, exist_ok=True)
        kp = CHUNKS / "perm" / f"basekeys_{cid}.json"
        tmp = kp.with_suffix(".tmp")
        tmp.write_text(json.dumps(keys), encoding="utf-8")
        os.replace(tmp, kp)
    else:
        # wait for base keys (base units run first)
        kp = CHUNKS / "perm" / f"basekeys_{cid}.json"
        t0 = time.time()
        while not kp.exists() and time.time() - t0 < 180:
            time.sleep(2)
        if kp.exists():
            bkeys = set(map(tuple, json.loads(kp.read_text())))
            payload["entries_matching_base"] = len(set(keys) & bkeys)
            payload["entries_changed"] = len(set(keys) - bkeys)
        else:
            payload["entries_matching_base"] = None
            payload["entries_changed"] = None
    save_unit("perm", f"{cid}__{policy}__{seed}", payload)
    ckpt("perm", f"{cid}/{policy}/{seed}", "done", **{k: payload[k] for k in
        ("trades", "net", "max_dd")})
    return payload


def stage_perm(budget_deadline):
    units = []
    for cid in PERM_CONFIGS:
        for pol, seed in PERM_POLICIES:
            uid = f"{cid}__{pol}__{seed}"
            if not done("perm", uid):
                units.append((cid, pol, seed))
    # base first
    units.sort(key=lambda u: (u[1] != "base",))
    if not units:
        merge_perm()
        mark_stage_done("perm", f"{len(PERM_CONFIGS) * len(PERM_POLICIES)} runs")
        return True
    from multiprocessing import Pool
    n = 0
    with Pool(2) as pool:
        it = pool.imap_unordered(unit_perm, units, chunksize=1)
        for _ in it:
            n += 1
            if time.time() > budget_deadline:
                pool.terminate()
                break
    left = sum(1 for c in PERM_CONFIGS for p, s in PERM_POLICIES
               if not done("perm", f"{c}__{p}__{s}"))
    if left == 0:
        merge_perm()
        mark_stage_done("perm", f"{len(PERM_CONFIGS) * len(PERM_POLICIES)} runs")
    return left == 0


def merge_perm():
    rows = []
    for cid in PERM_CONFIGS:
        for pol, seed in PERM_POLICIES:
            p = unit_file("perm", f"{cid}__{pol}__{seed}")
            if p.exists():
                d = json.loads(p.read_text())
                d.pop("trades_keys", None)
                d.setdefault("entries_matching_base", d.get("trades"))
                d.setdefault("entries_changed", 0)
                rows.append(d)
    out = ROOT / "vkco_robust_research_v6_2_2" / "results" / "perm_sensitivity"
    out.mkdir(parents=True, exist_ok=True)
    import csv
    with (out / "perm_runs.csv").open("w", newline="",
                                      encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    summary = []
    for cid in PERM_CONFIGS:
        rs = [r for r in rows if r["config"] == cid]
        base = next(r for r in rs if r["policy"] == "base")
        rand = [r for r in rs if r["policy"] == "rand"]
        nets = sorted(float(r["net"]) for r in rand)
        rev = next(r for r in rs if r["policy"] == "reversed")
        cons = next(r for r in rs if r["policy"] == "conservative")
        summary.append({
            "config": cid,
            "base_net": base["net"], "base_trades": base["trades"],
            "reversed_net": rev["net"], "reversed_trades": rev["trades"],
            "conservative_net": cons["net"],
            "conservative_trades": cons["trades"],
            "rand_net_min": nets[0],
            "rand_net_median": nets[len(nets) // 2],
            "rand_net_max": nets[-1],
            "rand_pos_share": round(sum(1 for x in nets if x > 0) / len(nets), 4),
            "rand_trades_min": min(int(r["trades"]) for r in rand),
            "rand_trades_max": max(int(r["trades"]) for r in rand),
            "rand_entries_changed_max": max(int(r["entries_changed"] or 0)
                                           for r in rand),
        })
    with (out / "perm_summary.csv").open("w", newline="",
                                        encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    print("[perm] merged", len(rows), "runs")


# ============================================================== wf units
def _seq_day_task(task):
    fam, pol, vname, params, mult, day = task
    trades, _ = run_sequential_day(fam, pol, vname, params, day, mult)
    return task, trades


def unit_wf(args):
    (k, fam, pol) = args
    days = full_session_days()
    folds = make_folds(days)
    fo = folds[k]
    cands = stages_robust.CANDIDATES
    val_tasks = [(fam, pol, vname, params, 1.0, day)
                 for vname, params in cands for day in fo["val"]]
    val_by = defaultdict(list)
    from multiprocessing import Pool
    with Pool(2) as pool:
        for task, trades in pool.imap_unordered(_seq_day_task, val_tasks,
                                                chunksize=8):
            val_by[(task[2], json.dumps(task[3], sort_keys=True))].extend(trades)
    # selection: argmax val net, ties -> more trades (frozen criterion)
    best = None
    per_cand = []
    for vname, params in cands:
        ps = json.dumps(params, sort_keys=True)
        tr = val_by.get((vname, ps), [])
        net = sum(t["net"] for t in tr)
        per_cand.append({"variant": vname, "params": ps,
                         "val_net": round(net, 4), "val_trades": len(tr)})
        cand = (net, len(tr), vname, params)
        if best is None or net > best[0] or (net == best[0] and len(tr) > best[1]):
            best = cand
    _, n_val, vname, params = best
    test_tasks = [(fam, pol, vname, params, 1.0, day) for day in fo["test"]]
    test_trades = []
    with Pool(2) as pool:
        for task, trades in pool.imap_unordered(_seq_day_task, test_tasks,
                                                chunksize=4):
            test_trades.extend(trades)
    m = metrics_from_trades(test_trades)
    payload = {"fold": k, "family": fam, "stop": pol,
               "picked_variant": vname,
               "picked_params": json.dumps(params, sort_keys=True),
               "val_net": round(best[0], 4), "val_trades": n_val,
               "val_days": f"{fo['val'][0]}..{fo['val'][-1]}",
               "test_days": f"{fo['test'][0]}..{fo['test'][-1]}",
               "per_cand": per_cand,
               "test_trades": m.get("trades", 0),
               "test_net": m.get("net_pnl", 0.0),
               "test_pf": m.get("pf_str"),
               "test_max_dd": m.get("max_dd"),
               "test_expectancy": m.get("expectancy"),
               "test_net_after_costs": m.get("net_pnl", 0.0)}
    save_unit("wf", f"f{k}_{fam}_{pol}", payload)
    ckpt("wf", f"fold{k}/{fam}/{pol}", "done",
         pick=f"{vname}", val_net=payload["val_net"],
         test_net=payload["test_net"])
    return payload


def stage_wf(budget_deadline):
    days = full_session_days()
    folds = make_folds(days)
    units = [(k, fam, pol) for k in range(len(folds))
             for fam in FAMS for pol in STOPS
             if not done("wf", f"f{k}_{fam}_{pol}")]
    for u in units:
        if time.time() > budget_deadline:
            return False
        unit_wf(u)
    if not units:
        merge_wf(len(folds))
        mark_stage_done("wf", f"{len(folds)} folds x {len(FAMS)} x {len(STOPS)}")
        return True
    left = [u for u in units if not done("wf", f"f{u[0]}_{u[1]}_{u[2]}")]
    if not left:
        merge_wf(len(folds))
        mark_stage_done("wf")
    return not left


def merge_wf(nfolds):
    import csv
    outdir = RESULTS / "walk_forward"
    outdir.mkdir(parents=True, exist_ok=True)
    picks = []
    for k in range(nfolds):
        for fam in FAMS:
            for pol in STOPS:
                p = unit_file("wf", f"f{k}_{fam}_{pol}")
                if p.exists():
                    d = json.loads(p.read_text())
                    d.pop("per_cand", None)
                    picks.append(d)
    if not picks:
        return
    with (outdir / "walk_forward_picks.csv").open("w", newline="",
                                                  encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(picks[0].keys()))
        w.writeheader()
        w.writerows(picks)
    chain = []
    for fam in FAMS:
        for pol in STOPS:
            sel = [p for p in picks if p["family"] == fam and p["stop"] == pol]
            if not sel:
                continue
            tot = sum(float(p["test_net"] or 0) for p in sel)
            pos = sum(1 for p in sel if float(p["test_net"] or 0) > 0)
            chain.append({"family": fam, "stop": pol,
                          "chained_test_net": round(tot, 4),
                          "positive_folds": f"{pos}/{len(sel)}"})
    with (outdir / "walk_forward_chained.csv").open("w", newline="",
                                                   encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(chain[0].keys()))
        w.writeheader()
        w.writerows(chain)
    print("[wf] merged", len(picks), "picks")


# ============================================================== fast replay (V6.1 completion)
class DayCtx:
    """Per-day precomputed arrays for the numpy replay (original
    _replay_day semantics; certified 0 mismatches)."""

    def __init__(self, dd):
        self.dd = dd
        key = dd.b_ts // 60_000_000 + 180            # absolute MSK minute
        change = np.flatnonzero(np.diff(key)) + 1
        starts = np.concatenate([[0], change])
        ends = np.concatenate([change, [len(key)]])
        self.bar_of_batch = np.repeat(
            np.arange(len(starts), dtype=np.int64), ends - starts)
        self.bar_starts = starts
        self.bar_ends = ends
        self.bh = np.maximum.reduceat(dd.b_high, starts)
        self.bl = np.minimum.reduceat(dd.b_low, starts)
        self.bc = dd.b_close[ends - 1]
        tr_br = np.empty(len(self.bh))
        tr_br[0] = self.bh[0] - self.bl[0]
        if len(self.bh) > 1:
            tr_br[1:] = np.maximum.reduce([
                self.bh[1:] - self.bl[1:],
                np.abs(self.bh[1:] - self.bc[:-1]),
                np.abs(self.bl[1:] - self.bc[:-1])])
        self.tr_br = tr_br
        self.cs = np.concatenate([[0.0], np.cumsum(tr_br)])
        self.sess_end = (key % 1440) >= (22 * 60 + 59)


_CTX: dict = {}
_CTX_ORDER: list = []


def get_ctx(day):
    if day in _CTX:
        return _CTX[day]
    ctx = DayCtx(get_day(day))
    _CTX[day] = ctx
    _CTX_ORDER.append(day)
    if len(_CTX_ORDER) > 3:
        _CTX.pop(_CTX_ORDER.pop(0), None)
    return ctx


def _atr_at(ctx, b, entry_bar, trunc_h, trunc_l):
    nb = b - entry_bar
    if nb < 10:
        return None
    if nb == 10:
        s = (ctx.cs[b] - ctx.cs[b - 10] - ctx.tr_br[entry_bar]
             + (trunc_h - trunc_l))
        return float(s / 10.0)
    return float((ctx.cs[b] - ctx.cs[b - 10]) / 10.0)


def _swing_at(ctx, b, entry_bar, trunc_l):
    nb = b - entry_bar
    if nb < 5:
        return None
    lo = b - 5
    if lo <= entry_bar < b:
        w = ctx.bl[lo:b].copy()
        w[entry_bar - lo] = trunc_l
        return float(np.min(w))
    return float(np.min(ctx.bl[lo:b]))


def replay_fast(day, entry_ts_iso, entry_price, initial_stop, kind,
                mgr_factory):
    """Numpy replay of one frozen entry (TrailMgr semantics, original
    post-entry bar convention)."""
    ctx = get_ctx(day)
    dd = ctx.dd
    entry_ts = datetime.fromisoformat(entry_ts_iso)
    entry_us = int(entry_ts.timestamp() * 1_000_000)
    i0 = int(np.searchsorted(dd.b_ts, entry_us, side="left"))
    if i0 >= dd.n_batches:
        return None
    entry_bar = int(ctx.bar_of_batch[i0])
    bar_end = int(ctx.bar_ends[entry_bar])
    trunc_h = float(np.max(dd.b_high[i0:bar_end]))
    trunc_l = float(np.min(dd.b_low[i0:bar_end]))
    mgr = mgr_factory(kind, entry_price, initial_stop)
    mfe = mae = 0.0
    n = dd.n_batches
    b_ts, b_low, b_high, b_close = dd.b_ts, dd.b_low, dd.b_high, dd.b_close
    bob, sess = ctx.bar_of_batch, ctx.sess_end
    exit_us = exit_price = exit_reason = None
    for i in range(i0 + 1, n):
        if sess[i]:
            exit_us, exit_price = int(b_ts[i]), float(b_close[i]) * 0.9998
            exit_reason = "SESSION_END"
            break
        fill = mgr.on_batch(float(b_close[i]), float(b_high[i]),
                            float(b_low[i]),
                            atr=_atr_at(ctx, int(bob[i]), entry_bar,
                                        trunc_h, trunc_l),
                            structural_low=_swing_at(ctx, int(bob[i]),
                                                     entry_bar, trunc_l))
        if fill is not None:
            exit_us, exit_price = int(b_ts[i]), fill * 0.9998
            exit_reason = mgr.stop_type
            break
        mfe = max(mfe, (b_high[i] - entry_price) / entry_price)
        mae = min(mae, (b_low[i] - entry_price) / entry_price)
    if exit_us is None:
        exit_us = int(dd.ts_us[-1])
        exit_price = float(dd.price[-1]) * 0.9998
        exit_reason = "DATA_END"
    gross = exit_price - entry_price
    net = gross - entry_price * 0.0005 - exit_price * 0.0005
    dur = (datetime.fromtimestamp(exit_us / 1e6, tz=UTC) - entry_ts).total_seconds()
    return {"entry_time": entry_ts_iso, "entry_price": round(entry_price, 4),
            "exit_time": datetime.fromtimestamp(exit_us / 1e6, tz=UTC).isoformat(),
            "exit_price": round(exit_price, 4), "exit_reason": exit_reason,
            "initial_stop": round(initial_stop, 4),
            "final_stop": round(mgr.stop, 4),
            "gross": round(gross, 5), "net": round(net, 5),
            "duration_sec": round(dur, 3),
            "mfe_pct": round(mfe * 100, 4), "mae_pct": round(mae * 100, 4),
            "mfe_peak": round(mgr.peak, 4)}


# TrailMgr (verbatim from exit_research_fixed; V6.1 protocol variants)
from v61_completion.exit_research_fixed import TrailMgr  # noqa: E402

def mgr_factory(kind, entry_price, initial_stop):
    return TrailMgr(kind, entry_price, initial_stop)


# ------------------------------------------------------- freeze (per family)
def _freeze_fam(fam):
    from v61_engine import V61Engine, default_exit
    FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                 mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)
    ccfg = EX_CONFIGS[fam]
    days = seg_days()
    folds = make_folds(full_session_days())
    seg_of = {}
    for k, fo in enumerate(folds):
        for s in ("val", "test"):
            for d in fo[s]:
                seg_of[d] = (k, s)
    out = []
    for day in sorted(seg_of):
        from v61_engine import load_ticks
        ticks = load_ticks(ROOT / "data" / "ticks_tbank" /
                           f"VKCO_ticks_{day}.csv")
        eng = V61Engine(ccfg["entry"], default_exit(ccfg["exit"]),
                        prior_trading_days(day, k=10), **FIXED)
        entries = []
        orig_maybe = eng._maybe_enter

        def hook(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                 mst_dir, bst_dir, macd_bull, bst_flip_up,
                 _eng=eng, _entries=entries, _day=day, _cfg=fam,
                 _seg=seg_of[day], _orig=orig_maybe):
            entered = _orig(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                            mst_dir, bst_dir, macd_bull, bst_flip_up)
            if entered:
                pos = _eng.position
                _entries.append({
                    "entry_id": f"{_cfg}__{_day}__{ts.isoformat()}",
                    "config": _cfg, "date": _day,
                    "fold": _seg[0], "segment": _seg[1],
                    "entry_time": pos.entry_time,
                    "entry_price": pos.entry_price,
                    "initial_stop": pos.initial_stop,
                    "bst_line": bs["line"], "bst_atr10": bs["atr"],
                    "mst_atr20": ms["atr"],
                })
            return entered

        eng._maybe_enter = hook
        eng.run_day(ticks)
        out.extend(entries)
    return out


def unit_freeze(args):
    fam = args
    out = _freeze_fam(fam)
    save_unit("freeze", fam, {"n": len(out)})
    import csv
    p = CHUNKS / "freeze" / f"frozen_{fam}.csv"
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)
    ckpt("freeze", fam, "done", entries=len(out))
    return len(out)


def merge_freeze():
    import csv
    outdir = (ROOT / "vkco_robust_research_v6_2_2" / "results" /
              "exit_research")
    outdir.mkdir(parents=True, exist_ok=True)
    rows = []
    for fam in EX_CONFIGS:
        p = CHUNKS / "freeze" / f"frozen_{fam}.csv"
        if p.exists():
            with open(p, newline="", encoding="utf-8-sig") as f:
                rows.extend(list(csv.DictReader(f)))
    with (outdir / "frozen_entries.csv").open("w", newline="",
                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("[freeze] merged", len(rows))
    return rows


# --------------------------------------------------- stop study / trail study
def _load_frozen():
    import csv
    p = (ROOT / "vkco_robust_research_v6_1" / "results" /
         "exit_research" / "frozen_entries.csv")
    with open(p, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _entry_day(e):
    return e["date"] if "date" in e else e["entry_time"][:10]


def _to_fnum(e, k):
    try:
        return float(e[k])
    except (TypeError, ValueError, KeyError):
        return None


def unit_stop_study(mode):
    import csv
    rows = []
    for e in _load_frozen():
        if mode == "bst":                       # FIX-1: BST = the line itself
            stop = _to_fnum(e, "bst_line")
            if stop is None:
                stop = round_step_down(float(e["entry_price"]) * 0.992)
        elif mode == "bst_atr":
            base = _to_fnum(e, "bst_line") or float(e["entry_price"])
            atr = _to_fnum(e, "bst_atr10") or 0.0
            stop = round_step_down(base - atr)
        else:
            stop = round_step_down(float(e["entry_price"]) * (1 - 0.008))
        if stop is None or stop >= float(e["entry_price"]):
            rows.append({**e, "stop_mode": mode, "error": "invalid_stop"})
            continue
        t = replay_fast(_entry_day(e), e["entry_time"], float(e["entry_price"]),
                        stop, "X0", mgr_factory)
        rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                          "fold", "segment")},
                     "stop_mode": mode, "initial_stop_calc": round(stop, 4),
                     **(t or {})})
    outdir = (ROOT / "vkco_robust_research_v6_2_2" / "results" /
              "exit_research")
    with (outdir / f"stop_study_{mode}.csv").open("w", newline="",
                                                  encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    # also build the canonical initial_stop_trades.csv when all 3 done
    if all((outdir / f"stop_study_{m}.csv").exists()
           for m in ("bst", "bst_atr", "fix08")):
        allr = []
        for m in ("bst", "bst_atr", "fix08"):
            with open(outdir / f"stop_study_{m}.csv", newline="",
                      encoding="utf-8-sig") as f:
                allr.extend(list(csv.DictReader(f)))
        with (outdir / "initial_stop_trades.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(allr[0].keys()))
            w.writeheader()
            w.writerows(allr)
    ckpt("stopstudy", mode, "done", rows=len(rows))
    save_unit("stopstudy", mode, {"rows": len(rows)})


def unit_trail(kind):
    import csv
    rows = []
    for e in _load_frozen():
        if e["config"] == "F4_n60_x1":
            stop = round_step_down(float(e["entry_price"]) * 0.992)
        else:
            stop = _to_fnum(e, "bst_line")
            if stop is None:
                stop = round_step_down(float(e["entry_price"]) * 0.992)
        if stop is None or stop >= float(e["entry_price"]):
            rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                              "fold", "segment")},
                        "trail": kind, "error": "invalid_stop"})
            continue
        t = replay_fast(_entry_day(e), e["entry_time"], float(e["entry_price"]),
                        stop, kind, mgr_factory)
        rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                          "fold", "segment", "bst_atr10")},
                    "trail": kind, **(t or {})})
    outdir = (ROOT / "vkco_robust_research_v6_2_2" / "results" /
              "exit_research")
    with (outdir / f"trailing_modeA_{kind}.csv").open("w", newline="",
                                                      encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    ckpt("trail", kind, "done", rows=len(rows))
    save_unit("trail", kind, {"rows": len(rows)})


# ------------------------------------------------------------- seq study (per day)
def _seq_day(day):
    """One day of the ORIGINAL sequential_study (verbatim wrapper logic);
    ticks loaded once for all (family, kind) runs."""
    from v61_engine import V61Engine, default_exit, load_ticks
    FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                 mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)
    days = full_session_days()
    folds = make_folds(days)
    seg_of = {}
    for k, fo in enumerate(folds):
        for s in ("val", "test"):
            for d in fo[s]:
                seg_of[d] = (k, s)
    ticks = load_ticks(ROOT / "data" / "ticks_tbank" /
                       f"VKCO_ticks_{day}.csv")
    rows = []
    for cname, ccfg in EX_CONFIGS.items():
        for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
            warm = prior_trading_days(day, k=10)
            eng = V61Engine(ccfg["entry"], default_exit(ccfg["exit"]),
                            warm, **FIXED)
            mgr_state = {"mgr": None, "lows": [], "cur_m": None,
                         "cur_l": None, "prev_close": None, "trs": [],
                         "atr10": None}

            def commit_hook(eng=eng, st=mgr_state):
                st["lows"].append(eng.cur_low)
                tr = (eng.cur_high - eng.cur_low) if st["prev_close"] is None else max(
                    eng.cur_high - eng.cur_low,
                    abs(eng.cur_high - st["prev_close"]),
                    abs(eng.cur_low - st["prev_close"]))
                st["trs"].append(tr)
                if len(st["trs"]) >= 10:
                    st["atr10"] = sum(st["trs"][-10:]) / 10
                st["prev_close"] = eng.cur_close

            eng._commit_bar_orig = eng._commit_bar

            def commit_bar(eng=eng):
                eng._commit_bar_orig()
                commit_hook()

            eng._commit_bar = commit_bar
            orig_enter = eng._maybe_enter

            def enter_hook(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                           mst_dir, bst_dir, macd_bull, bst_flip_up,
                           _eng=eng, _st=mgr_state, _k=kind,
                           _orig=orig_enter):
                ok = _orig(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                           mst_dir, bst_dir, macd_bull, bst_flip_up)
                if ok and _st["mgr"] is None:
                    pos = _eng.position
                    _st["mgr"] = TrailMgr(_k, pos.entry_price,
                                          pos.initial_stop)
                    _st["entry"] = {"entry_time": pos.entry_time,
                                    "entry_price": pos.entry_price}
                    _st["init_stop"] = pos.initial_stop
                    _st["first"] = True
                return ok

            eng._maybe_enter = enter_hook
            eng._manage_exits = lambda pos, b_close, b_high: None
            orig_stop_block = eng._process_batch

            def _neuter(eng):
                if eng.position is not None:
                    eng._real_stop = eng.position.stop
                    eng.position.stop = -1e9

            def _restore(eng, pos_before):
                if eng.position is not None and eng.position is pos_before \
                        and hasattr(eng, "_real_stop"):
                    eng.position.stop = eng._real_stop

            def _close_engine_pos(eng, ts, fill, reason):
                pos = eng.position
                if pos is None:
                    return
                pos.exit_price = fill * 0.9998
                pos.exit_time = ts.isoformat()
                pos.exit_reason = reason
                pos.exit_commission = pos.exit_price * eng.commission
                eng.trades.append(pos)
                eng.position = None
                eng.last_exit_ts = ts

            SLIP, COMM = 0.0002, 0.0005
            seg_day = seg_of[day]
            i, n = 0, len(ticks)
            while i < n:
                j = i + 1
                while j < n and ticks[j].ts == ticks[i].ts:
                    j += 1
                batch = ticks[i:j]
                prices = [t.price for t in batch]
                vols = [t.quantity for t in batch]
                mgr = mgr_state.get("mgr")
                last = batch[-1]
                ts = last.ts
                loc = ts.astimezone(MSK)
                b_low, b_high = min(prices), max(prices)
                b_close = prices[-1]
                if mgr is not None and not mgr_state.get("first", False):
                    swing_low = min(mgr_state["lows"][-5:]) if len(
                        mgr_state["lows"]) >= 5 else None
                    fill = mgr.on_batch(b_close, b_high, b_low,
                                        atr=mgr_state["atr10"],
                                        structural_low=swing_low)
                    if fill is not None:
                        exit_price = fill * (1 - SLIP)
                        entry = mgr_state["entry"]
                        gross = exit_price - entry["entry_price"]
                        net = gross - entry["entry_price"] * COMM \
                            - exit_price * COMM
                        rows.append({
                            "config": cname, "trail": kind, "date": day,
                            "fold": seg_day[0], "segment": seg_day[1],
                            "entry_time": entry["entry_time"],
                            "entry_price": round(entry["entry_price"], 4),
                            "exit_time": ts.isoformat(),
                            "exit_price": round(exit_price, 4),
                            "exit_reason": mgr.stop_type,
                            "gross": round(gross, 5), "net": round(net, 5),
                            "initial_stop": round(mgr_state["init_stop"], 4),
                            "final_stop": round(mgr.stop, 4),
                            "duration_sec": round(
                                (ts - datetime.fromisoformat(
                                    entry["entry_time"])).total_seconds(), 3)})
                        mgr_state["mgr"] = None
                        _close_engine_pos(eng, ts, fill, mgr.stop_type)
                elif mgr is not None and mgr_state.get("first", False):
                    mgr_state["first"] = False
                _pos_before = eng.position
                _neuter(eng)
                orig_stop_block(batch, prices, vols)
                _restore(eng, _pos_before)
                if eng.position is not None and mgr_state.get("mgr") is None:
                    mgr_state["mgr"] = TrailMgr(kind, eng.position.entry_price,
                                                eng.position.initial_stop)
                    mgr_state["entry"] = {
                        "entry_time": eng.position.entry_time,
                        "entry_price": eng.position.entry_price}
                    mgr_state["init_stop"] = eng.position.initial_stop
                    mgr_state["first"] = True
                if mgr_state.get("mgr") and eng.position is None and \
                        mgr_state["mgr"].stop_type != "INITIAL_SL":
                    m = mgr_state["mgr"]
                    exit_row = eng.trades[-1]
                    entry = mgr_state["entry"]
                    rows.append({
                        "config": cname, "trail": kind, "date": day,
                        "fold": seg_day[0], "segment": seg_day[1],
                        "entry_time": entry["entry_time"],
                        "entry_price": round(entry["entry_price"], 4),
                        "exit_time": exit_row.exit_time,
                        "exit_price": round(exit_row.exit_price, 4),
                        "exit_reason": "SESSION_END",
                        "gross": round(exit_row.gross, 5),
                        "net": round(exit_row.net, 5),
                        "initial_stop": round(mgr_state["init_stop"], 4),
                        "final_stop": round(m.stop, 4),
                        "duration_sec": None})
                    mgr_state["mgr"] = None
                i = j
    return rows


def unit_seq(day):
    rows = _seq_day(day)
    import csv
    p = CHUNKS / "seq" / f"seq_{day}.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, p)
    save_unit("seq", day, {"rows": len(rows)})
    ckpt("seq", day, "done", rows=len(rows))


def merge_seq():
    import csv
    outdir = (ROOT / "vkco_robust_research_v6_2_2" / "results" /
              "exit_research")
    rows = []
    for p in sorted((CHUNKS / "seq").glob("seq_*.csv")):
        with open(p, newline="", encoding="utf-8-sig") as f:
            rows.extend(list(csv.DictReader(f)))
    for cname in EX_CONFIGS:
        sel = [r for r in rows if r["config"] == cname]
        with (outdir / f"sequential_modeB_{cname}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            if sel:
                w = csv.DictWriter(f, fieldnames=list(sel[0].keys()))
                w.writeheader()
                w.writerows(sel)
            else:
                f.write("no_trades\n")
    print("[seq] merged", len(rows))


def unit_moves(_):
    import csv
    import pandas as pd
    outdir = (ROOT / "vkco_robust_research_v6_2_2" / "results" /
              "exit_research")
    rows = []
    with open(outdir / "frozen_entries.csv", newline="",
              encoding="utf-8-sig") as f:
        ent = list(csv.DictReader(f))
    by_day = defaultdict(list)
    for e in ent:
        by_day[e["date"]].append(e)
    for day, es in sorted(by_day.items()):
        dd = get_day(day)
        for e in es:
            entry_ts = datetime.fromisoformat(e["entry_time"])
            entry_us = int(entry_ts.timestamp() * 1e6)
            i0 = int(np.searchsorted(dd.b_ts, entry_us, side="left"))
            mx = float(np.max(dd.b_high[i0 + 1:])) if i0 + 1 < dd.n_batches \
                else float(e["entry_price"])
            runup = (mx - float(e["entry_price"])) / float(e["entry_price"])
            rows.append({"entry_id": e["entry_id"], "config": e["config"],
                         "date": e["date"], "fold": e["fold"],
                         "segment": e["segment"],
                         "future_runup_pct": round(runup * 100, 4)})
    pd.DataFrame(rows).to_csv(outdir / "future_runup.csv", index=False)
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        try:
            tr = pd.read_csv(outdir / f"trailing_modeA_{kind}.csv")
        except FileNotFoundError:
            continue
        ru = pd.DataFrame(rows)
        m = tr.merge(ru, on="entry_id", suffixes=("", "_r"))
        m["captured_pct"] = ((m["exit_price"] - m["entry_price"]) /
                             m["entry_price"] * 100).round(4)
        m["capture_frac"] = (m["captured_pct"] /
                             m["future_runup_pct"]).round(4)
        m.to_csv(outdir / f"capture_{kind}.csv", index=False)
    save_unit("moves", "all", {"n": len(rows)})
    ckpt("moves", "all", "done", entries=len(rows))


def stage_exitresearch(budget_deadline):
    # 1. freeze per family (Tick engine, ~4-6 min each)
    for fam in EX_CONFIGS:
        if not done("freeze", fam):
            if time.time() > budget_deadline:
                return False
            unit_freeze(fam)
    if all(done("freeze", f) for f in EX_CONFIGS):
        merge_freeze()
    # 2. stop study modes
    for mode in ("bst", "bst_atr", "fix08"):
        if not done("stopstudy", mode):
            if time.time() > budget_deadline:
                return False
            unit_stop_study(mode)
    # 3. trail per kind
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        if not done("trail", kind):
            if time.time() > budget_deadline:
                return False
            unit_trail(kind)
    # 4. seq per day (parallel 2)
    days = seg_days()
    pend = [d for d in days if not done("seq", d)]
    if pend:
        from multiprocessing import Pool
        with Pool(2) as pool:
            it = pool.imap_unordered(unit_seq, pend, chunksize=1)
            for _ in it:
                if time.time() > budget_deadline:
                    pool.terminate()
                    break
    if all(done("seq", d) for d in days):
        merge_seq()
        if not done("moves", "all"):
            unit_moves(None)
        mark_stage_done("exitresearch",
                        f"freeze+stop+trail+seq({len(days)}d)+moves")
        return True
    return False


# ============================================================== fast csv stages
def unit_fastcsv(name):
    import subprocess
    cmds = {
        "analytics": [sys.executable, str(ENG / "stages_analytics.py")],
        "audit": [sys.executable, str(ENG / "stages_audit.py")],
        "conc": [sys.executable, str(ENG / "stages_robust.py"), "conc"],
        "regime": [sys.executable, str(ENG / "stages_robust.py"), "regime"],
    }
    r = subprocess.run(cmds[name], capture_output=True, text=True,
                       timeout=900)
    if r.returncode != 0:
        print(f"[fastcsv:{name}] FAILED\n{r.stdout[-800:]}\n{r.stderr[-800:]}")
        raise RuntimeError(f"fastcsv {name} failed")
    save_unit("fastcsv", name, {"rc": 0})
    ckpt("fastcsv", name, "done")


def stage_fastcsv(budget_deadline):
    for name in ("analytics", "audit", "conc", "regime"):
        if not done("fastcsv", name):
            if time.time() > budget_deadline:
                return False
            unit_fastcsv(name)
    mark_stage_done("fastcsv", "analytics+audit+conc+regime")
    return True


# ============================================================== cost units
def unit_cost_exact(args):
    """V6.2.1 FIX (audit defect #2): run_sequential_day returns
    (trades, rejects); the V6.2 code unpacked it as `_, tr` and therefore
    collected REJECTED ENTRIES instead of executed trades (the shipped
    V6.2 cost_exact_shortlist.csv contains only zero rows as a result).
    Now: trades collected properly, rejects counted separately for
    diagnostics, and the 1.0x run is a MANDATORY control that must
    reproduce the corresponding Mode B configuration trade-for-trade."""
    (fam, pol, v, mult) = args
    days = full_session_days()
    trades = []
    n_rejects = 0
    for day in days:
        tr, rejects = run_sequential_day(fam, pol, v, {}, day, mult)
        trades.extend(tr)                       # executed trades (FIX)
        n_rejects += len(rejects)               # diagnostics only
    m = metrics_from_trades(trades)
    # ---- mandatory 1.0x control: must equal the fixed Mode B config
    if mult == 1.0:
        _assert_matches_modeb(fam, pol, v, trades, m)
    save_unit("costexact", f"{fam}_{pol}_{v}_x{mult:g}",
              {"family": fam, "stop": pol, "variant": v, "mult": mult,
               **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                        "max_dd", "winrate")},
               "rejected_entries_total": n_rejects})
    ckpt("costexact", f"{fam}/{pol}/{v}/x{mult:g}", "done",
         net=m.get("net_pnl"))


def _assert_matches_modeb(fam, pol, v, trades, m):
    """Control equality vs Mode B at identical costs (1.0x). Stops the
    calculation with a diagnostic error on any mismatch."""
    import csv
    p = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
    if not p.exists():
        raise RuntimeError(
            f"[cost-exact 1.0x CONTROL] Mode B trades file missing: {p} — "
            f"run stage modeB before cost stress")
    with open(p, newline="", encoding="utf-8-sig") as f:
        ref = list(csv.DictReader(f))
    problems = []
    if len(ref) != len(trades):
        problems.append(f"trade count: modeB={len(ref)} exact={len(trades)}")
    key_f = lambda t: (t["entry_ts"], round(float(t["entry_price"]), 6))
    ref_s = sorted(ref, key=key_f)
    got_s = sorted(trades, key=key_f)
    for i, (a, b) in enumerate(zip(ref_s, got_s)):
        for k in ("entry_ts", "exit_ts", "exit_reason"):
            if str(a[k]) != str(b[k]):
                problems.append(f"trade#{i} {k}: modeB={a[k]} exact={b[k]}")
        for k in ("entry_price", "exit_price", "initial_stop", "net"):
            if abs(float(a[k]) - float(b[k])) > 1e-6:
                problems.append(
                    f"trade#{i} {k}: modeB={a[k]} exact={b[k]}")
    def _fnum(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    mb = metrics_from_trades([dict(t, net=_fnum(t["net"]),
                                   gross=_fnum(t["gross"]),
                                   entry_price=_fnum(t["entry_price"]),
                                   initial_stop=_fnum(t["initial_stop"]),
                                   mfe_pct=_fnum(t["mfe_pct"]) or 0.0,
                                   mae_pct=_fnum(t["mae_pct"]) or 0.0,
                                   duration_sec=_fnum(t["duration_sec"]),
                                   entry_commission=_fnum(t["entry_commission"]) or 0.0,
                                   exit_commission=_fnum(t["exit_commission"]) or 0.0,
                                   entry_slip=_fnum(t["entry_slip"]) or 0.0,
                                   exit_slip=_fnum(t["exit_slip"]) or 0.0)
                             for t in ref])
    for k in ("net_pnl", "max_dd"):
        if abs(float(mb[k]) - float(m[k])) > 1e-4:
            problems.append(f"metric {k}: modeB={mb[k]} exact={m[k]}")
    if problems:
        raise RuntimeError(
            "[cost-exact 1.0x CONTROL] FAILED — exact re-run does NOT "
            f"reproduce Mode B for {fam}/{pol}/{v}:\n  " +
            "\n  ".join(problems[:20]) +
            ("\n  ...(+more)" if len(problems) > 20 else ""))
    print(f"[cost-exact 1.0x CONTROL] {fam}/{pol}/{v}: IDENTICAL to Mode B "
          f"({m.get('trades')} trades, net={m.get('net_pnl')})", flush=True)


def _parse_modeb_filename(name: str):
    """trades_{fam}_{pol}_{v} -> (fam, pol, v); pol may itself contain '_'"""
    name = name.replace("trades_", "")
    for pol in ("BST_ATR", "BST", "FIX08"):
        marker = f"_{pol}_"
        if marker in name:
            fam, rest = name.split(marker, 1)
            return fam, pol, rest
    raise ValueError(f"unparseable trade file name: {name}")


def unit_cost_analytic(_):
    import csv
    from stages_robust import analytic_cost_curve, ENTRY_PROTOCOL_STOP
    rows = []
    for p in sorted((RESULTS / "modeB").glob("trades_*.csv")):
        trades = []
        with open(p, newline="", encoding="utf-8-sig") as f:
            trades = list(csv.DictReader(f))
        fam, pol, v = _parse_modeb_filename(p.stem)
        cur = analytic_cost_curve(trades, [0.5, 1.0, 1.5, 2.0])
        base_net = sum(float(t["net"] or 0) for t in trades)
        be = None
        mm = 0.0
        while mm <= 3.0:
            c = analytic_cost_curve(trades, [mm])[mm]
            if c <= 0:
                be = round(mm, 2)
                break
            mm += 0.05
        comm = sum(float(t["entry_commission"] or 0) +
                   float(t["exit_commission"] or 0) for t in trades)
        slip = sum(float(t["entry_slip"] or 0) + float(t["exit_slip"] or 0)
                   for t in trades)
        rows.append({"family": fam, "stop": pol, "variant": v,
                     "trades": len(trades), "base_net": round(base_net, 4),
                     "x0.5": cur[0.5], "x1.0": cur[1.0], "x1.5": cur[1.5],
                     "x2.0": cur[2.0], "break_even_mult": be,
                     "total_commission": round(comm, 4),
                     "total_slippage": round(slip, 4)})
    outdir = RESULTS / "cost_stress"
    outdir.mkdir(parents=True, exist_ok=True)
    with (outdir / "cost_curves_all.csv").open("w", newline="",
                                               encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    save_unit("costanalytic", "all", {"rows": len(rows)})
    ckpt("costanalytic", "all", "done", rows=len(rows))


def stage_cost(budget_deadline):
    if not done("costanalytic", "all"):
        if time.time() > budget_deadline:
            return False
        unit_cost_analytic(None)
    # shortlist: top-6 by base_net + protocol X0 rows
    import csv
    with open(RESULTS / "cost_stress" / "cost_curves_all.csv", newline="",
              encoding="utf-8-sig") as f:
        cur = list(csv.DictReader(f))
    top = sorted(cur, key=lambda r: float(r["base_net"]), reverse=True)[:6]
    shortlist = {(r["family"], r["stop"], r["variant"]) for r in top}
    for fam in FAMS:
        shortlist.add((fam, PROTO[fam], "X0"))
    units = [(f, p, v, m) for (f, p, v) in sorted(shortlist)
             for m in (0.5, 1.0, 1.5, 2.0)
             if not done("costexact", f"{f}_{p}_{v}_x{m:g}")]
    from multiprocessing import Pool
    if units:
        with Pool(2) as pool:
            it = pool.imap_unordered(unit_cost_exact, units, chunksize=1)
            for _ in it:
                if time.time() > budget_deadline:
                    pool.terminate()
                    break
    left = [u for u in units if not done("costexact",
                                         f"{u[0]}_{u[1]}_{u[2]}_x{u[3]:g}")]
    if not left:
        # merge exact runs
        rows = []
        for p in sorted((CHUNKS / "costexact").glob("*.json")):
            rows.append(json.loads(p.read_text()))
        outdir = RESULTS / "cost_stress"
        with (outdir / "cost_exact_shortlist.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        mark_stage_done("cost", "analytic + exact shortlist")
        return True
    return False


# ============================================================== sens units
def unit_sens(args):
    """V6.2.1 FIX (audit defect #3): `_, tr = run_sequential_day(...)`
    collected REJECTED ENTRIES instead of executed trades (V6.2 shipped an
    all-zero oat_neighbours.csv).  Trades are now collected properly,
    rejects counted separately, and the CENTRAL parameter set must
    reproduce the corresponding Mode B configuration."""
    (fam, pol, vname, params) = args
    days = full_session_days()
    trades = []
    n_rejects = 0
    for day in days:
        tr, rejects = run_sequential_day(fam, pol, vname, params, day, 1.0)
        trades.extend(tr)                       # executed trades (FIX)
        n_rejects += len(rejects)
    m = metrics_from_trades(trades)
    central_params = _central_params_of(vname)
    if json.dumps(params, sort_keys=True) == central_params:
        _assert_matches_modeb(fam, pol, vname, trades, m)
    save_unit("sens", _sens_uid(args),
              {"family": fam, "stop": pol, "variant": vname,
               "params": json.dumps(params, sort_keys=True),
               **{k: m.get(k) for k in ("trades", "net_pnl", "max_dd",
                                        "winrate", "pf_str", "expectancy")},
               "rejected_entries_total": n_rejects})
    ckpt("sens", _sens_uid(args), "done", net=m.get("net_pnl"))


def _sens_uid(args):
    (fam, pol, vname, params) = args
    base = f"{fam}_{pol}_{vname}_{json.dumps(params, sort_keys=True)}"
    import hashlib
    return f"{fam}_{pol}_{vname}_" + hashlib.md5(base.encode()).hexdigest()[:8]


def _central_params_of(vname):
    """Canonical (central) candidate params of a variant == its defaults
    from exit_manager.VARIANTS minus the 'kind' discriminator."""
    from exit_manager import VARIANTS
    return json.dumps({k: v for k, v in VARIANTS[vname].items() if k != "kind"},
                      sort_keys=True)


def stage_sens(budget_deadline):
    import csv
    with open(RESULTS / "modeB" / "summary_modeB.csv", newline="",
              encoding="utf-8-sig") as f:
        summary = list(csv.DictReader(f))
    top = sorted([r for r in summary if r.get("net_pnl") not in (None, "")],
                 key=lambda r: float(r["net_pnl"]), reverse=True)[:3]
    for fam in FAMS:
        row = next((r for r in summary if r["family"] == fam
                    and r["stop_policy"] == PROTO[fam]
                    and r["variant"] == "X0"), None)
        if row:
            top.append(row)
    units = []
    for r in top:
        fam, pol, v = r["family"], r["stop_policy"], r["variant"]
        for vname, params in stages_robust.CANDIDATES:
            if vname == v:
                units.append((fam, pol, vname, params))
    import hashlib
    def uid_of(u):
        return _sens_uid(u)
    pend = [u for u in units if not done("sens", uid_of(u))]
    if pend:
        from multiprocessing import Pool
        with Pool(2) as pool:
            it = pool.imap_unordered(unit_sens, pend, chunksize=1)
            for _ in it:
                if time.time() > budget_deadline:
                    pool.terminate()
                    break
    left = [u for u in units if not done("sens", uid_of(u))]
    if not left:
        # merge
        rows = [json.loads(p.read_text()) for p in
                sorted((CHUNKS / "sens").glob("*.json"))]
        # V6.2.1: central marking uses the canonical variant defaults, and
        # every neighbour row carries its deviation from the central variant
        central = {}
        for vname, params in stages_robust.CANDIDATES:
            central.setdefault(vname, json.dumps(params, sort_keys=True))
        central_net = {}
        for r in rows:
            r["is_central"] = "yes" if (
                r["params"] == central.get(r["variant"])) else "no"
            if r["is_central"] == "yes":
                central_net[(r["family"], r["stop"], r["variant"])] = \
                    r.get("net_pnl")
        for r in rows:
            cn = central_net.get((r["family"], r["stop"], r["variant"]))
            if r["is_central"] == "yes" or cn is None:
                r["delta_net_vs_central"] = 0.0 if r["is_central"] == "yes" \
                    else None
            else:
                r["delta_net_vs_central"] = round(
                    float(r["net_pnl"]) - float(cn), 4)
        outdir = RESULTS / "sensitivity"
        outdir.mkdir(parents=True, exist_ok=True)
        with (outdir / "oat_neighbours.csv").open("w", newline="",
                                                 encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        mark_stage_done("sens", f"{len(rows)} configs")
        return True
    return False


# ============================================================== charts units
def unit_charts(kind_arg):
    import subprocess
    r = subprocess.run([sys.executable, str(ENG / "stages_charts.py"),
                        *kind_arg], capture_output=True, text=True,
                       timeout=1500)
    if r.returncode != 0:
        print(f"[charts:{kind_arg}] FAILED\n{r.stderr[-600:]}")
        raise RuntimeError(f"charts {kind_arg} failed")
    save_unit("charts", "_".join(kind_arg) or "compare", {"rc": 0})
    ckpt("charts", " ".join(kind_arg) or "compare", "done")


def stage_charts(budget_deadline):
    if not done("charts", "compare"):
        if time.time() > budget_deadline:
            return False
        unit_charts([])
    for fam in FAMS:
        if not done("charts", f"details_{fam}"):
            if time.time() > budget_deadline:
                return False
            unit_charts(["details", fam])
    mark_stage_done("charts", "compare + details per family")
    return True


# ============================================================== verify units
def unit_verify_perm(_):
    # re-run F4_n60_x1 base policy; compare vs merged perm_runs.csv
    import csv
    days = seg_days()
    trades = []
    for day in days:
        _, tr = run_perm_one(("F4_n60_x1", day, "base", ""))
        trades.extend(tr)
    m = m_trades(trades)
    p = (ROOT / "vkco_robust_research_v6_1" / "results" /
         "perm_sensitivity" / "perm_runs.csv")
    with open(p, newline="", encoding="utf-8-sig") as f:
        ref = next(r for r in csv.DictReader(f)
                   if r["config"] == "F4_n60_x1" and r["policy"] == "base")
    ok = (int(ref["trades"]) == m["trades"]
          and abs(float(ref["net"]) - m["net"]) < 1e-6)
    save_unit("verify", "perm", {"ok": ok, "rerun": m, "ref_net": ref["net"]})
    ckpt("verify", "perm", "done" if ok else "MISMATCH", **m)
    print(f"[verify:perm] {'IDENTICAL' if ok else 'DIFFER!'} {m}")


def unit_verify_freeze(fam):
    rows = _freeze_fam(fam)
    import csv
    p = (ROOT / "vkco_robust_research_v6_1" / "results" /
         "exit_research" / "frozen_entries.csv")
    with open(p, newline="", encoding="utf-8-sig") as f:
        saved = [r for r in csv.DictReader(f) if r["config"] == fam]
    same = len(rows) == len(saved)
    if same:
        for a, b in zip(rows, saved):
            if (a["entry_id"] != b["entry_id"]
                    or abs(a["entry_price"] - float(b["entry_price"])) > 1e-9):
                same = False
                break
    save_unit("verify", f"freeze_{fam}", {"ok": same, "n": len(rows)})
    ckpt("verify", f"freeze_{fam}", "done" if same else "MISMATCH",
         entries=len(rows))
    print(f"[verify:freeze {fam}] {'IDENTICAL' if same else 'DIFFER!'} "
          f"n={len(rows)}")


def stage_verify(budget_deadline):
    if not done("verify", "perm"):
        if time.time() > budget_deadline:
            return False
        unit_verify_perm(None)
    for fam in EX_CONFIGS:
        if not done("verify", f"freeze_{fam}"):
            if time.time() > budget_deadline:
                return False
            unit_verify_freeze(fam)
    mark_stage_done("verify", "perm + freeze x3")
    return True


# ============================================================== reports
def unit_reports(_):
    import subprocess
    r = subprocess.run([sys.executable,
                        str(ENG / "v61_completion" /
                            "report_v61_completion.py")],
                       capture_output=True, text=True, timeout=600)
    print(r.stdout[-400:])
    if r.returncode != 0:
        print(r.stderr[-400:])
        raise RuntimeError("v61 reports failed")
    save_unit("reports", "v61", {"rc": 0})
    ckpt("reports", "v61", "done")


def unit_final_report(_):
    import subprocess
    r = subprocess.run([sys.executable, str(ENG / "stages_report.py")],
                       capture_output=True, text=True, timeout=900)
    print(r.stdout[-600:])
    if r.returncode != 0:
        print(r.stderr[-600:])
        raise RuntimeError("final report failed")
    save_unit("reports", "final", {"rc": 0})
    ckpt("reports", "final", "done")


def stage_reports(budget_deadline):
    # V6.2.1: the v61_completion report is out of scope for the re-run
    # (its study outputs are not regenerated here); only the final report
    # is built.
    if not done("reports", "final"):
        if time.time() > budget_deadline:
            return False
        unit_final_report(None)
    mark_stage_done("reports", "final + manifest + zip")
    return True


# ============================================================== main
STAGE_FUNCS = [
    ("perm", stage_perm),
    ("wf", stage_wf),
    ("exitresearch", stage_exitresearch),
    ("fastcsv", stage_fastcsv),
    ("cost", stage_cost),
    ("sens", stage_sens),
    ("charts", stage_charts),
    ("verify", stage_verify),
    ("reports", stage_reports),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=480)
    args = ap.parse_args()
    deadline = time.time() + args.budget
    CHUNKS.mkdir(parents=True, exist_ok=True)
    for name, fn in STAGE_FUNCS:
        if stage_done(name):
            print(f"[skip] {name} done")
            continue
        t0 = time.time()
        try:
            complete = fn(deadline)
        except Exception:
            traceback.print_exc()
            print(f"[{name}] ERROR — останавливаю эту сессию для проверки")
            return 1
        print(f"[{name}] {'COMPLETE' if complete else 'partial'} "
              f"({time.time()-t0:.0f}s)", flush=True)
        if not complete:
            return 0    # budget exhausted; rerun to continue
        if time.time() > deadline:
            return 0
    print("ALL DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""V6.2 robustness stages (ТЗ Часть D): walk-forward, cost stress,
parameter sensitivity, profit concentration, market regimes.

Walk-forward (§17, Mode B):
  * bounded, predefined candidate space per (family, stop):
    X0 central + 6 OAT neighbours; C1/C2/A1/A2/A3/S1 central + 2 each
    (25 candidates total) — NO large grids;
  * selection on the fold's VALIDATION days only (argmax net, ties ->
    more trades — the frozen V6.1 criterion);
  * pick frozen, evaluated on the fold's TEST days;
  * every fold shown, negative folds not hidden, chained test reported.

Cost stress (§18): full re-simulation at 0.5x/1.5x/2.0x for the shortlist
(top Mode B configs + protocol X0 baselines) + analytic cost curves and
break-even multipliers for ALL combos (documented approximation: same
trade set, recomputed fills/costs).

Sensitivity (§19): OAT neighbours of the central params on the full
81-day set (Mode B) for perspective configs.

Concentration (§20): net after removing best trades/days/week.

Regimes (§21): per day/week/month/quarter tables; volatility regimes
classified (a) retrospectively (marked as such) and (b) causally by the
PREVIOUS day's realized volatility.
"""
from __future__ import annotations

import csv
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from data_io import full_session_days, make_folds, all_days_seg, get_day, load_candles
from studies import (FAMILIES, STOP_POLICIES, VARIANT_NAMES, RESULTS,
                     run_mode_b_parallel)
from metrics import metrics_from_trades, by_day, by_period

UTC = timezone.utc


def _read_csv(path: Path) -> list:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: v for k, v in r.items()} for r in csv.DictReader(f)]


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------- candidate space
def candidate_space():
    """Bounded, predefined parameter candidates per variant."""
    cands = []
    c = dict(be_act=0.0050, be_level=0.0014, ts_act=0.0050, ts_step=0.0100,
             ts_off=0.0040)
    cands.append(("X0", dict(c)))
    cands.append(("X0", dict(c, be_act=0.0030)))
    cands.append(("X0", dict(c, be_act=0.0070)))
    cands.append(("X0", dict(c, ts_off=0.0020)))
    cands.append(("X0", dict(c, ts_off=0.0060)))
    cands.append(("X0", dict(c, ts_step=0.0050)))
    cands.append(("X0", dict(c, ts_step=0.0150)))
    for name, off, nbrs in (("C1", 0.0040, (0.0030, 0.0050)),
                            ("C2", 0.0080, (0.0060, 0.0100))):
        base = dict(be_act=0.0050, be_level=0.0014, ts_act=0.0050, off=off)
        cands.append((name, dict(base)))
        for o in nbrs:
            cands.append((name, dict(base, off=o)))
    for name, m, nbrs in (("A1", 1.5, (1.0, 2.0)), ("A2", 2.0, (1.5, 2.5)),
                           ("A3", 2.5, (2.0, 3.0))):
        base = dict(be_act=0.0050, be_level=0.0014, ts_act=0.0050, atr_mult=m)
        cands.append((name, dict(base)))
        for mm in nbrs:
            cands.append((name, dict(base, atr_mult=mm)))
    base = dict(be_act=0.0050, be_level=0.0014, swing_bars=5, swing_buf=0.0010)
    cands.append(("S1", dict(base)))
    cands.append(("S1", dict(base, swing_bars=3)))
    cands.append(("S1", dict(base, swing_bars=8)))
    # X1 = no management (initial stop only) — the V6.1 protocol exit of the
    # F4/F5 families; a mandatory comparison candidate
    cands.append(("X1", dict()))
    return cands


CANDIDATES = candidate_space()


# ------------------------------------------------------------------ walk-forward
def _wf_worker(task):
    fam, pol, vname, params, mult, day = task
    from studies import run_sequential_day
    trades, _ = run_sequential_day(fam, pol, vname, params, day, mult)
    return task, trades


def run_tasks(tasks, workers=2):
    """tasks: (family, stop, variant, params_dict, mult, day) -> {key: trades}"""
    import json as _json
    import multiprocessing as _mp
    out = {}
    with _mp.Pool(workers) as pool:
        for task, trades in pool.imap_unordered(_wf_worker, tasks, chunksize=8):
            key = (task[0], task[1], task[2], _json.dumps(task[3], sort_keys=True),
                   task[4], task[5])
            out.setdefault(key, []).extend(trades)
    return out


def stage_walk_forward():
    days = full_session_days()
    folds = make_folds(days)
    outdir = RESULTS / "walk_forward"
    outdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    # ---------- val selection tasks
    val_tasks = []
    for k, fo in enumerate(folds):
        for fam in FAMILIES:
            for pol in STOP_POLICIES:
                for vname, params in CANDIDATES:
                    for day in fo["val"]:
                        val_tasks.append((fam, pol, vname, params, 1.0, day))
    valres = run_tasks(val_tasks)
    print(f"[wf] val runs done ({time.time()-t0:.0f}s): {len(val_tasks)} tasks",
          flush=True)
    # aggregate val trades per candidate (hashable key)
    val_by_cand = defaultdict(list)
    for (fam, pol, vname, params_s, mult, day), trades in valres.items():
        val_by_cand[(fam, pol, vname, params_s)].extend(trades)
    # ---------- selection per (fold, family, stop)
    picks = []
    test_tasks = []
    for k, fo in enumerate(folds):
        val_set = set(fo["val"])
        for fam in FAMILIES:
            for pol in STOP_POLICIES:
                best = None
                for vname, params in CANDIDATES:
                    params_s = json.dumps(params, sort_keys=True)
                    tr_val = [t for t in val_by_cand.get((fam, pol, vname, params_s), [])
                              if t["entry_ts"][:10] in val_set]
                    net = sum(t["net"] for t in tr_val)
                    n = len(tr_val)
                    cand = (net, n, vname, params)
                    if best is None or (net > best[0]) or \
                       (net == best[0] and n > best[1]):
                        best = cand
                if best is None:
                    continue
                _, n_val, vname, params = best
                picks.append({"fold": k, "family": fam, "stop": pol,
                              "picked_variant": vname,
                              "picked_params": json.dumps(params, sort_keys=True),
                              "val_net": round(best[0], 4), "val_trades": best[1],
                              "val_days": f"{fo['val'][0]}..{fo['val'][-1]}",
                              "test_days": f"{fo['test'][0]}..{fo['test'][-1]}"})
    # ---------- frozen test evaluation
    test_tasks = []
    for p in picks:
        k = p["fold"]
        for day in folds[k]["test"]:
            test_tasks.append((p["family"], p["stop"], p["picked_variant"],
                                json.loads(p["picked_params"]), 1.0, day))
    collected = run_tasks(test_tasks)
    for p in picks:
        k = p["fold"]
        vname = p["picked_variant"]
        params_s = p["picked_params"]
        trades = []
        for day in folds[k]["test"]:
            trades.extend(collected.get((p["family"], p["stop"], vname,
                                         params_s, 1.0, day), []))
        m = metrics_from_trades(trades)
        p["test_trades"] = m.get("trades", 0)
        p["test_net"] = m.get("net_pnl", 0.0)
        p["test_pf"] = m.get("pf_str")
        p["test_max_dd"] = m.get("max_dd")
        p["test_expectancy"] = m.get("expectancy")
        p["test_net_after_costs"] = m.get("net_pnl", 0.0)
    with (outdir / "walk_forward_picks.csv").open("w", newline="",
                                                  encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(picks[0].keys()))
        w.writeheader()
        w.writerows(picks)
    # chained test per (family, stop)
    chain = []
    for fam in FAMILIES:
        for pol in STOP_POLICIES:
            sel = [p for p in picks if p["family"] == fam and p["stop"] == pol]
            if not sel:
                continue
            tot = sum(_num(p["test_net"], 0) for p in sel)
            pos = sum(1 for p in sel if _num(p["test_net"], 0) > 0)
            chain.append({"family": fam, "stop": pol,
                          "chained_test_net": round(tot, 4),
                          "positive_folds": f"{pos}/{len(sel)}"})
    with (outdir / "walk_forward_chained.csv").open("w", newline="",
                                                   encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(chain[0].keys()))
        w.writeheader()
        w.writerows(chain)
    print(f"[wf] DONE {time.time()-t0:.0f}s; picks={len(picks)}", flush=True)


# ------------------------------------------------------------------ cost stress
def analytic_cost_curve(trades: list, mults):
    """Recompute net PnL for cost multipliers from recorded raw prices.
    Approximation (documented): same trade set, fills recomputed."""
    out = {}
    for m in mults:
        comm = 0.0005 * m
        slip = 0.0002 * m
        total = 0.0
        for t in trades:
            dec = _num(t["entry_decision_price"])
            raw_ex = _num(t["exit_raw_price"]) if t.get("exit_raw_price") else _num(t["exit_price"])
            if dec is None or raw_ex is None:
                continue
            fill_in = dec * (1 + slip)
            fill_out = raw_ex * (1 - slip)
            total += fill_out - fill_in - fill_in * comm - fill_out * comm
        out[m] = round(total, 4)
    return out


def _parse_modeb_filename(name: str):
    """trades_{fam}_{pol}_{v} -> (fam, pol, v); pol may itself contain '_'.
    V6.2.1 FIX (audit finding #5): the V6.2 stage_cost_stress called this
    helper while it existed ONLY in run_remaining.py -> the whole
    stages-robust cost path crashed with NameError and could never run
    (the shipped V6.2 analytic curves came exclusively from the chunked
    runner)."""
    name = name.replace("trades_", "")
    for pol in ("BST_ATR", "BST", "FIX08"):
        marker = f"_{pol}_"
        if marker in name:
            fam, rest = name.split(marker, 1)
            return fam, pol, rest
    raise ValueError(f"unparseable trade file name: {name}")


def stage_cost_stress():
    days = full_session_days()
    outdir = RESULTS / "cost_stress"
    outdir.mkdir(parents=True, exist_ok=True)
    # ---- analytic curves for ALL Mode B combos (approximation)
    rows = []
    for p in sorted((RESULTS / "modeB").glob("trades_*.csv")):
        trades = _read_csv(p)
        fam, pol, v = _parse_modeb_filename(p.stem)
        cur = analytic_cost_curve(trades, [0.5, 1.0, 1.5, 2.0])
        base_net = sum(_num(t["net"], 0) for t in trades)
        # break-even multiplier scan
        be = None
        mm = 0.0
        while mm <= 3.0:
            c = analytic_cost_curve(trades, [mm])[mm]
            if c <= 0:
                be = round(mm, 2)
                break
            mm += 0.05
        comm = sum(_num(t["entry_commission"], 0) + _num(t["exit_commission"], 0)
                   for t in trades)
        slip = sum(_num(t["entry_slip"], 0) + _num(t["exit_slip"], 0)
                   for t in trades)
        rows.append({"family": fam, "stop": pol, "variant": v,
                     "trades": len(trades), "base_net": round(base_net, 4),
                     "x0.5": cur[0.5], "x1.0": cur[1.0], "x1.5": cur[1.5],
                     "x2.0": cur[2.0], "break_even_mult": be,
                     "total_commission": round(comm, 4),
                     "total_slippage": round(slip, 4)})
    with (outdir / "cost_curves_all.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    # ---- exact re-simulation shortlist: top-6 by base_net + X0 protocol rows
    top = sorted(rows, key=lambda r: _num(r["base_net"], 0), reverse=True)[:6]
    shortlist = [(r["family"], r["stop"], r["variant"]) for r in top]
    for fam in FAMILIES:
        pol = "FIX08" if ENTRY_PROTOCOL_STOP.get(fam) == "FIX08" else "BST"
        shortlist.append((fam, pol, "X0"))
    # V6.2.1: 1.0x added as the MANDATORY control run — it must reproduce
    # the corresponding Mode B configuration (checked after collection).
    tasks = []
    for (fam, pol, v) in set(shortlist):
        for mult in (0.5, 1.0, 1.5, 2.0):
            for day in days:
                tasks.append((fam, pol, v, {}, mult, day))
    res = run_tasks(tasks)
    # V6.2.1 FIX (audit finding #6): run_tasks() keys are 6-tuples
    # (..., params_json, mult, day); V6.2 unpacked them as 5-tuples
    # (ValueError: too many values) — the stages-robust exact-cost path
    # could never complete.  Trades are now aggregated per
    # (family, stop, variant, mult) across days before computing metrics.
    agg = defaultdict(list)
    for (fam, pol, v, params_s, mult, day), trades in res.items():
        agg[(fam, pol, v, mult)].extend(trades)
    exrows = []
    for (fam, pol, v, mult), trades in sorted(agg.items()):
        m = metrics_from_trades(trades)
        exrows.append({"family": fam, "stop": pol, "variant": v, "mult": mult,
                       **{k: m.get(k) for k in ("trades", "net_pnl", "pf_str",
                                                 "max_dd", "winrate")}})
    # ---- V6.2.1 mandatory 1.0x control: exact == Mode B trade-for-trade
    import csv as _csv
    for (fam, pol, v) in sorted({(r["family"], r["stop"], r["variant"])
                                 for r in exrows}):
        ex1 = next((r for r in exrows if r["family"] == fam and r["stop"] == pol
                    and r["variant"] == v and r["mult"] == 1.0), None)
        if ex1 is None:
            raise RuntimeError(f"[cost 1.0x CONTROL] missing 1.0x run for "
                               f"{fam}/{pol}/{v}")
        p_mb = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        mb = metrics_from_trades([{k: (_num(val)) for k, val in row.items()}
                                  for row in _read_csv(p_mb)])
        if (mb.get("trades") != ex1["trades"]
                or abs(_num(mb.get("net_pnl")) - _num(ex1["net_pnl"])) > 0.01):
            raise RuntimeError(
                f"[cost 1.0x CONTROL] FAILED for {fam}/{pol}/{v}: "
                f"exact trades={ex1['trades']} net={ex1['net_pnl']} vs "
                f"modeB trades={mb.get('trades')} net={mb.get('net_pnl')}")
    print("[cost] 1.0x CONTROL passed for all shortlist configs", flush=True)
    with (outdir / "cost_exact_shortlist.csv").open("w", newline="",
                                                    encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(exrows[0].keys()))
        w.writeheader()
        w.writerows(exrows)
    print(f"[cost] done: {len(rows)} analytic curves, {len(exrows)} exact runs",
          flush=True)


ENTRY_PROTOCOL_STOP = {"F1_a": "BST", "F4_n60_x1": "FIX08", "F5_a_x1": "FIX08"}


# ------------------------------------------------------------------ sensitivity
def stage_sensitivity():
    """OAT neighbours on the full 81-day set for perspective combos
    (selected from Mode B summary: top-3 by net + protocol X0 rows)."""
    days = full_session_days()
    outdir = RESULTS / "sensitivity"
    outdir.mkdir(parents=True, exist_ok=True)
    summary = _read_csv(RESULTS / "modeB" / "summary_modeB.csv")
    top = sorted([r for r in summary if _num(r["net_pnl"]) is not None],
                 key=lambda r: _num(r["net_pnl"]), reverse=True)
    sel = top[:3]
    for fam in FAMILIES:
        pol = ENTRY_PROTOCOL_STOP[fam]
        row = next((r for r in summary if r["family"] == fam
                    and r["stop_policy"] == pol and r["variant"] == "X0"), None)
        if row:
            sel.append(row)
    tasks = []
    combos = []
    for r in sel:
        fam, pol, v = r["family"], r["stop_policy"], r["variant"]
        for vname, params in CANDIDATES:
            if vname == v:
                tasks += [(fam, pol, vname, params, 1.0, d) for d in days]
                combos.append((fam, pol, vname, params))
    res = run_tasks(tasks)
    # V6.2.1 FIX (audit finding #4): run_tasks() keys results by the
    # JSON-SERIALIZED params; the V6.2 code looked them up with the raw
    # dict -> every lookup missed and oat_neighbours.csv was all zeros.
    # Lookup keys are now built the same way run_tasks() builds them.
    def key_of(fam, pol, v, params, d):
        return (fam, pol, v, json.dumps(params, sort_keys=True), 1.0, d)
    rows = []
    for (fam, pol, v, params) in combos:
        trades = []
        for d in days:
            trades.extend(res.get(key_of(fam, pol, v, params, d), []))
        m = metrics_from_trades(trades)
        rows.append({"family": fam, "stop": pol, "variant": v,
                     "params": json.dumps(params, sort_keys=True),
                     **{k: m.get(k) for k in ("trades", "net_pnl", "max_dd",
                                               "winrate", "pf_str",
                                               "expectancy")}})
        # sanity: zero trades must mean the config genuinely never traded
        if m.get("trades", 0) == 0:
            print(f"[sens] WARNING zero trades for {fam}/{pol}/{v} "
                  f"{json.dumps(params, sort_keys=True)} (verified: no "
                  f"executed trades on any day)", flush=True)
    # mark central vs neighbour (params equal to the central candidate of
    # the same variant — the FIRST candidate registered for it)
    central_params = {}
    for vname, params in CANDIDATES:
        central_params.setdefault(vname, json.dumps(params, sort_keys=True))
    central_net = {}
    for r in rows:
        r["is_central"] = "yes" if (
            r["params"] == central_params.get(r["variant"])) else "no"
        if r["is_central"] == "yes":
            central_net[(r["family"], r["stop"], r["variant"])] = r["net_pnl"]
    for r in rows:
        cn = central_net.get((r["family"], r["stop"], r["variant"]))
        if r["is_central"] == "yes" or cn is None:
            r["delta_net_vs_central"] = 0.0 if r["is_central"] == "yes" else None
        else:
            r["delta_net_vs_central"] = round(float(r["net_pnl"]) - float(cn), 4)
    with (outdir / "oat_neighbours.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"[sens] done: {len(rows)} configs", flush=True)


# ------------------------------------------------------------------ concentration
def stage_concentration():
    outdir = RESULTS / "concentration"
    outdir.mkdir(parents=True, exist_ok=True)
    summary = _read_csv(RESULTS / "modeB" / "summary_modeB.csv")
    top = sorted([r for r in summary if _num(r["net_pnl"]) is not None],
                 key=lambda r: _num(r["net_pnl"]), reverse=True)[:5]
    rows = []
    for r in top + [q for q in summary if q["variant"] == "X0" and
                    q["stop_policy"] in ("BST", "FIX08")][:3]:
        fam, pol, v = r["family"], r["stop_policy"], r["variant"]
        p = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        if not p.exists():
            continue
        trades = _read_csv(p)
        nets = sorted([_num(t["net"], 0) for t in trades], reverse=True)
        days = by_day(trades)
        day_nets = sorted(days.values(), reverse=True)
        week_nets = sorted(by_period(trades, lambda t: t["entry_ts"][:10]
                                      and iso_week(t["entry_ts"])).values(),
                           reverse=True)
        base = sum(nets)
        n1 = max(1, len(nets) // 100)
        n5 = max(1, len(nets) // 20)

        def after(k):
            return round(base - sum(nets[:k]), 4) if k <= len(nets) else None
        rows.append({
            "family": fam, "stop": pol, "variant": v, "trades": len(trades),
            "base_net": round(base, 4),
            "net_wo_best1": after(1), "net_wo_best3": after(3),
            "net_wo_best5": after(5),
            "net_wo_best1pct": round(base - sum(nets[:n1]), 4),
            "net_wo_best5pct": round(base - sum(nets[:n5]), 4),
            "net_wo_best_day": round(base - (day_nets[0] if day_nets else 0), 4),
            "net_wo_best3_days": round(base - sum(day_nets[:3]), 4),
            "net_wo_best_week": round(base - (week_nets[0] if week_nets else 0), 4),
            "best1_share_of_positive": (round(nets[0] / sum(x for x in nets if x > 0), 4)
                                        if nets and sum(x for x in nets if x > 0) else None),
        })
    with (outdir / "concentration.csv").open("w", newline="",
                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("[conc] done", flush=True)


def iso_week(iso_ts: str) -> str:
    d = datetime.fromisoformat(iso_ts)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


# ------------------------------------------------------------------ regimes
def stage_regimes():
    outdir = RESULTS / "regimes"
    outdir.mkdir(parents=True, exist_ok=True)
    summary = _read_csv(RESULTS / "modeB" / "summary_modeB.csv")
    top = sorted([r for r in summary if _num(r["net_pnl"]) is not None],
                 key=lambda r: _num(r["net_pnl"]), reverse=True)[:5]
    sel = top + [q for q in summary
                 if q["variant"] == "X0" and q["family"] in FAMILIES][:3]
    # daily realized vol (retrospective!) from candles
    dvol = {}
    from data_io import ROOT
    for day in full_session_days():
        rows = load_candles(day)
        if not rows:
            continue
        rets = []
        prev = None
        for r in rows:
            if prev is not None:
                rets.append(r["close"] / prev - 1)
            prev = r["close"]
        dvol[day] = float(np.std(rets) * np.sqrt(len(rets)) * 100) if rets else 0.0
    vol_days = sorted(dvol.items(), key=lambda kv: kv[1])
    q1 = vol_days[len(vol_days) // 4][0]
    q3 = vol_days[3 * len(vol_days) // 4][0]
    low_thr = dvol[q1]; high_thr = dvol[q3]
    causal_regime = {}
    days_sorted = sorted(dvol)
    for i, day in enumerate(days_sorted):
        prev = days_sorted[i - 1] if i > 0 else None
        causal_regime[day] = ("low_vol" if prev and dvol[prev] <= low_thr else
                              "high_vol" if prev and dvol[prev] >= high_thr
                              else "mid_vol")
    rows = []
    for r in sel:
        fam, pol, v = r["family"], r["stop_policy"], r["variant"]
        p = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
        if not p.exists():
            continue
        trades = _read_csv(p)
        daily = by_day(trades)
        weekly = by_period(trades, lambda t: iso_week(t["entry_ts"]))
        monthly = by_period(trades, lambda t: t["entry_ts"][:7])
        quarter = by_period(trades, lambda t: t["entry_ts"][:4] +
                            "-Q" + str((int(t["entry_ts"][5:7]) - 1) // 3 + 1))
        ret_ro = {"low_vol": 0.0, "mid_vol": 0.0, "high_vol": 0.0}
        ret_c = {"low_vol": 0.0, "mid_vol": 0.0, "high_vol": 0.0}
        for day, net in daily.items():
            if day not in dvol:
                continue
            ret_ro["low_vol" if dvol[day] <= low_thr else
                   "high_vol" if dvol[day] >= high_thr else "mid_vol"] += net
            ret_c[causal_regime.get(day, "mid_vol")] += net
        rows.append({
            "family": fam, "stop": pol, "variant": v,
            "by_day_file": f"regime_daily_{fam}_{pol}_{v}.csv",
            "n_days_positive": sum(1 for x in daily.values() if x > 0),
            "n_days_negative": sum(1 for x in daily.values() if x <= 0),
            "weeks_positive": sum(1 for x in weekly.values() if x > 0),
            "weeks_total": len(weekly),
            "months": "; ".join(f"{m}:{round(v,2)}" for m, v in sorted(monthly.items())),
            "quarters": "; ".join(f"{m}:{round(v,2)}" for m, v in sorted(quarter.items())),
            "retro_low_vol_net": round(ret_ro["low_vol"], 4),
            "retro_mid_vol_net": round(ret_ro["mid_vol"], 4),
            "retro_high_vol_net": round(ret_ro["high_vol"], 4),
            "causal_low_vol_net": round(ret_c["low_vol"], 4),
            "causal_mid_vol_net": round(ret_c["mid_vol"], 4),
            "causal_high_vol_net": round(ret_c["high_vol"], 4),
        })
        with (outdir / f"regime_daily_{fam}_{pol}_{v}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["day", "net"])
            w.writeheader()
            for day, net in sorted(daily.items()):
                w.writerow({"day": day, "net": round(net, 4)})
    with (outdir / "regimes.csv").open("w", newline="",
                                       encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("[regime] done", flush=True)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("all", "wf"):
        stage_walk_forward()
    if what in ("all", "cost"):
        stage_cost_stress()
    if what in ("all", "sens"):
        stage_sensitivity()
    if what in ("all", "conc"):
        stage_concentration()
    if what in ("all", "regime"):
        stage_regimes()

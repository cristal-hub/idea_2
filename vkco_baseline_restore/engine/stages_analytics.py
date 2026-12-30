"""V6.2 analytics stages (ТЗ Часть C): MFE/MAE, premature exits,
strong impulses. All analytics are RETROSPECTIVE diagnostics: future
prices are used ONLY to grade exit quality, never inside any trading
decision. Day-grouped loads (cache-friendly).
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from data_io import get_day
from studies import RESULTS
from metrics import metrics_from_trades, by_day

UTC = timezone.utc

MFE_BUCKETS = [(0.0, 0.3), (0.3, 0.5), (0.5, 1.0), (1.0, 1.5),
               (1.5, 2.0), (2.0, 3.0), (3.0, 4.0), (4.0, float("inf"))]


def _read_csv(path: Path) -> list:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: v for k, v in r.items()} for r in csv.DictReader(f)]


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------- MFE/MAE (§13)
def stage_mfe_mae():
    """MFE buckets, capture ratio, giveback; computed on Mode A trades
    (same entries across variants)."""
    outdir = RESULTS / "mfe_mae"
    outdir.mkdir(parents=True, exist_ok=True)
    for fam in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        for pol in ("BST", "BST_ATR", "FIX08"):
            for v in ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1"):
                p = RESULTS / "modeA" / f"trades_{fam}_{pol}_{v}.csv"
                if not p.exists():
                    continue
                trades = _read_csv(p)
                rows = []
                for lo, hi in MFE_BUCKETS:
                    sel = [t for t in trades
                           if lo <= _num(t["mfe_pct"], 0) < hi]
                    if not sel:
                        rows.append({"bucket": f"{lo}-{hi}%", "trades": 0})
                        continue
                    nets = [_num(t["net"], 0) for t in sel]
                    mfes = [_num(t["mfe_pct"], 0) for t in sel]
                    realized = [_num(t["gross"], 0) / _num(t["entry_price"], 1) * 100
                                for t in sel]
                    giveback = [m - r for m, r in zip(mfes, realized)]
                    durs = [_num(t["duration_sec"], 0) for t in sel
                            if t.get("duration_sec") not in (None, "")]
                    rows.append({
                        "bucket": f"{lo}-{hi}%", "trades": len(sel),
                        "wins": sum(1 for n in nets if n > 0),
                        "losses": sum(1 for n in nets if n <= 0),
                        "avg_net": round(sum(nets) / len(nets), 4),
                        "avg_win": round(sum(n for n in nets if n > 0) /
                                         max(1, sum(1 for n in nets if n > 0)), 4),
                        "avg_loss": round(sum(n for n in nets if n <= 0) /
                                          max(1, sum(1 for n in nets if n <= 0)), 4),
                        "avg_mfe": round(sum(mfes) / len(mfes), 4),
                        "avg_realized": round(sum(realized) / len(realized), 4),
                        "avg_giveback": round(sum(giveback) / len(giveback), 4),
                        "sum_net": round(sum(nets), 4),
                        "avg_hold_min": round(sum(durs) / len(durs) / 60, 1)
                        if durs else None,
                    })
                with (outdir / f"mfe_buckets_{fam}_{pol}_{v}.csv").open(
                        "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                    w.writeheader()
                    w.writerows(rows)
    print("[mfe] buckets done")


# ------------------------------------------------------- post-exit moves (§14)
def stage_post_exit():
    """Movement AFTER exit at 1/3/5/10/15/30 min horizons (diagnostic,
    limited by session end). Day-grouped to load each day once."""
    outdir = RESULTS / "mfe_mae"
    HORIZONS = [1, 3, 5, 10, 15, 30]
    rows = []
    for fam in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        for pol in ("BST", "BST_ATR", "FIX08"):
            for v in ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1"):
                p = RESULTS / "modeA" / f"trades_{fam}_{pol}_{v}.csv"
                if not p.exists():
                    continue
                trades = _read_csv(p)
                stats = defaultdict(lambda: defaultdict(list))
                by_day = defaultdict(list)
                for t in trades:
                    day = t.get("day") or t["entry_ts"][:10]
                    by_day[day].append(t)
                for day, day_trades in sorted(by_day.items()):
                    dd = get_day(day)
                    if dd is None:
                        continue
                    for t in day_trades:
                        exit_ts = t.get("exit_ts")
                        if not exit_ts:
                            continue
                        ex_us = int(datetime.fromisoformat(exit_ts).timestamp() * 1e6)
                        idx = np.searchsorted(dd.b_ts, ex_us, side="right") - 1
                        if idx < 0 or idx >= dd.n_batches - 1:
                            continue
                        for h in HORIZONS:
                            tgt_us = ex_us + h * 60 * 1e6
                            j = np.searchsorted(dd.b_ts, int(tgt_us), side="right") - 1
                            end_limit = dd.b_ts[-1]
                            if j <= idx or tgt_us > end_limit:
                                continue
                            exit_px = _num(t["exit_raw_price"]) or _num(t["exit_price"])
                            fwd = (float(dd.b_close[j]) - exit_px) / exit_px * 100
                            stats[h]["fwd"].append(fwd)
                            stats[h]["cont"].append(1 if fwd > 0 else 0)
                row = {"family": fam, "stop_policy": pol, "variant": v}
                for h in HORIZONS:
                    s = stats[h]
                    if s["fwd"]:
                        row[f"m{h}_avg_fwd_pct"] = round(sum(s["fwd"]) / len(s["fwd"]), 4)
                        row[f"m{h}_cont_share"] = round(sum(s["cont"]) / len(s["fwd"]), 4)
                        row[f"m{h}_n"] = len(s["fwd"])
                rows.append(row)
    outdir.mkdir(parents=True, exist_ok=True)
    with (outdir / "post_exit_moves.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in rows for k in r}))
        w.writeheader()
        w.writerows(rows)
    print("[mfe] post-exit moves done")


# ------------------------------------------------------- strong impulses (§15)
def stage_strong_impulses():
    """Entries whose post-entry MFE reached 1/2/3/4%+ — how many, closed
    +/-, potential profit lost, best variant, cost of the best variant on
    ordinary trades (MFE < 1%)."""
    outdir = RESULTS / "mfe_mae"
    rows = []
    for fam in ("F1_a", "F4_n60_x1", "F5_a_x1"):
        for pol in ("BST", "BST_ATR", "FIX08"):
            base = {}
            for v in ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1"):
                p = RESULTS / "modeA" / f"trades_{fam}_{pol}_{v}.csv"
                if p.exists():
                    base[v] = _read_csv(p)
            if not base:
                continue
            x0 = base.get("X0", [])
            for thr in (1.0, 2.0, 3.0, 4.0):
                strong = [t for t in x0 if _num(t["mfe_pct"], 0) >= thr]
                if not strong:
                    rows.append({"family": fam, "stop": pol, "threshold": thr,
                                 "n_strong": 0})
                    continue
                npos = sum(1 for t in strong if _num(t["net"]) > 0)
                realized = sum(_num(t["net"], 0) for t in strong)
                best_v, best_net = None, None
                for v, trs in base.items():
                    ids = {t["signal_ts"] for t in strong}
                    vsel = [t for t in trs if t.get("signal_ts") in ids]
                    vnet = sum(_num(t["net"], 0) for t in vsel)
                    if best_net is None or vnet > best_net:
                        best_v, best_net = v, round(vnet, 4)
                bv = base.get(best_v, [])
                ordinary_bv = [t for t in bv if _num(t["mfe_pct"], 0) < 1.0]
                ordinary_x0 = [t for t in x0 if _num(t["mfe_pct"], 0) < 1.0]
                rows.append({
                    "family": fam, "stop": pol, "threshold": thr,
                    "n_strong": len(strong), "closed_positive": npos,
                    "closed_negative": len(strong) - npos,
                    "avg_mfe_pct": round(sum(_num(t["mfe_pct"], 0) for t in strong) / len(strong), 4),
                    "x0_net_on_strong": round(realized, 4),
                    "potential_net_if_full_MFE": round(
                        sum(_num(t["mfe_pct"], 0) / 100 * _num(t["entry_price"], 0)
                            for t in strong), 4),
                    "best_variant": best_v, "best_variant_net_on_strong": best_net,
                    "best_variant_net_ordinary": round(
                        sum(_num(t["net"], 0) for t in ordinary_bv), 4),
                    "x0_net_ordinary": round(sum(_num(t["net"], 0) for t in ordinary_x0), 4),
                })
    with (outdir / "strong_impulses.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in rows for k in r}))
        w.writeheader()
        w.writerows(rows)
    print("[mfe] strong impulses done")


if __name__ == "__main__":
    stage_mfe_mae()
    stage_post_exit()
    stage_strong_impulses()

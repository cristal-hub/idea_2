"""Walk-forward runner for the pre-registered V6 grid.

Folds (protocol §3): min_train=30, val=15, test=16, step=16 on the 81
non-diagnostic full-session days, chronological.

For every fold and every config:
- train days are NOT used for selection (only context; we do not optimize
  parameters inside folds — the grid is fixed), but we record metrics;
- selection metric: net on validation segment of the fold;
- frozen pick per fold: argmax validation net (ties -> more trades);
- test segment metrics recorded for the frozen pick and all configs.

Outputs:
- results/fold_metrics.csv: config × fold × segment metrics
- results/fold_boundaries.csv
- results/all_trades_<config>.csv per config (zipped into results/)
- results/fold_picks.csv (frozen pick per fold + test outcome)
"""
from __future__ import annotations

import csv
import json
import sys
import time as time_mod
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V6 = ROOT / "vkco_robust_research_v6_1/results/stageA_original"  # stage A copy
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6" / "engine"))
from v6_engine import V6Engine, default_exit, load_ticks, prior_trading_days  # noqa: E402

DIAG_DAYS = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}


def full_session_days():
    days = []
    d = datetime(2026, 8, 24).date()
    end = datetime(2026, 12, 25).date()
    from datetime import timedelta
    while d <= end:
        iso = d.isoformat()
        tp = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{iso}.csv"
        cp = ROOT / "data" / "candles" / f"VKCO_1m_{iso}.csv"
        if tp.exists() and cp.exists() and iso not in DIAG_DAYS:
            days.append(iso)
        d += timedelta(days=1)
    return days


def make_folds(days):
    folds = []
    start = 0
    min_train, val_len, test_len, step = 30, 15, 16, 16
    while start + min_train + val_len + test_len <= len(days):
        folds.append({
            "train": days[:start + min_train + val_len - test_len],  # context only
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:start + min_train + val_len + test_len],
        })
        start += step
    # final shorter test if at least train+val remain
    if start + min_train + val_len < len(days):
        folds.append({
            "train": days[:start + min_train + val_len],
            "val": days[start + min_train:start + min_train + val_len],
            "test": days[start + min_train + val_len:],
        })
    return folds


def run_config_on_days(cfg, days, cost_mult=1.0):
    exit_cfg = default_exit(cfg["exit"])
    trades = []
    for day in days:
        warm = prior_trading_days(day, k=10)
        ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
        eng = V6Engine(cfg["entry"], exit_cfg, warm, cost_mult=cost_mult)
        eng.run_day(ticks)
        for t in eng.trades_list():
            t["date"] = day
            trades.append(t)
    return trades


def metrics(trades):
    if not trades:
        return {"trades": 0, "net": 0.0, "gross": 0.0, "pf": None,
                "winrate": None, "expectancy": 0.0, "max_dd": 0.0,
                "worst_day": 0.0, "top1_share": None, "top5_share": None,
                "avg_dur": None}
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    by_day = {}
    for t in trades:
        by_day[t["date"]] = by_day.get(t["date"], 0.0) + t["net"]
    day_nets = sorted(by_day.values(), reverse=True)
    eq, peak, dd = 0.0, 0.0, 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    pos_total = sum(x for x in day_nets if x > 0)
    durs = [t["duration_sec"] for t in trades if t["duration_sec"] is not None]
    return {
        "trades": len(nets), "net": round(sum(nets), 4),
        "gross": round(sum(t["gross"] for t in trades), 4),
        "pf": round(gw / gl, 4) if gl > 0 else None,
        "winrate": round(len(wins) / len(nets), 4),
        "expectancy": round(sum(nets) / len(nets), 4),
        "max_dd": round(dd, 4),
        "worst_day": round(min(day_nets), 4) if day_nets else 0.0,
        "top1_share": round(day_nets[0] / pos_total, 4) if pos_total > 0 else None,
        "top5_share": round(sum(day_nets[:5]) / pos_total, 4) if pos_total > 0 else None,
        "avg_dur": round(sum(durs) / len(durs), 1) if durs else None,
    }


def main():
    res = V6 / "results"
    res.mkdir(exist_ok=True)
    grid = json.load(open(ROOT / "vkco_robust_research_v6" / "cfg" / "grid.json"))["configs"]
    days = full_session_days()
    folds = make_folds(days)
    print("days:", len(days), "folds:", len(folds))
    with (res / "fold_boundaries.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["fold", "val_start", "val_end", "test_start", "test_end"])
        for k, fo in enumerate(folds):
            w.writerow([k, fo["val"][0], fo["val"][-1], fo["test"][0], fo["test"][-1]])
    t0 = time_mod.time()
    fm = []
    all_trades = {}
    fold_picks = []
    day_cache = {}
    for k, fo in enumerate(folds):
        for cfg in grid:
            for seg_name, seg in (("val", fo["val"]), ("test", fo["test"])):
                trades = run_config_on_days(cfg, seg)
                m = metrics(trades)
                fm.append({"config": cfg["id"], "fold": k, "segment": seg_name, **m})
                for t in trades:
                    all_trades.setdefault(cfg["id"], []).append(
                        {**t, "fold": k, "segment": seg_name})
        # frozen pick: argmax val net, tie -> more trades
        val_rows = [r for r in fm if r["fold"] == k and r["segment"] == "val"]
        pick = max(val_rows, key=lambda r: (r["net"], r["trades"]))
        pick_test = next((r for r in fm if r["fold"] == k and r["segment"] == "test"
                          and r["config"] == pick["config"]), None)
        fold_picks.append({"fold": k, "picked_config": pick["config"],
                           "val_net": pick["net"], "val_trades": pick["trades"],
                           "test_net": pick_test["net"] if pick_test else None,
                           "test_trades": pick_test["trades"] if pick_test else None})
        print(f"fold {k}: pick {pick['config']} val {pick['net']} test {pick_test['net'] if pick_test else None} "
              f"({time_mod.time()-t0:.0f}s)")
    with (res / "fold_metrics.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fm[0].keys()))
        w.writeheader()
        w.writerows(fm)
    with (res / "fold_picks.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fold_picks[0].keys()))
        w.writeheader()
        w.writerows(fold_picks)
    # per-config trades dump
    for cid, trs in all_trades.items():
        safe = cid.replace("/", "_")
        with (res / f"trades_{safe}.csv").open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(trs[0].keys()) if trs else ["none"])
            w.writeheader()
            w.writerows(trs)
    print("done", round(time_mod.time() - t0, 1), "s; rows:", len(fm))


if __name__ == "__main__":
    main()

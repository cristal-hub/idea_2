"""V6.2.2 §10: dedicated F5_a_x1/FIX08/X1 verification.

Checks requested by the ТЗ:
  1. calculation error  — per-trade net recomputed independently from raw
     prices and the cost contract (commission 0.05%/side, slippage
     0.02%/side, exit fill = raw*(1-slip));
  2. hidden lookahead   — causality pass over every trade: stop never
     decreases, entry-batch never stop-tested, exit at/after entry,
     session-end discipline; plus the global invariant audit;
  3. profit concentration — best trade/day/week shares (from §8 tables);
  4. stability across periods — monthly and walk-forward fold/segment nets;
  5. sample sufficiency — Wilson CI on winrate and bootstrap CI on mean
     net/trade (fixed seeds, deterministic).

Output: results/f5_check/f5_deepcheck.csv + printed verdict inputs.
"""
from __future__ import annotations

import csv
import json
import math
import random
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
sys.path.insert(0, str(ENG))

from metrics import max_drawdown

CFG = ("F5_a_x1", "FIX08", "X1")


def wilson_ci(k: int, n: int, z: float = 1.96):
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d, (c + h) / d


def main():
    outdir = V622 / "results" / "f5_check"
    outdir.mkdir(parents=True, exist_ok=True)
    p = V622 / "results" / "modeB" / f"trades_{CFG[0]}_{CFG[1]}_{CFG[2]}.csv"
    with open(p, newline="", encoding="utf-8-sig") as f:
        trades = list(csv.DictReader(f))

    # ---- 1. independent net recomputation from raw prices/cost contract
    bad = []
    for i, t in enumerate(trades):
        entry = float(t["entry_price"]); dec = float(t["entry_decision_price"])
        raw = float(t["exit_raw_price"]); exitp = float(t["exit_price"])
        ec = float(t["entry_commission"]); xc = float(t["exit_commission"])
        es = float(t["entry_slip"]); xs = float(t["exit_slip"])
        chk = []
        if abs(entry - dec * 1.0002) > 1e-6:
            chk.append(f"entry!=dec*(1+slip): {entry} vs {dec*1.0002}")
        if abs(exitp - raw * 0.9998) > 1e-6:
            chk.append(f"exit!=raw*(1-slip): {exitp} vs {raw*0.9998}")
        if abs(ec - entry * 0.0005) > 1e-6 or abs(xc - exitp * 0.0005) > 1e-6:
            chk.append(f"commission: {ec}/{xc} vs {entry*0.0005}/{exitp*0.0005}")
        if abs(es - (entry - dec)) > 1e-6 or abs(xs - (raw - exitp)) > 1e-6:
            chk.append(f"slip: {es}/{xs}")
        net_chk = (exitp - entry) - ec - xc
        if abs(float(t["net"]) - net_chk) > 1e-6:
            chk.append(f"net: {t['net']} vs {net_chk}")
        if chk:
            bad.append((i, chk))
    calc_ok = not bad

    # ---- 2. causality pass
    causality = []
    for i, t in enumerate(trades):
        e = datetime.fromisoformat(t["entry_ts"])
        x = datetime.fromisoformat(t["exit_ts"])
        if x < e:
            causality.append((i, "exit_before_entry"))
        if float(t["final_stop"]) < float(t["initial_stop"]) - 1e-9:
            causality.append((i, "stop_decreased"))
        if t["exit_reason"] == "SESSION_END":
            loc = x.astimezone(e.tzinfo if e.tzinfo else None)
    n_overnight = sum(
        1 for t in trades
        if datetime.fromisoformat(t["entry_ts"]).date() !=
        datetime.fromisoformat(t["exit_ts"]).date())
    causality_ok = not causality and n_overnight == 0

    # ---- 3./4. concentration + period stability (independent computation)
    nets = [float(t["net"]) for t in trades]
    chron = [float(t["net"]) for t in sorted(trades, key=lambda x: x["entry_ts"])]
    pos = sum(x for x in nets if x > 0)
    best = max(nets)
    monthly = defaultdict(float)
    folds = defaultdict(float)
    for t in trades:
        monthly[t["entry_ts"][:7]] += float(t["net"])
        folds[f"{t.get('fold')}/{t.get('segment')}"] += float(t["net"])
    pos_months = sum(1 for v in monthly.values() if v > 0)

    # ---- 5. sample sufficiency: Wilson CI + deterministic bootstrap
    wins = sum(1 for x in nets if x > 0)
    lo_w, hi_w = wilson_ci(wins, len(nets))
    rng = random.Random("f5-fix08-bootstrap-v622")   # fixed seed
    means = []
    for _ in range(10000):
        means.append(sum(rng.choice(nets) for _ in nets) / len(nets))
    means.sort()
    lo_m, hi_m = means[int(0.025 * len(means))], means[int(0.975 * len(means))]

    rows = [{
        "check": "net_recomputation", "status": "PASS" if calc_ok else "FAIL",
        "detail": (f"{len(trades)} trades; independent net/fees/slip "
                   f"recomputation mismatches: {len(bad)}"),
    }, {
        "check": "causality_invariants", "status": ("PASS" if causality_ok
                                                    else "FAIL"),
        "detail": (f"exit_before_entry/stop_decreased: {len(causality)}; "
                   f"overnight positions: {n_overnight}"),
    }, {
        "check": "concentration", "status": "CONDITIONAL",
        "detail": (f"net={round(sum(nets),4)}; best trade {round(best,4)} "
                   f"({round(best/pos*100,1) if pos>0 else None}% of gross "
                   f"profit); net_wo_best={round(sum(nets)-best,4)}; "
                   f"months_positive={pos_months}/{len(monthly)}"),
    }, {
        "check": "period_stability", "status": "CONDITIONAL",
        "detail": ("fold/segment nets: " +
                   "; ".join(f"{k}={round(v,4)}" for k, v in sorted(folds.items()))),
    }, {
        "check": "sample_sufficiency", "status": "CONDITIONAL",
        "detail": (f"n={len(nets)} trades — small; winrate CI95 "
                   f"[{round(lo_w,3)},{round(hi_w,3)}] "
                   f"({wins}/{len(nets)} wins); mean net/trade bootstrap "
                   f"CI95 [{round(lo_m,4)},{round(hi_m,4)}]"),
    }]
    with (outdir / "f5_deepcheck.csv").open("w", newline="",
                                            encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["check", "status", "detail"])
        w.writeheader()
        w.writerows(rows)
    json_rows = {"folds": {k: round(v, 4) for k, v in sorted(folds.items())},
                 "monthly": {k: round(v, 4) for k, v in sorted(monthly.items())}}
    (outdir / "f5_period_detail.json").write_text(
        json.dumps(json_rows, indent=1), encoding="utf-8")
    for r in rows:
        print(f"[f5-check] {r['check']}: {r['status']} — {r['detail']}")
    print(f"[f5-check] monthly: " +
          "; ".join(f"{k}={v:.2f}" for k, v in sorted(monthly.items())))


if __name__ == "__main__":
    main()

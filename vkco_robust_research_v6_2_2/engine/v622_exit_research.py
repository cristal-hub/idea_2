"""V6.2.2 §7: exit research on the FIXED engine.

Exits are compared on the SAME entry set per family: the exit-independent
frozen signal stream (results/signals) is replayed per (stop policy, exit
variant) exactly as stages_core.stage_mode_a does.  No entry/exit
co-optimization: entries never depend on the exit under test.

Per trade: MFE, MAE, realized profit (gross/net), captured share of MFE,
giveback, exit reason.  Plus impulse retention: how well each exit variant
keeps the moves whose MFE reached 3% / 4%.

Outputs:
  results/exit_research/exit_research.csv       per-trade rows
  results/exit_research/exit_research_summary.csv
  results/exit_research/impulse_retention.csv
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ENG = Path(__file__).resolve().parent
V622 = ENG.parent
sys.path.insert(0, str(ENG))

RESULTS = V622 / "results"
FAMS = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOPS = ("BST", "BST_ATR", "FIX08")
VARIANTS = ("X0", "C1", "C2", "A1", "A2", "A3", "S1", "X1")


def _read(p: Path):
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main():
    outdir = RESULTS / "exit_research"
    outdir.mkdir(parents=True, exist_ok=True)
    trade_rows = []
    summary = []
    impulse = []
    for fam in FAMS:
        for pol in STOPS:
            for v in VARIANTS:
                trades = _read(RESULTS / "modeA" /
                               f"trades_{fam}_{pol}_{v}.csv")
                if not trades:
                    continue
                nets, caps, gbacks = [], [], []
                n_imp3 = n_imp4 = net_imp3 = net_imp4 = 0
                cap3 = cap4 = 0.0
                for t in trades:
                    mfe = float(t["mfe_pct"])
                    gross = float(t["gross"])
                    entry = float(t["entry_price"])
                    realized_pct = gross / entry * 100.0
                    giveback = mfe - realized_pct
                    cap = (realized_pct / mfe) if mfe > 0 else None
                    trade_rows.append({
                        "family": fam, "stop": pol, "variant": v,
                        "signal_ts": t.get("signal_ts"),
                        "entry_ts": t["entry_ts"],
                        "entry_price": entry,
                        "exit_ts": t["exit_ts"],
                        "exit_price": t["exit_price"],
                        "exit_reason": t["exit_reason"],
                        "initial_stop": t["initial_stop"],
                        "final_stop": t["final_stop"],
                        "mfe_pct": mfe, "mae_pct": float(t["mae_pct"]),
                        "gross": gross, "net": float(t["net"]),
                        "realized_pct": round(realized_pct, 4),
                        "capture_frac": (round(cap, 4) if cap is not None
                                         else None),
                        "giveback_pct": round(giveback, 4),
                    })
                    nets.append(float(t["net"]))
                    if cap is not None:
                        caps.append(cap)
                        gbacks.append(giveback)
                    if mfe >= 3.0:
                        n_imp3 += 1
                        net_imp3 += float(t["net"])
                        if cap is not None:
                            cap3 += cap
                    if mfe >= 4.0:
                        n_imp4 += 1
                        net_imp4 += float(t["net"])
                        if cap is not None:
                            cap4 += cap
                gw = sum(x for x in nets if x > 0)
                gl = -sum(x for x in nets if x <= 0)
                summary.append({
                    "family": fam, "stop": pol, "variant": v,
                    "trades": len(nets),
                    "net": round(sum(nets), 4),
                    "pf": (round(gw / gl, 4) if gl > 0 else None),
                    "winrate": round(sum(1 for x in nets if x > 0) / len(nets), 4),
                    "avg_capture_frac": (round(sum(caps) / len(caps), 4)
                                         if caps else None),
                    "avg_giveback_pct": (round(sum(gbacks) / len(gbacks), 4)
                                         if gbacks else None),
                })
                impulse.append({
                    "family": fam, "stop": pol, "variant": v,
                    "n_mfe_ge3": n_imp3,
                    "net_on_mfe_ge3": round(net_imp3, 4),
                    "avg_capture_on_mfe_ge3": (round(cap3 / n_imp3, 4)
                                               if n_imp3 else None),
                    "n_mfe_ge4": n_imp4,
                    "net_on_mfe_ge4": round(net_imp4, 4),
                    "avg_capture_on_mfe_ge4": (round(cap4 / n_imp4, 4)
                                               if n_imp4 else None),
                })
    cols = list(trade_rows[0].keys()) if trade_rows else []
    with (outdir / "exit_research.csv").open("w", newline="",
                                             encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(trade_rows)
    with (outdir / "exit_research_summary.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)
    with (outdir / "impulse_retention.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(impulse[0].keys()))
        w.writeheader()
        w.writerows(impulse)
    print(f"[exit-research] trades={len(trade_rows)} configs={len(summary)}")


if __name__ == "__main__":
    main()

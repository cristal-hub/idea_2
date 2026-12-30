"""BASELINE RESTORE — Stage 1 (ТЗ §3): fresh short-period reproduction with
the ORIGINAL V6.2.2 engine, byte-identical copy, in vkco_baseline_restore.

Runs:
  A) the three PRIORITY configs exactly as v622_priority_modeb.main() does
     (81 protocol days, Mode B, costs commission 0.05%/side + slippage
     0.02%/side, one position, session end close) -> results/modeB/
  B) the SAME entries with the ORIGINAL full accompaniment X0
     (ТЗ §3: "восстановить исходные стратегии с полноценным
     сопровождением X0; не путать с X1") -> results/modeB_x0/

No parameters are tuned; the engine code is untouched (byte-identical copy).
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
sys.path.insert(0, str(RESTORE / "engine"))

import v622_priority_modeb  # noqa: E402  (original module, writes results/modeB)
from data_io import full_session_days  # noqa: E402
from studies import run_mode_b_parallel  # noqa: E402
from metrics import metrics_from_trades  # noqa: E402

PRIORITY = v622_priority_modeb.PRIORITY
X0_SETS = [("F4_n60_x1", "BST", "X0"),
           ("F4_n60_x1", "BST_ATR", "X0"),
           ("F5_a_x1", "FIX08", "X0")]


def write_modeb_output(tasks_res, sets, outdir: Path):
    """Same output format as v622_priority_modeb.main() (V6.2.1 format)."""
    seg = None
    from data_io import all_days_seg
    seg = all_days_seg()
    outdir.mkdir(parents=True, exist_ok=True)
    summary = []
    for fam, pol, v in sets:
        trades = []
        for item in tasks_res:
            t = item["task"]
            if (t[0], t[1], t[2]) == (fam, pol, v):
                trades = item["trades"]
                break
        for t in trades:
            t["family"] = fam
            t["stop_policy"] = pol
            t["variant"] = v
            t["fold"], t["segment"] = seg.get(t["entry_ts"][:10], (None, None))
            t["mode"] = "B_sequential"
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        with (outdir / f"trades_{fam}_{pol}_{v}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
        m = metrics_from_trades(trades)
        summary.append({"family": fam, "stop_policy": pol, "variant": v,
                        **{k: m.get(k) for k in
                           ("trades", "net_pnl", "pf_str", "max_dd",
                            "winrate", "expectancy", "max_losing_streak",
                            "avg_hold_min", "total_commission",
                            "total_slippage")}})
        print(f"[stage1] {fam}/{pol}/{v}: trades={m['trades']} "
              f"net={m['net_pnl']} pf={m['pf_str']} dd={m['max_dd']}", flush=True)
    with (outdir / "summary_modeB.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader()
        w.writerows(summary)


def main() -> int:
    days = full_session_days()
    assert len(days) == 81, f"expected 81 session days, got {len(days)}"
    print(f"[stage1] protocol days: {len(days)} ({days[0]}..{days[-1]})", flush=True)

    # --- A) exact reproduction of the priority run (X1) ---
    print("[stage1] A) priority Mode B (X1) fresh run...", flush=True)
    v622_priority_modeb.main()

    # --- B) original full accompaniment X0 on the same entries ---
    print("[stage1] B) X0 full accompaniment Mode B...", flush=True)
    tasks = [(fam, pol, v, {}, 1.0, day) for (fam, pol, v) in X0_SETS
             for day in days]
    res = run_mode_b_parallel(tasks, workers=2)
    write_modeb_output(res, X0_SETS, RESTORE / "results" / "modeB_x0")

    print("[stage1] DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

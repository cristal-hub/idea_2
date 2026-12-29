"""V7.0.3 §3: chronology policy comparison — stable sort vs exclusion.

The sandbox copies of 30 V6.2-era days contain timestamp-order violations
(large prints interleaved out of file order).  Three views are produced:

  1. STABLE-SORT policy (current default): all days kept; the engine's
     documented load-time stable sort orders rows by timestamp (file order
     preserved WITHIN equal timestamps; the true intraday order of
     same-timestamp ticks is NOT invented);
  2. EXCLUDE policy: days with violations dropped from the run;
  3. AMBIGUOUS-GROUP statistics: per-day groups sharing one timestamp with
     >1 distinct price (the irreducible ambiguity no policy can remove).

The comparison runs the priority configs (+F5) on both day sets and reports
per-config metrics and per-violating-day contributions.  Original CSVs are
never modified; nothing invents a "true" market order.

Usage (from the repository root):
  python vkco_research_v7\\chronology_compare.py --tag fix_703
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

V7 = Path(__file__).resolve().parent
sys.path.insert(0, str(V7))

from v7.paths import find_repo_root                      # noqa: E402
from v7.engine_adapter import (init_engine, run_stage,   # noqa: E402
                               load_stage_trades)
from v7.analytics import summarize                       # noqa: E402


def log(msg):
    print(msg, flush=True)
from v7 import intraday as intra                         # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="diag_v703")
    args = ap.parse_args()
    cfg = json.loads((V7 / "config.json").read_text(encoding="utf-8"))
    repo = find_repo_root()
    out = V7.parent / "reports" / "vkco_research_v7" / args.tag
    out.mkdir(parents=True, exist_ok=True)

    qa_path = V7.parent / "reports" / "vkco_research_v7" / \
        "data_quality_report.json"
    if not qa_path.exists():
        raise RuntimeError("data_quality_report.json not found — run "
                           "run_research_v7.py check first")
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    per_day = qa["per_day"]
    eng = init_engine(Path(repo))
    days = eng.data_io.full_session_days()
    violating = sorted(d for d in days
                       if per_day.get(d, {}).get("chronology_violations", 0) > 0)
    clean = [d for d in days if d not in violating]
    print(f"[chrono] days={len(days)} violating={len(violating)} "
          f"clean={len(clean)}")

    # ambiguous-group statistics (irreducible same-timestamp ambiguity)
    amb_rows = []
    for d in days:
        v = per_day.get(d)
        if v and v.get("ambiguous_ts_groups_diff_prices"):
            amb_rows.append({
                "day": d, "batches": v.get("batches") or "",
                "ambiguous_groups_diff_prices":
                    v["ambiguous_ts_groups_diff_prices"],
                "duplicate_ts_rows": v.get("duplicate_ts_rows"),
                "note": ("order inside these groups is NOT determined by "
                         "the data; the engine keeps FILE order (no "
                         "invented market order)")})
    intra.write_csv(out / "ambiguous_timestamp_groups.csv", amb_rows)

    # run both policies
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    run_ids = cfg["priority"] + ["F5_FIX08"]

    def tasks_for(day_subset, stage):
        t = []
        for cid in run_ids:
            c = cfg["configs"][cid]
            for d in day_subset:
                t.append({"key": (stage, cid, d), "cfg_id": cid,
                          "family_id": c["family"], "stop": c["stop"],
                          "variant": c["variant"], "day": d,
                          "warmup": warmups[d], "cost_mult": 1.0,
                          "entry_window": None})
        return t

    run_stage(repo, "chrono_A", tasks_for(days, "chrono_A"), out,
              workers=cfg.get("workers", 2), log=log, cfg=cfg)
    run_stage(repo, "chrono_B", tasks_for(clean, "chrono_B"), out,
              workers=cfg.get("workers", 2), log=log, cfg=cfg)

    rows, day_rows = [], []
    for cid in run_ids:
        ta = load_stage_trades(out, "chrono_A", cid)
        tb = load_stage_trades(out, "chrono_B", cid)
        sa, sb = summarize(ta), summarize(tb)
        rows.append({
            "config": cid,
            "policy_A_days": len(days), "policy_A_trades": sa.get("trades", 0),
            "policy_A_net": sa.get("net_pnl"), "policy_A_pf": sa.get("pf"),
            "policy_A_max_dd": sa.get("max_dd"),
            "policy_B_days": len(clean), "policy_B_trades": sb.get("trades", 0),
            "policy_B_net": sb.get("net_pnl"), "policy_B_pf": sb.get("pf"),
            "policy_B_max_dd": sb.get("max_dd"),
            "net_delta_A_minus_B": (round(sa.get("net_pnl", 0)
                                          - sb.get("net_pnl", 0), 4)),
        })
        # per-violating-day contribution (policy A)
        by_day = {}
        for t in ta:
            by_day[t["day"]] = by_day.get(t["day"], [0, 0.0])
            by_day[t["day"]][0] += 1
            by_day[t["day"]][1] += t["net_pnl"]
        for d in violating:
            n, net = by_day.get(d, [0, 0.0])
            day_rows.append({"config": cid, "day": d,
                             "chronology_violations":
                                 per_day[d]["chronology_violations"],
                             "trades": n, "net_pnl": round(net, 4)})
    intra.write_csv(out / "chronology_comparison.csv", rows)
    intra.write_csv(out / "chronology_violating_days_contribution.csv",
                    day_rows)
    verdict = {
        "policy_A": "stable sort (current default, documented)",
        "policy_B": "exclude days with violations",
        "violating_days": violating,
        "ambiguous_note": ("same-timestamp groups with >1 distinct price "
                           "are irreducible: neither policy can restore "
                           "the true market order; file order is kept"),
        "interpretation": ("net_delta_A_minus_B shows how much the result "
                           "depends on keeping vs excluding the violating "
                           "days; large deltas mean the conclusions are "
                           "sensitive to the data-quality policy"),
    }
    (out / "chronology_comparison_summary.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[chrono] done — see chronology_comparison.csv")


if __name__ == "__main__":
    main()

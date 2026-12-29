"""VKCO Research V7 — two-year F4/F5 study runner (ТЗ §13).

Runs on the USER'S machine against the local two-year dataset
(C:\\Users\\Cristal\\Desktop\\idea_2-git).  GLM has no access to that data;
on the GLM sandbox the same code is validated on the available 81-day
period and those results are clearly labelled as sandbox validation.

Modes:
  check  — data quality report + F5 FIX08 precision reconciliation (§5, §11)
  repro  — reproduce V6.2.2 results on the 81-day period (§6 acceptance)
  full   — two-year pipeline: day selection, F4 BST/BST_ATR runs, sessions,
           intraday, holdout, cost stress, robustness, reports (§6-§12)
  all    — check -> repro -> full

One PowerShell command (home):
  cd C:\\Users\\Cristal\\Desktop\\idea_2-git; python vkco_research_v7\\run_research_v7.py all

Quick mode first:
  python vkco_research_v7\\run_research_v7.py check

Resume: every long stage writes per-day JSONL chunks; rerun the same
command to continue after an interruption (done days are skipped).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

V7_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(V7_DIR))

from v7.paths import find_repo_root                      # noqa: E402
from v7 import data_quality as dq                        # noqa: E402
from v7 import daylist                                   # noqa: E402
from v7.engine_adapter import (init_engine, run_stage,   # noqa: E402
                               load_stage_trades)
from v7 import f5_audit, repro as repro_mod              # noqa: E402
from v7.npz_cache import verify_and_rebuild              # noqa: E402
from v7 import intraday as intra                         # noqa: E402
from v7 import holdout as hold                           # noqa: E402
from v7 import robustness as rob                         # noqa: E402
from v7.analytics import summarize                       # noqa: E402


def load_config() -> dict:
    return json.loads((V7_DIR / "config.json").read_text(encoding="utf-8"))


def out_dir_for(tag: str) -> Path:
    d = V7_DIR.parent / "reports" / "vkco_research_v7"
    if tag:
        d = d / tag
    d.mkdir(parents=True, exist_ok=True)
    return d


def log(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ check
def stage_check(cfg: dict, repo_root: Path, out: Path, refresh_qa=False):
    log("=== [check] data quality + F5 reconciliation ===")
    qa = dq.build_report(repo_root, cfg, out / "data_quality_report.json",
                         refresh=refresh_qa, log=log)
    eng = init_engine(repo_root)
    days = eng.data_io.full_session_days()
    # V7.0.1: verify the derived NPZ cache against the CSVs BEFORE any
    # day-run (stale/truncated cache silently produced 0 trades)
    verify_and_rebuild(repo_root, eng, days, qa["per_day"], log=log)
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    summary = f5_audit.run_f5_check(repo_root, cfg, days, warmups, out, log)
    log(f"=== [check] done: F5 {summary['net_pass']}/{summary['trades']} "
        f"PASS; verdict: {summary['verdict_engine']}")
    return summary


# ------------------------------------------------------------------ repro
def stage_repro(cfg: dict, repo_root: Path, out: Path):
    log("=== [repro] V6.2.2 period reproduction ===")
    s = repro_mod.run_repro(repo_root, cfg, out, log)
    log(f"=== [repro] all_identical={s['all_identical']} ===")
    return s


# ------------------------------------------------------------------- full
def _cfg_tasks(cfg, cfg_id, days, warmups, stage, cost_mult=1.0,
               entry_window=None):
    c = cfg["configs"][cfg_id]
    return [{"key": (stage, cfg_id, d), "cfg_id": cfg_id,
             "family_id": c["family"], "stop": c["stop"],
             "variant": c["variant"], "day": d, "warmup": warmups[d],
             "cost_mult": cost_mult, "entry_window": entry_window}
            for d in days]


def stage_full(cfg: dict, repo_root: Path, out: Path, refresh_qa=False):
    log("=== [full] pipeline ===")
    t0 = time.time()
    qa = dq.build_report(repo_root, cfg, out / "data_quality_report.json",
                         refresh=refresh_qa, log=log)
    eng0 = init_engine(repo_root)
    verify_and_rebuild(repo_root, eng0, list(qa["per_day"].keys()),
                       qa["per_day"], log=log)
    days, excluded = daylist.select_days(repo_root, cfg, qa["per_day"])
    log(f"[full] selected {len(days)} trading days, {len(excluded)} "
        f"excluded (excluded_days.json)")
    (out / "excluded_days.json").write_text(
        json.dumps(excluded, ensure_ascii=False, indent=1), encoding="utf-8")
    if not days:
        log("[full] NO usable days — check data root/period; aborting")
        return None
    warmups = daylist.warmup_lists(days, cfg, repo_root)
    train_end = cfg["split"]["train_end"]
    hold_start = cfg["split"]["holdout_start"]
    train_days = [d for d in days if d <= train_end]
    hold_days = [d for d in days if d >= hold_start]
    log(f"[full] chronological split (fixed a priori in config.json): "
        f"train={len(train_days)} days (<= {train_end}), "
        f"holdout={len(hold_days)} days (>= {hold_start})")

    run_ids = cfg["priority"] + ["F5_FIX08"]
    base_tasks = [t for cfg_id in run_ids
                  for t in _cfg_tasks(cfg, cfg_id, days, warmups, "full")]
    run_stage(repo_root, "full", base_tasks, out,
              workers=cfg.get("workers", 2),
              progress_every=cfg.get("progress_every", 10), log=log,
              cfg=cfg)

    # ---------------- session windows: true reruns for B/C/D per config
    windows = {k: w for k, w in cfg["sessions"].items() if w is not None}
    for label, window in sorted(windows.items()):
        tasks = [t for cfg_id in cfg["priority"]
                 for t in _cfg_tasks(cfg, cfg_id, days, warmups,
                                     f"sess_{label}", 1.0, window)]
        run_stage(repo_root, f"sess_{label}", tasks, out,
                  workers=cfg.get("workers", 2),
                  progress_every=cfg.get("progress_every", 10), log=log,
                  cfg=cfg)

    # ---------------- session comparison (both methods, per config)
    sess_rows = []
    for cfg_id in cfg["priority"]:
        base_trades = load_stage_trades(out, "full", cfg_id)
        runs = {"A": {"window": None, "rerun": base_trades,
                      "base": base_trades}}
        for label, window in sorted(windows.items()):
            runs[label] = {"window": window,
                           "rerun": load_stage_trades(out, f"sess_{label}",
                                                      cfg_id),
                           "base": base_trades}
        for r in hold.session_table(runs, cfg["impulse_threshold_rub"]):
            sess_rows.append({"config": cfg_id, **r})
    intra.write_csv(out / "f4_session_comparison.csv", sess_rows)

    # ---------------- intraday (descriptive, full period)
    intra_rows, monthly_pivot = [], []
    for cfg_id in cfg["priority"]:
        trades = load_stage_trades(out, "full", cfg_id)
        for r in intra.intraday_table(trades, qa):
            intra_rows.append({"config": cfg_id, **r})
        for r in intra.monthly_stability(trades):
            monthly_pivot.append({"config": cfg_id, **r})
    intra.write_csv(out / "f4_intraday_15m.csv", intra_rows)
    intra.write_csv(out / "f4_intraday_monthly_stability.csv", monthly_pivot)

    # ---------------- holdout: frozen selection on TRAIN, verify on holdout
    holdout_rows = []
    chosen_by_cfg = {}
    # V7.0.3 (ТЗ §2): an empty/degenerate TRAIN must NEVER be reported as a
    # holdout validation.  Explicit INSUFFICIENT_TRAIN_DATA status instead.
    train_trades_present = any(
        any(t["day"] <= train_end
            for t in load_stage_trades(out, "full", cid))
        for cid in cfg["priority"])
    if len(train_days) == 0 or not train_trades_present:
        reason = ("no trading days before train_end="
                  f"{train_end} in the selected dataset"
                  if len(train_days) == 0 else
                  "priority configs produced no trades on the TRAIN part")
        log(f"[holdout] STATUS: INSUFFICIENT_TRAIN_DATA — {reason}; "
            "holdout validation NOT performed (window selection impossible)")
        holdout_rows.append({
            "status": "INSUFFICIENT_TRAIN_DATA",
            "reason": reason,
            "train_days": len(train_days),
            "holdout_days": len(hold_days),
            "train_end": train_end, "holdout_start": hold_start,
            "note": ("holdout validation is NOT a full check under this "
                     "status; the split boundary itself is unchanged "
                     "(fixed a priori in config.json)")})
    else:
        for cfg_id in cfg["priority"]:
            base_all = load_stage_trades(out, "full", cfg_id)
            train_base = [t for t in base_all if t["day"] <= train_end]
            train_runs = {"A": {"window": None, "rerun": train_base,
                                "base": train_base}}
            for label, window in sorted(windows.items()):
                train_rer = [t for t in
                             load_stage_trades(out, f"sess_{label}", cfg_id)
                             if t["day"] <= train_end]
                train_runs[label] = {"window": window, "rerun": train_rer,
                                     "base": train_base}
            sel = hold.choose_window_on_train(train_runs, cfg)
            chosen_label = sel[0] if sel else None
            chosen_window = sel[1] if sel else None
            chosen_by_cfg[cfg_id] = (chosen_label, chosen_window)
            log(f"[holdout] {cfg_id}: window selected on TRAIN by the "
                f"frozen rule -> {chosen_label or 'N/A'} "
                f"{chosen_window or ''}")
            base_hold = [t for t in base_all if t["day"] >= hold_start]
            runs = {"A": {"window": None, "rerun": base_hold,
                          "base": base_hold}}
            for label, window in sorted(windows.items()):
                rer = [t for t in
                       load_stage_trades(out, f"sess_{label}", cfg_id)
                       if t["day"] >= hold_start]
                runs[label] = {"window": window, "rerun": rer,
                               "base": base_hold}
            for r in hold.holdout_table(runs, chosen_window,
                                        chosen_label or ""):
                holdout_rows.append({"config": cfg_id, **r})
    intra.write_csv(out / "f4_holdout.csv", holdout_rows)

    # ---------------- cost stress (exact reruns at 1.5x/2.0x; 1.0x = base)
    cost_rows = []
    for cfg_id in cfg["priority"]:
        base_trades = load_stage_trades(out, "full", cfg_id)
        runs_by_mult = {1.0: base_trades}
        for mult in cfg["costs"]["stress_multipliers"]:
            if mult == 1.0:
                continue
            stage = f"cost_x{mult:g}"
            tasks = _cfg_tasks(cfg, cfg_id, days, warmups, stage, mult, None)
            run_stage(repo_root, stage, tasks, out,
                      workers=cfg.get("workers", 2),
                      progress_every=cfg.get("progress_every", 10), log=log)
            runs_by_mult[mult] = load_stage_trades(out, stage, cfg_id)
        for r in rob.cost_stress_table(base_trades, runs_by_mult, cfg_id,
                                       cfg["costs"]["commission_per_side"],
                                       cfg["costs"]["slippage_per_side"]):
            cost_rows.append(r)
    intra.write_csv(out / "f4_cost_stress.csv", cost_rows)

    # ---------------- robustness (§10)
    rob_rows = []
    for cfg_id in cfg["priority"]:
        rob_rows += rob.robustness_table(load_stage_trades(out, "full",
                                                           cfg_id), cfg_id)
    intra.write_csv(out / "f4_robustness.csv", rob_rows)

    # ---------------- daily / monthly / summary / journals
    daily_rows, monthly_rows, summary_rows, f4_journal = [], [], [], []
    for cfg_id in run_ids:
        trades = load_stage_trades(out, "full", cfg_id)
        per_day = defaultdict(lambda: [0, 0.0])
        per_month = defaultdict(lambda: [0, 0.0])
        for t in trades:
            per_day[t["day"]][0] += 1
            per_day[t["day"]][1] += t["net_pnl"]
            per_month[t["entry_ts"][:7]][0] += 1
            per_month[t["entry_ts"][:7]][1] += t["net_pnl"]
        for d, (n, net) in sorted(per_day.items()):
            daily_rows.append({"config": cfg_id, "day": d, "trades": n,
                               "net_pnl": round(net, 4)})
        for m, (n, net) in sorted(per_month.items()):
            monthly_rows.append({"config": cfg_id, "month": m, "trades": n,
                                 "net_pnl": round(net, 4)})
        s = summarize(trades)
        summary_rows.append({"config": cfg_id,
                             **{k: v for k, v in s.items() if k != "monthly"},
                             "monthly_positive": sum(
                                 1 for v in s.get("monthly", {}).values()
                                 if v > 0),
                             "monthly_total": len(s.get("monthly", {}))})
        if cfg_id.startswith("F4"):
            f4_journal += trades
        else:
            intra.write_csv(out / "f5_trades_full_precision.csv", trades)
    intra.write_csv(out / "f4_daily.csv", daily_rows)
    intra.write_csv(out / "f4_monthly.csv", monthly_rows)
    intra.write_csv(out / "f4_strategy_summary.csv", summary_rows)
    intra.write_csv(out / "f4_trades.csv", f4_journal)

    # ---------------- README_RESULTS.md + zip
    from v7.reporting import write_readme_results, build_zip
    write_readme_results(cfg, out, qa, len(days), excluded,
                         time.time() - t0, chosen_by_cfg)
    build_zip(cfg, out, V7_DIR)
    log(f"=== [full] pipeline complete in {time.time()-t0:.0f}s ===")
    return {"days": len(days)}


def main():
    ap = argparse.ArgumentParser(description="VKCO Research V7")
    ap.add_argument("mode", choices=["check", "repro", "full", "all"])
    ap.add_argument("--tag", default=None,
                    help="results subdirectory tag (default: none)")
    ap.add_argument("--data-root", default=None,
                    help="explicit data root (or env VKCO_REPO_ROOT)")
    ap.add_argument("--refresh-qa", action="store_true",
                    help="rebuild the data quality scan")
    ap.add_argument("--limit-days", type=int, default=None,
                    help="smoke mode: cap the number of trading days")
    args = ap.parse_args()
    cfg = load_config()
    repo_root = find_repo_root(args.data_root)
    out = out_dir_for(args.tag)
    log(f"[v7] repo/data root: {repo_root}")
    log(f"[v7] results dir:   {out}")
    if args.mode in ("check", "all"):
        stage_check(cfg, repo_root, out, refresh_qa=args.refresh_qa)
    if args.mode in ("repro", "all"):
        stage_repro(cfg, repo_root, out)
    if args.mode in ("full", "all"):
        if args.limit_days:
            eng = init_engine(repo_root)
            qa = dq.build_report(repo_root, cfg,
                                 out / "data_quality_report.json")
            days, _ = daylist.select_days(repo_root, cfg, qa["per_day"])
            if days:
                cfg = json.loads(json.dumps(cfg))
                cfg["period"]["end"] = days[min(args.limit_days,
                                                len(days)) - 1]
                log(f"[v7] SMOKE: period end -> {cfg['period']['end']} "
                    f"(<= {min(args.limit_days, len(days))} days)")
        stage_full(cfg, repo_root, out, refresh_qa=args.refresh_qa)
    log("[v7] DONE")


if __name__ == "__main__":
    main()

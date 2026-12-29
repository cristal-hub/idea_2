"""V7.1 two-year research driver (NORMALIZED + STRICT + cost stress)."""
import sys, json, time
from pathlib import Path
from collections import defaultdict

REPO = Path(__file__).resolve().parents[0]
sys.path.insert(0, str(REPO / "vkco_research_v7"))
sys.path.insert(0, str(REPO / "vkco_robust_research_v6_2_2" / "engine"))

from v7.engine_adapter import init_engine, run_stage, load_stage_trades
from v7.analytics import summarize
from v7 import intraday as intra

OUT = REPO / "vkco_research_v7_1" / "reports"
OUT.mkdir(parents=True, exist_ok=True)


def log(m):
    print(m, flush=True)


def main():
    eng = init_engine(REPO)
    inv = json.loads((REPO / "vkco_research_v7_1" / "reports" /
                      "dataset_summary.json").read_text(encoding="utf-8"))
    manifest_days = {}
    import csv as _csv
    with open(REPO / "vkco_research_v7_1" / "reports" / "dataset_manifest.csv", encoding="utf-8-sig") as f:
        for r in _csv.DictReader(f):
            if r["kind"] == "tick":
                manifest_days[r["day"]] = r
    # day classification (ТЗ §5: all valid dates, no silent exclusions)
    normalized_days = sorted(d for d, r in manifest_days.items()
                             if r["classification"] in ("VALID", "VALID_WITH_FLAGS")
                             and r["partial"] != "True" and int(r["exchange_rows"] or 0) > 0)
    strict_days = sorted(d for d in normalized_days
                         if int(manifest_days[d].get("chronology_violations") or 0) == 0)
    log(f"[v71] NORMALIZED days={len(normalized_days)} STRICT days={len(strict_days)}")
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in normalized_days}

    run_ids = ["F4_BST", "F4_BST_ATR", "F5_FIX08"]

    def tasks_for(days, stage, cost_mult=1.0):
        t = []
        for cid in run_ids:
            c = CFGS[cid]
            for d in days:
                t.append({"key": (stage, cid, d), "cfg_id": cid,
                          "family_id": c["family"], "stop": c["stop"],
                          "variant": c["variant"], "day": d,
                          "warmup": warmups[d], "cost_mult": cost_mult,
                          "entry_window": None})
        return t

    CFGS = cfg["configs"]
    t0 = time.time()
    # 1) NORMALIZED base run
    run_stage(REPO, "v71_base", tasks_for(normalized_days, "v71_base"), OUT,
              workers=2, progress_every=100, log=log, cfg=cfg)
    # 2) STRICT run
    run_stage(REPO, "v71_strict", tasks_for(strict_days, "v71_strict"), OUT,
              workers=2, progress_every=100, log=log, cfg=cfg)
    # 3) cost stress (1.5x / 2.0x) on NORMALIZED days
    for mult in (1.5, 2.0):
        run_stage(REPO, f"v71_cost_x{mult:g}",
                  tasks_for(normalized_days, f"v71_cost_x{mult:g}", mult), OUT,
                  workers=2, progress_every=100, log=log, cfg=cfg)
    # 4) daily F5/F4 signal stream counts (record mode)
    log(f"[v71] runs complete in {time.time()-t0:.0f}s; building reports")

    # daily signals via record pass
    sig_daily = {}
    for cid in run_ids:
        c = CFGS[cid]
        for d in normalized_days:
            dd = eng.data_io.get_day(d)
            sim = eng.sim.DaySim(dict(eng.sim.ENTRY_FAMILIES[c["family"]]),
                                 c["stop"], c["variant"], warmup_days=warmups[d])
            sig_daily[(cid, d)] = len(sim.record_signals(dd))
    log("[v71] signal recording done")

    # ---------------- daily_results.csv
    rows = []
    for cid in run_ids:
        trades = load_stage_trades(OUT, "v71_base", cid)
        by_day = defaultdict(list)
        for t in trades:
            by_day[t["day"]].append(t)
        for d in normalized_days:
            ts = by_day.get(d, [])
            s = summarize(ts)
            rows.append({"config": cid, "day": d,
                         "signals": sig_daily.get((cid, d), 0),
                         "entries": len(ts),
                         "trades": s.get("trades", 0),
                         "wins": sum(1 for t in ts if t["net_pnl"] > 0),
                         "losses": sum(1 for t in ts if t["net_pnl"] <= 0),
                         "gross_pnl": round(sum(t["gross_pnl"] for t in ts), 6),
                         "net_pnl": round(sum(t["net_pnl"] for t in ts), 6),
                         "commission": round(sum(t["commission"] for t in ts), 6),
                         "slippage": round(sum(t["slippage"] for t in ts), 6),
                         "pf": s.get("pf"),
                         "avg_win": s.get("avg_win"), "avg_loss": s.get("avg_loss"),
                         "exit_reasons": "; ".join(
                             f"{k}:{v}" for k, v in sorted(
                                 defaultdict(int, {t["exit_reason"]: 1 for t in ts}).items()))})
    intra.write_csv(OUT / "daily_results.csv", rows)

    # ---------------- trades.csv
    trades_all = []
    for cid in run_ids:
        for t in load_stage_trades(OUT, "v71_base", cid):
            t2 = dict(t); t2["config"] = cid
            trades_all.append(t2)
    intra.write_csv(OUT / "trades.csv", trades_all)

    # ---------------- equity / drawdown
    eq_rows, dd_rows = [], []
    for cid in run_ids:
        ts = sorted([t for t in trades_all if t["config"] == cid],
                    key=lambda t: t["entry_ts"])
        eq, peak, maxdd = 0.0, 0.0, 0.0
        peak_ts = None
        for t in ts:
            eq += t["net_pnl"]
            if eq > peak:
                peak, peak_ts = eq, t["entry_ts"]
            dd = peak - eq
            maxdd = max(maxdd, dd)
            eq_rows.append({"config": cid, "entry_ts": t["entry_ts"],
                            "net_pnl": round(t["net_pnl"], 6),
                            "equity": round(eq, 6)})
            dd_rows.append({"config": cid, "entry_ts": t["entry_ts"],
                            "drawdown": round(dd, 6),
                            "max_drawdown_so_far": round(maxdd, 6)})
    intra.write_csv(OUT / "equity_curve.csv", eq_rows)
    intra.write_csv(OUT / "drawdown.csv", dd_rows)

    # ---------------- yearly / quarterly summary
    yr = defaultdict(lambda: defaultdict(list))
    q = defaultdict(lambda: defaultdict(list))
    for t in trades_all:
        yr[t["entry_ts"][:4]][t["config"]].append(t)
        q[t["entry_ts"][:4] + "-Q" + str((int(t["entry_ts"][5:7]) - 1)//3 + 1)][t["config"]].append(t)
    yr_rows, q_rows = [], []
    for period, table, rows_ in ((None, yr, yr_rows), (None, q, q_rows)):
        for per, per_cfgs in sorted(table.items()):
            for cid, ts in sorted(per_cfgs.items()):
                s = summarize(ts)
                rows_.append({"period": per, "config": cid,
                              "trades": s.get("trades", 0),
                              "net_pnl": s.get("net_pnl"),
                              "pf": s.get("pf"), "winrate": s.get("winrate"),
                              "max_dd": s.get("max_dd"),
                              "expectancy": s.get("expectancy")})
    intra.write_csv(OUT / "yearly_summary.csv", yr_rows)
    intra.write_csv(OUT / "quarterly_summary.csv", q_rows)

    # ---------------- split analysis (TRAIN / VALIDATION / HOLDOUT)
    split = cfg["split_v71"]
    sp_rows = []
    for name, lo, hi in (("TRAIN", None, split["train_end"]),
                         ("VALIDATION", split["validation_start"], split["holdout_start"]),
                         ("HOLDOUT", split["holdout_start"], None)):
        for cid in run_ids:
            ts = [t for t in trades_all if t["config"] == cid
                  and (lo is None or t["entry_ts"] >= lo)
                  and (hi is None or t["entry_ts"][:10] <= hi)]
            s = summarize(ts)
            sp_rows.append({"part": name, "config": cid,
                            "trades": s.get("trades", 0),
                            "net_pnl": s.get("net_pnl"), "pf": s.get("pf"),
                            "winrate": s.get("winrate"),
                            "max_dd": s.get("max_dd"),
                            "max_losing_streak": s.get("max_losing_streak"),
                            "sufficient_trades": (s.get("trades", 0) >= 30)})
    intra.write_csv(OUT / "train_validation_holdout.csv", sp_rows)

    # ---------------- cost stress
    cs_rows = []
    for cid in run_ids:
        base = load_stage_trades(OUT, "v71_base", cid)
        for mult in (1.0, 1.5, 2.0):
            if mult == 1.0:
                ts = base
            else:
                ts = load_stage_trades(OUT, f"v71_cost_x{mult:g}", cid)
            s = summarize(ts)
            cs_rows.append({"config": cid, "mult": mult,
                            "trades": s.get("trades", 0),
                            "net_pnl": s.get("net_pnl"), "pf": s.get("pf"),
                            "max_dd": s.get("max_dd"),
                            "commission_total": s.get("commission_total"),
                            "slippage_total": s.get("slippage_total")})
    intra.write_csv(OUT / "cost_stress.csv", cs_rows)

    # ---------------- chronology STRICT vs NORMALIZED (§6)
    ch_rows = []
    strict_set = set(strict_days)
    for cid in run_ids:
        tn = load_stage_trades(OUT, "v71_base", cid)
        ts_ = load_stage_trades(OUT, "v71_strict", cid)
        sn, ss = summarize(tn), summarize(ts_)
        ch_rows.append({"config": cid,
                        "policy": "NORMALIZED", "days": len(normalized_days),
                        "ticks_days_source": "stable sort",
                        "trades": sn.get("trades", 0),
                        "net_pnl": sn.get("net_pnl"), "pf": sn.get("pf"),
                        "max_dd": sn.get("max_dd")})
        ch_rows.append({"config": cid,
                        "policy": "STRICT", "days": len(strict_days),
                        "ticks_days_source": "excluded violating days",
                        "trades": ss.get("trades", 0),
                        "net_pnl": ss.get("net_pnl"), "pf": ss.get("pf"),
                        "max_dd": ss.get("max_dd")})
    intra.write_csv(OUT / "chronology_comparison.csv", ch_rows)

    log(f"[v71] reports complete in {time.time()-t0:.0f}s")


cfg = json.loads((REPO / "vkco_research_v7" / "v71_config.json").read_text(encoding="utf-8"))
if __name__ == "__main__":
    main()

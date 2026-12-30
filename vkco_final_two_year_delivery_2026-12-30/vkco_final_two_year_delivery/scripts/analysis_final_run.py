#!/usr/bin/env python3
"""Анализ финального двухлетнего прогона на ЗАФИКСИРОВАННОЙ выборке
(ТЗ 2026-12-30 п.4; план reports/plan_window81_vs_rest.md — методы §2).

Выборка:
  * оцениваемый набор: 2025-01-15..2026-12-25, свечные дни минус 8
    DIAG-дней = 491 день;
  * окно W: 2026-08-24..2026-12-25 без DIAG = 81 день;
  * остаток R: 491 - 81 = 410 дней;
  * первые 10 торговых дней (26.12.2024..14.01.2025) — только прогрев,
    их сделки ИСКЛЮЧЕНЫ из всех итоговых метрик (учтены отдельно).

Основной протокол: плечо v622 (полный 10-дневный прогрев), X1.
Контроль: плечо v71_effective. Аккомпанемент: v622 X0.

Только описательный анализ. Никаких изменений стратегии/параметров.
Все пути — от расположения файла (Windows-совместимо).

Выход: results/final_run/analysis/*.csv + analysis_summary.json.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
from scipy import stats as sps

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parents[1]
REPO = RESTORE.parent
sys.path.insert(0, str(RESTORE / "engine"))
from metrics import metrics_from_trades  # noqa: E402

TWO_YEAR = RESTORE / "results" / "two_year" / "chunks"
JOURNAL = (REPO / "vkco_research_v7_1_full" / "vkco_research_v7_1"
           / "reports" / "chunks")
CANDLES = REPO / "data" / "candles"
OUT = RESTORE / "results" / "final_run" / "analysis"

MSK = timezone(timedelta(hours=3))
DIAG = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}
SIM_START, SIM_END = "2024-12-26", "2026-12-25"
EVAL_START, EVAL_END = "2025-01-15", "2026-12-25"
WINDOW_START, WINDOW_END = "2026-08-24", "2026-12-25"
CFGS = {"F4_BST": ("F4_n60_x1", "BST"),
        "F4_BST_ATR": ("F4_n60_x1", "BST_ATR"),
        "F5_FIX08": ("F5_a_x1", "FIX08")}
X0_SETS = {"F4_BST": ("F4_n60_x1", "BST"),
           "F4_BST_ATR": ("F4_n60_x1", "BST_ATR"),
           "F5_FIX08": ("F5_a_x1", "FIX08")}
ARMS = {"v622": "плечо V6.2.2 (полный 10-дн. прогрев)",
        "v71_effective": "плечо V7.1 (движковый прогрев, контроль)"}


def calendar() -> list:
    cal = []
    for p in sorted(CANDLES.glob("VKCO_1m_*.csv")):
        d = p.stem.replace("VKCO_1m_", "")
        try:
            with p.open(encoding="utf-8-sig") as f:
                if f.readline().strip() and f.readline().strip():
                    cal.append(d)
        except Exception:
            pass
    return sorted(cal)


def load_leg(mode: str, fam: str, pol: str, v: str) -> dict:
    d = TWO_YEAR / f"{mode}_{fam}_{pol}_{v}"
    out = {}
    for p in sorted(d.glob("*.json")):
        out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return out


def dsum(nets) -> Decimal:
    """Exact decimal sum of trade nets (summation-order independent)."""
    return sum((Decimal(repr(float(x))) for x in nets), Decimal(0))


def seg_metrics(trades: list) -> dict:
    m = metrics_from_trades(trades)
    if not trades:
        m.update({"net_pnl": 0.0, "pf_str": "n/a", "max_dd": 0.0})
    return m


def write_csv(path: Path, rows: list, fields: list):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cal = calendar()
    first10 = [d for d in cal if d < EVAL_START]
    eval_days = [d for d in cal if EVAL_START <= d <= EVAL_END
                 and d not in DIAG]
    win_days = [d for d in eval_days if WINDOW_START <= d <= WINDOW_END]
    rest_days = [d for d in eval_days if d not in set(win_days)]
    seg_of = {d: ("W" if d in set(win_days) else "R") for d in eval_days}
    print(f"[an] first10={len(first10)} eval={len(eval_days)} "
          f"W={len(win_days)} R={len(rest_days)}", flush=True)
    assert len(eval_days) == 491 and len(win_days) == 81

    journal = {c: {} for c in CFGS}
    for c in CFGS:
        with open(JOURNAL / f"v71_base__{c}.jsonl", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if "day" in r:
                    journal[c][r["day"]] = r

    legs = {}
    for cfg, (fam, pol) in CFGS.items():
        legs[("v622", cfg)] = load_leg("v622", fam, pol, "X1")
        legs[("v71_effective", cfg)] = load_leg("v71_effective", fam, pol,
                                                "X1")
    for cfg, (fam, pol) in X0_SETS.items():
        legs[("v622_x0", cfg)] = load_leg("v622", fam, pol, "X0")

    # ---------------------------------------------------------- 1. summary
    sum_rows, recon_rows, excl_rows = [], [], []
    mfe_mae_rows, exit_rows = [], []
    trades_by = {}          # (arm, cfg) -> {seg: [trades]}
    for (arm, cfg), chunks in sorted(legs.items()):
        t_eval = {"W": [], "R": []}
        t_excl = []
        for day, ch in chunks.items():
            if day in first10:
                t_excl.extend(ch["trades"])
            elif day in seg_of:
                t_eval[seg_of[day]].extend(ch["trades"])
        for t in t_excl:
            t["day"] = t.get("day", "")
        trades_by[(arm, cfg)] = t_eval
        label = {"W": "window81", "R": "rest", "E": "evaluated"}["E"]
        segs = {"evaluated": t_eval["W"] + t_eval["R"],
                "window81": t_eval["W"], "rest": t_eval["R"]}
        for seg, tl in segs.items():
            m = seg_metrics(tl)
            sum_rows.append({"arm": arm, "config": cfg, "segment": seg,
                             "days": {"evaluated": len(eval_days),
                                      "window81": len(win_days),
                                      "rest": len(rest_days)}[seg],
                             **m})
        # reconciliation with exact decimal sums
        net_eval = dsum([t["net"] for t in segs["evaluated"]])
        net_w = dsum([t["net"] for t in segs["window81"]])
        net_r = dsum([t["net"] for t in segs["rest"]])
        cnt_eval = len(segs["evaluated"])
        recon_rows.append({"arm": arm, "config": cfg,
                           "eval_trades": cnt_eval,
                           "window_trades": len(segs["window81"]),
                           "rest_trades": len(segs["rest"]),
                           "trades_sum_ok": (cnt_eval ==
                                             len(segs["window81"]) +
                                             len(segs["rest"])),
                           "eval_net_exact": str(net_eval),
                           "window_net_exact": str(net_w),
                           "rest_net_exact": str(net_r),
                           "w_plus_r_net_exact": str(net_w + net_r),
                           "net_reconciles_exact": str(net_eval) ==
                           str(net_w + net_r)})
        # excluded first-10 days
        m_excl = seg_metrics(t_excl)
        excl_rows.append({"arm": arm, "config": cfg,
                          "excluded_days": len(first10),
                          "warmup_ramp": "0..9 (документировано)",
                          **m_excl})
        # MFE/MAE quantiles + exit reasons per segment
        for seg, tl in (("evaluated", segs["evaluated"]),
                        ("window81", segs["window81"]),
                        ("rest", segs["rest"])):
            if not tl:
                continue
            mfe = np.array([t["mfe_pct"] for t in tl])
            mae = np.array([t["mae_pct"] for t in tl])
            q = [5, 25, 50, 75, 95]
            mfe_mae_rows.append({
                "arm": arm, "config": cfg, "segment": seg, "n": len(tl),
                **{f"mfe_q{p}": float(np.percentile(mfe, p)) for p in q},
                **{f"mae_q{p}": float(np.percentile(mae, p)) for p in q}})
            byr = defaultdict(lambda: [0, 0.0])
            for t in tl:
                byr[t["exit_reason"]][0] += 1
                byr[t["exit_reason"]][1] += float(t["net"])
            for reason, (n, net) in sorted(byr.items()):
                exit_rows.append({"arm": arm, "config": cfg,
                                  "segment": seg, "exit_reason": reason,
                                  "trades": n,
                                  "net_pnl": round(net, 4)})
    write_csv(OUT / "summary_by_segment.csv", sum_rows,
              ["arm", "config", "segment", "days", "trades", "net_pnl",
               "pf", "pf_str", "max_dd", "winrate", "expectancy",
               "avg_win", "avg_loss", "payoff", "gross_profit",
               "gross_loss", "max_losing_streak", "avg_hold_min",
               "avg_mfe_pct", "avg_mae_pct", "capture_ratio",
               "total_commission", "total_slippage", "avg_r",
               "net_pnl_pct"])
    write_csv(OUT / "reconciliation.csv", recon_rows,
              list(recon_rows[0].keys()))
    write_csv(OUT / "excluded_first10_days.csv", excl_rows,
              list(excl_rows[0].keys()))
    write_csv(OUT / "mfe_mae_quantiles.csv", mfe_mae_rows,
              list(mfe_mae_rows[0].keys()))
    write_csv(OUT / "exit_reasons_by_segment.csv", exit_rows,
              list(exit_rows[0].keys()))

    # --------------------------------------------- 2. daily PnL + segments
    daily_rows = []
    for (arm, cfg), t_eval in sorted(trades_by.items()):
        by_day = defaultdict(lambda: [0, 0.0])
        for t in t_eval["W"] + t_eval["R"]:
            d = t["entry_ts"][:10]
            by_day[d][0] += 1
            by_day[d][1] += float(t["net"])
        for d in eval_days:
            n, net = by_day.get(d, [0, 0.0])
            daily_rows.append({"arm": arm, "config": cfg, "day": d,
                               "segment": seg_of[d], "trades": n,
                               "net_pnl": round(net, 4)})
    write_csv(OUT / "daily_pnl.csv", daily_rows,
              ["arm", "config", "day", "segment", "trades", "net_pnl"])

    # ------------------------------------------------- 3. monthly dynamics
    month_rows = []
    for (arm, cfg) in [("v622", c) for c in CFGS] + \
            [("v71_effective", c) for c in CFGS]:
        tl = trades_by[(arm, cfg)]["W"] + trades_by[(arm, cfg)]["R"]
        agg = defaultdict(list)
        for t in tl:
            agg[t["entry_ts"][:7]].append(float(t["net"]))
        for month, nets in sorted(agg.items()):
            gw = sum(x for x in nets if x > 0)
            gl = -sum(x for x in nets if x <= 0)
            month_rows.append({"arm": arm, "config": cfg, "month": month,
                               "trades": len(nets),
                               "net_pnl": round(sum(nets), 4),
                               "pf": f"{gw / gl:.3f}" if gl > 0 else "n/a"})
    write_csv(OUT / "monthly_summary.csv", month_rows,
              ["arm", "config", "month", "trades", "net_pnl", "pf"])

    # ------------------------------------------------- 4. rolling 21/42/63
    roll_rows = []
    for (arm, cfg) in [("v622", c) for c in CFGS]:
        tl = sorted(trades_by[(arm, cfg)]["W"] + trades_by[(arm, cfg)]["R"],
                    key=lambda t: t["entry_ts"])
        by_day = defaultdict(list)
        for t in tl:
            by_day[t["entry_ts"][:10]].append(t)
        for wlen in (21, 42, 63):
            for end in range(wlen, len(eval_days) + 1, 5):
                span = eval_days[end - wlen:end]
                st = [t for d in span for t in by_day.get(d, [])]
                nets = [t["net"] for t in st]
                gw = sum(x for x in nets if x > 0)
                gl = -sum(x for x in nets if x <= 0)
                eq = peak = dd = 0.0
                for x in nets:
                    eq += x
                    peak = max(peak, eq)
                    dd = max(dd, peak - eq)
                roll_rows.append({"config": cfg, "window_days": wlen,
                                  "start_day": span[0], "end_day": span[-1],
                                  "trades": len(st),
                                  "net_pnl": round(sum(nets), 4),
                                  "pf": f"{gw / gl:.3f}" if gl > 0
                                  else ("inf" if gw > 0 else "n/a"),
                                  "max_dd": round(dd, 4)})
    if roll_rows:
        write_csv(OUT / "rolling_windows.csv", roll_rows,
                  list(roll_rows[0].keys()))

    # ------------------------------------------- 5. concentration / top-N
    conc_rows, top_rows = [], []
    for (arm, cfg) in [("v622", c) for c in CFGS]:
        for seg in ("W", "R"):
            tl = trades_by[(arm, cfg)][seg]
            if not tl:
                continue
            nets_pos = sorted((t["net"] for t in tl if t["net"] > 0),
                              reverse=True)
            tot_pos = sum(nets_pos)
            if tot_pos > 0:
                cum = 0.0
                rec50 = rec80 = False
                for k, x in enumerate(nets_pos, 1):
                    cum += x
                    share = cum / tot_pos
                    if share >= 0.5 and not rec50:
                        conc_rows.append({
                            "arm": arm, "config": cfg, "segment": seg,
                            "kind": "wins_by_trades", "share": "50%",
                            "n_items": k})
                        rec50 = True
                    if share >= 0.8 and not rec80:
                        conc_rows.append({
                            "arm": arm, "config": cfg, "segment": seg,
                            "kind": "wins_by_trades", "share": "80%",
                            "n_items": k})
                        rec80 = True
            # top-5 trades impact
            m_all = seg_metrics(tl)
            top5 = sorted(tl, key=lambda t: -t["net"])[:5]
            top5_keys = {t["entry_ts"] for t in top5}
            rest5 = [t for t in tl if t["entry_ts"] not in top5_keys]
            m_wo = seg_metrics(rest5)
            top_rows.append({"arm": arm, "config": cfg, "segment": seg,
                             "what": "without_top5_trades",
                             "trades": m_wo["trades"],
                             "net_pnl": m_wo["net_pnl"],
                             "pf_str": m_wo["pf_str"],
                             "top5_net": round(sum(t["net"] for t in top5),
                                               4),
                             "net_all": m_all["net_pnl"],
                             "pf_all": m_all["pf_str"]})
            # top-5 days impact
            by_day = defaultdict(float)
            for t in tl:
                by_day[t["entry_ts"][:10]] += float(t["net"])
            top5d = sorted(by_day.items(), key=lambda kv: -kv[1])[:5]
            top5d_set = {d for d, _ in top5d}
            tl_wo_d = [t for t in tl if t["entry_ts"][:10] not in top5d_set]
            m_wo_d = seg_metrics(tl_wo_d)
            top_rows.append({"arm": arm, "config": cfg, "segment": seg,
                             "what": "without_top5_days",
                             "trades": m_wo_d["trades"],
                             "net_pnl": m_wo_d["net_pnl"],
                             "pf_str": m_wo_d["pf_str"],
                             "top5_net": round(sum(v for _, v in top5d), 4),
                             "net_all": m_all["net_pnl"],
                             "pf_all": m_all["pf_str"]})
    write_csv(OUT / "concentration.csv", conc_rows,
              ["arm", "config", "segment", "kind", "share", "n_items"])
    write_csv(OUT / "top5_robustness.csv", top_rows,
              list(top_rows[0].keys()))

    # --------------------------------------------------- 6. market features
    mf_rows = []
    diag_ticks = {}
    for day in eval_days:
        with open(CANDLES / f"VKCO_1m_{day}.csv", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        closes = [float(r["close"]) for r in rows]
        rets = np.diff(closes) / closes[:-1]
        vol_1m = float(np.std(rets)) * 100
        eff = float(abs(rets.sum()) / np.abs(rets).sum()) if \
            np.abs(rets).sum() > 0 else 0.0
        hi = max(float(r["high"]) for r in rows)
        lo = min(float(r["low"]) for r in rows)
        o = float(rows[0]["open"])
        c = closes[-1]
        volume = sum(float(r["volume"]) for r in rows)
        ticks = journal["F4_BST"].get(day, {}).get("diag", {}).get("ticks")
        diag_ticks[day] = ticks
        mf_rows.append({"day": day, "segment": seg_of[day],
                        "ret_pct": round((c / o - 1) * 100, 4),
                        "vol_1m_pct": round(vol_1m, 5),
                        "range_pct": round((hi - lo) / o * 100, 4),
                        "efficiency": round(eff, 4),
                        "volume": volume, "ticks": ticks})
    write_csv(OUT / "market_features_by_day.csv", mf_rows,
              list(mf_rows[0].keys()))

    # --------------------------------------------------- 7. W vs R statistics
    stat_rows = []
    rng = np.random.default_rng(42)
    for cfg in CFGS:
        tl_w = trades_by[("v622", cfg)]["W"]
        tl_r = trades_by[("v622", cfg)]["R"]
        day_w = [x for x in daily_rows if x["config"] == cfg and
                 x["arm"] == "v622" and x["segment"] == "W"]
        day_r = [x for x in daily_rows if x["config"] == cfg and
                 x["arm"] == "v622" and x["segment"] == "R"]
        pn_w = np.array([x["net_pnl"] for x in day_w])
        pn_r = np.array([x["net_pnl"] for x in day_r])
        # daily PnL: KS + bootstrap of mean difference (by day)
        ks = sps.ks_2samp(pn_w, pn_r)
        boot = [float(rng.choice(pn_w, len(pn_w)).mean() -
                      rng.choice(pn_r, len(pn_r)).mean())
                for _ in range(10000)]
        lo_b, hi_b = np.percentile(boot, [2.5, 97.5])
        stat_rows.append({"config": cfg, "metric": "daily_net",
                          "W_mean": round(float(pn_w.mean()), 4),
                          "R_mean": round(float(pn_r.mean()), 4),
                          "ks_d": round(float(ks.statistic), 4),
                          "ks_p": float(f"{ks.pvalue:.3e}"),
                          "boot_mean_diff": round(float(pn_w.mean() -
                                                        pn_r.mean()), 4),
                          "boot_ci_low": round(float(lo_b), 4),
                          "boot_ci_high": round(float(hi_b), 4),
                          "n_W": len(pn_w), "n_R": len(pn_r)})
        # trade-level distributions
        for key, name in (("mfe_pct", "mfe_pct"), ("mae_pct", "mae_pct"),
                          ("duration_sec", "duration_min")):
            a = np.array([t[key] / (60 if key == "duration_sec" else 1)
                          for t in tl_w])
            b = np.array([t[key] / (60 if key == "duration_sec" else 1)
                          for t in tl_r])
            ks2 = sps.ks_2samp(a, b)
            stat_rows.append({"config": cfg, "metric": name,
                              "W_mean": round(float(a.mean()), 4),
                              "R_mean": round(float(b.mean()), 4),
                              "ks_d": round(float(ks2.statistic), 4),
                              "ks_p": float(f"{ks2.pvalue:.3e}"),
                              "boot_mean_diff": round(float(a.mean() -
                                                            b.mean()), 4),
                              "boot_ci_low": "", "boot_ci_high": "",
                              "n_W": len(a), "n_R": len(b)})
        # capture ratio (realized gross % / mfe %)
        def caps(tl):
            out = []
            for t in tl:
                if t["mfe_pct"] and t["mfe_pct"] > 0:
                    out.append((t["gross"] / t["entry_price"] * 100) /
                               t["mfe_pct"])
            return np.array(out)
        cw, cr = caps(tl_w), caps(tl_r)
        ks3 = sps.ks_2samp(cw, cr)
        stat_rows.append({"config": cfg, "metric": "capture_ratio",
                          "W_mean": round(float(cw.mean()), 4),
                          "R_mean": round(float(cr.mean()), 4),
                          "ks_d": round(float(ks3.statistic), 4),
                          "ks_p": float(f"{ks3.pvalue:.3e}"),
                          "boot_mean_diff": round(float(cw.mean() -
                                                        cr.mean()), 4),
                          "boot_ci_low": "", "boot_ci_high": "",
                          "n_W": len(cw), "n_R": len(cr)})
    write_csv(OUT / "w_vs_r_statistics.csv", stat_rows,
              list(stat_rows[0].keys()))

    # ------------------------------------------------- 8. intraday profile
    intra_rows = []
    for (arm, cfg) in [("v622", c) for c in CFGS]:
        for seg in ("W", "R"):
            by_h = defaultdict(lambda: [0, 0.0])
            for t in trades_by[(arm, cfg)][seg]:
                h = datetime.fromisoformat(
                    t["entry_ts"]).astimezone(MSK).hour
                by_h[h][0] += 1
                by_h[h][1] += float(t["net"])
            for h, (n, net) in sorted(by_h.items()):
                intra_rows.append({"config": cfg, "segment": seg,
                                   "entry_hour_msk": h, "trades": n,
                                   "net_pnl": round(net, 4),
                                   "avg_net": round(net / n, 4)})
    write_csv(OUT / "intraday_profile.csv", intra_rows,
              list(intra_rows[0].keys()))

    # --------------------------------------- 9. signal flow (journal diag)
    flow_rows = []
    for cfg in CFGS:
        for day in eval_days:
            dg = journal[cfg].get(day, {}).get("diag", {})
            flow_rows.append({"config": cfg, "day": day,
                              "segment": seg_of[day],
                              "entry_gates": dg.get("entry_gates"),
                              "opened": dg.get("opened"),
                              "closed": dg.get("closed"),
                              "rejected_invalid_stop":
                                  dg.get("rejected_invalid_stop")})
    write_csv(OUT / "signal_flow_by_day.csv", flow_rows,
              list(flow_rows[0].keys()))

    # ------------------------------------------------------------- summary
    key = {}
    for cfg in CFGS:
        for arm in ("v622", "v71_effective"):
            r = {x["segment"]: x for x in sum_rows
                 if x["arm"] == arm and x["config"] == cfg}
            key[f"{arm}/{cfg}"] = {
                seg: {k: r[seg][k] for k in ("trades", "net_pnl", "pf",
                                             "max_dd", "winrate",
                                             "expectancy")}
                for seg in ("evaluated", "window81", "rest")}
    summary = {
        "sample": {"first10_excluded": first10,
                   "evaluated_days": len(eval_days),
                   "window_days": len(win_days), "rest_days": len(rest_days),
                   "diagram_days": sorted(DIAG),
                   "window": [WINDOW_START, WINDOW_END],
                   "evaluated": [EVAL_START, EVAL_END]},
        "key_metrics": key,
        "reconciliation": recon_rows,
    }
    (OUT / "analysis_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print("[an] done ->", OUT, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

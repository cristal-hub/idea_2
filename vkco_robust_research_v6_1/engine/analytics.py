"""§9 walk-forward selection integrity + §10 candidate deep-dive.

§9: for every variant (ORIGINAL/X1_ONLY/OTHER_ONLY/ALL/STRESS): the frozen
per-fold validation pick (argmax val net, ties->more trades, the V6
criterion), its val/test metrics, and the walk-forward chained test
sequence. Makes explicit WHAT is summed (§9: only the PICKED config per
fold is a strategy result; sums over all configs are diagnostic).

§10: candidate dossier F4_n60_x1 & F5_a_x1 across V6/X1_ONLY/OTHER_ONLY/
ALL/stress/perm: per month, per fold, top/bottom days, contribution of
best/worst days, result without best day / top-3 days, December detail.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V61 = ROOT / "vkco_robust_research_v6_1"
V6 = ROOT / "vkco_robust_research_v6"

VARIANTS = {
    "V6_SAVED": V6 / "results",
    "ORIGINAL": V61 / "results" / "stage_ORIGINAL",
    "X1_ONLY": V61 / "results" / "stageBC" / "X1_ONLY",
    "OTHER_ONLY": V61 / "results" / "stage_OTHER_ONLY",
    "ALL": V61 / "results" / "stageBC" / "ALL",
    "STRESS_x1.5": V61 / "results" / "stage_STRESS_x1.5",
    "STRESS_x2.0": V61 / "results" / "stage_STRESS_x2.0",
}


def load_fm(path):
    if (path / "fold_metrics.csv").exists():
        return list(csv.DictReader(open(path / "fold_metrics.csv", newline="",
                                        encoding="utf-8-sig")))
    rows = []
    for sh in (0, 1):
        p = path / f"fold_metrics_shard{sh}.csv"
        if p.exists():
            rows.extend(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    return rows


def load_trades(path, cid):
    cands = [path / f"trades_{cid}.csv"]
    cands += [path / f"trades_{cid}_shard{sh}.csv" for sh in (0, 1)]
    for p in cands:
        if p.exists():
            return list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    return []


def picks_walkforward(tag, fm):
    """Frozen criterion: argmax validation net; ties -> more trades."""
    by_fold = defaultdict(dict)
    for r in fm:
        by_fold[int(r["fold"])][r["segment"]] = by_fold[int(r["fold"])].get(
            r["segment"], {})
        by_fold[int(r["fold"])][r["segment"]][r["config"]] = r
    out = []
    for k in sorted(by_fold):
        vals = by_fold[k].get("val", {})
        if not vals:
            continue
        pick = max(vals.items(), key=lambda kv: (float(kv[1]["net"]),
                                                  int(kv[1]["trades"])))
        cid, vr = pick
        tr = by_fold[k].get("test", {}).get(cid)
        out.append({
            "variant": tag, "fold": k, "picked_config": cid,
            "criterion": "argmax val net (ties->more trades)",
            "val_net": round(float(vr["net"]), 4),
            "val_trades": vr["trades"],
            "val_pf": vr.get("pf"), "val_dd": vr.get("max_dd"),
            "test_net": round(float(tr["net"]), 4) if tr else None,
            "test_trades": tr["trades"] if tr else None,
            "test_pf": tr.get("pf") if tr else None,
            "test_dd": tr.get("max_dd") if tr else None,
            "test_worst_day": tr.get("worst_day") if tr else None,
        })
    return out


def candidate_dossier(cid):
    """§10 dossier rows for one candidate."""
    rows = []
    for tag, path in VARIANTS.items():
        fm = load_fm(path)
        if not fm:
            continue
        my = [r for r in fm if r["config"] == cid]
        if not my:
            continue
        for seg in ("val", "test"):
            s = [r for r in my if r["segment"] == seg]
            net = sum(float(r["net"]) for r in s)
            rows.append({"candidate": cid, "variant": tag, "segment": seg,
                         "net_total": round(net, 4),
                         "trades": sum(int(r["trades"]) for r in s)})
        # stress delta vs ALL base
    # day-level deep-dive from ALL trades + V6 trades
    deep = []
    for tag, path in (("V6_SAVED", VARIANTS["V6_SAVED"]),
                      ("ALL", VARIANTS["ALL"])):
        trs = load_trades(path, cid)
        for t in trs:
            deep.append({"variant": tag, **t})
    return rows, deep


def day_concentration(deep, tag):
    rows = [t for t in deep if t["variant"] == tag and t.get("net") not in (None, "")]
    if not rows:
        return None
    by_day = defaultdict(float)
    for t in rows:
        by_day[t["date"]] += float(t["net"])
    nets = [float(t["net"]) for t in rows]
    total = sum(nets)
    days_sorted = sorted(by_day.items(), key=lambda kv: -kv[1])
    top5 = days_sorted[:5]
    bot5 = days_sorted[-5:]
    dec = sum(v for d, v in by_day.items() if d.startswith("2026-12"))
    out = {
        "variant": tag,
        "trades": len(rows), "net": round(total, 4),
        "days_traded": len(by_day),
        "best_day": f"{top5[0][0]} ({round(top5[0][1],3)})" if top5 else "",
        "top5_days": "; ".join(f"{d}:{round(v,2)}" for d, v in top5),
        "bottom5_days": "; ".join(f"{d}:{round(v,2)}" for d, v in bot5),
        "top5_contribution": round(sum(v for _, v in top5), 4),
        "bottom5_contribution": round(sum(v for _, v in bot5), 4),
        "net_ex_best_day": round(total - (top5[0][1] if top5 else 0), 4),
        "net_ex_top3_days": round(total - sum(v for _, v in top5[:3]), 4),
        "december_net": round(dec, 4),
        "avg_trade": round(total / len(rows), 4) if rows else None,
    }
    return out


def monthly(deep, tag):
    rows = [t for t in deep if t["variant"] == tag]
    by_month = defaultdict(lambda: [0, 0.0])
    for t in rows:
        m = t["date"][:7]
        by_month[m][0] += 1
        by_month[m][1] += float(t["net"])
    return {m: {"trades": v[0], "net": round(v[1], 4)} for m, v in
            sorted(by_month.items())}


def main():
    outdir = V61 / "results" / "analytics"
    outdir.mkdir(parents=True, exist_ok=True)
    # §9 picks for every available variant
    all_picks = []
    for tag, path in VARIANTS.items():
        fm = load_fm(path)
        if fm:
            all_picks.extend(picks_walkforward(tag, fm))
    with (outdir / "walkforward_picks_all_variants.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(all_picks[0].keys()))
        w.writeheader()
        w.writerows(all_picks)
    # chained walk-forward test sequence per variant
    chain = []
    for tag in VARIANTS:
        picks = [p for p in all_picks if p["variant"] == tag]
        if not picks:
            continue
        seq = [(p["fold"], p["picked_config"], p["test_net"]) for p in picks]
        chain.append({"variant": tag,
                      "test_sequence": "; ".join(
                          f"f{k}:{c}({n})" for k, c, n in seq),
                      "chained_test_net": round(
                          sum(n for _, _, n in seq if n is not None), 4),
                      "pos_folds": sum(1 for _, _, n in seq
                                      if (n or 0) > 0),
                      "n_folds": len(seq)})
    with (outdir / "walkforward_chained_test.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(chain[0].keys()))
        w.writeheader()
        w.writerows(chain)
    # §10 dossiers
    for cid in ("F4_n60_x1", "F5_a_x1"):
        rows, deep = candidate_dossier(cid)
        base = VARIANTS["ALL"]
        # variant-level net table
        with (outdir / f"dossier_{cid}_variants.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        conc_rows = []
        for tag in ("V6_SAVED", "ALL"):
            c = day_concentration(deep, tag)
            if c:
                conc_rows.append({"candidate": cid, **c})
        if conc_rows:
            with (outdir / f"dossier_{cid}_concentration.csv").open(
                    "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(conc_rows[0].keys()))
                w.writeheader()
                w.writerows(conc_rows)
        # monthly
        mrows = []
        for tag in ("V6_SAVED", "ALL"):
            for m, v in monthly(deep, tag).items():
                mrows.append({"candidate": cid, "variant": tag, "month": m, **v})
        if mrows:
            with (outdir / f"dossier_{cid}_monthly.csv").open(
                    "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(mrows[0].keys()))
                w.writeheader()
                w.writerows(mrows)
    print("analytics written to", outdir)
    for c in chain:
        print(c["variant"], c["chained_test_net"], f"({c['pos_folds']}/{c['n_folds']})")


if __name__ == "__main__":
    main()

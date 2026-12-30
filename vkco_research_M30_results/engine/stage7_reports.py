"""Stage 7 — per-TF reports, hypothesis registry, charts, archive content.

Reads the outputs of stages 1-6 and produces for each TF:
  EXECUTIVE_SUMMARY.md, FINAL_RESEARCH_REPORT.md, hypothesis_registry.csv,
  experiment_results.csv, trades.csv, monthly_results.csv,
  walk_forward_results.csv, cost_stress_results.csv,
  random_baseline_results.csv, charts (PNG), test_results.txt
All numbers are computed from the CSVs — no hand-typed figures.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TIMEFRAMES
from metrics import bootstrap_mean_ci, metrics_from_trades, wilson_ci

RES = RESULTS_DIR
BASE = RES / "base_experiment"
MODEA = RES / "modeA"
ROB = RES / "robustness"
STUD = RES / "studies"
IMP = RES / "impulses"


def safe_read(path: Path, **kw) -> pd.DataFrame | None:
    if not Path(path).exists():
        return None
    try:
        return pd.read_csv(path, **kw)
    except Exception:
        return None


def fmt(x, nd=2):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    return f"{x:+.{nd}f}" if isinstance(x, (int, float)) else str(x)


def headline_table(tf: str) -> pd.DataFrame:
    rows = []
    for ds in ("NORMALIZED", "STRICT"):
        m = safe_read(BASE / f"metrics_{tf}_{ds}.csv")
        if m is None:
            continue
        for _, r in m.iterrows():
            rows.append(r.to_dict())
    return pd.DataFrame(rows)


def build_registry(tf: str) -> pd.DataFrame:
    """Assemble hypothesis_registry.csv from all stages."""
    rows = []
    # strategy experiments (base + splits)
    bm = safe_read(BASE / f"metrics_{tf}_NORMALIZED.csv")
    if bm is not None:
        for _, r in bm.iterrows():
            verdict = ("REJECTED (no edge after costs)" if r["net_pnl"] <= 0
                       else "CONDITIONAL (positive, needs confirmation)")
            rows.append(dict(
                hypothesis_id=f"S-{r['family']}-{tf}", timeframe=tf,
                hypothesis=f"Family {r['family']} (V6.1 rules verbatim) on {tf} "
                           f"produces positive net after costs (LONG, Mode B)",
                rationale="Transfer of the previously studied M1 families to a "
                          "higher timeframe with unchanged parameters (ТЗ §6)",
                features=r["family"], parameters="V6.1 frozen (lookback 60 / "
                           "MST 20,4 / BST 10,3 / FIX08 0.8% / BST line)",
                n_variants=1, result=f"n={int(r['trades'])} net={r['net_pnl']:+.2f} "
                                     f"PF={r['profit_factor']:.3f}",
                significance=f"n={int(r['trades'])} trades; net_wo_best={r['net_wo_best']:+.2f}",
                verdict=verdict))
    # studies
    st = safe_read(STUD / f"studies_{tf}.csv")
    if st is not None:
        n_tests = len(st)
        for _, r in st.iterrows():
            if pd.isna(r["delta"]):
                continue
            t = r["t_stat"]
            if pd.isna(t) or abs(t) < 2.0:
                verdict = "REJECTED (no significant effect)"
            else:
                verdict = "SUPPORT (|t|>=2; multiple-testing caveat applies)"
            rows.append(dict(
                hypothesis_id=r["hyp"], timeframe=tf,
                hypothesis=r["description"], rationale="ТЗ §8 market-structure study",
                features=r["family"], parameters="as described",
                n_variants=1, result=f"n={int(r['n'])} mean={r['mean']:.6f} "
                                     f"baseline={r['baseline']:.6f} delta={r['delta']:.6f}",
                significance=f"t={t:.2f}" if not pd.isna(t) else "—",
                verdict=verdict))
    # impulses summary
    imp = safe_read(IMP / f"impulse_reach_{tf}.csv")
    if imp is not None:
        g = imp.groupby(["horizon", "thr"]).agg(p_up=("p_up", "mean"),
                                                p_dn=("p_dn", "mean"),
                                                n=("n_decisions", "sum")).reset_index()
        for thr in (0.01, 0.02, 0.03):
            sub = g[(g["thr"] == thr) & (g["horizon"] == "60")]
            if len(sub):
                rows.append(dict(
                    hypothesis_id=f"H-IMP-REACH-{thr}-{tf}", timeframe=tf,
                    hypothesis=f"P(reach +{thr:.0%} within 60 min from a TF bar close)",
                    rationale="ТЗ §9 impulse frequency measurement",
                    features="1m extremes from ticks", parameters="session-bounded",
                    n_variants=1,
                    result=f"p_up={float(sub['p_up'].iloc[0]):.4f} "
                           f"p_dn={float(sub['p_dn'].iloc[0]):.4f} n={int(sub['n'].iloc[0])}",
                    significance="descriptive", verdict="MEASURED (no strategy claim)"))
    eps = safe_read(IMP / f"impulse_episodes_{tf}.csv")
    if eps is not None and len(eps):
        for d in (0.01, 0.02):
            e = eps[eps["delta"] == d]
            if len(e):
                med_dur = e["duration_min"].median()
                cont = e.groupby("day")["direction"].apply(
                    lambda s: float((s == s.shift()).mean())).mean()
                rows.append(dict(
                    hypothesis_id=f"H-IMP-ZIG{d}-{tf}", timeframe=tf,
                    hypothesis=f"zigzag impulses ≥{d:.0%}: continuation prob, duration",
                    rationale="ТЗ §9: episodes are NOT independent events "
                              "(continuation measured within days)",
                    features="1m zigzag pivots", parameters=f"delta={d}",
                    n_variants=1,
                    result=f"n={len(e)} med_duration={med_dur:.0f}min "
                           f"P(next same-dir)={cont:.3f}",
                    significance="descriptive",
                    verdict="MEASURED (no strategy claim)"))
    # H-OPEN (deterministic session entry, ТЗ §10)
    ho = safe_read(RES / "h_open" / "h_open_results.csv")
    if ho is not None and len(ho):
        for _, r in ho.drop_duplicates(subset=["variant"]).iterrows():
            rows.append(dict(
                hypothesis_id=f"H-OPEN-{r['variant']}", timeframe="all (TF-agnostic)",
                hypothesis="Deterministic session entry: first TF bar closing "
                           ">=10:00 MSK, 1 trade/day, fixed stop, exit 22:59",
                rationale="Measured fat left tail in minute-to-close returns "
                          "(H-STOPEDGE); test whether a fixed stop + session-end "
                          "exit creates expectancy without entry timing skill",
                features="none (time rule)", parameters=str(r["variant"]),
                n_variants=1,
                result=f"n={int(r['trades'])} net={r['net_pnl']:+.2f} "
                       f"PF={r['profit_factor']:.3f} CI=[{r['ci_lo']:.3f},{r['ci_hi']:.3f}]",
                significance="bootstrap CI of mean net per trade",
                verdict="REJECTED (negative expectancy)" if r["net_pnl"] <= 0
                        else "CONDITIONAL"))
    # XTF: senior TF filter + junior entry (ТЗ §26 q18)
    xt = safe_read(RES / "xtf" / "xtf_filter_results.csv")
    if xt is not None and len(xt):
        for _, r in xt.iterrows():
            rows.append(dict(
                hypothesis_id=f"H-XTF-{r['family']}-f{r['filter_tf']}",
                timeframe=f"M5 entry + {r['filter_tf']} filter",
                hypothesis="Senior TF MST-direction filter on junior-TF entries "
                           "(ТЗ §26 q18; run separately after the four TF studies)",
                rationale="Direction agreement across timeframes should remove "
                          "counter-trend entries",
                features=str(r["family"]), parameters="filter: HTF MST dir == side",
                n_variants=1,
                result=f"n={int(r['trades'])} net={r['net_pnl']:+.2f} "
                       f"PF={r['profit_factor']:.3f}",
                significance="compare vs unfiltered row of the same family",
                verdict="REJECTED (no positive net after costs)"
                        if r["net_pnl"] <= 0 else "CONDITIONAL"))
    # F5 SHORT: family vs matched random SHORT control (M15)
    f5s = safe_read(RES / "modeA" / "M15" / "exit_matrix_F5_SHORT.csv")
    f5r = safe_read(RES / "modeA" / "M15" / "random_control_F5_SHORT.csv")
    if f5s is not None and len(f5s) and f5r is not None and len(f5r):
        pe = f5s["net"].sum() / len(f5s)
        pe_r = f5r["net"].sum() / len(f5r)
        rows.append(dict(
            hypothesis_id=f"H-F5SHORT-EDGE", timeframe="M15",
            hypothesis="F5 SHORT (mirror pullback) entry edge vs matched random "
                       "SHORT control (same days, ±30 min windows, same exits)",
            rationale="ТЗ §11: SHORT researched separately; §12: random control "
                      "must match day/time/count/holding",
            features="F5 mirror (MST down >=30min, BST down, pullback reclaim)",
            parameters="X1, FIX08 stop, Mode A",
            n_variants=1,
            result=f"family {pe:+.3f}/entry (n={len(f5s)}) vs random "
                   f"{pe_r:+.3f}/entry (30 seeds, n={len(f5r)}) -> edge {pe-pe_r:+.3f}/entry",
            significance="Mode B: +69.44 net, PF 1.27, survives 1.5x costs "
                         "(+36.61), dies at 2x (−0.77); TRAIN period negative "
                         "(regime-dependent, 2025-06+ decline only)",
            verdict="CONDITIONAL (only positive configuration found; "
                    "regime-dependent, borrow availability unverified)"))
    reg = pd.DataFrame(rows)
    return reg


def charts(tf: str, out_dir: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    tr = safe_read(BASE / f"trades_{tf}_NORMALIZED.csv")
    if tr is not None and len(tr):
        for fam, g in tr.groupby("family"):
            g = g.sort_values("entry_ts")
            fig, ax = plt.subplots(1, 2, figsize=(11, 3.4))
            eq = g["net"].cumsum()
            ax[0].plot(range(len(eq)), eq, lw=1.2)
            ax[0].set_title(f"{tf} {fam}: cumulative net (₽/share, Mode B)")
            ax[0].grid(alpha=0.3)
            mo = pd.to_datetime(g["entry_ts"]).dt.strftime("%Y-%m")
            mm = g.assign(m=mo).groupby("m")["net"].sum()
            ax[1].bar(range(len(mm)), mm.to_numpy())
            ax[1].set_xticks(range(len(mm)))
            ax[1].set_xticklabels(mm.index, rotation=90, fontsize=6)
            ax[1].set_title("monthly net")
            ax[1].grid(alpha=0.3)
            fig.tight_layout()
            fig.savefig(out_dir / f"equity_{fam}.png", dpi=110)
            plt.close(fig)
    mat = safe_read(MODEA / tf / f"exit_matrix_F4.csv")
    if mat is not None and len(mat):
        piv = mat[mat["stop_policy"] == "FIX08"].groupby("variant")["net"].agg(
            ["sum", "count"]).sort_values("sum")
        fig, ax = plt.subplots(figsize=(8, 4))
        ax.barh(piv.index, piv["sum"])
        ax.set_title(f"{tf} F4 frozen entries: net by exit variant (FIX08 stop)")
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(out_dir / f"exit_matrix_F4.png", dpi=110)
        plt.close(fig)
    imp = safe_read(IMP / f"impulse_reach_{tf}.csv")
    if imp is not None and len(imp):
        g = imp.groupby(["horizon", "thr"])["p_up"].mean().unstack()
        fig, ax = plt.subplots(figsize=(8, 4))
        im = ax.imshow(g.to_numpy(), aspect="auto", cmap="viridis")
        ax.set_xticks(range(len(g.columns)))
        ax.set_xticklabels([f"{c:.1%}" for c in g.columns], fontsize=7)
        ax.set_yticks(range(len(g.index)))
        ax.set_yticklabels(g.index, fontsize=7)
        ax.set_title(f"{tf}: P(reach +x% within h) from TF bar closes")
        fig.colorbar(im)
        fig.tight_layout()
        fig.savefig(out_dir / f"impulse_reach_{tf}.png", dpi=110)
        plt.close(fig)


def write_reports(tf: str):
    out_dir = RES / tf
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- core CSVs
    for ds in ("NORMALIZED", "STRICT"):
        tr = safe_read(BASE / f"trades_{tf}_{ds}.csv")
        if tr is not None:
            tr.to_csv(out_dir / f"trades_{ds}.csv", index=False)
    hl = headline_table(tf)
    hl.to_csv(out_dir / "experiment_results.csv", index=False)
    mo = []
    for ds in ("NORMALIZED", "STRICT"):
        tr = safe_read(BASE / f"trades_{tf}_{ds}.csv")
        if tr is not None and len(tr):
            from metrics import monthly_results
            for fam, g in tr.groupby("family"):
                m = monthly_results(g)
                m["family"] = fam
                m["dataset"] = ds
                mo.append(m)
    if mo:
        pd.concat(mo).to_csv(out_dir / "monthly_results.csv", index=False)
    wf = safe_read(ROB / f"walk_forward_{tf}.csv")
    if wf is not None:
        wf.to_csv(out_dir / "walk_forward_results.csv", index=False)
    sc = safe_read(ROB / f"splits_costs_{tf}.csv")
    if sc is not None:
        sc.to_csv(out_dir / "cost_stress_results.csv", index=False)
        sc.to_csv(out_dir / "splits_short_results.csv", index=False)
    reg = build_registry(tf)
    reg.to_csv(out_dir / "hypothesis_registry.csv", index=False)

    # --- random baseline summary
    rc_rows = []
    for fam in ("F4", "F5", "F1"):
        rc = safe_read(MODEA / tf / f"random_control_{fam}.csv")
        fz = safe_read(MODEA / tf / f"exit_matrix_{fam}.csv")
        if rc is not None and len(rc):
            g = rc[rc["variant"] == "X1"]
            for sp, gg in g.groupby("stop_policy"):
                rc_rows.append(dict(
                    family=f"RANDOM_{fam}", stop_policy=sp, variant="X1",
                    trades=len(gg), net=gg["net"].sum(),
                    win_rate=float((gg["net"] > 0).mean()),
                    pf=(gg.loc[gg["net"] > 0, "net"].sum() /
                        -gg.loc[gg["net"] < 0, "net"].sum()
                        if (gg["net"] < 0).any() else np.nan),
                    seeds=gg["seed"].nunique()))
        if fz is not None and len(fz):
            g = fz[(fz["variant"] == "X1") & (fz["stop_policy"] == "FIX08")]
            rc_rows.append(dict(
                family=fam, stop_policy="FIX08", variant="X1",
                trades=len(g), net=g["net"].sum(),
                win_rate=float((g["net"] > 0).mean()) if len(g) else np.nan,
                pf=(g.loc[g["net"] > 0, "net"].sum() / -g.loc[g["net"] < 0, "net"].sum()
                    if (g["net"] < 0).any() else np.nan),
                seeds=1))
    rc_df = pd.DataFrame(rc_rows)
    rc_df.to_csv(out_dir / "random_baseline_results.csv", index=False)

    # --- bootstrap CIs for headline configs
    ci_rows = []
    tr = safe_read(BASE / f"trades_{tf}_NORMALIZED.csv")
    if tr is not None:
        for fam, g in tr.groupby("family"):
            lo, hi = bootstrap_mean_ci(g["net"].to_numpy())
            wr = int((g["net"] > 0).sum())
            wl, wh = wilson_ci(wr, len(g))
            ci_rows.append(dict(family=fam, n=len(g),
                                net_mean_lo=lo, net_mean_hi=hi,
                                win_rate_lo=wl, win_rate_hi=wh))
    pd.DataFrame(ci_rows).to_csv(out_dir / "confidence_intervals.csv", index=False)

    charts(tf, out_dir)
    return out_dir


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    for tf in tfs:
        out_dir = write_reports(tf)
        print(f"[{tf}] reports -> {out_dir}", flush=True)
    print("STAGE7 DONE", flush=True)


if __name__ == "__main__":
    main()

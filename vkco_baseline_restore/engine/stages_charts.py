"""V6.2 charts (ТЗ §23): 10 comparison chart types + >=20 detailed trade
charts. Fonts: DejaVu Sans (full Cyrillic coverage). All figures saved as
PNG under charts/.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from data_io import get_day, prior_trading_days, MSK
from studies import RESULTS, load_signals_csv, BarContext, replay_signal

UTC = timezone.utc
CHARTS = Path(__file__).resolve().parents[1] / "charts"
plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["axes.unicode_minus"] = False

FAMS = ("F1_a", "F4_n60_x1", "F5_a_x1")
STOPS = ("BST", "BST_ATR", "FIX08")
VARS = ("X0", "C1", "C2", "A1", "A2", "A3", "S1")
PROTO = {"F1_a": "BST", "F4_n60_x1": "FIX08", "F5_a_x1": "FIX08"}


def _read_csv(path: Path) -> list:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{k: v for k, v in r.items()} for r in csv.DictReader(f)]


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _mb_trades(fam, pol, v):
    p = RESULTS / "modeB" / f"trades_{fam}_{pol}_{v}.csv"
    return _read_csv(p) if p.exists() else []


def _equity(nets):
    eq = np.cumsum([0.0] + list(nets))
    peak = np.maximum.accumulate(eq)
    return eq, eq - peak


# ------------------------------------------------------------- comparison charts
def chart_equity_and_dd():
    fig, axes = plt.subplots(1, 2, figsize=(14, 5), constrained_layout=True)
    sel = []
    for fam in FAMS:
        sel.append((f"{fam}/{PROTO[fam]}/X0", _mb_trades(fam, PROTO[fam], "X0")))
    # add best-by-net combo
    try:
        summ = _read_csv(RESULTS / "modeB" / "summary_modeB.csv")
        best = sorted(summ, key=lambda r: _num(r["net_pnl"], -1e9))[-1]
        sel.append((f"{best['family']}/{best['stop_policy']}/{best['variant']} "
                    f"(best net)", _mb_trades(best["family"], best["stop_policy"],
                                              best["variant"])))
    except Exception:
        pass
    for (label, trades), ax in zip(sel, axes):
        nets = [float(t["net"]) for t in trades]
        eq, dd = _equity(nets)
        ax.plot(eq, lw=1.4, color="#1a6fA0")
        ax.set_title(f"Equity (mode B): {label}\n{len(nets)} trades, "
                     f"net={sum(nets):.1f} RUB/share")
        ax.grid(alpha=0.3)
        axb = ax.twinx()
        axb.fill_between(range(len(dd)), dd, color="#c0392b", alpha=0.15)
        axb.set_ylabel("drawdown", color="#c0392b")
    fig.savefig(CHARTS / "01_equity_and_drawdown.png", dpi=110)
    plt.close(fig)


def chart_distribution():
    fig, axes = plt.subplots(1, 3, figsize=(16, 4.2), constrained_layout=True)
    for fam, ax in zip(FAMS, axes):
        trades = _mb_trades(fam, PROTO[fam], "X0")
        nets = [float(t["net"]) for t in trades]
        ax.hist(nets, bins=40, color="#3498db", edgecolor="white")
        ax.axvline(0, color="#c0392b", lw=1)
        ax.set_title(f"Распределение результатов сделок: {fam} "
                    f"({PROTO[fam]}/X0)")
        ax.set_xlabel("net, RUB/share")
        ax.grid(alpha=0.3)
    fig.savefig(CHARTS / "02_trade_distribution.png", dpi=110)
    plt.close(fig)


def chart_mfe_mae_capture():
    fig, axes = plt.subplots(1, 3, figsize=(16, 4.6), constrained_layout=True)
    alltr = []
    for fam in FAMS:
        alltr += _mb_trades(fam, PROTO[fam], "X0")
    mfe = [_num(t["mfe_pct"]) for t in alltr]
    mae = [_num(t["mae_pct"]) for t in alltr]
    net_pct = [_num(t["net"]) / _num(t["entry_price"]) * 100 for t in alltr]
    axes[0].scatter(mfe, net_pct, s=6, alpha=0.4, color="#1a6faf")
    lim = max(2.0, max(mfe) if mfe else 2)
    axes[0].plot([0, lim], [0, lim], "r--", lw=1, label="полный захват MFE")
    axes[0].set_xlabel("MFE, %"); axes[0].set_ylabel("результат, %")
    axes[0].set_title("MFE против фактического результата (X0, все семейства)")
    axes[0].legend(); axes[0].grid(alpha=0.3)
    axes[1].scatter(mae, net_pct, s=6, alpha=0.4, color="#c0392b")
    axes[1].set_xlabel("MAE, %"); axes[1].set_ylabel("результат, %")
    axes[1].set_title("MAE против фактического результата")
    axes[1].grid(alpha=0.3)
    caps = []
    for t in alltr:
        m = _num(t["mfe_pct"])
        if m and m > 0:
            caps.append(net_pct[alltr.index(t)] / m)
    axes[2].hist(caps, bins=40, color="#27ae60", edgecolor="white")
    axes[2].axvline(0, color="#333", lw=1)
    axes[2].set_xlabel("Capture Ratio = realized/MFE")
    axes[2].set_title(f"Доля захваченного движения (n={len(caps)})")
    axes[2].grid(alpha=0.3)
    fig.savefig(CHARTS / "03_mfe_mae_capture.png", dpi=110)
    plt.close(fig)


def chart_by_month():
    fig, ax = plt.subplots(figsize=(14, 4.6), constrained_layout=True)
    width = 0.26
    months = sorted({t["entry_ts"][:7] for fam in FAMS
                     for t in _mb_trades(fam, PROTO[fam], "X0")})
    for i, fam in enumerate(FAMS):
        tr = _mb_trades(fam, PROTO[fam], "X0")
        by = defaultdict(float)
        for t in tr:
            by[t["entry_ts"][:7]] += float(t["net"])
        vals = [by.get(m, 0.0) for m in months]
        ax.bar(np.arange(len(months)) + (i - 1) * width, vals, width,
               label=f"{fam} (X0)")
    ax.set_xticks(range(len(months)), months, rotation=45)
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Результат по месяцам (режим B, протокольные стопы, X0)")
    ax.set_ylabel("net, RUB/share")
    ax.legend()
    ax.grid(alpha=0.3, axis="y")
    fig.savefig(CHARTS / "04_by_month.png", dpi=110)
    plt.close(fig)


def chart_variant_comparison():
    fig, axes = plt.subplots(1, 3, figsize=(16, 4.6), constrained_layout=True)
    for fam, ax in zip(FAMS, axes):
        vals = []
        for v in VARS:
            tr = _mb_trades(fam, PROTO[fam], v)
            vals.append(sum(float(t["net"]) for t in tr))
        colors = ["#7f8c8d" if v == "X0" else "#2980b9" for v in VARS]
        ax.bar(VARS, vals, color=colors)
        ax.axhline(0, color="k", lw=0.8)
        ax.set_title(f"{fam} — сравнение сопровождений (режим B, "
                     f"стоп {PROTO[fam]})")
        ax.set_ylabel("net, RUB/share")
        ax.grid(alpha=0.3, axis="y")
    fig.savefig(CHARTS / "05_variant_comparison.png", dpi=110)
    plt.close(fig)


def chart_stop_comparison():
    fig, axes = plt.subplots(1, 3, figsize=(16, 4.6), constrained_layout=True)
    for fam, ax in zip(FAMS, axes):
        vals = []
        for pol in STOPS:
            tr = _mb_trades(fam, pol, "X0")
            vals.append(sum(float(t["net"]) for t in tr))
        ax.bar(STOPS, vals, color=["#8e44ad", "#16a085", "#f39c12"])
        ax.axhline(0, color="k", lw=0.8)
        ax.set_title(f"{fam} — первоначальный стоп (режим B, X0)")
        ax.set_ylabel("net, RUB/share")
        ax.grid(alpha=0.3, axis="y")
    fig.savefig(CHARTS / "06_stop_comparison.png", dpi=110)
    plt.close(fig)


def chart_cost_sensitivity():
    p = RESULTS / "cost_stress" / "cost_curves_all.csv"
    if not p.exists():
        return
    rows = _read_csv(p)
    fig, ax = plt.subplots(figsize=(12, 5.5), constrained_layout=True)
    for r in rows:
        if r["variant"] != "X0":
            continue
        xs = [0.5, 1.0, 1.5, 2.0]
        ys = [_num(r["x0.5"]), _num(r["x1.0"]), _num(r["x1.5"]), _num(r["x2.0"])]
        ax.plot(xs, ys, marker="o", ms=4,
                label=f"{r['family']}/{r['stop']}")
    ax.axhline(0, color="k", lw=1)
    ax.set_xlabel("множитель издержек (комиссия 0.05% и слип 0.02% на сторону)")
    ax.set_ylabel("net, RUB/share")
    ax.set_title("Чувствительность к издержкам (режим B, X0, аналитическая "
                 "кривая по журналу сделок)")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)
    fig.savefig(CHARTS / "07_cost_sensitivity.png", dpi=110)
    plt.close(fig)


def chart_walk_forward():
    p = RESULTS / "walk_forward" / "walk_forward_picks.csv"
    if not p.exists():
        return
    rows = _read_csv(p)
    fig, ax = plt.subplots(figsize=(14, 5.2), constrained_layout=True)
    combos = sorted({(r["family"], r["stop"]) for r in rows})
    xs = np.arange(len(combos))
    for k in (0, 1, 2):
        vals = []
        for (fam, st) in combos:
            sel = [r for r in rows if r["family"] == fam and r["stop"] == st
                   and int(r["fold"]) == k]
            vals.append(_num(sel[0]["test_net"], 0) if sel else 0)
        ax.bar(xs + (k - 1) * 0.26, vals, 0.26, label=f"fold {k} (test)")
    ax.set_xticks(xs, [f"{f}/{s}" for f, s in combos], rotation=45, ha="right")
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Walk-forward: net на test-окне выбранной (замороженной "
                 "на val) конфигурации")
    ax.set_ylabel("net, RUB/share")
    ax.legend()
    ax.grid(alpha=0.3, axis="y")
    fig.savefig(CHARTS / "08_walk_forward_folds.png", dpi=110)
    plt.close(fig)


def chart_modeA_vs_modeB():
    fig, axes = plt.subplots(1, 2, figsize=(14, 4.6), constrained_layout=True)
    for fam, ax in zip(FAMS, axes[:1]):
        pass
    ax = axes[0]
    for fam in FAMS:
        a = []
        for v in VARS:
            p = RESULTS / "modeA" / f"trades_{fam}_{PROTO[fam]}_{v}.csv"
            if p.exists():
                a.append(sum(_num(t["net"], 0) for t in _read_csv(p)))
        ax.plot(VARS, a, marker="o", label=f"{fam} (режим A, виртуальные)")
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Режим A: сравнение сопровождений на одинаковых входах")
    ax.set_ylabel("net, RUB/share")
    ax.legend()
    ax.grid(alpha=0.3)
    ax = axes[1]
    for fam in FAMS:
        b = [sum(float(t["net"]) for t in _mb_trades(fam, PROTO[fam], v)) for v in VARS]
        ax.plot(VARS, b, marker="s", label=f"{fam} (режим B, последовательно)")
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Режим B: та же сетка сопровождений (последовательная торговля)")
    ax.set_ylabel("net, RUB/share")
    ax.legend()
    ax.grid(alpha=0.3)
    fig.savefig(CHARTS / "09_modeA_vs_modeB.png", dpi=110)
    plt.close(fig)


def chart_sensitivity_heat():
    p = RESULTS / "sensitivity" / "oat_neighbours.csv"
    if not p.exists():
        return
    rows = _read_csv(p)
    fig, axes = plt.subplots(1, 3, figsize=(16, 4.4), constrained_layout=True)
    combos = sorted({(r["family"], r["stop"], r["variant"]) for r in rows})
    # choose the 3 largest groups
    by_group = defaultdict(list)
    for r in rows:
        by_group[(r["family"], r["stop"], r["variant"])].append(r)
    top = sorted(by_group.items(), key=lambda kv: -len(kv[1]))[:3]
    for (key, rs), ax in zip(top, axes):
        labels = [f"{r['params'][:60]}…" if len(r["params"]) > 60
                  else r["params"] for r in rs]
        vals = [_num(r["net_pnl"], 0) for r in rs]
        colors = ["#27ae60" if _num(r["net_pnl"], 0) > 0 else "#c0392b"
                  for r in rs]
        ax.barh(range(len(vals)), vals, color=colors)
        ax.set_yticks(range(len(vals)),
                      [f"{i}:{l}" for i, l in enumerate(labels)], fontsize=6)
        ax.axvline(0, color="k", lw=0.8)
        ax.set_title(f"{key[0]}/{key[1]}/{key[2]}\n(центральный + соседние)")
        ax.grid(alpha=0.3, axis="x")
    fig.savefig(CHARTS / "10_param_sensitivity.png", dpi=110)
    plt.close(fig)


# ------------------------------------------------------------- trade detail charts
def _draw_trade(dd, t, fname, title, extra_notes=""):
    fig, ax = plt.subplots(figsize=(13, 5.4), constrained_layout=True)
    i0 = int(t["entry_batch_idx"]) if t.get("entry_batch_idx") else None
    if i0 is None:
        ts0 = datetime.fromisoformat(t["entry_ts"]).timestamp() * 1e6
        i0 = int(np.searchsorted(dd.ts_us, ts0))
    i1 = len(dd.ts_us) - 1
    if t.get("exit_ts"):
        ts1 = datetime.fromisoformat(t["exit_ts"]).timestamp() * 1e6
        i1 = int(np.searchsorted(dd.ts_us, ts1))
    lo = max(0, i0 - 400)
    hi = min(len(dd.ts_us) - 1, i1 + 400)
    xs = np.arange(lo, hi)
    ax.plot(xs, dd.price[lo:hi], lw=0.6, color="#555", label="цена (тики)")
    ax.axvline(i0, color="#2980b9", lw=1.4, ls="--")
    ax.annotate("вход", (i0, t["entry_price"]), color="#2980b9",
                fontsize=9, xytext=(i0, t["entry_price"] * 1.004))
    # initial stop from the entry moment only (never before activation)
    if t.get("initial_stop") is not None:
        ax.hlines(t["initial_stop"], i0, min(i1, hi), color="#c0392b",
                  lw=1.1, ls=":", label="первоначальный стоп")
    # stop path after each activation
    path = t.get("stop_path") or []
    for k, (ts_us, stop, typ) in enumerate(path):
        if ts_us is None:
            continue
        x = int(np.searchsorted(dd.ts_us, float(ts_us)))
        x2 = min(i1, hi)
        if x2 > x:
            ax.hlines(stop, x, x2, color="#8e44ad" if "TRAIL" in typ else "#e67e22",
                      lw=1.3, alpha=0.9,
                      label="стоп" if k == 1 else None)
    if t.get("be_ts"):
        x = int(np.searchsorted(dd.ts_us,
                                datetime.fromisoformat(t["be_ts"]).timestamp() * 1e6))
        ax.axvline(x, color="#f39c12", lw=1, ls="-.",
                   label="активация BE")
    if t.get("trail_ts"):
        x = int(np.searchsorted(dd.ts_us,
                                datetime.fromisoformat(t["trail_ts"]).timestamp() * 1e6))
        ax.axvline(x, color="#16a085", lw=1, ls="-.",
                   label="активация трейлинга")
    ax.axvline(i1, color="#c0392b", lw=1.4, ls="--")
    ax.annotate(f"выход: {t.get('exit_reason','')}", (i1, t["exit_price"]),
                color="#c0392b", fontsize=9,
                xytext=(i1 - 30, t["exit_price"] * 0.996))
    ax.set_title(title + extra_notes, fontsize=10)
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8, loc="best")
    fig.savefig(CHARTS / fname, dpi=110)
    plt.close(fig)


def _replay_with_path(fam, sig, pol, variant):
    dd = get_day(sig["day"])
    ctx = BarContext(dd, prior_trading_days(sig["day"], k=10))
    return replay_signal(dd, ctx, sig, pol, variant, {}, keep_path=True)


def chart_trade_details():
    """Categories per ТЗ §23: strong/ordinary winners, small/big losses,
    premature exits, wide-trail-worse / wide-trail-better."""
    made = 0
    for fam in FAMS:
        made += _details_one_family(fam)
    print(f"[charts] trade detail charts made: {made}")
    return made


def _details_one_family(fam):
    """Detail charts for ONE family (chunk unit)."""
    made = 0
    sigs = load_signals_csv(fam)
    pol = PROTO[fam]
    by_day = defaultdict(list)
    for s in sigs:
        by_day[s["day"]].append(s)
    pairs = []
    for day, day_sigs in sorted(by_day.items()):
        dd = get_day(day)
        ctx = BarContext(dd, prior_trading_days(day, k=10))
        for s in day_sigs:
            r0 = replay_signal(dd, ctx, s, pol, "X0", {}, keep_path=True)
            r2 = replay_signal(dd, ctx, s, pol, "C2", {}, keep_path=True)
            if r0 and r2 and r0.get("status") == "ok" \
                    and r2.get("status") == "ok":
                pairs.append((s, r0, r2))
    if not pairs:
        return 0
    worse = sorted([p for p in pairs if p[2]["net"] < p[1]["net"] - 0.5],
                   key=lambda p: p[1]["net"] - p[2]["net"])
    for s, r0, r2 in worse[:2]:
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_wide_trail_worse_{fam}.png",
                    f"Широкий трейлинг ХУЖЕ: {fam} {s['day']} "
                    f"X0 net={r0['net']:.2f} vs C2 net={r2['net']:.2f}")
        made += 1
    better = sorted([p for p in pairs if p[1]["net"] < p[2]["net"] - 0.5],
                    key=lambda p: p[2]["net"] - p[1]["net"])
    for s, r0, r2 in better[:2]:
        _draw_trade(get_day(s["day"]), r2,
                    f"t{made+1:02d}_wide_trail_better_{fam}.png",
                    f"Широкий трейлинг ЛУЧШЕ: {fam} {s['day']} "
                    f"C2 net={r2['net']:.2f} (X0 дал бы {r0['net']:.2f})")
        made += 1
    prem = [p for p in pairs
            if _num(p[1]["mfe_pct"], 0) >= 1.5
            and p[1]["net"] < 0.3 * p[1]["mfe_pct"] * p[1]["entry_price"] / 100]
    for s, r0, r2 in prem[:2]:
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_premature_exit_{fam}.png",
                    f"Преждевременный выход: {fam} {s['day']} "
                    f"MFE={r0['mfe_pct']:.2f}% -> net={r0['net']:.2f}")
        made += 1
    ok = sorted([p for p in pairs if p[1]["net"] > 0],
                key=lambda p: -p[1]["net"])
    strong = [p for p in ok if _num(p[1]["mfe_pct"], 0) >= 2.0]
    for s, r0, r2 in strong[:2]:
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_strong_winner_{fam}.png",
                    f"Сильная прибыльная: {fam} {s['day']} "
                    f"net={r0['net']:.2f} MFE={r0['mfe_pct']:.2f}%")
        made += 1
    if len(ok) > 6:
        s, r0, r2 = ok[len(ok) // 2]
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_ordinary_winner_{fam}.png",
                    f"Обычная прибыльная: {fam} {s['day']} net={r0['net']:.2f}")
        made += 1
    losses = sorted([p for p in pairs if p[1]["net"] <= 0],
                    key=lambda p: p[1]["net"])
    small = [p for p in losses if p[1]["net"] > -0.35]
    for s, r0, r2 in small[:1]:
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_small_loss_{fam}.png",
                    f"Небольшой убыток: {fam} {s['day']} net={r0['net']:.2f}")
        made += 1
    for s, r0, r2 in losses[:1]:
        _draw_trade(get_day(s["day"]), r0,
                    f"t{made+1:02d}_big_loss_{fam}.png",
                    f"Крупный убыток: {fam} {s['day']} net={r0['net']:.2f} "
                    f"MAE={r0['mae_pct']:.2f}%")
        made += 1
def run_compare_charts():
    CHARTS.mkdir(parents=True, exist_ok=True)
    chart_equity_and_dd()
    chart_distribution()
    chart_mfe_mae_capture()
    chart_by_month()
    chart_variant_comparison()
    chart_stop_comparison()
    chart_cost_sensitivity()
    chart_walk_forward()
    chart_modeA_vs_modeB()
    chart_sensitivity_heat()
    print(f"[charts] compare charts done; files: "
          f"{len(list(CHARTS.glob('*.png')))}")


def run_all_charts():
    run_compare_charts()
    n = chart_trade_details()
    print(f"[charts] done; total files: "
          f"{len(list(CHARTS.glob('*.png')))} (details: {n})")


if __name__ == "__main__":
    import sys as _sys
    _a = _sys.argv[1:]
    if not _a:
        run_compare_charts()
    elif _a[0] == "all":
        run_all_charts()
    elif _a[0] == "details" and len(_a) > 1:
        fam = _a[1]
        made = 0
        # run chart_trade_details restricted to one family: reuse internals
        import stages_charts as _sc
        made = _sc._details_one_family(fam)
        print(f"[charts] details {fam}: {made}")
    else:
        run_compare_charts()

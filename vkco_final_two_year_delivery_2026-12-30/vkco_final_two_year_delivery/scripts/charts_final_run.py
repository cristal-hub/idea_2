#!/usr/bin/env python3
"""Графики финального анализа (план §3: 4-6 графиков). Все подписи на
русском; шрифт DejaVu Sans (кириллица). Только чтение данных анализа.
Выход: results/final_run/charts/*.png."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parents[1]
AN = RESTORE / "results" / "final_run" / "analysis"
CH = RESTORE / "results" / "final_run" / "charts"
CFGS = ["F4_BST", "F4_BST_ATR", "F5_FIX08"]
COL = {"F4_BST": "#1f77b4", "F4_BST_ATR": "#d62728", "F5_FIX08": "#2ca02c"}
WINDOW_START, WINDOW_END = "2026-08-24", "2026-12-25"

plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def read_csv(name):
    with open(AN / name, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def shade_window(ax):
    x0 = datetime.strptime(WINDOW_START, "%Y-%m-%d")
    x1 = datetime.strptime(WINDOW_END, "%Y-%m-%d")
    ax.axvspan(x0, x1, color="#fff3cd", alpha=0.55, zorder=0)


def main() -> int:
    CH.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------ 1. equity curves
    daily = read_csv("daily_pnl.csv")
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 9), sharex=False,
                             constrained_layout=True)
    for ax, cfg in zip(axes, CFGS):
        rows = [r for r in daily if r["config"] == cfg and
                r["arm"] == "v622"]
        rows.sort(key=lambda r: r["day"])
        days = [datetime.strptime(r["day"], "%Y-%m-%d") for r in rows]
        eq = np.cumsum([float(r["net_pnl"]) for r in rows])
        ax.plot(days, eq, color=COL[cfg], lw=1.4,
                label="Кумулятивный Net, плечо v622 (X1)")
        shade_window(ax)
        ax.axhline(0, color="#999", lw=0.6)
        ax.set_title(f"{cfg}: кумулятивный Net по дням (оцениваемая "
                     f"выборка 491 день; жёлтая зона — окно W 81 день)")
        ax.set_ylabel("Net, RUB/акцию")
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m.%Y"))
        ax.legend(loc="upper left", fontsize=8)
    fig.savefig(CH / "1_equity_curves.png", dpi=150)
    plt.close(fig)

    # ------------------------------------------------ 2. monthly net
    monthly = read_csv("monthly_summary.csv")
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 9), sharex=True,
                             constrained_layout=True)
    for ax, cfg in zip(axes, CFGS):
        rows = [r for r in monthly if r["config"] == cfg and
                r["arm"] == "v622"]
        months = [r["month"] for r in rows]
        nets = [float(r["net_pnl"]) for r in rows]
        colors = ["#2ca02c" if x >= 0 else "#d62728" for x in nets]
        ax.bar(range(len(months)), nets, color=colors)
        ax.set_xticks(range(len(months)))
        ax.set_xticklabels(months, rotation=60, fontsize=7)
        ax.axhline(0, color="#999", lw=0.6)
        ax.set_title(f"{cfg}: Net по месяцам (плечо v622)")
        ax.set_ylabel("Net, RUB/акцию")
    fig.savefig(CH / "2_monthly_net.png", dpi=150)
    plt.close(fig)

    # --------------------------------------- 3. daily PnL distributions
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 9), sharex=False,
                             constrained_layout=True)
    for ax, cfg in zip(axes, CFGS):
        w = [float(r["net_pnl"]) for r in daily
             if r["config"] == cfg and r["arm"] == "v622"
             and r["segment"] == "W"]
        r_ = [float(r["net_pnl"]) for r in daily
              if r["config"] == cfg and r["arm"] == "v622"
              and r["segment"] == "R"]
        lo = min(min(w), min(r_))
        hi = max(max(w), max(r_))
        bins = np.linspace(lo, hi, 41)
        ax.hist(r_, bins=bins, color="#d62728", alpha=0.55,
                label=f"R (остаток, {len(r_)} дн.)")
        ax.hist(w, bins=bins, color="#1f77b4", alpha=0.55,
                label=f"W (окно, {len(w)} дн.)")
        ax.axvline(np.mean(w), color="#1f77b4", ls="--", lw=1)
        ax.axvline(np.mean(r_), color="#d62728", ls="--", lw=1)
        ax.set_title(f"{cfg}: распределение дневного Net, W vs R "
                     f"(пунктир — средние)")
        ax.set_ylabel("дней")
        ax.legend(fontsize=8)
    fig.savefig(CH / "3_daily_pnl_distributions.png", dpi=150)
    plt.close(fig)

    # ------------------------------------------------ 4. concentration
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.6),
                             constrained_layout=True)
    tl = {}
    trades_csv = {}
    # rebuild trade lists from chunks via daily files is insufficient for
    # trade-level concentration; use day-level concentration (days)
    for ax, seg, title in ((axes[0], "W", "Окно W (81 дн.)"),
                           (axes[1], "R", "Остаток R (410 дн.)")):
        for cfg in CFGS:
            rows = [float(r["net_pnl"]) for r in daily
                    if r["config"] == cfg and r["arm"] == "v622"
                    and r["segment"] == seg]
            pos = sorted((x for x in rows if x > 0), reverse=True)
            tot = sum(pos)
            if tot <= 0:
                continue
            cum = np.cumsum(pos) / tot
            ax.plot(range(1, len(cum) + 1), cum * 100, color=COL[cfg],
                    label=cfg)
        ax.axhline(50, color="#999", lw=0.7, ls="--")
        ax.axhline(80, color="#999", lw=0.7, ls="--")
        ax.set_xlabel("лучшие дни (по Net), шт.")
        ax.set_ylabel("% положительного Net")
        ax.set_title(f"Концентрация прибыли: {title}")
        ax.set_xlim(0, 40)
        ax.legend(fontsize=8)
    fig.savefig(CH / "4_concentration.png", dpi=150)
    plt.close(fig)

    # ------------------------------------------------ 5. rolling PF
    roll = read_csv("rolling_windows.csv")
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 9), sharex=True,
                             constrained_layout=True)
    for ax, cfg in zip(axes, CFGS):
        for wlen, ls in ((21, "-"), (42, "--"), (63, ":")):
            rows = [r for r in roll if r["config"] == cfg and
                    int(r["window_days"]) == wlen]
            xs = [datetime.strptime(r["end_day"], "%Y-%m-%d") for r in rows]
            ys = [float(r["pf"]) if r["pf"] not in ("n/a",) else np.nan
                  for r in rows]
            ax.plot(xs, ys, ls=ls, lw=1.2, label=f"скольз. {wlen} дн.")
        shade_window(ax)
        ax.axhline(1.0, color="#999", lw=0.7)
        ax.set_title(f"{cfg}: скользящий PF (21/42/63 торговых дня, "
                     f"шаг 5)")
        ax.set_ylabel("PF")
        ax.legend(fontsize=8, loc="upper left")
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m.%Y"))
    fig.savefig(CH / "5_rolling_pf.png", dpi=150)
    plt.close(fig)

    # ------------------------------------------------ 6. intraday profile
    intra = read_csv("intraday_profile.csv")
    fig, axes = plt.subplots(3, 1, figsize=(10.5, 9), sharex=True,
                             constrained_layout=True)
    for ax, cfg in zip(axes, CFGS):
        for seg, color, lbl in (("W", "#1f77b4", "W (окно)"),
                                ("R", "#d62728", "R (остаток)")):
            rows = {int(r["entry_hour_msk"]):
                    (float(r["net_pnl"]), int(r["trades"]))
                    for r in intra
                    if r["config"] == cfg and r["segment"] == seg}
            hs = sorted(rows)
            ax.bar([h + (-0.2 if seg == "W" else 0.2) for h in hs],
                   [rows[h][0] for h in hs],
                   width=0.4, color=color, alpha=0.75, label=lbl)
        ax.axhline(0, color="#999", lw=0.6)
        ax.set_title(f"{cfg}: Net по часу входа (MSK), W vs R")
        ax.set_ylabel("Net, RUB/акцию")
        ax.legend(fontsize=8)
    axes[-1].set_xlabel("час входа, MSK")
    fig.savefig(CH / "6_intraday_profile.png", dpi=150)
    plt.close(fig)

    print("[charts] done ->", CH, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

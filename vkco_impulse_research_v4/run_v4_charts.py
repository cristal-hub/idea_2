"""Stage 17 charts: best/worst trades of the final configs with MST/BST/SL/
BE/TS annotations, plus equity curves and manual-coverage bars.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from common import REPO_ROOT, CHARTS, REPORTS, MANUAL, msk, load_day_rows
from features import build_day_features
from vkco_strategy_tester_v3 import load_config

CFG = load_config(REPO_ROOT / "vkco_tester_v3_config.json")
plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False


def read_csv_rows(p):
    with p.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def trade_chart(trade_row, title_suffix, fname, window_before_min=60,
                window_after_min=15):
    day = trade_row["day"]
    cid = trade_row["config_id"]
    feats = build_day_features(day, CFG)
    ent = datetime.fromisoformat(trade_row["entry_time"])
    ex = datetime.fromisoformat(trade_row["exit_time"]) if trade_row["exit_time"] else ent
    lo = msk(ent).replace(tzinfo=None) - timedelta(minutes=window_before_min)
    hi = msk(ex).replace(tzinfo=None) + timedelta(minutes=window_after_min)

    candles = [c for c in feats.eng.candles if lo <= c["minute"] <= hi]
    idx_of = {c["idx"]: i for i, c in enumerate(candles)}
    xs = list(range(len(candles)))
    closes = [c["close"] for c in candles]
    mins = [c["minute"].strftime("%H:%M") for c in candles]

    mst_line = [feats.c_mst_line[c["idx"]] for c in candles]
    bst_line = [feats.c_bst_line[c["idx"]] for c in candles]
    hist = [feats.c_hist[c["idx"]] or 0 for c in candles]
    vol = [feats.c_vol[c["idx"]] for c in candles]

    # trade row index markers
    def tpos(iso):
        t = msk(datetime.fromisoformat(iso)).replace(second=0, microsecond=0, tzinfo=None)
        for i, c in enumerate(candles):
            if c["minute"] == t:
                return i
        return None

    ent_i = tpos(trade_row["entry_time"])
    ex_i = tpos(trade_row["exit_time"]) if trade_row["exit_time"] else None

    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(14, 9), sharex=True,
                                        gridspec_kw={"height_ratios": [3, 1, 1]},
                                        constrained_layout=True)
    ax1.plot(xs, closes, color="#222", lw=1.2, label="Цена (close 1м)")
    ax1.plot(xs, mst_line, color="#1565c0", lw=1.0, label="MST (20/4), закрытые свечи")
    ax1.plot(xs, bst_line, color="#c2185b", lw=1.0, label="BST (10/3), закрытые свечи")
    if trade_row.get("initial_stop"):
        ax1.axhline(float(trade_row["initial_stop"]), color="#e53935", ls="--", lw=1.0,
                    label=f"Стоп начальный {float(trade_row['initial_stop']):.2f}")
    if trade_row.get("final_stop_price"):
        ax1.axhline(float(trade_row["final_stop_price"]), color="#fb8c00", ls=":", lw=1.0,
                    label=f"Стоп финальный {float(trade_row['final_stop_price']):.2f}")
    if ent_i is not None:
        ax1.axvline(ent_i, color="#2e7d32", lw=1.2, alpha=0.8)
        ax1.scatter([ent_i], [float(trade_row["entry_price"])], marker="^", s=90,
                    color="#2e7d32", zorder=5, label=f"Вход {float(trade_row['entry_price']):.2f}")
        ax1.annotate(f"вход: {trade_row.get('trigger','')}", (ent_i, float(trade_row["entry_price"])),
                     textcoords="offset points", xytext=(6, 10), fontsize=8)
    if ex_i is not None and trade_row.get("exit_price"):
        ax1.scatter([ex_i], [float(trade_row["exit_price"])], marker="x", s=90,
                    color="#6a1b9a", zorder=5,
                    label=f"Выход {trade_row['exit_reason']} {float(trade_row['exit_price']):.2f}")
    ax1.set_title(f"{cid} — {day}  {title_suffix}  net={float(trade_row['net_pnl_per_share']):+.3f} п.ц.")
    ax1.legend(fontsize=8, loc="best")
    ax1.grid(alpha=0.3)

    ax2.bar(xs, vol, color="#90a4ae", width=0.8)
    ax2.set_ylabel("Объём")
    ax2.grid(alpha=0.3)

    ax3.bar(xs, hist, color=["#2e7d32" if h >= 0 else "#c62828" for h in hist], width=0.8)
    ax3.set_ylabel("MACD hist")
    ax3.grid(alpha=0.3)
    step = max(1, len(mins) // 12)
    ax3.set_xticks(xs[::step])
    ax3.set_xticklabels(mins[::step], rotation=45, fontsize=8)
    out = CHARTS / fname
    fig.savefig(out, dpi=130)
    plt.close(fig)
    return out


def main() -> int:
    trades = read_csv_rows(REPORTS / "all_trades.csv")
    final_ids = [t for t in trades if t["config_id"].endswith("_filt_oos")
                 or t["config_id"] == "V3_baseline"]
    # best and worst per final config (OOS)
    made = []
    for cid in sorted({t["config_id"] for t in final_ids}):
        sub = [t for t in final_ids
               if t["config_id"] == cid and t["exit_reason"] not in ("SESSION_END_UNFILLED", "OPEN_AT_DATA_END")]
        if not sub:
            continue
        best = max(sub, key=lambda t: float(t["net_pnl_per_share"]))
        worst = min(sub, key=lambda t: float(t["net_pnl_per_share"]))
        for t, tag in ((best, "лучший вход"), (worst, "худший вход")):
            fn = f"trade_{cid[:40]}_{tag.replace(' ','_')}.png"
            made.append((trade_chart(t, tag, fn), cid, tag,
                         float(t["net_pnl_per_share"])))
    print(f"trade charts: {len(made)}")

    # equity curves across dev/val/oos for final configs + V3 baseline,
    # aligned to the GLOBAL day index (all 89 days)
    daily = read_csv_rows(REPORTS / "daily_results.csv")
    fig, ax = plt.subplots(figsize=(13, 6), constrained_layout=True)
    all_days = sorted({r["day"] for r in daily})
    x_of = {d: i for i, d in enumerate(all_days)}
    n_dev, n_val = 53, 18
    for r in daily:
        r["_net"] = float(r["net_pnl"] or 0)
    want = {"A_Pmst_macd_combo_vwap-above_adx-adx_rising_filt": "A_Pmst_macd+VWAP+ADX-rising",
            "A_Pmst_macd_adx-adx_rising_filt": "A_Pmst_macd+ADX-rising",
            "A_Pmst_macd_vwap-above_filt": "A_Pmst_macd+VWAP above",
            "F_nolow_brk_adx-adx25_filt": "F_nolow_brk+ADX25",
            "V3_baseline": "V3 baseline"}
    for base_id, label in want.items():
        rows = [r for r in daily
                if (r["config_id"] == base_id
                    or r["config_id"] == base_id + "_oos"
                    or r["config_id"] == base_id + "_val")]
        by_day = defaultdict(float)
        for r in rows:
            by_day[r["day"]] += r["_net"]
        cum, xs_, ys_ = 0.0, [], []
        for d in all_days:
            cum += by_day.get(d, 0.0)
            xs_.append(x_of[d])
            ys_.append(cum)
        ax.plot(xs_, ys_, lw=1.4, label=label)
    ax.axvline(n_dev - 0.5, color="#888", ls="--", lw=1)
    ax.axvline(n_dev + n_val - 0.5, color="#888", ls="--", lw=1)
    ymax = ax.get_ylim()[1]
    ax.text(n_dev / 2, ymax * 0.93, "development", ha="center", fontsize=9)
    ax.text(n_dev + n_val / 2, ymax * 0.93, "validation", ha="center", fontsize=9)
    ax.text(n_dev + n_val + 9, ymax * 0.93, "OOS", ha="center", fontsize=9)
    ax.set_title("Кумулятивный net PnL по календарю торговых дней (по 1 п.ц. на сделку)")
    ax.set_xlabel("торговые дни 2026-08-24 .. 2026-12-25 (89 полных дней)")
    ax.set_ylabel("пункты цены")
    ax.legend(fontsize=8, loc="lower left")
    ax.grid(alpha=0.3)
    eq = CHARTS / "equity_curves_final.png"
    fig.savefig(eq, dpi=130)
    plt.close(fig)
    print(f"equity chart: {eq.name}")

    # manual coverage bars
    comp = read_csv_rows(REPORTS / "manual_entry_comparison.csv")
    fams = sorted({r["family"] for r in comp})
    cover = []
    for fam in fams:
        mvs = {r["movement_id"] for r in comp if r["family"] == fam and r["entered_in_window"] == "1"}
        cover.append(len(mvs))
    fig, ax = plt.subplots(figsize=(9, 4.5), constrained_layout=True)
    ax.bar(fams, cover, color="#1565c0")
    ax.axhline(10, color="#888", ls="--", lw=1)
    ax.set_title("Покрытие 10 ручных входов (окно -30/+15 мин) по семействам")
    ax.set_ylabel("движений с входом (из 10)")
    ax.grid(alpha=0.3, axis="y")
    mc = CHARTS / "manual_coverage.png"
    fig.savefig(mc, dpi=130)
    plt.close(fig)
    print(f"manual coverage chart: {mc.name}")

    # false-entry reasons bar
    fe = read_csv_rows(REPORTS / "false_entries_analysis.csv")
    losers = [r for r in fe if r["false_reason"] != "not_losing"]
    from collections import Counter
    cnt = Counter(r["false_reason"] for r in losers)
    fig, ax = plt.subplots(figsize=(10, 4.5), constrained_layout=True)
    names = [k for k, _ in cnt.most_common()]
    vals = [cnt[k] for k in names]
    ax.bar(names, vals, color="#c62828")
    ax.set_title("Причины убыточных сделок (формальная классификация, все конфигурации и прогоны)")
    ax.set_ylabel("сделок")
    ax.grid(alpha=0.3, axis="y")
    for i, v in enumerate(vals):
        ax.text(i, v, str(v), ha="center", va="bottom", fontsize=8)
    plt.setp(ax.get_xticklabels(), rotation=30, ha="right", fontsize=8)
    fb = CHARTS / "false_entry_reasons.png"
    fig.savefig(fb, dpi=130)
    plt.close(fig)
    print(f"false entry chart: {fb.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

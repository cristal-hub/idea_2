"""Charts for V5 research:
- 10 manual entry charts (price, BST/MST lines at flips, MACD, mid line,
  manual entry/exit, robot first-permitted entry, actual robot entry, initial SL)
- trailing comparison charts (same trade under several trailings)
- equity curves dev/val/OOS for key variants.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
fm.fontManager.addfont('/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf')
import matplotlib.pyplot as plt
plt.rcParams['font.sans-serif'] = ['Noto Sans SC', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, load_ticks  # noqa: E402
import engine.stage2_reconstruct as s2  # noqa: E402

MOVES = s2.MOVES
charts = V5 / "charts"
charts.mkdir(exist_ok=True)


def build_manual_chart(mid_):
    day, t_entry, px_entry, t_exit, px_exit = MOVES[mid_]
    warm = s2.prior_trading_days(day, k=10)
    ticks, snaps = s2.replay_with_snapshots(day, warm)
    entry_dt = datetime.fromisoformat(f"{day} {t_entry}").replace(tzinfo=MSK)
    exit_dt = datetime.fromisoformat(f"{day} {t_exit}").replace(tzinfo=MSK)
    lo = entry_dt - timedelta(minutes=30)
    hi = max(entry_dt + timedelta(minutes=15), exit_dt + timedelta(minutes=2))
    # aggregated per-batch points in window
    pts = [(s["ts_msk"], s["price"]) for s in snaps if lo <= s["ts_msk"] <= hi]
    bst_line_pts = [(s["ts_msk"], s["bst_line"]) for s in snaps
                    if lo <= s["ts_msk"] <= hi and s["bst_line"]]
    mst_line_pts = [(s["ts_msk"], s["mst_line"]) for s in snaps
                    if lo <= s["ts_msk"] <= hi and s["mst_line"]]
    macd_pts = [(s["ts_msk"], s["macd"] - s["signal"]) for s in snaps
                if lo <= s["ts_msk"] <= hi]
    # robot info from reconstruction csv
    with (V5 / "reports" / "manual_10_reconstruction.csv").open(newline="", encoding="utf-8-sig") as f:
        recon = {r["movement_id"]: r for r in csv.DictReader(f)}
    r = recon[mid_]
    fig, axes = plt.subplots(3, 1, figsize=(13, 9), sharex=True,
                             gridspec_kw={"height_ratios": [3, 1, 1]},
                             constrained_layout=True)
    ax = axes[0]
    ax.plot([p[0] for p in pts], [p[1] for p in pts], lw=0.5, color="0.4", label="цена (тики)")
    ax.plot([p[0] for p in bst_line_pts], [p[1] for p in bst_line_pts], lw=1.0,
            color="magenta", label="BST 10/3")
    ax.plot([p[0] for p in mst_line_pts], [p[1] for p in mst_line_pts], lw=1.0,
            color="tab:blue", label="MST 20/4")
    # mid of the flip candle: from flip event snapshot
    flip_t = r.get("bst_flip_at_entry_window") or r.get("last_bst_flip_up_before")
    if flip_t:
        fdt = datetime.fromisoformat(flip_t)
        fsn = None
        for s in snaps:
            if s["ts_msk"] == fdt:
                fsn = s
                break
        if fsn:
            mid_val = (fsn["bar_high"] + fsn["bar_low"]) / 2
            ax.hlines(mid_val, fsn["ts_msk"], fsn["ts_msk"] + timedelta(minutes=1),
                      color="green", lw=2.5)
            ax.annotate("середина свечи BST", (fsn["ts_msk"], mid_val),
                        textcoords="offset points", xytext=(10, 8), color="green", fontsize=8)
    ax.axvline(entry_dt, color="red", lw=1, ls="--")
    ax.annotate(f"ручной вход {px_entry}", (entry_dt, px_entry), color="red", fontsize=9,
                textcoords="offset points", xytext=(8, 10))
    if r.get("first_all_conditions_time"):
        fdt = datetime.fromisoformat(r["first_all_conditions_time"])
        fp = float(r["first_all_conditions_price"])
        ax.plot([fdt], [fp], marker="^", color="orange", ms=9)
        ax.annotate("1-й допустимый вход (A)", (fdt, fp), color="orange", fontsize=8,
                    textcoords="offset points", xytext=(8, -14))
    if r.get("robot_variantA_entry_near"):
        rdt = datetime.fromisoformat(r["robot_variantA_entry_near"])
        rp = float(r["robot_variantA_entry_price_near"])
        ax.plot([rdt], [rp], marker="*", color="purple", ms=12)
        ax.annotate("вход робота A", (rdt, rp), color="purple", fontsize=8,
                    textcoords="offset points", xytext=(8, 16))
    # manual exit
    ax.axvline(exit_dt, color="darkred", lw=0.8, ls=":")
    ax.annotate(f"ручной выход {px_exit}", (exit_dt, float(px_exit)), color="darkred",
                fontsize=8, textcoords="offset points", xytext=(-70, 12))
    ax.set_title(f"{mid_}: {day} {t_entry} MSK — ручной вход {px_entry}, "
                 f"выход {px_exit} (terminal-parity реплей V5)")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.3)
    axes[1].plot([p[0] for p in macd_pts], [p[1] for p in macd_pts], lw=0.7, color="tab:green")
    axes[1].axhline(0, color="k", lw=0.5)
    axes[1].set_ylabel("MACD−sig")
    axes[1].grid(alpha=0.3)
    axes[2].plot([p[0] for p in pts], [p[1] for p in pts], lw=0.5, color="0.5")
    axes[2].set_xlim(lo, hi)
    axes[2].set_title("зум входа")
    axes[2].grid(alpha=0.3)
    for a in axes:
        a.tick_params(axis="x", rotation=20)
    out = charts / f"manual_{mid_}.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def build_trailing_chart():
    details = list(csv.DictReader((V5 / "trailing_research" /
                                   "trailing_trade_details.csv").open(newline="", encoding="utf-8-sig")))
    # pick movements with meaningful MFE: M5, M8, M1, M3 and the M4 stop-out case
    focus = ["M4", "M5", "M8", "M1", "M3"]
    variants = ["T0_v3", "T1_0.4pp", "T1_1.5pp", "T3_atr1.5", "T4_struct5", "T5_hybrid"]
    fig, axes = plt.subplots(1, len(focus), figsize=(4.2 * len(focus), 4.6),
                             constrained_layout=True)
    data = {(d["movement_id"], d["variant"]): d for d in details}
    for ax, mid_ in zip(axes, focus):
        vals = []
        for v in variants:
            d = data.get((mid_, v))
            vals.append(float(d["net"]) if d else None)
        colors = ["tab:gray", "tab:green", "tab:red", "tab:orange", "tab:blue", "tab:purple"]
        bars = ax.bar(range(len(variants)), [v if v is not None else 0 for v in vals], color=colors)
        ax.set_xticks(range(len(variants)))
        ax.set_xticklabels([v.replace("_", "\n") for v in variants], fontsize=6.5)
        ax.axhline(0, color="k", lw=0.8)
        ax.set_title(f"{mid_}\n(ручной результат: {manual_result(mid_)})", fontsize=9)
        ax.grid(alpha=0.3, axis="y")
        for b, v in zip(bars, vals):
            if v is not None:
                ax.annotate(f"{v:+.2f}", (b.get_x() + b.get_width() / 2, v),
                            ha="center", va="bottom" if v >= 0 else "top", fontsize=6.5)
    fig.suptitle("Сравнение трейлингов на одинаковых входах (net, п.ц. на акцию)")
    out = charts / "trailing_comparison_bars.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def manual_result(mid_):
    _, _, px_in, _, px_out = MOVES[mid_]
    return f"{px_in}→{px_out} ({(px_out - px_in):+.2f} п.ц.)"


def build_equity_charts():
    trades = list(csv.DictReader((V5 / "reports" / "all_trades.csv").open(
        newline="", encoding="utf-8-sig")))
    fig, axes = plt.subplots(1, 3, figsize=(15, 4), constrained_layout=True)
    for ax, split in zip(axes, ("dev", "validation", "oos")):
        for variant, color in (("A", "tab:blue"), ("B", "tab:orange"), ("E3", "tab:green"), ("F", "tab:red")):
            rows = [t for t in trades if t["split"] == split and t["variant"] == variant]
            if not rows:
                continue
            rows.sort(key=lambda t: t["entry_time"])
            cum = []
            s = 0.0
            for t in rows:
                s += float(t["net_pnl"])
                cum.append(s)
            ax.plot(range(1, len(cum) + 1), cum, label=variant, lw=1.1, color=color)
        ax.axhline(0, color="k", lw=0.6)
        ax.set_title(f"{split}")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle("Кривые накопленного PnL по выборкам (net, п.ц.)")
    out = charts / "equity_curves.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def main():
    outs = []
    for mid_ in MOVES:
        outs.append(build_manual_chart(mid_))
        print("chart:", mid_)
    outs.append(build_trailing_chart())
    outs.append(build_equity_charts())
    print("charts:", len(outs))


if __name__ == "__main__":
    main()

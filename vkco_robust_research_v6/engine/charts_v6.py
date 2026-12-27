"""Charts for V6: fold equity curves, family val/test heatmap, trailing comparison."""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm
fm.fontManager.addfont('/usr/share/fonts/truetype/chinese/NotoSansSC-Regular.ttf')
import matplotlib.pyplot as plt
plt.rcParams['font.sans-serif'] = ['Noto Sans SC', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

ROOT = Path(__file__).resolve().parents[2]
V6 = ROOT / "vkco_robust_research_v6"
charts = V6 / "charts"
charts.mkdir(exist_ok=True)


def equity_by_fold():
    picks = list(csv.DictReader((V6 / "results" / "fold_picks.csv").open(newline="", encoding="utf-8-sig")))
    fig, axes = plt.subplots(1, len(picks), figsize=(5 * len(picks), 4),
                             constrained_layout=True)
    if len(picks) == 1:
        axes = [axes]
    for ax, p in zip(axes, picks):
        cid = p["picked_config"].replace("/", "_")
        f = V6 / "results" / f"trades_{cid}.csv"
        if not f.exists():
            continue
        rows = [r for r in csv.DictReader(f.open(newline="", encoding="utf-8-sig"))
                if r["segment"] == "test"]
        rows.sort(key=lambda r: r["entry_time"])
        cum = []
        s = 0.0
        for r in rows:
            s += float(r["net"])
            cum.append(s)
        ax.plot(range(1, len(cum) + 1), cum, marker=".", ms=3, lw=1)
        ax.axhline(0, color="k", lw=0.6)
        ax.set_title(f"фолд {p['fold']}: {p['picked_config']}\nval {p['val_net']} → test {p['test_net']}",
                     fontsize=9)
        ax.grid(alpha=0.3)
        ax.set_xlabel("сделка (test)")
        ax.set_ylabel("накопл. net, п.ц.")
    fig.suptitle("Walk-forward: замороженные выборы по фолдам (только test)")
    out = charts / "fold_equity.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def family_heatmap():
    fm = list(csv.DictReader((V6 / "results" / "fold_metrics.csv").open(newline="", encoding="utf-8-sig")))
    cfgs = sorted({r["config"] for r in fm})
    val = {r["config"]: sum(float(x["net"]) for x in fm
                            if x["config"] == r["config"] and x["segment"] == "val")
           for r in fm}
    test = {r["config"]: sum(float(x["net"]) for x in fm
                             if x["config"] == r["config"] and x["segment"] == "test")
            for r in fm}
    fig, ax = plt.subplots(figsize=(9, max(6, 0.22 * len(cfgs))), constrained_layout=True)
    ys = range(len(cfgs))
    colors = []
    for c in cfgs:
        v, t = val[c], test[c]
        colors.append(1 if (v > 0 and t > 0) else 0)
    ax.barh(list(ys), [val[c] for c in cfgs], color="tab:blue", label="val net")
    ax.barh(list(ys), [test[c] for c in cfgs], color="tab:orange", alpha=0.6,
            left=[0]*len(cfgs), label="test net")
    ax.set_yticks(list(ys))
    ax.set_yticklabels(cfgs, fontsize=7)
    ax.axvline(0, color="k", lw=0.8)
    ax.legend(fontsize=8)
    ax.set_title("Суммарный net по фолдам: validation vs test (все 35 конфигураций)")
    ax.grid(alpha=0.3, axis="x")
    out = charts / "family_val_test.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def trailing_chart():
    f = V6 / "results" / "trailing_same_entries.csv"
    if not f.exists():
        return None
    rows = list(csv.DictReader(f.open(newline="", encoding="utf-8-sig")))
    agg = defaultdict(float)
    cnt = defaultdict(int)
    for r in rows:
        agg[r["trail"]] += float(r["net"])
        cnt[r["trail"]] += 1
    variants = ["X0", "C1", "C2", "A1", "A2", "A3", "S1"]
    fig, ax = plt.subplots(figsize=(8, 4.5), constrained_layout=True)
    nets = [agg.get(v, 0.0) for v in variants]
    bars = ax.bar(variants, nets, color=["tab:gray", "tab:green", "tab:olive",
                                         "tab:orange", "tab:red", "tab:pink", "tab:blue"])
    ax.axhline(0, color="k", lw=0.8)
    for b, v in zip(bars, nets):
        ax.annotate(f"{v:+.1f}", (b.get_x() + b.get_width() / 2, v),
                    ha="center", va="bottom" if v >= 0 else "top", fontsize=8)
    ax.set_title("Трейлинги на одинаковых входах (первый F1-сигнал дня, 81 день)")
    ax.set_ylabel("net, п.ц. на акцию")
    ax.grid(alpha=0.3, axis="y")
    out = charts / "trailing_comparison.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def main():
    outs = [equity_by_fold(), family_heatmap()]
    t = trailing_chart()
    if t:
        outs.append(t)
    from PIL import Image
    for o in outs:
        im = Image.open(o).convert("L")
        h = im.histogram()
        print(o.name, im.size, "non-white", round(1 - h[255] / sum(h), 3))


if __name__ == "__main__":
    main()

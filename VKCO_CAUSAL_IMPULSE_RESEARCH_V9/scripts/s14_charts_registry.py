"""V9 s14 — mandatory charts + hypothesis registry (stage T)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHARTS_DIR, CONFIGS, CONFIG_LABEL, CSV_DIR, VERIF_DIR,
                       V9_DIR, dump_json, log, read_csv, write_csv)

plt.rcParams.update({"figure.dpi": 110, "axes.grid": True,
                     "grid.alpha": 0.3, "font.size": 9})


def save(fig, name):
    fig.tight_layout()
    fig.savefig(CHARTS_DIR / f"{name}.png")
    plt.close(fig)


def main() -> int:
    ext = VERIF_DIR / "external_reference"

    # 01/02 equity + drawdown (W, exact)
    fig, ax = plt.subplots(figsize=(11, 5))
    fig2, ax2 = plt.subplots(figsize=(11, 4))
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades = sorted(read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv"),
                        key=lambda t: t["exit_ts"])
        eq = np.cumsum([float(t["net"]) for t in trades])
        xs = np.arange(len(eq))
        ax.plot(xs, eq, label=cfg)
        peak = np.maximum.accumulate(eq)
        ax2.plot(xs, eq - peak, label=cfg)
    ax.set_title("Equity (Net, руб/акцию), окно W 2026-08-24..2026-12-25, "
                 "тик-точное воспроизведение")
    ax.set_xlabel("сделка №")
    ax.set_ylabel("руб")
    ax.legend()
    save(fig, "01_equity_baseline")
    ax2.set_title("Drawdown по сделкам (руб)")
    ax2.legend()
    save(fig2, "02_drawdown_baseline")

    # 03 impulse amplitudes
    cat = read_csv(CSV_DIR / "impulse_catalog.csv")
    fig, ax = plt.subplots(figsize=(10, 4.5))
    for seg, col in (("W", "tab:green"), ("R", "tab:red")):
        amps = [float(r["amplitude_pct"]) for r in cat if r["segment"] == seg]
        ax.hist(amps, bins=60, alpha=0.5, label=f"{seg} (n={len(amps)})",
                color=col)
    ax.set_yscale("log")
    ax.set_xlabel("амплитуда волны по close, %")
    ax.set_ylabel("число волн (лог)")
    ax.set_title("Распределение амплитуд импульсов (метод W1, 491 день)")
    ax.legend()
    save(fig, "03_impulse_amplitudes")

    # 04 coverage
    cov = read_csv(CSV_DIR / "impulse_coverage.csv")
    big = [r for r in cov if float(r["threshold_pct"]) >= 1.0]
    classes = ["C1_early", "C2_delayed", "C3_late", "C4_missed", "C5_blocked",
               "C6_early_exit", "C7_held"]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    w = 0.38
    xs = np.arange(len(classes))
    for k, (seg, off) in enumerate((("W", -w / 2), ("R", w / 2))):
        cnt = defaultdict(int)
        for r in big:
            if r["segment"] == seg:
                cnt[r["class"]] += 1
        ys = [cnt[c] for c in classes]
        ax.bar(xs + off, ys, width=w, label=seg)
    ax.set_xticks(xs)
    ax.set_xticklabels([c.split("_")[0] for c in classes])
    ax.set_title("Покрытие импульсов >=1%: классы C1..C7 (W=тик, R=свечи-прокси)")
    ax.set_ylabel("импульсов (по 3 конфигам)")
    ax.legend()
    save(fig, "04_impulse_coverage")

    # 05 missed reasons (W >=1%)
    rr = read_csv(CSV_DIR / "missed_impulse_reasons.csv")
    reasons = defaultdict(int)
    for r in rr:
        if r["segment"] == "W" and float(r["threshold_pct"]) >= 1.0:
            reasons[r["primary_reason"]] += 1
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.barh(list(reasons), list(reasons.values()))
    ax.set_title("Причины пропусков (W, импульсы >=1%, тик-уровень)")
    ax.set_xlabel("случаев")
    save(fig, "05_missed_reasons")

    # 06 delays
    d = read_csv(CSV_DIR / "entry_delay.csv")
    tot = [float(r["delay_base_to_entry_sec"]) / 60 for r in d]
    amps = [float(r["amp_passed_at_signal_pct"]) for r in d
            if r.get("amp_passed_at_signal_pct") not in ("", None)]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    axes[0].hist(tot, bins=40)
    axes[0].set_title("Задержка входа (основание->вход), мин")
    axes[1].hist(amps, bins=40)
    axes[1].set_title("Пройдено амплитуды к сигналу, %")
    save(fig, "06_entry_delay")

    # 07 delay vs outcome
    fig, ax = plt.subplots(figsize=(8, 5))
    net_by = [(a, float(r["realized_net_sum"])) for r in cov
              for a in [r.get("price_frac_elapsed")]
              if a not in ("", None) and r["resolution"] == "tick"]
    ax.scatter([float(a) * 100 for a, _ in net_by], [n for _, n in net_by],
               s=6, alpha=0.4)
    ax.set_xlabel("пройдено импульса к входу, %")
    ax.set_ylabel("суммарный net по сделкам в окне, руб")
    ax.set_title("Поздний вход против результата (W, тик-уровень)")
    save(fig, "07_delay_vs_outcome")

    # 08 stop distance vs outcome
    sd = read_csv(CSV_DIR / "stop_distance_analysis.csv")
    fig, ax = plt.subplots(figsize=(8, 5))
    dist = [float(r["stop_distance_pct"]) for r in sd]
    net = [float(r["net"]) for r in sd]
    ax.scatter(dist, net, s=6, alpha=0.4)
    ax.set_xlabel("дистанция до стопа, % цены")
    ax.set_ylabel("net сделки, руб")
    ax.set_title("Дистанция до стопа против результата (W)")
    save(fig, "08_stop_distance_vs_outcome")

    # 09/10 MFE vs realized; MAE vs net
    mfe = read_csv(CSV_DIR / "mfe_mae_analysis.csv")
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.scatter([float(r["mfe_pct"]) for r in mfe],
               [float(r["net"]) for r in mfe], s=6, alpha=0.4)
    ax.set_xlabel("MFE, %")
    ax.set_ylabel("net, руб")
    ax.set_title("MFE против реализованного результата (W)")
    save(fig, "09_mfe_vs_realized")
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.scatter([float(r["mae_pct"]) for r in mfe],
               [float(r["net"]) for r in mfe], s=6, alpha=0.4)
    ax.set_xlabel("MAE, %")
    ax.set_ylabel("net, руб")
    ax.set_title("MAE против результата (W)")
    save(fig, "10_mae_vs_net")

    # 11 post-exit movement
    post = read_csv(CSV_DIR / "post_exit_analysis.csv")
    horizons = ["1m", "3m", "5m", "10m", "15m", "30m", "eod"]
    ups, downs = [], []
    for h in horizons:
        u = [float(r[f"max_up_{h}_pct"]) for r in post
             if r.get(f"max_up_{h}_pct") not in ("", None)]
        dn = [float(r[f"max_down_{h}_pct"]) for r in post
              if r.get(f"max_down_{h}_pct") not in ("", None)]
        ups.append(np.mean(u) if u else 0)
        downs.append(np.mean(dn) if dn else 0)
    fig, ax = plt.subplots(figsize=(9, 4.5))
    xs = np.arange(len(horizons))
    ax.bar(xs - 0.2, ups, 0.4, label="рост после выхода, % (среднее)")
    ax.bar(xs + 0.2, downs, 0.4, label="падение после выхода, % (среднее)")
    ax.set_xticks(xs)
    ax.set_xticklabels(horizons)
    ax.set_title("Движение цены после выхода (W, тик-уровень)")
    ax.legend()
    save(fig, "11_post_exit_movement")

    # 12 W vs R daily nets (exact reference)
    ref = read_csv(ext / "daily_pnl.csv")
    fig, ax = plt.subplots(figsize=(10, 4.5))
    for cfg, col in (("F4_BST", "tab:blue"), ("F4_BST_ATR", "tab:orange"),
                     ("F5_FIX08", "tab:green")):
        w_n = [float(r["net_pnl"]) for r in ref
               if r["config"] == cfg and r["segment"] == "W"]
        r_n = [float(r["net_pnl"]) for r in ref
               if r["config"] == cfg and r["segment"] == "R"]
        parts = ax.violinplot([w_n, r_n], positions=[0, 1], widths=0.8)
        ax.set_xticks([0, 1])
    ax.set_xticklabels(["W (81 день)", "R (410 дней)"])
    ax.set_title("Дневной net: W против R (эталон поставки 2026-12-30), "
                 "F4_BST")
    save(fig, "12_w_vs_r")

    # 13 hourly (W tick F4_BST + R proxy)
    hr = read_csv(CSV_DIR / "hourly_analysis.csv")
    fig, ax = plt.subplots(figsize=(11, 4.5))
    for cfg, off in (("F4_BST", 0),):
        w_h = [(r["hour_msk"], float(r["net_sum"])) for r in hr
               if r["config"] == cfg and r["resolution"] == "tick"]
        ax.bar([int(h) - 0.2 for h, _ in w_h], [n for _, n in w_h],
               width=0.4, label=f"{cfg} W (тик)")
        r_h = [(int(r["hour_msk"]), float(r["net_sum"])) for r in hr
               if r["config"] == cfg and r["resolution"] == "candle"]
        ax.bar([h + 0.2 for h, _ in r_h], [n for _, n in r_h], width=0.4,
               label=f"{cfg} R (свечи-прокси)")
    ax.set_xlabel("час MSK (время входа)")
    ax.set_ylabel("net, руб")
    ax.set_title("Результат по часам сессии")
    ax.legend()
    save(fig, "13_hourly_results")

    # 14 monthly (reference daily nets)
    mon = defaultdict(float)
    for r in ref:
        if r["config"] == "F4_BST":
            mon[r["day"][:7]] += float(r["net_pnl"])
    fig, ax = plt.subplots(figsize=(11, 4.5))
    items = sorted(mon.items())
    ax.bar([k for k, _ in items], [v for _, v in items])
    ax.set_title("Net по месяцам, F4_BST (эталон, 491 день)")
    ax.tick_params(axis="x", rotation=60, labelsize=7)
    ax.set_ylabel("руб")
    save(fig, "14_monthly_results")

    # 15 walk-forward
    wf = read_csv(CSV_DIR / "walk_forward_results.csv")
    fig, ax = plt.subplots(figsize=(9, 4.5))
    arms = ("M1", "M2", "M3", "M4")
    test_n = [sum(float(r["test_net"]) for r in wf if r["arm"] == a)
              for a in arms]
    ax.bar(arms, test_n)
    ax.set_title("Walk-forward (3 фолда): суммарный test net по плечам, W")
    ax.set_ylabel("руб")
    save(fig, "15_walk_forward")

    # 16 cost sensitivity (analytic)
    rob = read_csv(CSV_DIR / "robustness_tests.csv")
    cs = [(r["config"], float(r["net"]), r["test"]) for r in rob
          if "cost_stress" in r["test"] or r["test"] == "baseline"]
    fig, ax = plt.subplots(figsize=(9, 4.5))
    cfgs = ("F4_BST", "F4_BST_ATR", "F5_FIX08")
    labels = ["x0.5", "base", "x1.5", "x2.0"]
    for ci, cfg in enumerate(cfgs):
        vals = [v for c, v, t in cs if c == cfg]
        if len(vals) == 4:
            ax.plot(labels, vals, "o-", label=cfg)
    ax.set_title("Чувствительность к издержкам (аналитическая, W)")
    ax.set_ylabel("net, руб")
    ax.legend()
    save(fig, "16_cost_sensitivity")

    # 17 concentration (Lorenz of daily nets, F4_BST reference)
    nets = sorted(float(r["net_pnl"]) for r in ref if r["config"] == "F4_BST")
    cum = np.cumsum(nets) / sum(nets) if sum(nets) else None
    fig, ax = plt.subplots(figsize=(7, 6))
    ax.plot(np.linspace(0, 1, len(nets)), cum, label="F4_BST, все дни")
    ax.plot([0, 1], [0, 1], "k--", lw=0.8)
    ax.set_title("Концентрация дневного net (Лоренц, эталон 491 день)")
    ax.set_xlabel("доля дней (наихудшие первыми)")
    ax.set_ylabel("доля накопленного net")
    ax.legend()
    save(fig, "17_concentration")

    # 18 early entry comparison
    bal = read_csv(CSV_DIR / "early_entry_comparison.csv")
    fig, ax = plt.subplots(figsize=(9, 4.5))
    arms = [r["arm"] for r in bal]
    ax.bar(arms, [float(r["net"]) for r in bal])
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Плечи раннего входа: итоговый net (W, F4)")
    ax.set_ylabel("руб")
    save(fig, "18_early_entry_comparison")

    # 19 exit variants
    xv = read_csv(CSV_DIR / "exit_variants_on_fixed_entries.csv")
    f4 = [r for r in xv if r["config"] == "F4_BST"]
    fig, ax = plt.subplots(figsize=(10, 4.5))
    ax.bar([r["variant"] for r in f4], [float(r["net_sum"]) for r in f4])
    ax.axhline(0, color="k", lw=0.8)
    ax.set_title("Варианты сопровождения на фиксированных входах (F4_BST, W)")
    ax.set_ylabel("руб")
    save(fig, "19_exit_variants")

    # 20 decomposition waterfall
    dc = read_csv(CSV_DIR / "loss_decomposition.csv")
    labels = [r["step"].split("_", 1)[1][:22] for r in dc]
    nets = [float(r["net"]) for r in dc]
    fig, ax = plt.subplots(figsize=(11, 5))
    colors = ["tab:blue"] + ["tab:red" if n < float(dc[0]["net"]) else
                             "tab:green" for n in nets[1:]]
    ax.bar(range(len(nets)), nets, color=colors)
    ax.set_xticks(range(len(nets)))
    ax.set_xticklabels(labels, rotation=30, ha="right", fontsize=7)
    ax.axhline(float(dc[0]["net"]), color="k", lw=0.8, ls="--")
    ax.set_title("Декомпозиция результата (последовательные контрфакты, "
                 "порядок в loss_decomposition.csv)")
    ax.set_ylabel("net, руб")
    save(fig, "20_loss_decomposition")

    # ---------------- hypothesis registry (stage T) ----------------
    hyp = read_csv(CSV_DIR / "regime_hypotheses.csv")
    bal = {r["arm"]: r for r in read_csv(CSV_DIR / "early_entry_comparison.csv")}
    xv_f4 = {r["variant"]: r for r in xv if r["config"] == "F4_BST"}
    dc0 = {r["step"]: r for r in dc}
    reg_rows = []

    def add(hid, desc, verdict, evid, scope):
        reg_rows.append({"hypothesis_id": hid, "description": desc,
                         "verdict": verdict, "evidence": evid, "scope": scope})

    for r in hyp:
        if r["config"] != "F4_BST":
            continue
        lo, hi = float(r["ci95_low"]), float(r["ci95_high"])
        diff = float(r["boot_diff"])
        verdict = ("CONFIRMED_WINDOW" if lo * hi > 0
                   else "NOT_SUPPORTED")
        if verdict == "CONFIRMED_WINDOW" and diff < 0:
            verdict = "REVERSED_WINDOW"
        add(r["hypothesis"], r["feature"] + " vs дневной net (медианный сплит)",
            verdict,
            f"diff={diff} CI=[{lo},{hi}] (полная выборка, эталонные дневные net)",
            "full sample (491 дней), описательно")
    add("E_DELAY", "Вход происходит после прохождения значительной части "
        "амплитуды импульса", "CONFIRMED_WINDOW",
        f"медиана {43.3:.1f}% амплитуды пройдена к сигналу; медианная "
        f"задержка основание->вход 23.5 мин", "W (тик)")
    for a, name in (("M2", "ранний вход MST+MACD"), ("M3", "ранний MACD+MST"),
                    ("M4", "вход 2 из 3"), ("M5", "M2 + BST-подтверждение")):
        r = bal[a]
        add(f"M_{a}", name + " улучшает результат", "NOT_SUPPORTED",
            f"net {r['net']} против M1 +21.77; добавлено {r['n_added_entries']} "
            f"входов (хороших {r['added_good']}, плохих {r['added_bad']}); "
            f"импульсов поймано +{r['impulse_catch_delta_vs_M1']}", "W (тик)")
    add("O_X0", "Сопровождение BE+TS улучшает результат на тех же входах",
        "NOT_SUPPORTED",
        f"X0 net {xv_f4['X0']['net_sum']} против X1 21.77 на фиксированных "
        "входах", "W (тик)")
    add("O_HOLD", "Удержание с замороженным стопом до конца сессии добавляет",
        "PARTIALLY_SUPPORTED",
        "+4.2 руб (F4_BST W), +0.8 (ATR), +0.5 (FIX08)", "W (тик)")
    add("S_STOPFIX", "Фиксированный стоп 0.8% лучше BST-стопа для F4",
        "NOT_SUPPORTED",
        f"F4+FIX08 net {dc0['2_stop_FIX08_instead_BST']['net']} против 21.77",
        "W (тик, контрфакт)")
    add("B_COVERAGE", "Большинство крупных импульсов не торгуется",
        "CONFIRMED_WINDOW",
        ">=1% W: 902 из 1404 окон пропущено полностью (C4, 64%), ещё 363 "
        "блокировано (C5, 26%); удержано (C7) 2.4% — по 3 конфигам", "W (тик)")
    add("I_COSTS", "Издержки — главный тормоз результата на W",
        "CONFIRMED_WINDOW",
        "60.43 руб = 2.8x итогового net +21.77 (F4_BST W)", "W (тик)")
    write_csv(CSV_DIR / "hypothesis_results.csv", reg_rows)
    verdict_counts = defaultdict(int)
    for r in reg_rows:
        verdict_counts[r["verdict"]] += 1
    dump_json(VERIF_DIR / "hypothesis_registry.json", {
        "n_cards": len(reg_rows),
        "verdicts": dict(verdict_counts),
        "note": "CONFIRMED_WINDOW = подтверждено только внутри известного "
                "прибыльного окна W; НЕ считать независимым OOS"})
    log(f"s14: charts + {len(reg_rows)} hypothesis cards")
    return 0


if __name__ == "__main__":
    sys.exit(main())

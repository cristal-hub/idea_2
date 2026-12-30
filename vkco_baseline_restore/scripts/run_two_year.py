"""BASELINE RESTORE — Этап 2 (ТЗ §5): two-year baseline run 2024-12-26..2026-12-25.

Engine: V6.2.2 copy inside vkco_baseline_restore (byte-identical, untouched).
Changes vs the 81-day reference run: ONLY the data period (ТЗ §5 "ничего не
меняем, кроме периода данных") and the warmup floor, which the engine
hardcodes to 2026-08-01 in data_io.prior_trading_days (81-day protocol) —
for the two-year span the warmup list is supplied by THIS runner directly
into DaySim (the mechanism the engine already supports; sim.py is not
modified).

Warmup modes:
  v622          — 10 prior trading days, earliest 2024-11-01 (V7 config
                  "warmup.earliest"; the intended V7 protocol);
  v71_effective — what V7.1 ACTUALLY ran (v71_run.py used
                  eng.data_io.prior_trading_days with the engine's hardcoded
                  earliest=2026-08-01 -> EMPTY warmup for every day before
                  2026-08-01). Included as the V7 discrepancy diagnostic.

Configs: 3 priority × X1 in both warmup modes + 3 × X0 (v622 mode) so the
original full accompaniment is restored on two years too.

Resumable: one atomic JSON chunk per (mode, config, day); merge at the end.
Day list: tick CSV present AND 1m candle present (rows>0) AND not in the
engine's DIAG_DAYS — mirrors the V6.1/V6.2 protocol rule on both segments.
"""
from __future__ import annotations

import csv
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
sys.path.insert(0, str(RESTORE / "engine"))

import data_io  # noqa: E402
from data_io import set_data_root  # noqa: E402

set_data_root(RESTORE / "data2")

from data_io import DayData, load_candles, DIAG_DAYS  # noqa: E402
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts, us_iso  # noqa: E402
from exit_manager import VARIANTS  # noqa: E402

OUT = RESTORE / "results" / "two_year"
CHUNKS = RESTORE / "results" / "two_year" / "chunks"
LOG = RESTORE / "reports" / "two_year_run.log"

SIM_START, SIM_END = "2024-12-26", "2026-12-25"
WARM_FLOOR = "2024-11-01"
V71_WARM_CUTOFF = "2026-08-01"     # engine data_io.prior_trading_days bound

CONFIGS = [("F4_n60_x1", "BST", "X1"), ("F4_n60_x1", "BST_ATR", "X1"),
           ("F5_a_x1", "FIX08", "X1")]
X0_SETS = [("F4_n60_x1", "BST", "X0"), ("F4_n60_x1", "BST_ATR", "X0"),
           ("F5_a_x1", "FIX08", "X0")]

RUN_SETS = ([("v622", *c) for c in CONFIGS] +
            [("v71_effective", *c) for c in CONFIGS] +
            [("v622", *c) for c in X0_SETS])


# ---------------------------------------------------------------- day list
def trading_calendar() -> list:
    """Days with a candle file that has data (derived or MOEX copy)."""
    cal = []
    for p in sorted((RESTORE / "data2" / "data" / "candles").glob("VKCO_1m_*.csv")):
        day = p.stem.replace("VKCO_1m_", "")
        try:
            with p.open(encoding="utf-8-sig") as f:
                has_rows = f.readline().strip() != "" and f.readline().strip() != ""
        except Exception:
            continue
        if has_rows:
            cal.append(day)
    return cal


def warmup_v622(day: str, cal_set: set) -> list:
    d = datetime.fromisoformat(day).date()
    out = []
    floor = datetime.fromisoformat(WARM_FLOOR).date()
    while len(out) < 10 and d > floor:
        d -= timedelta(days=1)
        if d.isoformat() in cal_set:
            out.append(d.isoformat())
    out.reverse()
    return out


def warmup_v71_effective(day: str, cal_set: set) -> list:
    """Exactly what V7.1 produced via the engine's hardcoded bound."""
    if day <= V71_WARM_CUTOFF:
        return []
    return warmup_v622(day, cal_set)


# ---------------------------------------------------------------- chunks
def chunk_path(mode, fam, pol, v, day) -> Path:
    return CHUNKS / f"{mode}_{fam}_{pol}_{v}" / f"{day}.json"


def run_one(task):
    mode, fam, pol, v, day, warm = task
    cp = chunk_path(mode, fam, pol, v, day)
    if cp.exists():
        return mode, fam, pol, v, day, "cached"
    dd = DayData(day)
    cfg = ENTRY_FAMILIES[fam]
    sim = DaySim(cfg, pol, v, cost_mult=1.0, warmup_days=warm)
    t0 = time.time()
    sim.run_day(dd)
    trades = trades_to_dicts(sim.trades)
    payload = {"mode": mode, "family": fam, "stop_policy": pol, "variant": v,
               "day": day, "warmup_days": warm, "n_warmup": len(warm),
               "trades": trades, "sim_seconds": round(time.time() - t0, 3)}
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.rename(cp)
    return mode, fam, pol, v, day, f"{len(trades)}"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    CHUNKS.mkdir(parents=True, exist_ok=True)
    cal = trading_calendar()
    cal_set = set(cal)
    days = [d for d in cal if SIM_START <= d <= SIM_END and d not in DIAG_DAYS]
    print(f"[2y] trading days with data: {len(days)} "
          f"({days[0]}..{days[-1]})", flush=True)

    tasks = []
    for mode, fam, pol, v in RUN_SETS:
        for day in days:
            warm = (warmup_v622(day, cal_set) if mode == "v622"
                    else warmup_v71_effective(day, cal_set))
            tasks.append((mode, fam, pol, v, day, warm))

    todo = [t for t in tasks if not chunk_path(*t[:5]).exists()]
    print(f"[2y] tasks: {len(tasks)} total, {len(todo)} to run", flush=True)

    # sequential per day (bounded memory), engine's own loader caches 3 days
    t0 = time.time()
    for i, task in enumerate(todo, 1):
        mode, fam, pol, v, day, res = run_one(task)
        if i % 100 == 0:
            rate = i / (time.time() - t0)
            print(f"[2y] progress {i}/{len(todo)} ({rate:.1f} tasks/s, "
                  f"eta {int((len(todo) - i) / max(rate, 1e-9) / 60)} min)",
                  flush=True)
    print(f"[2y] all chunks done in {(time.time() - t0) / 60:.1f} min", flush=True)

    # ---------------- merge ----------------
    merged = {}
    for mode, fam, pol, v, day, _ in tasks:
        cp = chunk_path(mode, fam, pol, v, day)
        data = json.loads(cp.read_text(encoding="utf-8"))
        key = f"{mode}_{fam}_{pol}_{v}"
        merged.setdefault(key, []).extend(data["trades"])

    from metrics import metrics_from_trades
    summary_rows, yearly_rows, monthly_rows = [], [], []
    for key, trades in merged.items():
        mode, fam, pol, v = key.split("_", 3)
        trades.sort(key=lambda t: t["entry_ts"])
        for t in trades:
            t["family"], t["stop_policy"], t["variant"] = fam, pol, v
            t["mode"], t["warmup_mode"] = "B_sequential", mode
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        with (OUT / f"trades_{key}.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
        m = metrics_from_trades(trades)
        summary_rows.append({"warmup_mode": mode, "family": fam,
                             "stop_policy": pol, "variant": v, **{
                                 k: m.get(k) for k in
                                 ("trades", "net_pnl", "pf_str", "max_dd",
                                  "winrate", "expectancy", "avg_win",
                                  "avg_loss", "max_losing_streak",
                                  "total_commission", "total_slippage")}})
        for tag, span in (("year", 4), ("month", 7)):
            agg = {}
            for t in trades:
                p = t["entry_ts"][:span]
                agg.setdefault(p, []).append(t["net"])
            for p, nets in sorted(agg.items()):
                gross_w = sum(x for x in nets if x > 0)
                gross_l = -sum(x for x in nets if x <= 0)
                pf = f"{gross_w / gross_l:.3f}" if gross_l > 0 else "n/a"
                row = {"warmup_mode": mode, "config": key, "period": p,
                       "trades": len(nets), "net_pnl": round(sum(nets), 4),
                       "pf": pf}
                (yearly_rows if span == 4 else monthly_rows).append(row)

    with (OUT / "summary_two_year.csv").open("w", newline="",
                                             encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)
    with (OUT / "yearly_summary.csv").open("w", newline="",
                                           encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["warmup_mode", "config", "period",
                                          "trades", "net_pnl", "pf"])
        w.writeheader()
        w.writerows(yearly_rows)
    with (OUT / "monthly_summary.csv").open("w", newline="",
                                            encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["warmup_mode", "config", "period",
                                          "trades", "net_pnl", "pf"])
        w.writeheader()
        w.writerows(monthly_rows)

    # ---------------- V7 comparison ----------------
    v7_csv = RESTORE.parent / "vkco_research_v7_1_full" / "vkco_research_v7_1" \
        / "reports" / "yearly_summary.csv"
    cmp_rows = []
    if v7_csv.exists():
        v7 = {(r["period"], r["config"]): r
              for r in csv.DictReader(v7_csv.open(encoding="utf-8-sig"))}
        cfg_by_id = {"F4_BST": "v622_F4_n60_x1_BST_X1",
                     "F4_BST_ATR": "v622_F4_n60_x1_BST_ATR_X1",
                     "F5_FIX08": "v622_F5_a_x1_FIX08_X1"}
        mine = {(r["period"], r["config"]): r
                for r in yearly_rows if r["warmup_mode"] == "v622"}
        mine_eff = {(r["period"], r["config"]): r
                    for r in yearly_rows if r["warmup_mode"] == "v71_effective"}
        for (period, cfgid), r7 in sorted(v7.items()):
            key = cfg_by_id[cfgid]
            r_base = mine.get((period, key))
            r_eff = mine_eff.get((period, key))
            cmp_rows.append({
                "period": period, "config": cfgid,
                "v7_trades": r7["trades"], "v7_net": r7["net_pnl"],
                "v7_pf": r7["pf"],
                "baseline_trades": r_base["trades"] if r_base else "",
                "baseline_net": r_base["net_pnl"] if r_base else "",
                "baseline_pf": r_base["pf"] if r_base else "",
                "v71_effective_trades": r_eff["trades"] if r_eff else "",
                "v71_effective_net": r_eff["net_pnl"] if r_eff else "",
                "v71_effective_pf": r_eff["pf"] if r_eff else ""})
        with (OUT / "v7_comparison.csv").open("w", newline="",
                                              encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(cmp_rows[0].keys()))
            w.writeheader()
            w.writerows(cmp_rows)
    print("[2y] summary:", flush=True)
    for r in summary_rows:
        print(f"  {r['warmup_mode']:>13} {r['family']}/{r['stop_policy']}/"
              f"{r['variant']}: trades={r['trades']} net={r['net_pnl']} "
              f"pf={r['pf_str']} dd={r['max_dd']}", flush=True)
    print("[2y] DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

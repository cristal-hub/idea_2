"""V9 s13 — top-100 lists (Q), case charts, manual examples (R).

Lists: largest independent impulses, largest missed, latest entries,
fastest losers, biggest MFE givebacks (all available if < 100).
Cases: annotated per-day charts (candle closes, impulse window, entries,
exits, stop, indicator events; ORACLE elements marked).
Manual (R): user's manual movements M1..M10 live on DIAG days (not
simulated by protocol). For each we compute the CAUSAL indicator timeline
(no-trade pass, ticks exist locally) and report the engine state at the
manual entry time + the nearest family signal. Manual cases are
diagnostic only and are NOT evidence of profitability.
"""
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
from v9_common import (CASES_DIR, CSV_DIR, DIAG_DAYS, MSK, REPO, V9_DIR,
                       eng_io, log, msk_ts_us, read_csv, utc_ts_us, write_csv)

REPO_ROOT = REPO


def impulse_chart(imp, trade, evs, out_path, title):
    day = imp["day"]
    rows = eng_io.load_candles(day)
    closes = np.array([r["close"] for r in rows])
    begins = [r["begin"] for r in rows]
    x = np.arange(len(closes))
    fig, ax = plt.subplots(figsize=(13, 6))
    ax.plot(x, closes, lw=0.8, color="#333")
    b_i = next((i for i, b in enumerate(begins) if b >= imp["base_ts"][:16]),
               0)
    p_i = next((i for i, b in enumerate(begins) if b >= imp["peak_ts"][:16]),
               len(closes) - 1)
    ax.axvspan(b_i, p_i, alpha=0.15, color="tab:orange",
               label="импульс (ORACLE_LABEL, ретроспектива)")
    ax.plot(b_i, closes[b_i], "v", color="green", ms=9, label="основание")
    ax.plot(p_i, closes[p_i], "^", color="red", ms=9, label="вершина")
    for e in evs:
        ts_s = utc_ts_us(_us_iso(e[0]))
        idx = int(np.searchsorted(
            [msk_ts_us(b) for b in begins], ts_s))
        if idx < len(closes):
            if e[1].startswith("entry"):
                ax.plot(idx, closes[min(idx, len(closes) - 1)], "o",
                        color="blue", ms=8, label="вход (движок)")
            elif e[1].startswith("signal"):
                ax.plot(idx, closes[min(idx, len(closes) - 1)], ".", 
                        color="tab:purple", ms=10)
    ax.set_title(title, fontsize=10)
    ax.set_xlabel("минуты сессии (MSK)")
    ax.set_ylabel("цена, руб")
    ax.legend(fontsize=8, loc="best")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_path, dpi=110)
    plt.close(fig)


def _us_iso(us: int) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(us / 1e6, tz=timezone.utc).isoformat()


def jr_map(kind):
    out = defaultdict(lambda: defaultdict(list))
    for cfg_dir in sorted((V9_DIR / "checkpoints" / kind).glob("*")):
        for cp in cfg_dir.glob("*.json"):
            p = json.loads(cp.read_text(encoding="utf-8"))
            out[p["config"]][p["day"]].extend(p["journal"])
    return out


def main() -> int:
    catalog = read_csv(CSV_DIR / "impulse_catalog.csv")
    cov = read_csv(CSV_DIR / "impulse_coverage.csv")
    missed = read_csv(CSV_DIR / "missed_impulses.csv")
    mfe = read_csv(CSV_DIR / "mfe_mae_analysis.csv")
    cat_rows = read_csv(CSV_DIR / "losing_trade_categories.csv")
    trades = {}
    for cfg in ("F4_BST", "F4_BST_ATR", "F5_FIX08"):
        trades[cfg] = read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv")

    # 1. largest independent (top-level) impulses
    top = [r for r in catalog if r["nesting_level"] in ("0", 0, "0.0")
           or r["nesting_level"] == ""]
    top = sorted(top, key=lambda r: -float(r["amplitude_pct"]))[:100]
    write_csv(CSV_DIR / "top100_impulses.csv", top)

    # 2. largest missed (C4/C5), top-level only
    top_ids = {r["impulse_id"] for r in top}
    missed_top = [r for r in missed if r["impulse_id"] in top_ids]
    missed_top = sorted(missed_top,
                        key=lambda r: -float(r["amplitude_pct"]))[:100]
    write_csv(CSV_DIR / "top100_missed_impulses.csv", missed_top)

    # 3. latest entries (price_frac descending among caught)
    latest = [r for r in cov if r["resolution"] == "tick"
              and r.get("price_frac_elapsed") not in ("", None)]
    latest = sorted(latest, key=lambda r: -float(r["price_frac_elapsed"]))
    write_csv(CSV_DIR / "top100_latest_entries.csv", latest[:100])

    # 4. fastest losing entries
    losers = [r for r in cat_rows
              if r["category"].startswith("loser") and r["duration_sec"]]
    losers = sorted(losers, key=lambda r: float(r["duration_sec"]))[:100]
    write_csv(CSV_DIR / "top100_fastest_losers.csv", losers)

    # 5. biggest MFE givebacks
    gb = [r for r in mfe if r.get("giveback_from_mfe_pct") not in ("", None)]
    gb = sorted(gb, key=lambda r: -float(r["giveback_from_mfe_pct"]))[:100]
    write_csv(CSV_DIR / "top100_mfe_givebacks.csv", gb)
    log(f"lists: impulses {len(top)}, missed {len(missed_top)}, "
        f"latest {min(100, len(latest))}, losers {len(losers)}, "
        f"givebacks {len(gb)}")

    # case charts: 8 biggest missed + 8 biggest caught (F4_BST)
    jr = jr_map("w_journal")
    caught_rows = [r for r in cov if r["segment"] == "W"
                   and r["config"] == "F4_BST" and r["first_entry_ts"]]
    caught_rows = sorted(caught_rows,
                         key=lambda r: -float(r["amplitude_pct"]))[:8]
    miss_rows = [r for r in missed_top if r["config"] == "F4_BST"][:8]
    imp_by_id = {r["impulse_id"]: r for r in catalog}
    n_charts = 0
    for r in miss_rows + caught_rows:
        imp = imp_by_id[r["impulse_id"]]
        evs = jr.get("F4_BST", {}).get(r["day"], [])
        cls = r["class"]
        fname = CASES_DIR / f"case_{cls}_{r['impulse_id']}.png"
        try:
            impulse_chart(imp, r, evs, fname,
                          f"{r['day']} {r['impulse_id']} {cls} "
                          f"amp={r['amplitude_pct']}% {r['config']}")
            n_charts += 1
        except Exception as e:  # noqa: BLE001
            log(f"  chart fail {r['impulse_id']}: {e}")
    log(f"case charts: {n_charts}")

    # ---- R: manual examples on DIAG days (timeline only, no simulation)
    man_rows = []
    ann = read_csv(REPO_ROOT / "vkco_manual_audit" /
                   "vkco_manual_annotations.csv")
    from v9_journal import JournalSim
    from sim import ENTRY_FAMILIES
    tl_cache = {}
    for r in ann:
        if r["record_type"] != "movement" or not r["entry_time"]:
            continue
        day = r["date"]
        hhmm = r["entry_time"]
        t_us = msk_ts_us(f"{day}T{hhmm}:00")
        if day not in tl_cache:
            from data_io import DayData
            from v9_common import warmup_v622
            d = DayData(day)
            sims = {}
            for fam_id, cfg_name in (("F4_n60_x1", "F4_BST"),
                                     ("F5_a_x1", "F5_FIX08")):
                s = JournalSim(ENTRY_FAMILIES[fam_id],
                               "BST" if fam_id.startswith("F4") else "FIX08",
                               "X1", warmup_days=warmup_v622(day),
                               no_trades=True)
                s.run_day(d)
                sims[cfg_name] = s
            tl_cache[day] = sims
        sims = tl_cache[day]
        row = {"movement_id": r["movement_id"], "day": day,
               "manual_entry_msk": hhmm,
               "manual_entry_price": r["entry_price_manual"],
               "note": r.get("source_note", ""),
               "protocol": "DIAG day: engine does not simulate trades "
                           "(protocol); causal timeline only"}
        for cfg_name, s in sims.items():
            evs = s.journal
            mst = next((e for e in reversed(evs)
                        if e[0] <= t_us and e[1].startswith("mst")), None)
            bst = next((e for e in reversed(evs)
                        if e[0] <= t_us and e[1].startswith("bst")), None)
            sigs = [e for e in evs if e[1] == "signal"]
            near = min(sigs, key=lambda e: abs(e[0] - t_us)) if sigs else None
            near_d = (abs(near[0] - t_us) / 1e6 if near else None)
            row[f"{cfg_name}_mst_dir_at_entry"] = (
                1 if mst and mst[1] == "mst_up" else
                -1 if mst else 0)
            row[f"{cfg_name}_bst_dir_at_entry"] = (
                1 if bst and bst[1] == "bst_up" else
                -1 if bst else 0)
            row[f"{cfg_name}_nearest_signal_sec"] = (
                round(near_d, 1) if near_d is not None else "")
            row[f"{cfg_name}_nearest_signal_price"] = (
                near[2] if near else "")
        man_rows.append(row)
    write_csv(CSV_DIR / "manual_examples_vs_engine.csv", man_rows)
    # case charts for manual movements on DIAG days
    for r in ann:
        if r["record_type"] != "movement" or not r["entry_time"]:
            continue
        day = r["date"]
        rows_ = eng_io.load_candles(day)
        closes = np.array([x["close"] for x in rows_])
        begins = [x["begin"] for x in rows_]
        fig, ax = plt.subplots(figsize=(13, 6))
        ax.plot(closes, lw=0.8, color="#333")
        ti = next((i for i, b in enumerate(begins)
                   if b[11:16] >= r["entry_time"]), 0)
        ei = next((i for i, b in enumerate(begins)
                   if b[11:16] >= (r["end_time"] or "23:49")), len(closes) - 1)
        ax.axvspan(ti, ei, alpha=0.15, color="tab:blue",
                   label="ручное движение (MSK, ретроспектива)")
        ax.plot(ti, closes[ti], "o", color="blue", ms=8, label="ручной вход")
        ax.set_title(f"{day} {r['movement_id']} ручной вход {r['entry_time']} "
                     f"@ {r['entry_price_manual']} (DIAG: движок не "
                     f"симулирует, таймлайн только)", fontsize=10)
        ax.set_xlabel("минуты (MSK)")
        ax.set_ylabel("цена, руб")
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(CASES_DIR / f"manual_{r['movement_id']}_{day}.png", dpi=110)
        plt.close(fig)
    log(f"manual: {len(man_rows)} movements compared, charts saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""V9 s07 — entry delays (E), losing-entry forensics (F), exit/hold audit (G).

All tick-level exact on W (81 days, 3 reference configs X1); R-level rows
come from the candle proxy and are labeled resolution=candle.
Outputs:
  csv/entry_delay.csv, csv/entry_delay_components.csv
  csv/losing_trade_categories.csv, csv/stop_distance_analysis.csv,
  csv/cost_decomposition.csv
  csv/mfe_mae_analysis.csv, csv/post_exit_analysis.csv,
  csv/exit_counterfactuals.csv
"""
from __future__ import annotations

import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIGS, CONFIG_LABEL, CSV_DIR, REPO, V9_DIR,
                       log, read_csv, us_hhmmss, write_csv)

DAY_BATCH_CACHE = {}


def day_batches(day: str):
    if day in DAY_BATCH_CACHE:
        return DAY_BATCH_CACHE[day]
    z = np.load(REPO / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz")
    ts, price = z["ts_us"], z["price"]
    change = np.flatnonzero(np.diff(ts)) + 1
    bstart = np.concatenate([[0], change])
    bend = np.concatenate([change, [len(ts)]])
    b_ts = ts[bstart]
    b_low = np.minimum.reduceat(price, bstart)
    b_high = np.maximum.reduceat(price, bstart)
    b_close = price[bend - 1]
    DAY_BATCH_CACHE[day] = (b_ts, b_low, b_high, b_close)
    if len(DAY_BATCH_CACHE) > 6:
        DAY_BATCH_CACHE.pop(next(iter(DAY_BATCH_CACHE)))
    return DAY_BATCH_CACHE[day]


def jr_map(kind: str) -> "dict[str, dict[str, list]]":
    import json
    out = defaultdict(lambda: defaultdict(list))
    for cfg_dir in sorted((CHK_DIR / kind).glob("*")):
        for cp in cfg_dir.glob("*.json"):
            p = json.loads(cp.read_text(encoding="utf-8"))
            out[p["config"]][p["day"]].extend(p["journal"])
    for cfg in out:
        for d in out[cfg]:
            out[cfg][d].sort(key=lambda e: e[0])
    return out


def ts_us(iso: str) -> int:
    """Universal parser (UTC ISO stamps AND naive MSK candle labels)."""
    from datetime import datetime
    from v9_common import MSK
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MSK)
    return int(dt.timestamp() * 1e6)


def first_event(evs, t0, t1, kind):
    for e in evs:
        if e[0] > t1:
            break
        if e[0] >= t0 and e[1] == kind:
            return e
    return None


def main() -> int:
    trades_w = {}
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades_w[cfg] = read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv")
    jr_w = jr_map("w_journal")
    jr_r = jr_map("r_proxy")
    imp_price = {}
    for imp in read_csv(CSV_DIR / "impulse_catalog.csv"):
        imp_price[imp["impulse_id"]] = (float(imp["base_price"]),
                                        float(imp["peak_price"]))

    # ---------------- E: entry delays (impulse-linked, W tick level) ------
    cov = read_csv(CSV_DIR / "impulse_coverage.csv")
    caught = [r for r in cov if r["segment"] == "W"
              and r["class"] in ("C1_early", "C2_delayed", "C3_late",
                                 "C6_early_exit", "C7_held")
              and r["first_entry_ts"]]
    delay_rows, comp_rows = [], []
    KINDS = [("mst_up", "mst_up"), ("macd_bull_on", "macd_bull_on"),
             ("bst_up", "bst_up"), ("signal", "signal")]
    for r in caught:
        day = r["day"]
        evs = jr_w[r["config"]].get(day, [])
        a_us = ts_us(r["base_ts"])
        e_us = ts_us(r["first_entry_ts"])
        base_p, peak_p = imp_price.get(r["impulse_id"], (None, None))
        row = {"impulse_id": r["impulse_id"], "config": r["config"],
               "day": day, "amplitude_pct": r["amplitude_pct"],
               "class": r["class"], "resolution": "tick",
               "delay_base_to_entry_sec": (e_us - a_us) / 1e6}
        comp = {"impulse_id": r["impulse_id"], "config": r["config"],
                "day": day}
        for name, kind in KINDS:
            ev = first_event(evs, a_us, e_us, kind)
            if ev is None:
                continue
            d_sec = (ev[0] - a_us) / 1e6
            row[f"delay_to_{name}_sec"] = round(d_sec, 2)
            row[f"price_at_{name}"] = ev[2]
            if base_p and peak_p:
                amp = peak_p - base_p
                if amp > 0:
                    row[f"amp_passed_at_{name}_pct"] = round(
                        (ev[2] - base_p) / amp * 100, 2)
        delay_rows.append(row)
    write_csv(CSV_DIR / "entry_delay.csv", delay_rows)
    # delay components: execution delay = entry - signal batch (engine: same
    # batch -> ~0); indicator delay = base->mst_up; sequence = base->signal
    for r in delay_rows:
        comp_rows.append({
            "impulse_id": r["impulse_id"], "config": r["config"],
            "day": r["day"],
            "indicator_delay_sec": r.get("delay_to_mst_up_sec", ""),
            "sequence_delay_sec": r.get("delay_to_signal_sec", ""),
            "execution_delay_sec": (
                round(r["delay_base_to_entry_sec"]
                      - (r.get("delay_to_signal_sec")
                         or r["delay_base_to_entry_sec"]), 2)
                if r.get("delay_to_signal_sec") is not None else 0.0),
            "total_delay_sec": r["delay_base_to_entry_sec"],
            "amp_passed_at_entry_pct": r.get("amp_passed_at_signal_pct",
                                             r.get("amp_passed_at_mst_up_pct",
                                                   ""))})
    write_csv(CSV_DIR / "entry_delay_components.csv", comp_rows)
    log(f"E delays: {len(delay_rows)} caught-impulse rows")

    # ---------------- F: losing trades + stop distance + costs ------------
    cat_rows, stop_rows, cost_rows = [], [], []
    for cfg, trades in trades_w.items():
        for t in trades:
            net = float(t["net"])
            dur = float(t["duration_sec"] or 0)
            mfe, mae = float(t["mfe_pct"]), float(t["mae_pct"])
            reason = t["exit_reason"] or ""
            if net > 0:
                cat = "winner"
            elif reason == "SESSION_END":
                cat = "loser_session_end"
            elif dur < 10:
                cat = "loser_stop_lt10s"
            elif dur < 30:
                cat = "loser_stop_lt30s"
            elif dur < 60:
                cat = "loser_stop_lt1m"
            elif dur < 180:
                cat = "loser_stop_lt3m"
            elif dur < 300:
                cat = "loser_stop_lt5m"
            elif mfe >= 0.3:
                cat = "loser_profit_then_loss"
            elif dur > 3600:
                cat = "loser_long"
            else:
                cat = "loser_other"
            entry_p = float(t["entry_price"])
            stop_d = entry_p - float(t["initial_stop"])
            atr = stop_d  # ATR-unit comparison done via percentile buckets
            cat_rows.append({
                "config": cfg, "entry_ts": t["entry_ts"], "day":
                    t["entry_ts"][:10], "category": cat, "net": net,
                "gross": float(t["gross"]),
                "duration_sec": dur, "mfe_pct": mfe, "mae_pct": mae,
                "exit_reason": reason})
            stop_rows.append({
                "config": cfg, "entry_ts": t["entry_ts"],
                "day": t["entry_ts"][:10],
                "stop_distance_rub": round(stop_d, 4),
                "stop_distance_pct": round(stop_d / entry_p * 100, 4),
                "stop_distance_steps": round(stop_d / 0.05, 1),
                "net": net, "mfe_pct": mfe, "mae_pct": mae,
                "win": int(net > 0)})
            gross = float(t["gross"])
            cost_rows.append({
                "config": cfg, "entry_ts": t["entry_ts"],
                "day": t["entry_ts"][:10],
                "gross": gross,
                "commission": float(t["commission"]),
                "slippage": float(t["entry_slip"]) + float(t["exit_slip"]),
                "net": net,
                "gross_positive_net_negative": int(gross > 0 >= net),
                "net_below_minus_commission": int(
                    net < -float(t["commission"])),
                "resolution": "tick"})
    write_csv(CSV_DIR / "losing_trade_categories.csv", cat_rows)
    write_csv(CSV_DIR / "stop_distance_analysis.csv", stop_rows)
    write_csv(CSV_DIR / "cost_decomposition.csv", cost_rows)
    log(f"F: {len(cat_rows)} trade rows categorized")

    # ---------------- G: MFE/MAE + post-exit + counterfactual hold --------
    mfe_rows, post_rows, cf_rows = [], [], []
    HORIZONS = [60, 180, 300, 600, 900, 1800, None]  # sec; None = eod
    for cfg, trades in trades_w.items():
        for t in trades:
            day = t["entry_ts"][:10]
            b_ts, b_low, b_high, b_close = day_batches(day)
            e_us, x_us = ts_us(t["entry_ts"]), ts_us(t["exit_ts"])
            entry_p = float(t["entry_price"])
            i0 = int(np.searchsorted(b_ts, e_us))
            i1 = int(np.searchsorted(b_ts, x_us))
            mfe_rows.append({
                "config": cfg, "entry_ts": t["entry_ts"], "day": day,
                "mfe_pct": float(t["mfe_pct"]), "mae_pct": float(t["mae_pct"]),
                "net": float(t["net"]),
                "mfe_realized_share": (round(
                    float(t["gross"]) / entry_p * 100 / float(t["mfe_pct"]), 4)
                    if float(t["mfe_pct"]) > 0 else ""),
                "time_to_mfe_sec": (round(
                    (ts_us(t["mfe_ts"]) - e_us) / 1e6, 1)
                    if t.get("mfe_ts") else ""),
                "time_mfe_to_exit_sec": (round(
                    (x_us - ts_us(t["mfe_ts"])) / 1e6, 1)
                    if t.get("mfe_ts") else ""),
                "giveback_from_mfe_pct": round(
                    float(t["mfe_pct"]) - float(t["gross"]) / entry_p * 100, 4),
                "resolution": "tick"})
            # post-exit movement (exact ticks after the exit batch)
            row = {"config": cfg, "entry_ts": t["entry_ts"], "day": day,
                   "exit_ts": t["exit_ts"], "exit_price":
                       float(t["exit_price"])}
            for H in HORIZONS:
                tag = "eod" if H is None else f"{H // 60}m"
                j_end = (int(np.searchsorted(
                    b_ts, x_us + H * 1_000_000)) if H else len(b_ts))
                if i1 + 1 >= j_end:
                    continue
                hi = float(b_high[i1 + 1:j_end].max())
                lo = float(b_low[i1 + 1:j_end].min())
                row[f"max_up_{tag}_pct"] = round((hi / float(t["exit_price"])
                                                  - 1) * 100, 4)
                row[f"max_down_{tag}_pct"] = round((lo / float(t["exit_price"])
                                                    - 1) * 100, 4)
            post_rows.append(row)
            # counterfactual: hold to ENGINE session end (22:59 MSK) with
            # frozen stops (protocol close, not last tick)
            msk_secs = (b_ts / 1e6 + 3 * 3600) % 86400
            ses_arr = np.flatnonzero(msk_secs >= 22 * 3600 + 59 * 60)
            ses_end = int(ses_arr[0]) if len(ses_arr) else len(b_ts) - 1
            for mode, stop_v in (
                    ("freeze_stop_at_exit", float(t["final_stop"])),
                    ("hold_initial_stop", float(t["initial_stop"]))):
                i = i1 + 1
                exit_px = None
                exit_i = None
                while i <= ses_end:
                    if b_low[i] <= stop_v:
                        exit_px = min(stop_v, float(b_low[i]))
                        exit_i = i
                        break
                    i += 1
                if exit_px is None:
                    exit_px = float(b_close[ses_end])
                    exit_i = ses_end
                exit_px = exit_px * (1 - 0.0002)
                net2 = (exit_px - entry_p
                        - entry_p * 0.0005 - exit_px * 0.0005)
                cf_rows.append({
                    "config": cfg, "entry_ts": t["entry_ts"], "day": day,
                    "mode": mode, "actual_net": float(t["net"]),
                    "counterfactual_net": round(net2, 5),
                    "delta": round(net2 - float(t["net"]), 5),
                    "hold_extended_min": round(
                        (int(b_ts[exit_i]) - e_us) / 6e7, 1),
                    "resolution": "tick"})
    write_csv(CSV_DIR / "mfe_mae_analysis.csv", mfe_rows)
    write_csv(CSV_DIR / "post_exit_analysis.csv", post_rows)
    write_csv(CSV_DIR / "exit_counterfactuals.csv", cf_rows)
    log(f"G: {len(mfe_rows)} mfe rows, {len(post_rows)} post-exit rows, "
        f"{len(cf_rows)} counterfactual rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

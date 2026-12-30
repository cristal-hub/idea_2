"""V9 s08 — causally available entry features (H) + good/bad comparison (I).

Features computed from information existing AT the entry batch only:
tick batches (W, exact) or candle batches (R proxy, labeled). Indicator
state from the journal events; market geometry from batch arrays.
Comparison: winners vs losers, high-MFE vs low-MFE, fast-stop vs rest;
effect sizes + day-cluster bootstrap CIs (ТЗ §12).
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIGS, CONFIG_LABEL, CSV_DIR, REPO,
                       V9_DIR, day_block_bootstrap_diff, log, read_csv,
                       segment_of, write_csv)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from s07_forensics import day_batches, jr_map, ts_us  # noqa: E402


def batch_features(b_ts, b_low, b_high, b_close, qty, e_us, evs, cfg_feats):
    """Causal features at batch time e_us. evs = journal events of the day."""
    i = int(np.searchsorted(b_ts, e_us))
    i = min(i, len(b_ts) - 1)
    px = float(b_close[i])
    f = {}
    # session-so-far aggregates
    c = b_close[:i + 1]
    hi = b_high[:i + 1]
    lo = b_low[:i + 1]
    sess_hi, sess_lo = float(hi.max()), float(lo.min())
    f["sess_ret_pct"] = (px / float(c[0]) - 1) * 100
    f["dist_to_sess_high_pct"] = (px / sess_hi - 1) * 100
    f["dist_to_sess_low_pct"] = (px / sess_lo - 1) * 100
    f["pos_in_range_pct"] = ((px - sess_lo) / max(sess_hi - sess_lo, 1e-9)) * 100
    path = float(np.abs(np.diff(c)).sum())
    f["efficiency_so_far"] = abs(px - float(c[0])) / path if path > 0 else 0.0
    dchg = int(np.sum(np.diff(np.sign(np.diff(c))) != 0))
    f["direction_changes"] = dchg
    # returns over lookbacks (batch-based approx of 1m/5m/15m)
    for lb_min, tag in ((1, "1m"), (5, "5m"), (15, "15m")):
        j = int(np.searchsorted(b_ts, e_us - lb_min * 60_000_000))
        f[f"ret_{tag}_pct"] = (px / float(b_close[j]) - 1) * 100
    # volatility: std of batch returns over last 30 min
    j30 = int(np.searchsorted(b_ts, e_us - 30 * 60_000_000))
    rets = np.diff(c[j30:i + 1]) / c[j30:i + 1][:-1] if i - j30 > 3 else np.array([0.0])
    f["rvol_30m_pct"] = float(np.std(rets) * 100) * np.sqrt(len(rets) * 12)
    # range expansion: range last 5m vs prior 30m
    j5 = int(np.searchsorted(b_ts, e_us - 5 * 60_000_000))
    rng5 = float(b_high[j5:i + 1].max() - b_low[j5:i + 1].min())
    rng30 = float(b_high[j30:i + 1].max() - b_low[j30:i + 1].min())
    f["range_expansion"] = rng5 / max(rng30 / max(i - j30, 1) * 5, 1e-9)
    # activity (tick data only)
    if qty is not None:
        m1 = int(np.searchsorted(b_ts, e_us - 60_000_000))
        f["ticks_last1m"] = int(i - m1)
        f["rel_vol_1m"] = (float(qty[m1:i + 1].sum())
                           / max(float(qty[:i + 1].mean()), 1e-9))
        vwap = float((b_close[:i + 1] * qty[:i + 1]).sum()
                     / max(qty[:i + 1].sum(), 1e-9))
        f["dist_to_vwap_pct"] = (px / vwap - 1) * 100
    else:
        f["ticks_last1m"] = ""
        f["rel_vol_1m"] = ""
        f["dist_to_vwap_pct"] = ""
    # indicator state from journal events before entry
    def last_ev(kinds):
        for e in reversed(evs):
            if e[0] <= e_us and e[1] in kinds:
                return e
        return None
    mst = last_ev(("mst_up", "mst_down"))
    bst = last_ev(("bst_up", "bst_down"))
    mac = last_ev(("macd_bull_on", "macd_bull_off"))
    f["mst_dir"] = (1 if mst and mst[1] == "mst_up" else
                    -1 if mst else 0)
    f["bst_dir"] = (1 if bst and bst[1] == "bst_up" else
                    -1 if bst else 0)
    f["macd_bull"] = (1 if mac and mac[1] == "macd_bull_on" else
                      0 if mac else -1)
    f["sec_since_mst_up"] = ((e_us - mst[0]) / 1e6
                             if mst and mst[1] == "mst_up" else "")
    f["sec_since_bst_up"] = ((e_us - bst[0]) / 1e6
                             if bst and bst[1] == "bst_up" else "")
    f["sec_since_macd_on"] = ((e_us - mac[0]) / 1e6
                              if mac and mac[1] == "macd_bull_on" else "")
    f["bst_line_gap_pct"] = cfg_feats.get("stop_distance_pct", "")
    # time features
    from datetime import datetime, timezone, timedelta
    dt = datetime.fromtimestamp(e_us / 1e6, tz=timezone.utc)
    msk = dt.astimezone(timezone(timedelta(hours=3)))
    f["hour"] = msk.hour
    f["minute_of_day"] = msk.hour * 60 + msk.minute
    f["weekday"] = msk.weekday()
    return f


def main() -> int:
    trades_w = {}
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades_w[cfg] = read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv")
    jr_w = jr_map("w_journal")
    jr_r = jr_map("r_proxy")
    stop_rows = read_csv(CSV_DIR / "stop_distance_analysis.csv")
    stop_map = {(r["config"], r["entry_ts"]): float(r["stop_distance_pct"])
                for r in stop_rows}

    feat_rows = []
    # ---- W exact (tick batches) ----
    for cfg, trades in trades_w.items():
        by_day = defaultdict(list)
        for t in trades:
            by_day[t["entry_ts"][:10]].append(t)
        for day, ts_ in by_day.items():
            b_ts, b_low, b_high, b_close = day_batches(day)
            z = np.load(REPO / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz")
            qty = z["qty"]
            evs = jr_w[cfg].get(day, [])
            day_trades_sorted = sorted(ts_, key=lambda t: ts_us(t["entry_ts"]))
            n_sig_so_far = 0
            for t in day_trades_sorted:
                e_us = ts_us(t["entry_ts"])
                f = batch_features(b_ts, b_low, b_high, b_close, qty, e_us,
                                   evs, {"stop_distance_pct":
                                         stop_map.get((cfg, t["entry_ts"]), "")})
                f.update({
                    "config": cfg, "day": day, "entry_ts": t["entry_ts"],
                    "resolution": "tick",
                    "n_signals_day_so_far": n_sig_so_far,
                    "n_trades_day_so_far": day_trades_sorted.index(t),
                    "day_pnl_so_far": round(sum(
                        float(x["net"]) for x in day_trades_sorted
                        if ts_us(x["exit_ts"]) <= e_us), 4),
                    "net": float(t["net"]), "mfe_pct": float(t["mfe_pct"]),
                    "mae_pct": float(t["mae_pct"]),
                    "win": int(float(t["net"]) > 0),
                    "fast_stop": int(float(t["duration_sec"] or 0) < 30
                                     and float(t["net"]) <= 0),
                    "duration_sec": float(t["duration_sec"] or 0)})
                feat_rows.append(f)
                n_sig_so_far += sum(
                    1 for e in evs if e[0] <= e_us and e[1] == "signal")
    # ---- R proxy (candle batches, labeled) ----
    proxy = defaultdict(list)
    for r in read_csv(CSV_DIR / "proxy_trades_R.csv"):
        r["day"] = r["entry_ts"][:10]
        proxy[r["config"]].append(r)
    from v9_common import CandleDayData
    for cfg, ts_ in proxy.items():
        by_day = defaultdict(list)
        for t in ts_:
            by_day[t["day"]].append(t)
        for day, dts in by_day.items():
            dd = CandleDayData(day)
            evs = jr_r[cfg].get(day, [])
            dts_sorted = sorted(dts, key=lambda t: ts_us(t["entry_ts"]))
            for t in dts_sorted:
                e_us = ts_us(t["entry_ts"])
                f = batch_features(dd.b_ts, dd.b_low, dd.b_high, dd.b_close,
                                   None, e_us, evs, {})
                f.update({
                    "config": cfg, "day": day, "entry_ts": t["entry_ts"],
                    "resolution": "candle",
                    "n_signals_day_so_far": "",
                    "n_trades_day_so_far": dts_sorted.index(t),
                    "day_pnl_so_far": "",
                    "net": float(t["net"]), "mfe_pct": float(t["mfe_pct"]),
                    "mae_pct": float(t["mae_pct"]),
                    "win": int(float(t["net"]) > 0),
                    "fast_stop": int(float(t["duration_sec"] or 0) < 30
                                     and float(t["net"]) <= 0),
                    "duration_sec": float(t["duration_sec"] or 0)})
                feat_rows.append(f)
    write_csv(CSV_DIR / "entry_features.csv", feat_rows)
    log(f"features: {len(feat_rows)} rows")

    # ---- I: good vs bad comparison (W exact only) ----
    w_rows = [r for r in feat_rows if r["resolution"] == "tick"]
    num_features = [k for k in w_rows[0]
                    if k not in ("config", "day", "entry_ts", "resolution",
                                 "net", "mfe_pct", "mae_pct", "win",
                                 "fast_stop", "duration_sec")]
    cmp_rows = []
    groups = [("win", lambda r: r["win"] == 1, lambda r: r["win"] == 0),
              ("high_mfe", lambda r: r["mfe_pct"] >= 1.0,
               lambda r: r["mfe_pct"] < 0.5),
              ("fast_stop", lambda r: r["fast_stop"] == 1,
               lambda r: r["fast_stop"] == 0)]
    for gname, ga, gb in groups:
        A = [r for r in w_rows if ga(r)]
        B = [r for r in w_rows if gb(r)]
        days_a = defaultdict(list)
        days_b = defaultdict(list)
        for r in A:
            days_a[r["day"]].append(r)
        for r in B:
            days_b[r["day"]].append(r)
        for k in num_features:
            va = [float(r[k]) for r in A if r[k] != ""]
            vb = [float(r[k]) for r in B if r[k] != ""]
            if len(va) < 5 or len(vb) < 5:
                continue
            da = {d: [float(r[k]) for r in rs if r[k] != ""]
                  for d, rs in days_a.items()}
            db = {d: [float(r[k]) for r in rs if r[k] != ""]
                  for d, rs in days_b.items()}
            try:
                pt, lo, hi = day_block_bootstrap_diff(da, db, n_boot=2000)
            except Exception:
                continue
            allv = va + vb
            sd = float(np.std(allv)) or 1e-9
            cmp_rows.append({
                "group": gname, "feature": k,
                "mean_A": round(float(np.mean(va)), 5),
                "mean_B": round(float(np.mean(vb)), 5),
                "median_A": round(float(np.median(va)), 5),
                "median_B": round(float(np.median(vb)), 5),
                "n_A": len(va), "n_B": len(vb),
                "cohens_d": round((np.mean(va) - np.mean(vb)) / sd, 4),
                "boot_mean_diff": round(pt, 5),
                "ci95_low": round(lo, 5), "ci95_high": round(hi, 5),
                "ci_excludes_zero": str(lo * hi > 0)})
    write_csv(CSV_DIR / "entry_outcomes.csv", cmp_rows)
    log(f"feature comparison: {len(cmp_rows)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

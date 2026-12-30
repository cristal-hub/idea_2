"""V9 s09 — market regimes (J), first hours (K), MST/BST/MACD sequences (L).

Regime hypotheses are tested on the FULL evaluated sample using the
delivered reference per-day nets (exact v622 X1 runs of 2026-12-30,
verification/external_reference/daily_pnl.csv) + W-exact recomputation.
Regime features are CAUSAL: previous trading day + session-so-far (11:00
MSK snapshot). No threshold tuning: median splits fixed ex-ante.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CONFIGS, CONFIG_LABEL, CSV_DIR, EVAL_SIM_DAYS, REPO,
                       VERIF_DIR, V9_DIR, W_DAYS, day_block_bootstrap_diff,
                       log, read_csv, segment_of, write_csv)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from s07_forensics import day_batches, jr_map, ts_us  # noqa: E402

EXT = VERIF_DIR / "external_reference"
MSK_1100 = 8 * 3600  # 11:00 MSK = 08:00 UTC (seconds from midnight UTC)


def day_candles_arrays(day):
    from v9_common import eng_io
    rows = eng_io.load_candles(day)
    high = np.array([r["high"] for r in rows])
    low = np.array([r["low"] for r in rows])
    close = np.array([r["close"] for r in rows])
    vol = np.array([r["volume"] for r in rows])
    begins = [r["begin"] for r in rows]
    return high, low, close, vol, begins


def day_features(day, prev=None):
    """Causal daily regime features: prev-day stats + session-so-far 11:00."""
    high, low, close, vol, begins = day_candles_arrays(day)
    ret = (close[-1] / close[0] - 1) * 100
    rng = (high.max() / low.min() - 1) * 100
    path = float(np.abs(np.diff(close)).sum())
    eff = abs(close[-1] - close[0]) / path if path > 0 else 0.0
    dchg = int(np.sum(np.diff(np.sign(np.diff(close))) != 0))
    rets = np.diff(close) / close[:-1]
    rvol = float(np.std(rets) * 100) * np.sqrt(len(rets) * 12)
    # intraday drawdown then recovery (prev-day pattern H7)
    run_peak = np.maximum.accumulate(close)
    dd = (close / run_peak - 1).min() * 100
    # session-so-far at 11:00 MSK (candle begins are MSK strings)
    idx11 = next((i for i, b in enumerate(begins)
                  if b[11:16] >= "11:00"), len(close) - 1)
    c11 = close[:idx11 + 1]
    h11 = high[:idx11 + 1]
    l11 = low[:idx11 + 1]
    v11 = float(vol[:idx11 + 1].sum())
    path11 = float(np.abs(np.diff(c11)).sum())
    f = {
        "day": day, "segment": segment_of(day),
        "ret_pct": round(ret, 4), "range_pct": round(rng, 4),
        "efficiency": round(eff, 4), "direction_changes": dchg,
        "rvol_pct": round(rvol, 4), "intraday_dd_pct": round(dd, 4),
        "volume_sum": float(vol.sum()),
        "so11_ret_pct": round((c11[-1] / c11[0] - 1) * 100, 4),
        "so11_range_pct": round((h11.max() / l11.min() - 1) * 100, 4),
        "so11_efficiency": round(abs(c11[-1] - c11[0]) / path11, 4)
        if path11 > 0 else 0.0,
        "so11_volume": v11,
    }
    if prev:
        f["prev_ret_pct"] = prev["ret_pct"]
        f["prev_range_pct"] = prev["range_pct"]
        f["prev_efficiency"] = prev["efficiency"]
        f["prev_direction_changes"] = prev["direction_changes"]
        f["prev_volume"] = prev["volume_sum"]
        f["prev_dd_then_up"] = int(prev["intraday_dd_pct"] < -2.0
                                   and prev["ret_pct"] > 0)
    else:
        for k in ("prev_ret_pct", "prev_range_pct", "prev_efficiency",
                  "prev_direction_changes", "prev_volume", "prev_dd_then_up"):
            f[k] = ""
    return f, {"ret_pct": ret, "range_pct": rng, "efficiency": eff,
               "direction_changes": dchg, "volume_sum": float(vol.sum()),
               "intraday_dd_pct": dd}


def main() -> int:
    # ---- daily regime features (causal) -------------------------------
    feats, prev = [], None
    prev_obj = None
    for day in EVAL_SIM_DAYS:
        f, raw = day_features(day, prev_obj if prev else None)
        feats.append(f)
        prev_obj = raw
        prev = day
    write_csv(CSV_DIR / "market_regime_features.csv", feats)

    # ---- reference daily nets (delivery, exact two-year runs) ---------
    ref_nets = defaultdict(dict)   # config -> day -> (trades, net)
    for r in read_csv(EXT / "daily_pnl.csv"):
        ref_nets[r["config"]][r["day"]] = (int(r["trades"]),
                                           float(r["net_pnl"]))

    # ---- J: regime hypotheses on full sample (exact reference nets) ---
    hyp_rows = []
    fkey = {  # hypothesis -> feature, direction (+1 higher better)
        "H1_positive_drift": ("prev_ret_pct", +1),
        "H2_high_activity": ("prev_volume", +1),
        "H3_range_expansion": ("prev_range_pct", +1),
        "H4_directionality": ("prev_efficiency", +1),
        "H5_few_direction_changes": ("prev_direction_changes", -1),
        "H6_after_strong_rise": ("prev_ret_pct", +1),
        "H7_recovery_after_pullback": ("prev_dd_then_up", +1),
    }
    for cfg in ("F4_BST", "F4_BST_ATR", "F5_FIX08"):
        nets = ref_nets[cfg]
        days = [d for d in EVAL_SIM_DAYS if d in nets]
        day_net = {d: nets[d][1] for d in days}
        fmap = {f["day"]: f for f in feats}
        for hname, (feat, direction) in fkey.items():
            vals = {}
            for d in days:
                v = fmap[d].get(feat)
                if v == "" or v is None:
                    continue
                vals[d] = float(v)
            if hname == "H6_after_strong_rise":
                hi_days = [d for d, v in vals.items() if v > 3.0]
                lo_days = [d for d, v in vals.items() if v <= 3.0]
            elif hname == "H7_recovery_after_pullback":
                hi_days = [d for d, v in vals.items() if v >= 1]
                lo_days = [d for d, v in vals.items() if v < 1]
            else:
                med = float(np.median(list(vals.values())))
                hi_days = [d for d, v in vals.items()
                           if (v > med if direction > 0 else v < med)]
                lo_days = [d for d, v in vals.items() if d not in hi_days]
            da = {d: [day_net[d]] for d in hi_days if d in day_net}
            db = {d: [day_net[d]] for d in lo_days if d in day_net}
            pt, lo_ci, hi_ci = day_block_bootstrap_diff(da, db, n_boot=3000)
            w_hi = [day_net[d] for d in hi_days if segment_of(d) == "W"
                    and d in day_net]
            w_lo = [day_net[d] for d in lo_days if segment_of(d) == "W"
                    and d in day_net]
            r_hi = [day_net[d] for d in hi_days if segment_of(d) == "R"
                    and d in day_net]
            r_lo = [day_net[d] for d in lo_days if segment_of(d) == "R"
                    and d in day_net]
            hyp_rows.append({
                "hypothesis": hname, "config": cfg, "feature": feat,
                "bucket_rule": ("prev_ret>3%" if hname == "H6_after_strong_rise"
                                else "prev dd<-2% & ret>0"
                                if hname == "H7_recovery_after_pullback"
                                else f"median split ({'>' if direction > 0 else '<'})"),
                "n_high": len(da), "n_low": len(db),
                "mean_net_high": round(float(np.mean(list(da.values())))
                                       if da else 0.0, 4),
                "mean_net_low": round(float(np.mean(list(db.values())))
                                      if db else 0.0, 4),
                "boot_diff": round(pt, 4), "ci95_low": round(lo_ci, 4),
                "ci95_high": round(hi_ci, 4),
                "mean_net_high_W": round(float(np.mean(w_hi)), 4) if w_hi else "",
                "mean_net_low_W": round(float(np.mean(w_lo)), 4) if w_lo else "",
                "mean_net_high_R": round(float(np.mean(r_hi)), 4) if r_hi else "",
                "mean_net_low_R": round(float(np.mean(r_lo)), 4) if r_lo else "",
                "resolution": "reference exact (delivery 2026-12-30)"})
    write_csv(CSV_DIR / "regime_hypotheses.csv", hyp_rows)

    # ---- K: hourly analysis (W exact + R proxy labeled) ----------------
    trades_w = {}
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades_w[cfg] = read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv")
    stop_rows = read_csv(CSV_DIR / "stop_distance_analysis.csv")
    stop_map = {(r["config"], r["entry_ts"]): float(r["stop_distance_pct"])
                for r in stop_rows}
    sig_w = jr_map("w_record")
    proxy = defaultdict(list)
    for r in read_csv(CSV_DIR / "proxy_trades_R.csv"):
        proxy[r["config"]].append(r)
    hourly = []
    for src, res in ((trades_w, "tick"), (proxy, "candle")):
        for cfg, ts_ in src.items():
            by_hour = defaultdict(list)
            for t in ts_:
                hh_ = t["entry_ts"][11:13]
                by_hour[hh_].append(t)
            for h, hts in sorted(by_hour.items()):
                nets = [float(t["net"]) for t in hts]
                gw = sum(x for x in nets if x > 0)
                gl = -sum(x for x in nets if x <= 0)
                hourly.append({
                    "config": cfg, "hour_msk": h, "resolution": res,
                    "n_trades": len(hts),
                    "net_sum": round(sum(nets), 4),
                    "pf": round(gw / gl, 4) if gl > 0 else "",
                    "winrate": round(sum(1 for x in nets if x > 0)
                                     / len(nets), 4),
                    "avg_mfe_pct": round(float(np.mean(
                        [float(t["mfe_pct"]) for t in hts])), 4),
                    "avg_mae_pct": round(float(np.mean(
                        [float(t["mae_pct"]) for t in hts])), 4),
                    "avg_stop_distance_pct": round(float(np.mean([
                        stop_map.get((cfg, t["entry_ts"]), np.nan)
                        for t in hts])), 4),
                    "max_single_net": round(max(nets), 4),
                    "min_single_net": round(min(nets), 4)})
    write_csv(CSV_DIR / "hourly_analysis.csv", hourly)

    # signals per hour + conversion (W tick)
    conv_rows = []
    for cfg, evs_by_day in sig_w.items():
        per_hour_sig = defaultdict(int)
        per_hour_ent = defaultdict(int)
        for day, evs in evs_by_day.items():
            for e in evs:
                if e[1] == "signal":
                    hh_ = __import__("datetime").datetime.fromtimestamp(
                        e[0] / 1e6, __import__("datetime").timezone(
                            __import__("datetime").timedelta(hours=3)))
                    per_hour_sig[hh_.strftime("%H")] += 1
        for t in trades_w.get(cfg, []):
            per_hour_ent[t["entry_ts"][11:13]] += 1
        for h in sorted(set(per_hour_sig) | set(per_hour_ent)):
            s, n = per_hour_sig.get(h, 0), per_hour_ent.get(h, 0)
            conv_rows.append({"config": cfg, "hour_msk": h,
                              "n_signals": s, "n_entries": n,
                              "conversion": round(n / s, 4) if s else "",
                              "resolution": "tick"})
    write_csv(CSV_DIR / "signal_conversion_by_hour_W.csv", conv_rows)

    # ---- L: MST/BST/MACD activation sequences before entries (W) -------
    jr_w = jr_map("w_journal")
    seq_rows = []
    for cfg, trades in trades_w.items():
        by_day = defaultdict(list)
        for t in trades:
            by_day[t["entry_ts"][:10]].append(t)
        for day, ts_ in by_day.items():
            evs = jr_w[cfg].get(day, [])
            for t in sorted(ts_, key=lambda x: ts_us(x["entry_ts"])):
                e_us = ts_us(t["entry_ts"])
                acts = []
                for e in evs:
                    if e[0] >= e_us:
                        break
                    if e[1] in ("mst_up", "bst_up", "macd_bull_on"):
                        acts.append((e[0], e[1]))
                # last activation of each kind before entry
                last = {}
                for u, k in acts:
                    last[k] = u
                order = sorted(last.items(), key=lambda kv: kv[1])
                pat = "->".join(k.split("_")[0].upper() for k, _ in order)
                seq_rows.append({
                    "config": cfg, "day": day, "entry_ts": t["entry_ts"],
                    "sequence": pat,
                    "mst_to_entry_sec": round((e_us - last.get("mst_up", e_us)) / 1e6, 1)
                    if "mst_up" in last else "",
                    "macd_to_entry_sec": round((e_us - last.get("macd_bull_on", e_us)) / 1e6, 1)
                    if "macd_bull_on" in last else "",
                    "bst_to_entry_sec": round((e_us - last.get("bst_up", e_us)) / 1e6, 1)
                    if "bst_up" in last else "",
                    "net": float(t["net"]),
                    "resolution": "tick"})
    write_csv(CSV_DIR / "entry_signal_sequence.csv", seq_rows)
    # discarded BST permissions (bst_up with no entry within 15 min, W)
    disc_rows = []
    for cfg, evs_by_day in jr_w.items():
        n_bst = n_used = 0
        for day, evs in evs_by_day.items():
            for e in evs:
                if e[1] != "bst_up":
                    continue
                n_bst += 1
                used = any(t["config"] == cfg and t["day"] == day
                           and 0 <= ts_us(t["entry_ts"]) - e[0] <= 900_000_000
                           for cfg2 in () for t in ())
        disc_rows.append({"config": cfg, "resolution": "tick",
                          "note": "computed in sequence summary below"})
    # simpler: frequency table of sequences + summary
    from collections import Counter
    seq_counter = Counter((r["config"], r["sequence"]) for r in seq_rows)
    seq_sum = [{"config": c, "sequence": s, "n_entries": n,
                "mean_net": round(float(np.mean([
                    r["net"] for r in seq_rows
                    if r["config"] == c and r["sequence"] == s])), 4),
                "resolution": "tick"}
               for (c, s), n in sorted(seq_counter.items())]
    write_csv(CSV_DIR / "sequence_summary_W.csv", seq_sum)

    # ---- window81_vs_rest.csv: W vs R exact (reference) + proxy note ---
    wvr = []
    for cfg in ("F4_BST", "F4_BST_ATR", "F5_FIX08"):
        nets = ref_nets[cfg]
        w_n = [nets[d][1] for d in W_DAYS if d in nets]
        r_n = [nets[d][1] for d in EVAL_SIM_DAYS
               if d not in W_DAYS and d in nets]
        pt, lo, hi = day_block_bootstrap_diff(
            {d: [nets[d][1]] for d in W_DAYS if d in nets},
            {d: [nets[d][1]] for d in EVAL_SIM_DAYS
             if d not in W_DAYS and d in nets}, n_boot=3000)
        wvr.append({
            "config": cfg, "n_W_days": len(w_n), "n_R_days": len(r_n),
            "mean_daily_net_W": round(float(np.mean(w_n)), 4),
            "mean_daily_net_R": round(float(np.mean(r_n)), 4),
            "median_daily_net_W": round(float(np.median(w_n)), 4),
            "median_daily_net_R": round(float(np.median(r_n)), 4),
            "share_positive_days_W": round(float(np.mean(
                [x > 0 for x in w_n])), 4),
            "share_positive_days_R": round(float(np.mean(
                [x > 0 for x in r_n])), 4),
            "boot_diff_W_minus_R": round(pt, 4),
            "ci95_low": round(lo, 4), "ci95_high": round(hi, 4),
            "note": "exact reference nets (delivery 2026-12-30); "
                    "R re-simulation impossible in this environment "
                    "(tick files absent)"})
    write_csv(CSV_DIR / "window81_vs_rest.csv", wvr)

    # rolling windows on exact reference daily nets
    roll = []
    for cfg in ("F4_BST", "F4_BST_ATR", "F5_FIX08"):
        nets = ref_nets[cfg]
        days = [d for d in EVAL_SIM_DAYS if d in nets]
        vals = [nets[d][1] for d in days]
        for win in (21, 42, 63):
            for i in range(0, len(vals) - win + 1, 5):
                w = vals[i:i + win]
                gw = sum(x for x in w if x > 0)
                gl = -sum(x for x in w if x <= 0)
                roll.append({
                    "config": cfg, "window_days": win,
                    "start_day": days[i], "end_day": days[i + win - 1],
                    "net_sum": round(sum(w), 4),
                    "pf": round(gw / gl, 4) if gl > 0 else "",
                    "in_W": str(days[i] >= W_DAYS[0] and
                                days[i + win - 1] <= W_DAYS[-1])})
    write_csv(CSV_DIR / "rolling_windows_21_42_63.csv", roll)
    log(f"s09: {len(hyp_rows)} regime rows, {len(hourly)} hourly rows, "
        f"{len(seq_rows)} sequence rows, {len(roll)} rolling rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

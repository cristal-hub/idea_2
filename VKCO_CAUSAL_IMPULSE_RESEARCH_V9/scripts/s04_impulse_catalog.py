"""V9 s04 — independent market impulse catalog on the FULL evaluated sample.

Method 1 (W1): retrospective price waves on 1m closes (zigzag per fixed
threshold set; ORACLE_LABEL — boundaries use future info, allowed only for
evaluation, never for decisions). Nesting: parent = wave at the next
coarser threshold containing the child; nesting_level 0 = top-level.

Method 2 (W2): target-reach events after every minute anchor: P(price
reaches +X% before -0.3% adverse gate), per horizon (1..60 min, eod).
Candle-resolution on ALL 491 days; tick-exact order-of-touch refinement
on a 12-day W sample (ticks exist only for W).

No double counting: waves are non-overlapping per scale, children marked
with parent_id; W2 events are a separate category, never summed with W1.
"""
from __future__ import annotations

import datetime as dtm
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CSV_DIR, EVAL_SIM_DAYS, IMPULSE_THRESHOLDS_PCT,
                       M2_ADVERSE_PCT, M2_HORIZONS_MIN, M2_TARGETS_PCT, REPO,
                       VERIF_DIR, W_DAYS, eng_io, dump_json, log, msk_ts_us,
                       scale_class, segment_of, write_csv)

BIG = np.iinfo(np.int64).max
GATE = M2_ADVERSE_PCT / 100.0
THRS = sorted(IMPULSE_THRESHOLDS_PCT)


def load_day(day: str):
    rows = eng_io.load_candles(day)
    high = np.array([r["high"] for r in rows])
    low = np.array([r["low"] for r in rows])
    close = np.array([r["close"] for r in rows])
    vol = np.array([r["volume"] for r in rows])
    begins = [r["begin"] for r in rows]
    return high, low, close, vol, begins


def zigzag_waves(close: np.ndarray, thr: float):
    """Alternating confirmed pivots; returns (lo_idx, hi_idx) up-wave spans."""
    n = len(close)
    if n < 3:
        return []
    mode = 0
    lo_i = hi_i = 0
    lo_v = hi_v = close[0]
    pivots = []
    pend_i, pend_v = 0, close[0]
    for i in range(1, n):
        c = close[i]
        if mode == 0:
            if c < lo_v:
                lo_i, lo_v = i, c
            if c > hi_v:
                hi_i, hi_v = i, c
            if hi_v >= lo_v * (1 + thr):
                if hi_i > lo_i:
                    pivots.append((lo_i, lo_v, "L"))
                    mode, pend_i, pend_v = 1, hi_i, hi_v
                else:
                    pivots.append((hi_i, hi_v, "H"))
                    mode, pend_i, pend_v = -1, lo_i, lo_v
        elif mode == 1:
            if c > pend_v:
                pend_i, pend_v = i, c
            elif c <= pend_v * (1 - thr):
                pivots.append((pend_i, pend_v, "H"))
                mode, pend_i, pend_v = -1, i, c
        else:
            if c < pend_v:
                pend_i, pend_v = i, c
            elif c >= pend_v * (1 + thr):
                pivots.append((pend_i, pend_v, "L"))
                mode, pend_i, pend_v = 1, i, c
    waves = []
    for k in range(len(pivots) - 1):
        a, b = pivots[k], pivots[k + 1]
        if a[2] == "L" and b[2] == "H" and b[0] > a[0]:
            waves.append((a[0], b[0]))
    return waves


def wave_rows(day, seg, high, low, close, vol, begins):
    n = len(close)
    all_waves = {}
    for thr_pct in IMPULSE_THRESHOLDS_PCT:
        thr = thr_pct / 100.0
        rows = []
        for k, (a, b) in enumerate(zigzag_waves(close, thr)):
            amp = close[b] / close[a] - 1.0
            c_seg = close[a:b + 1]
            steps = float(np.abs(np.diff(c_seg)).sum())
            peak_run = c_seg[0]
            interim_dd = 0.0
            for c in c_seg:
                peak_run = max(peak_run, c)
                interim_dd = min(interim_dd, c / peak_run - 1.0)
            rows.append({
                "impulse_id": f"W1_t{thr_pct:g}_{day}_{k}",
                "method": "W1_waves", "day": day, "segment": seg,
                "threshold_pct": thr_pct,
                "scale_class": scale_class(amp * 100),
                "base_idx": int(a), "peak_idx": int(b),
                "base_ts": begins[a], "peak_ts": begins[b],
                "base_price": round(float(close[a]), 4),
                "peak_price": round(float(close[b]), 4),
                "amplitude_pct": round(amp * 100, 4),
                "amplitude_highlow_pct": round(
                    float(high[a:b + 1].max() / low[a:b + 1].min() - 1) * 100, 4),
                "duration_min": int(b - a),
                "speed_pct_per_min": round(amp * 100 / max(b - a, 1), 5),
                "max_interim_dd_pct": round(interim_dd * 100, 4),
                "directness": round(float((c_seg[-1] - c_seg[0]) / steps)
                                    if steps > 0 else 0.0, 4),
                "volume_sum": float(vol[a:b + 1].sum()),
                "n_bars": int(b - a + 1),
                "oracle_label": "ORACLE_LABEL",
                "parent_id": "", "nesting_level": -1,
            })
        all_waves[thr_pct] = rows
    # nesting parents
    id_row = {}
    for thr_pct in THRS:
        for r in all_waves[thr_pct]:
            id_row[r["impulse_id"]] = r
    for j, thr_pct in enumerate(THRS[:-1]):
        coarser = THRS[j + 1]
        coarse_waves = all_waves[coarser]
        for r in all_waves[thr_pct]:
            parent = None
            for w in coarse_waves:
                if w["base_idx"] <= r["base_idx"] and \
                        r["peak_idx"] <= w["peak_idx"]:
                    parent = w["impulse_id"]
                    break
            r["parent_id"] = parent or ""
    # nesting levels (memoized up the parent chain)
    def level(rid, seen=None):
        seen = seen or set()
        if rid not in id_row:
            return 0
        r = id_row[rid]
        if r["nesting_level"] >= 0:
            return r["nesting_level"]
        pid = r["parent_id"]
        if not pid or pid in seen:
            r["nesting_level"] = 0
        else:
            seen.add(pid)
            r["nesting_level"] = 1 + level(pid, seen)
        return r["nesting_level"]

    out = []
    for thr_pct in THRS:
        for r in all_waves[thr_pct]:
            level(r["impulse_id"])
            out.append(r)
    return out


def method2_day(high, low, close):
    """first-touch offsets (in 1m bars, strictly after anchor candle)."""
    n = len(close)
    res = {}
    for t_pct in M2_TARGETS_PCT:
        T = close * (1 + t_pct / 100.0)
        G = close * (1 - GATE)
        first_t = np.full(n, BIG, dtype=np.int64)
        first_g = np.full(n, BIG, dtype=np.int64)
        for k in range(1, n):
            m = first_t[:n - k] == BIG
            first_t[:n - k][m & (high[k:] >= T[:n - k])] = k
            m = first_g[:n - k] == BIG
            first_g[:n - k][m & (low[k:] <= G[:n - k])] = k
        res[(t_pct, "eod")] = (first_t, first_g)
        for H in [h for h in M2_HORIZONS_MIN if h > 0]:
            res[(t_pct, H)] = (
                np.where(first_t <= H, first_t, BIG),
                np.where(first_g <= H, first_g, BIG))
    return res


def suffix_maxmin(high, low):
    fmax = np.maximum.accumulate(high[::-1])[::-1]
    fmin = np.minimum.accumulate(low[::-1])[::-1]
    return fmax, fmin


def method2_summary_row(day, seg, close, high, low, res):
    n = len(close)
    fmax, fmin = suffix_maxmin(high, low)
    rows = []
    valid = np.arange(n) < n - 1
    for (t_pct, H), (ht, hg) in res.items():
        tgt = (ht < hg)
        adv = (hg < ht)
        amb = (ht == hg) & (ht != BIG)
        nei = (ht == BIG) & (hg == BIG)
        row = {
            "day": day, "segment": seg, "target_pct": t_pct, "horizon": H,
            "n_anchors": int(valid.sum()),
            "p_target_first": round(float(tgt[valid].mean()), 5),
            "p_adverse_first": round(float(adv[valid].mean()), 5),
            "p_ambiguous": round(float(amb[valid].mean()), 5),
            "p_neither": round(float(nei[valid].mean()), 5),
        }
        if H == "eod":
            row["mean_mfe_pct"] = round(float(((fmax / close - 1) * 100)[valid].mean()), 4)
            row["mean_mae_pct"] = round(float(((fmin / close - 1) * 100)[valid].mean()), 4)
        rows.append(row)
    return rows


def tick_refine_day(day, seg, close, begins):
    """Tick-exact eod order-of-touch on W sample days (per target)."""
    z = np.load(REPO / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz")
    ts, price = z["ts_us"], z["price"]
    minute_end = np.array([msk_ts_us(b) + 59_999_000 for b in begins],
                          dtype=np.int64)
    out = []
    for t_pct in M2_TARGETS_PCT:
        T = close * (1 + t_pct / 100.0)
        G = close * (1 - GATE)
        for i in range(len(close) - 1):
            p0 = int(np.searchsorted(ts, minute_end[i]))
            if p0 >= len(ts):
                continue
            sp, st = price[p0:], ts[p0:]
            up = np.flatnonzero(sp >= T[i])
            dn = np.flatnonzero(sp <= G[i])
            ui = int(up[0]) if len(up) else None
            di_ = int(dn[0]) if len(dn) else None
            if ui is None and di_ is None:
                tick_says = "neither"
            elif di_ is None or (ui is not None and ui < di_):
                tick_says = "target"
            elif ui is None or di_ < ui:
                tick_says = "adverse"
            else:
                tick_says = "ambiguous"
            out.append({
                "day": day, "segment": seg, "target_pct": t_pct,
                "anchor_idx": i, "anchor_ts": begins[i],
                "horizon": "eod", "tick_resolution": tick_says,
                "delay_target_min": round(
                    (st[ui] - minute_end[i]) / 6e7, 2) if ui is not None else None,
            })
    return out


def main() -> int:
    waves_all, m2_rows, daily_counts, tick_rows = [], [], [], []
    tick_ref_days = {W_DAYS[i] for i in
                     (0, 8, 16, 24, 32, 40, 48, 56, 64, 72, 78, 80)}
    n_days = len(EVAL_SIM_DAYS)
    for di, day in enumerate(EVAL_SIM_DAYS):
        seg = segment_of(day)
        high, low, close, vol, begins = load_day(day)
        waves_all.extend(wave_rows(day, seg, high, low, close, vol, begins))
        res = method2_day(high, low, close)
        m2_rows.extend(method2_summary_row(day, seg, close, high, low, res))
        cnt = {}
        for r in waves_all:
            if r["day"] == day:
                cnt[r["threshold_pct"]] = cnt.get(r["threshold_pct"], 0) + 1
        daily_counts.append({"day": day, "segment": seg,
                             **{f"waves_t{t:g}": cnt.get(t, 0)
                                for t in IMPULSE_THRESHOLDS_PCT}})
        if day in tick_ref_days:
            tick_rows.extend(tick_refine_day(day, seg, close, begins))
        if (di + 1) % 100 == 0:
            log(f"  catalog {di + 1}/{n_days} days, waves so far {len(waves_all)}")
    write_csv(CSV_DIR / "impulse_catalog.csv", waves_all)
    write_csv(CSV_DIR / "method2_events_by_day.csv", m2_rows)
    write_csv(CSV_DIR / "impulse_daily_counts.csv", daily_counts)
    write_csv(VERIF_DIR / "method2_tick_refinement_W.csv", tick_rows)

    agg = {}
    name_map = {"tgt": "p_target_first", "adv": "p_adverse_first",
                "amb": "p_ambiguous", "nei": "p_neither"}
    for r in m2_rows:
        key = (r["segment"], r["target_pct"], r["horizon"])
        a = agg.setdefault(key, {"n": 0, "tgt": 0.0, "adv": 0.0,
                                 "amb": 0.0, "nei": 0.0})
        a["n"] += r["n_anchors"]
        for k, col in name_map.items():
            a[k] += r[col] * r["n_anchors"]
    agg_rows = [{"segment": s, "target_pct": t, "horizon": h,
                 "n_anchors": a["n"],
                 "p_target_first": round(a["tgt"] / max(a["n"], 1), 5),
                 "p_adverse_first": round(a["adv"] / max(a["n"], 1), 5),
                 "p_ambiguous": round(a["amb"] / max(a["n"], 1), 5),
                 "p_neither": round(a["nei"] / max(a["n"], 1), 5)}
                for (s, t, h), a in sorted(
                    agg.items(), key=lambda kv: (kv[0][0], kv[0][1],
                                                 str(kv[0][2])))]
    write_csv(CSV_DIR / "method2_probability_table.csv", agg_rows)

    by = {}
    for r in waves_all:
        b = by.setdefault((r["segment"], r["threshold_pct"]),
                          {"n": 0, "amp": [], "dur": [], "top": 0})
        b["n"] += 1
        b["amp"].append(r["amplitude_pct"])
        b["dur"].append(r["duration_min"])
        if r["nesting_level"] == 0:
            b["top"] += 1
    summary_rows = []
    for (seg, t), b in sorted(by.items()):
        amp = np.array(b["amp"])
        summary_rows.append({
            "segment": seg, "threshold_pct": t, "n_waves": b["n"],
            "top_level_n": b["top"],
            "mean_amp_pct": round(float(amp.mean()), 3),
            "median_amp_pct": round(float(np.median(amp)), 3),
            "p90_amp_pct": round(float(np.quantile(amp, 0.9)), 3),
            "max_amp_pct": round(float(amp.max()), 3),
            "mean_duration_min": round(float(np.mean(b["dur"])), 1)})
    write_csv(CSV_DIR / "impulse_catalog_summary.csv", summary_rows)
    dump_json(VERIF_DIR / "impulse_catalog_meta.json", {
        "n_days": n_days, "n_wave_rows": len(waves_all),
        "thresholds_pct": IMPULSE_THRESHOLDS_PCT,
        "m2_gate_pct": M2_ADVERSE_PCT, "m2_targets_pct": M2_TARGETS_PCT,
        "m2_horizons": M2_HORIZONS_MIN, "tick_ref_days": sorted(tick_ref_days),
        "oracle_note": "W1 boundaries use future info (ORACLE_LABEL); W2 "
                       "anchors causal, forward windows evaluation-only",
    })
    log(f"s04 catalog: {len(waves_all)} waves on {n_days} days, "
        f"{len(agg_rows)} m2 aggregate rows, {len(tick_rows)} tick-refined")
    return 0


if __name__ == "__main__":
    sys.exit(main())

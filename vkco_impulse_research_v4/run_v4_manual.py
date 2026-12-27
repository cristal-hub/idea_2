"""Stages 1 and 7: manual entries features and per-family diagnostics.

Stage 1: manual_entries_features.csv - one row per manual entry (M1-M10),
every value either reconstructed from historical data (authoritative) or
marked as visual/unknown.

Stage 7: manual_entry_comparison.csv + manual_entry_diagnostics.md +
per-movement timeline CSVs - how each family/config behaves around each
manual entry (window: -30 min ... +15 min), including block reasons.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from common import (REPO_ROOT, REPORTS, MANUAL, msk, load_day_rows, write_csv)
from features import build_day_features
from families import build_primitive_configs, run_family
from vkco_strategy_tester_v3 import load_config, IntrabarEngine
from vkco_engine import load_ticks

SCREENSHOT_OF = {"M1": "1.jpg", "M2": "2.jpg", "M3": "3-4.jpg", "M4": "3-4.jpg",
                 "M5": "5.jpg", "M6": "6.jpg", "M7": "7.jpg", "M8": "8.jpg",
                 "M9": "9.jpg", "M10": "10.jpg"}

# corrected M7 exit price (per user instruction and manual audit)
EXIT_PRICE_CORRECTION = {"M7": 211.35}


def load_manual_movements():
    rows = []
    with (REPO_ROOT / "vkco_manual_annotations.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["record_type"] == "movement":
                rows.append(r)
    return rows


def _fmt(v, n=4):
    if v is None:
        return ""
    if isinstance(v, float):
        return round(v, n)
    return v


def manual_features_row(mv, feats, ctx_row_idx) -> dict:
    """Reconstruct features at the manual entry tick (row in corrected stream)."""
    f = feats.f
    i = ctx_row_idx
    L = f["last_closed"][i]
    price = feats.stream[i][1]
    local = msk(feats.stream[i][0])
    # last event times before entry tick
    def last_event(ev):
        best = None
        for j in range(i + 1):
            if feats.stream[j][{"mst_up": 2, "mst_down": 3, "macd_up": 4,
                                "macd_down": 5, "bst_up": 6}[ev]]:
                best = j
        return best

    j_bst = last_event("bst_up")
    j_mst_up = last_event("mst_up")
    j_mst_dn = last_event("mst_down")
    j_macd_up = last_event("macd_up")
    j_macd_dn = last_event("macd_down")

    def last_flip_time(j):
        return msk(feats.stream[j][0]).strftime("%H:%M:%S") if j is not None else ""

    mst_dir_i = f["mst_dir_i"][i]
    bst_dir_i = f["bst_dir_i"][i]
    bst_line_i = f["bst_line_i"][i]
    mst_line_i = f["mst_line_i"][i]
    macd_i = f["macd_i"][i]
    macd_sig_i = f["macd_sig_i"][i]
    hist_i = f["hist_i"][i]
    rsi_c = f["rsi_c"][i]
    adx_c = f["adx_c"][i]
    pdi_c = f["pdi_c"][i]
    ndi_c = f["ndi_c"][i]
    vwap = feats.vwap[i]
    minute_vol = feats.minute_vol[i] or 0
    vol_ma20 = feats.c_vol_ma20[L] if L >= 0 else None
    lh3 = feats.c_local_high[3][L] if L >= 0 else None
    lh20 = feats.c_local_high[20][L] if L >= 0 else None
    ll3 = feats.c_local_low[3][L] if L >= 0 else None
    ll10 = feats.c_local_low[10][L] if L >= 0 else None
    w20pct = feats.c_w20_pct[L] if L >= 0 else None

    manual_price = float(mv["entry_price_manual"])
    pullback_depth = ((lh20 - price) / price) if lh20 else None
    return {
        "movement_id": mv["movement_id"],
        "screenshot": SCREENSHOT_OF[mv["movement_id"]],
        "date": mv["date"],
        "entry_time_manual_msk": mv["entry_time"],
        "entry_price_manual": manual_price,
        "exit_time_manual_msk": mv["exit_time"],
        "exit_price_manual": mv["exit_price_manual"],
        "exit_price_recorded": mv.get("exit_price_recorded") or EXIT_PRICE_CORRECTION.get(mv["movement_id"], mv["exit_price_manual"]),
        "entry_tick_msk": local.strftime("%H:%M:%S.%f")[:-3],
        "entry_tick_price_data": _fmt(price),
        "MST_direction_at_entry": _fmt(mst_dir_i, 0),
        "MST_line_at_entry": _fmt(mst_line_i),
        "MST_last_flip_before": (f"mst_up {last_flip_time(j_mst_up)}" if (j_mst_up and (j_mst_dn is None or j_mst_up > j_mst_dn))
                                 else f"mst_down {last_flip_time(j_mst_dn)}" if j_mst_dn is not None else "none(warmup)"),
        "BST_direction_at_entry": _fmt(bst_dir_i, 0),
        "BST_line_at_entry": _fmt(bst_line_i),
        "BST_last_flip_up_before": last_flip_time(j_bst),
        "price_vs_BST": ("above" if (bst_line_i and price > bst_line_i) else "below" if bst_line_i else "unknown"),
        "price_vs_BST_dist_pct": _fmt((price - bst_line_i) / bst_line_i if bst_line_i else None),
        "price_vs_MST": ("above" if (mst_line_i and price > mst_line_i) else "below" if mst_line_i else "unknown"),
        "price_vs_MST_dist_pct": _fmt((price - mst_line_i) / mst_line_i if mst_line_i else None),
        "MACD_line": _fmt(macd_i), "MACD_signal": _fmt(macd_sig_i),
        "MACD_state": ("above_signal" if (macd_i and macd_sig_i and macd_i > macd_sig_i)
                       else "below_signal" if macd_i and macd_sig_i else "unknown"),
        "MACD_hist": _fmt(hist_i),
        "MACD_last_event_before": (f"up {last_flip_time(j_macd_up)}" if (j_macd_up and (j_macd_dn is None or j_macd_up > j_macd_dn))
                                   else f"down {last_flip_time(j_macd_dn)}" if j_macd_dn is not None else "none"),
        "MACD_up_age_sec": _fmt((local - msk(feats.stream[j_macd_up][0])).total_seconds() if j_macd_up is not None else None, 0),
        "RSI14_closed": _fmt(rsi_c, 2),
        "ADX14_closed": _fmt(adx_c, 2),
        "pDI": _fmt(pdi_c, 2), "nDI": _fmt(ndi_c, 2),
        "VWAP_session": _fmt(vwap),
        "price_vs_VWAP": ("above" if (vwap and price > vwap) else "below" if vwap else "unknown"),
        "price_vs_VWAP_dist_pct": _fmt((price - vwap) / vwap if vwap else None),
        "volume_entry_minute": _fmt(minute_vol, 0),
        "volume_MA20": _fmt(vol_ma20, 0),
        "volume_ratio_vs_MA20": _fmt(minute_vol / vol_ma20 if vol_ma20 else None, 3),
        "local_high3": _fmt(lh3), "local_high20": _fmt(lh20),
        "local_low3": _fmt(ll3), "local_low10": _fmt(ll10),
        "break_local_max3": ("yes" if (lh3 and price > lh3) else "no" if lh3 else "unknown"),
        "pullback_depth_from_high20_pct": _fmt(pullback_depth * 100 if pullback_depth is not None else None, 3),
        "consolidation_w20_percentile": _fmt(w20pct, 3),
        "distance_from_local_min10_pct": _fmt((price - ll10) / ll10 * 100 if ll10 else None, 3),
        "entry_candle_range_pct": _fmt((f["bar_high"][i] - f["bar_low"][i]) / price * 100 if f["bar_high"][i] else None, 3),
        "source_note": ("все значения колонок *_data восстановлены из тиков CorrectedRecorder; "
                        "направления MST/BST и MACD подтверждены визуально на скриншоте; "
                        "M7: цена выхода исправлена на 211.35"),
    }


def main() -> int:
    cfg = load_config(REPO_ROOT / "vkco_tester_v3_config.json")
    movements = load_manual_movements()
    feats_by_day = {}
    rows = []
    for mv in movements:
        day = mv["date"]
        if day not in feats_by_day:
            feats_by_day[day] = build_day_features(day, cfg)
        feats = feats_by_day[day]
        # find the stream row closest to the manual entry time (MSK)
        target = datetime.fromisoformat(f"{day}T{mv['entry_time']}:00").replace(tzinfo=None)
        best_i, best_dt = None, None
        for i, rec in enumerate(feats.stream):
            lt = msk(rec[0]).replace(tzinfo=None)
            d = abs((lt - target).total_seconds())
            if best_dt is None or d < best_dt:
                best_dt, best_i = d, i
        row = manual_features_row(mv, feats, best_i)
        rows.append(row)
    write_csv(MANUAL / "manual_entries_features.csv", rows)
    print(f"manual_entries_features.csv: {len(rows)} rows")

    # ---- stage 7: family diagnostics around each manual entry -------------
    diag_configs = list(build_primitive_configs())
    # add the 4 final OOS configs and V3 baseline
    from run_v4_sweep import all_configs_with_filters
    reg = {c["config_id"]: c for c in all_configs_with_filters()}
    for fid in ("A_Pmst_macd_combo_vwap-above_adx-adx_rising_filt",
                "A_Pmst_macd_adx-adx_rising_filt",
                "A_Pmst_macd_vwap-above_filt",
                "F_nolow_brk_adx-adx25_filt"):
        base = fid[:-5] if fid.endswith("_filt") else fid
        if base in reg:
            c = dict(reg[base])
            c["config_id"] = fid
            diag_configs.append(c)

    ctx = __import__("vkco_accum_core", fromlist=["make_context"]).make_context(
        "vkco_tester_v3_config.json")
    comparison = []
    timelines_md = []
    tl_dir = MANUAL / "timelines"
    tl_dir.mkdir(parents=True, exist_ok=True)

    for mv in movements:
        day = mv["date"]
        feats = feats_by_day[day]
        target = datetime.fromisoformat(f"{day}T{mv['entry_time']}:00").replace(tzinfo=None)
        w_lo = target - timedelta(minutes=30)
        w_hi = target + timedelta(minutes=15)
        # V3 baseline result
        v3_trades, v3_armed = _run_v3_day(day, cfg)
        results = []
        for c in diag_configs:
            res = run_family(c, feats, ctx, day, sample="manual_diag")
            results.append((c["config_id"], c["family"], res))
        results.append(("V3_baseline", "V3", {"trades": v3_trades, "armed": v3_armed,
                                              "rejects": [], "events": []}))
        for cid, fam, res in results:
            trades_w = [t for t in res["trades"]
                        if w_lo <= msk(datetime.fromisoformat(t["entry_time"])).replace(tzinfo=None) <= w_hi]
            armed_w = []
            for a in res.get("armed", []):
                at = msk(a[0]).replace(tzinfo=None)
                if w_lo <= at <= w_hi:
                    armed_w.append(a)
            rej_w = defaultdict(int)
            for rj in res.get("rejects", []):
                try:
                    rt = msk(datetime.fromisoformat(rj["time"])).replace(tzinfo=None)
                except Exception:
                    continue
                if w_lo <= rt <= w_hi:
                    for reason in rj["reasons"]:
                        rej_w[reason] += 1
            entered = bool(trades_w)
            first = min(trades_w, key=lambda t: t["entry_time"]) if entered else None
            manual_price = float(mv["entry_price_manual"])
            comparison.append({
                "movement_id": mv["movement_id"], "date": day,
                "manual_entry_time": mv["entry_time"],
                "manual_price": manual_price,
                "config_id": cid, "family": fam,
                "entered_in_window": int(entered),
                "entry_time": first["entry_time"] if first else "",
                "entry_time_msk": msk(datetime.fromisoformat(first["entry_time"])).strftime("%H:%M:%S") if first else "",
                "entry_price": _fmt(first["entry_price"]) if first else "",
                "entry_vs_manual_sec": _fmt((datetime.fromisoformat(first["entry_time"]) - datetime.fromisoformat(f"{day}T{mv['entry_time']}:00+03:00")).total_seconds(), 0) if first else "",
                "entry_price_minus_manual": _fmt(first["entry_price"] - manual_price, 3) if first else "",
                "armed_in_window": len(armed_w),
                "armed_times": "; ".join(msk(a[0]).strftime("%H:%M:%S") for a in armed_w[:6]),
                "block_reasons_in_window": json.dumps(dict(rej_w), ensure_ascii=False),
                "exit_reason": first.get("exit_reason") if first else "",
            })
        # timeline CSV (per movement)
        _write_timeline(mv, feats, target, tl_dir)

    write_csv(MANUAL / ".." / "reports" / "manual_entry_comparison.csv", comparison)
    print(f"manual_entry_comparison.csv: {len(comparison)} rows")
    return 0


def _run_v3_day(day, cfg):
    ticks = load_ticks([REPO_ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
    eng = IntrabarEngine(warmup_bars=int(cfg["warmup_bars"]),
                         commission_rate=float(cfg["commission_buy"]),
                         slippage_rate=float(cfg["slippage_buy"]),
                         session_end=cfg["_session_end_time"],
                         be_activation_pct=float(cfg["be_activation_pct"]),
                         be_stop_level_pct=float(cfg["be_stop_level_pct"]),
                         trail_activation_pct=float(cfg["trail_activation_pct"]),
                         trail_step_pct=float(cfg["trail_step_pct"]),
                         trail_offset_pct=float(cfg["trail_offset_pct"]),
                         entry_mode="baseline")
    eng.run(ticks)
    trades = []
    for t in eng.trades:
        t2 = dict(t)
        t2.setdefault("config_id", "V3_baseline")
        t2.setdefault("family", "V3")
        trades.append(t2)
    armed = []
    for e in eng.events:
        if e.get("event") == "ENTRY_ARMED":
            t = e["time"]
            if isinstance(t, str):
                t = datetime.fromisoformat(t)
            armed.append((t, "V3", e.get("price")))
    return trades, armed


def _write_timeline(mv, feats, target_msk_naive, tl_dir: Path):
    """Minute-level timeline -30..+15 min around the manual entry."""
    f = feats.f
    rows = []
    lo = target_msk_naive - timedelta(minutes=30)
    hi = target_msk_naive + timedelta(minutes=16)
    # minute candles in window
    for c in feats.eng.candles:
        m = c["minute"]
        if not (lo <= m <= hi):
            continue
        j = c["idx"]
        row = {
            "minute": m.strftime("%H:%M"),
            "open": _fmt(c["open"], 2), "high": _fmt(c["high"], 2),
            "low": _fmt(c["low"], 2), "close": _fmt(c["close"], 2),
            "volume": _fmt(feats.c_vol[j], 0),
            "mst_dir": feats.c_mst_dir[j], "mst_line": _fmt(feats.c_mst_line[j], 3),
            "bst_dir": feats.c_bst_dir[j], "bst_line": _fmt(feats.c_bst_line[j], 3),
            "macd_hist": _fmt(feats.c_hist[j], 4),
            "rsi": _fmt(feats.c_rsi[j], 2), "adx": _fmt(feats.c_adx[j], 2),
            "pdi": _fmt(feats.c_pdi[j], 2), "ndi": _fmt(feats.c_ndi[j], 2),
            "vwap": _fmt(feats.c_vwap_end[j], 3),
            "local_high3": _fmt(feats.c_local_high[3][j], 3),
            "local_low3": _fmt(feats.c_local_low[3][j], 3),
            "local_high20": _fmt(feats.c_local_high[20][j], 3),
            "local_low20": _fmt(feats.c_local_low[20][j], 3),
            "manual_entry_minute": int(target_msk_naive.replace(second=0, microsecond=0) == m),
        }
        rows.append(row)
    write_csv(tl_dir / f"{mv['movement_id']}_timeline.csv", rows)


if __name__ == "__main__":
    sys.exit(main())

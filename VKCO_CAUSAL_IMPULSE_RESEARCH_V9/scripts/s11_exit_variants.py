"""V9 s11 — exit/management variants on FIXED entries (ТЗ §18, stage O).

Entries are frozen (exact baseline trades of each config, X1). Each trade
is replayed independently from its entry batch with an alternative exit
variant; the initial stop stays as recorded; stops never decrease; stop
fills = min(stop, batch_low)*(1-slip); BE activation on batch close (V6.1
semantics). ATR10 / swing-low context is recomputed from committed bars
(engine semantics) and is identical across variants.
Variants: X0 (BE+TS), C1, C2, A1, A2, A3, S1, HOLD_EOD (no management).
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CONFIGS, CONFIG_LABEL, CSV_DIR, REPO, V9_DIR, log,
                       read_csv, utc_ts_us, write_csv)
from exit_manager import ExitManager, Position, VARIANTS

DAY_CTX = {}


def day_context(day: str):
    """Per-batch (atr10, swing5, b_low/high/close) from committed bars."""
    if day in DAY_CTX:
        return DAY_CTX[day]
    z = np.load(REPO / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz")
    ts, price = z["ts_us"], z["price"]
    change = np.flatnonzero(np.diff(ts)) + 1
    bstart = np.concatenate([[0], change])
    bend = np.concatenate([change, [len(ts)]])
    b_ts = ts[bstart]
    b_low = np.minimum.reduceat(price, bstart).astype(float)
    b_high = np.maximum.reduceat(price, bstart).astype(float)
    b_close = price[bend - 1].astype(float)
    minutes = ((b_ts // 60_000_000) + 1) * 60_000_000  # minute boundaries
    # engine session end: first batch with MSK time >= 22:59:00
    msk_secs = (b_ts / 1e6 + 3 * 3600) % 86400
    ses_idx_arr = np.flatnonzero(msk_secs >= 22 * 3600 + 59 * 60)
    ses_end_idx = int(ses_idx_arr[0]) if len(ses_idx_arr) else len(b_ts) - 1
    bars = []          # (high, low, close) committed bars
    atr10_arr = np.zeros(len(b_ts))
    swing5_arr = np.zeros(len(b_ts))
    cur_hi, cur_lo = b_high[0], b_low[0]
    cur_min = minutes[0]
    for i in range(len(b_ts)):
        if minutes[i] != cur_min:
            bars.append((cur_hi, cur_lo, b_close[i - 1]))
            cur_hi, cur_lo, cur_min = b_high[i], b_low[i], minutes[i]
        else:
            cur_hi = max(cur_hi, b_high[i])
            cur_lo = min(cur_lo, b_low[i])
        n = len(bars)
        if n >= 10:
            trs = []
            for k in range(n - 10, n):
                h, l, c = bars[k]
                pc = bars[k - 1][2] if k > 0 else None
                trs.append(h - l if pc is None
                           else max(h - l, abs(h - pc), abs(l - pc)))
            atr10_arr[i] = sum(trs) / 10.0
        else:
            atr10_arr[i] = np.nan
        swing5_arr[i] = min(l for _, l, _ in bars[-5:]) if bars else np.nan
    DAY_CTX[day] = (b_ts, b_low, b_high, b_close, atr10_arr, swing5_arr,
                    ses_end_idx)
    if len(DAY_CTX) > 4:
        DAY_CTX.pop(next(iter(DAY_CTX)))
    return DAY_CTX[day]


def replay_variant(day, entry_ts_us, entry_price, initial_stop, kind_key):
    b_ts, b_low, b_high, b_close, atr_arr, swing_arr, ses_end = day_context(day)
    i0 = int(np.searchsorted(b_ts, entry_ts_us))
    params = dict(VARIANTS[kind_key])
    mgr = ExitManager(params, 0.0005, 0.0002)
    pos = Position(signal_ts="", signal_batch_idx=i0, entry_ts="",
                   entry_batch_idx=i0, entry_price=entry_price,
                   entry_decision_price=entry_price,
                   initial_stop=initial_stop, stop=initial_stop,
                   entry_commission=entry_price * 0.0005)
    pos.peak = entry_price
    exit_px = None
    i = i0 + 1
    while i < len(b_ts):
        if i >= ses_end:
            exit_px = float(b_close[i]) * (1 - 0.0002)  # SESSION_END close
            break
        if b_low[i] <= pos.stop:
            exit_px = min(pos.stop, float(b_low[i])) * (1 - 0.0002)
            break
        new_mfe = max(pos.mfe, (b_high[i] - entry_price) / entry_price)
        new_mae = min(pos.mae, (b_low[i] - entry_price) / entry_price)
        pos.mfe, pos.mae = new_mfe, new_mae
        pos.peak = max(pos.peak, b_high[i])
        atr10 = None if np.isnan(atr_arr[i]) else float(atr_arr[i])
        sw = None if np.isnan(swing_arr[i]) else float(swing_arr[i])
        mgr.on_batch(pos, int(b_ts[i]), "", float(b_close[i]),
                     float(b_high[i]), float(b_low[i]),
                     atr10=atr10, swing_low=sw)
        i += 1
    if exit_px is None:
        exit_px = float(b_close[ses_end]) * (1 - 0.0002)
    net = (exit_px - entry_price - entry_price * 0.0005 - exit_px * 0.0005)
    return net, pos.mfe, pos.mae


def main() -> int:
    VARIANTS_RUN = ["X1", "X0", "C1", "C2", "A1", "A2", "A3", "S1", "HOLD_EOD"]
    rows = []
    summary = defaultdict(list)
    for fam, pol in CONFIGS:
        cfg = CONFIG_LABEL[(fam, pol)]
        trades = read_csv(V9_DIR / "csv" / f"trades_W_{cfg}.csv")
        for t in trades:
            day = t["entry_ts"][:10]
            e_us = utc_ts_us(t["entry_ts"])
            entry_p = float(t["entry_price"])
            initial_stop = float(t["initial_stop"])
            for vk in VARIANTS_RUN:
                if vk == "HOLD_EOD":
                    b_ts, b_low, b_high, b_close, _, _, ses_end = \
                        day_context(day)
                    i0 = int(np.searchsorted(b_ts, e_us))
                    exit_px = None
                    i = i0 + 1
                    mfe = mae = 0.0
                    while i < len(b_ts):
                        mfe = max(mfe, (float(b_high[i]) - entry_p) / entry_p)
                        mae = min(mae, (float(b_low[i]) - entry_p) / entry_p)
                        if i >= ses_end:
                            exit_px = float(b_close[i]) * (1 - 0.0002)
                            break
                        if b_low[i] <= initial_stop:
                            exit_px = min(initial_stop, float(b_low[i])) \
                                * (1 - 0.0002)
                            break
                        i += 1
                    if exit_px is None:
                        exit_px = float(b_close[ses_end]) * (1 - 0.0002)
                    net = (exit_px - entry_p - entry_p * 0.0005
                           - exit_px * 0.0005)
                    mfe = round(mfe * 100, 4)
                    mae = round(mae * 100, 4)
                else:
                    net, mfe, mae = replay_variant(day, e_us, entry_p,
                                                   initial_stop, vk)
                rows.append({"config": cfg, "entry_ts": t["entry_ts"],
                             "day": day, "variant": vk,
                             "actual_net_X1": float(t["net"]),
                             "variant_net": round(net, 5),
                             "variant_mfe_pct": mfe, "variant_mae_pct": mae})
                summary[(cfg, vk)].append(net)
    out_rows = []
    for (cfg, vk), nets in sorted(summary.items()):
        out_rows.append({
            "config": cfg, "variant": vk, "n_trades": len(nets),
            "net_sum": round(sum(nets), 4),
            "pf": round(sum(x for x in nets if x > 0)
                        / -sum(x for x in nets if x <= 0), 4)
            if sum(x for x in nets if x <= 0) < 0 else "",
            "winrate": round(sum(1 for x in nets if x > 0) / len(nets), 4),
            "avg_net": round(float(np.mean(nets)), 5)})
    write_csv(CSV_DIR / "exit_variants_on_fixed_entries.csv", out_rows)
    write_csv(CSV_DIR / "exit_variants_trades.csv", rows)
    for r in out_rows:
        if r["variant"] in ("X1", "X0", "A3", "S1", "HOLD_EOD"):
            log(f"  {r['config']} {r['variant']}: net={r['net_sum']} "
                f"pf={r['pf']} wr={r['winrate']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

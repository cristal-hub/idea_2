"""V8 stage I: loss autopsy for F4 BST / F4 BST_ATR / F5 FIX08.

Uses the V7.1 two-year trade journal (full-precision) to decompose WHY the
strategies lose: entry timing, stop placement, post-entry favourable
movement, exit giveback, costs.  Descriptive only - no strategy changes.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V71R = REPO / "vkco_research_v7_1" / "reports"
OUT = Path(__file__).resolve().parent / "reports"
OUT.mkdir(parents=True, exist_ok=True)


def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d, (c + h) / d


def main():
    tr = pd.read_csv(V71R / "trades.csv", encoding="utf-8-sig")
    tr["hour_msk"] = pd.to_datetime(tr["entry_ts"]).dt.hour
    rows = []
    for cid, g in tr.groupby("config"):
        nets = g["net_pnl"].to_numpy()
        gross = g["gross_pnl"].to_numpy()
        comm = g["commission"].to_numpy()
        slip = g["slippage"].to_numpy()
        wins = nets > 0
        n = len(g)
        # 1. how much favourable movement existed after entry?
        mfe = g["mfe_pct"].to_numpy()
        mae = g["mae_pct"].to_numpy()
        # captured fraction: realized gross / MFE (per trade, MFE>0)
        captured = np.where(mfe > 0, gross / (mfe / 100 * g["entry_price"]),
                            np.nan)
        # 2. stop-tightness proxy: MAE beyond the initial stop means the
        # stop was hit; how often did price go favourable AFTER a stop-out?
        stop_outs = g[g["exit_reason"].isin(
            ["INITIAL_BST_SL", "INITIAL_BST_ATR_SL", "FIXED_SL_X1"])]
        trail_outs = g[g["exit_reason"].isin(
            ["TRAILING_STOP", "BREAKEVEN_STOP", "ATR_TRAILING_STOP",
             "STRUCTURAL_STOP"])]
        sess_outs = g[g["exit_reason"] == "SESSION_END"]
        # MFE of losing trades: how many losers had >=0.5% favourable move?
        losers = g[~wins]
        losers_good_mfe = int((losers["mfe_pct"] >= 0.5).sum())
        # giveback: MFE% - realized%
        realized_pct = gross / g["entry_price"] * 100
        giveback = (mfe - realized_pct)
        rows.append({
            "config": cid, "trades": n,
            "net_pnl": round(float(nets.sum()), 2),
            "gross_pnl": round(float(gross.sum()), 2),
            "commission_total": round(float(comm.sum()), 2),
            "slippage_total": round(float(slip.sum()), 2),
            "winrate": round(float(wins.mean()), 4),
            "winrate_ci": json.dumps([round(x, 3) for x in wilson(wins.sum(), n)]),
            "avg_mfe_pct": round(float(np.nanmean(mfe)), 3),
            "avg_mae_pct": round(float(np.nanmean(mae)), 3),
            "avg_giveback_pct": round(float(np.nanmean(giveback)), 3),
            "median_captured_frac_of_mfe": round(float(np.nanmedian(captured)), 3),
            "stop_out_trades": len(stop_outs),
            "stop_out_share": round(len(stop_outs) / n, 3),
            "stop_out_net": round(float(stop_outs["net_pnl"].sum()), 2),
            "trail_out_trades": len(trail_outs),
            "trail_out_net": round(float(trail_outs["net_pnl"].sum()), 2),
            "session_end_trades": len(sess_outs),
            "session_end_net": round(float(sess_outs["net_pnl"].sum()), 2),
            "losers_with_mfe_ge_05pct": losers_good_mfe,
            "losers_with_mfe_ge_05pct_share": round(losers_good_mfe / max(1, len(losers)), 3),
            "mfe_p90_pct": round(float(np.nanpercentile(mfe, 90)), 3),
            "best_trade_net": round(float(nets.max()), 2),
            "worst_trade_net": round(float(nets.min()), 2),
        })
    df = pd.DataFrame(rows)
    df.to_csv(OUT / "loss_autopsy_summary.csv", index=False, encoding="utf-8-sig")

    # 2. what distinguishes winners from losers? (per config, per feature)
    feat_rows = []
    for cid, g in tr.groupby("config"):
        g = g.copy()
        g["win"] = (g["net_pnl"] > 0).astype(int)
        g["hour"] = pd.to_datetime(g["entry_ts"]).dt.hour
        g["dow"] = pd.to_datetime(g["entry_ts"]).dt.dayofweek
        g["entry_price_round"] = g["entry_price"]
        g["stop_dist_pct"] = (g["entry_price"] - g["initial_stop"]) / g["entry_price"] * 100
        g["hold_min"] = g["duration_sec"] / 60
        g["month"] = g["entry_ts"].str[:7]
        for feat in ("hour", "dow", "stop_dist_pct", "hold_min", "month",
                     "entry_price"):
            stats = []
            for val, sub in g.groupby(feat):
                stats.append({"value": str(val), "n": len(sub),
                              "winrate": round(sub["win"].mean(), 3),
                              "avg_net": round(sub["net_pnl"].mean(), 3),
                              "total_net": round(sub["net_pnl"].sum(), 2)})
            for st in stats:
                feat_rows.append({"config": cid, "feature": feat, **st})
    pd.DataFrame(feat_rows).to_csv(OUT / "loss_autopsy_by_feature.csv",
                                   index=False, encoding="utf-8-sig")

    # 3. hour-of-day table (entry timing quality)
    hour_rows = []
    for cid, g in tr.groupby("config"):
        g2 = g.copy()
        g2["hour"] = pd.to_datetime(g2["entry_ts"]).dt.hour
        for h, sub in g2.groupby("hour"):
            hour_rows.append({"config": cid, "hour_msk": int(h),
                              "trades": len(sub),
                              "winrate": round((sub["net_pnl"] > 0).mean(), 3),
                              "net_pnl": round(sub["net_pnl"].sum(), 2),
                              "avg_net": round(sub["net_pnl"].mean(), 3)})
    pd.DataFrame(hour_rows).to_csv(OUT / "loss_autopsy_by_hour.csv",
                                   index=False, encoding="utf-8-sig")
    print("[autopsy] done:", len(rows), "configs;",
          "F4_BST net:", df.iloc[0]["net_pnl"])


if __name__ == "__main__":
    main()

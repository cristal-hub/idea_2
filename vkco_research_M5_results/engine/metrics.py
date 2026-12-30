"""Trade metrics (ТЗ §19) + bootstrap/Wilson confidence intervals."""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd


def metrics_from_trades(df: pd.DataFrame, equity_base: float = 0.0) -> dict:
    """Metrics over a trade journal (per-share PnL, ₽)."""
    m: dict = {}
    n = len(df)
    m["trades"] = n
    if n == 0:
        for k in ("wins", "losses", "win_rate", "gross_pnl", "net_pnl",
                  "profit_factor", "avg_win", "avg_loss", "expectancy",
                  "max_drawdown", "max_loss_streak", "avg_duration_min",
                  "median_duration_min", "total_costs", "cost_share",
                  "pnl_per_trade", "best_trade", "worst_trade",
                  "net_wo_best", "net_wo_top3", "mfe_mean", "mae_mean"):
            m[k] = np.nan if "rate" not in k else np.nan
        m["trades"] = 0
        m["wins"] = m["losses"] = 0
        return m
    net = df["net"].to_numpy()
    gross = df["gross"].to_numpy()
    wins = net > 0
    losses = net < 0
    m["wins"] = int(wins.sum())
    m["losses"] = int(losses.sum())
    m["win_rate"] = float(wins.mean())
    m["gross_pnl"] = float(gross.sum())
    m["net_pnl"] = float(net.sum())
    gp = net[wins].sum()
    gl = -net[losses].sum()
    m["profit_factor"] = float(gp / gl) if gl > 0 else (np.inf if gp > 0 else np.nan)
    m["avg_win"] = float(net[wins].mean()) if wins.any() else 0.0
    m["avg_loss"] = float(net[losses].mean()) if losses.any() else 0.0
    m["expectancy"] = float(net.mean())
    # equity / max drawdown over the sequential trade sequence
    eq = np.cumsum(net)
    peak = np.maximum.accumulate(eq)
    m["max_drawdown"] = float((peak - eq).max())
    # longest losing streak
    max_streak = cur = 0
    for x in net:
        if x < 0:
            cur += 1
            max_streak = max(max_streak, cur)
        else:
            cur = 0
    m["max_loss_streak"] = max_streak
    if "duration_sec" in df and df["duration_sec"].notna().any():
        dm = df["duration_sec"] / 60.0
        m["avg_duration_min"] = float(dm.mean())
        m["median_duration_min"] = float(dm.median())
    else:
        m["avg_duration_min"] = m["median_duration_min"] = np.nan
    costs = df["entry_commission"] + df["exit_commission"] \
        + df["entry_slip"].abs() + df["exit_slip"].abs()
    m["total_costs"] = float(costs.sum())
    m["cost_share"] = float(costs.sum() / abs(gross.sum())) if gross.sum() != 0 else np.nan
    m["pnl_per_trade"] = float(net.mean())
    m["best_trade"] = float(net.max())
    m["worst_trade"] = float(net.min())
    srt = np.sort(net)[::-1]
    m["net_wo_best"] = float(net.sum() - srt[0])
    m["net_wo_top3"] = float(net.sum() - srt[:3].sum())
    if "mfe" in df:
        m["mfe_mean"] = float(df["mfe"].mean())
        m["mae_mean"] = float(df["mae"].mean())
    return m


def wilson_ci(k: int, n: int, z: float = 1.96) -> tuple:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d, (c + h) / d)


def bootstrap_mean_ci(x: np.ndarray, iters: int = 5000, seed: int = 42,
                      alpha: float = 0.05) -> tuple:
    if len(x) == 0:
        return (np.nan, np.nan)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), size=(iters, len(x)))
    means = x[idx].mean(axis=1)
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def monthly_results(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["month"] = pd.to_datetime(d["entry_ts"]).dt.strftime("%Y-%m")
    g = d.groupby("month")["net"].agg(trades="count", net_pnl="sum",
                                      win_rate=lambda s: (s > 0).mean())
    g["expectancy"] = d.groupby("month")["net"].mean()
    return g.reset_index()


def mfe_mae_capture(df: pd.DataFrame) -> dict:
    """Exit quality (ТЗ §14): how much of the move was kept / given back."""
    if len(df) == 0:
        return {}
    out = {}
    # MFE is a fraction of entry price; net is ₽/share
    entry = df["entry_decision_price"].to_numpy()
    potential = df["mfe"].to_numpy() * entry          # ₽ captured if exited at MFE
    kept = df["net"].to_numpy()
    out["potential_sum"] = float(potential.sum())
    out["captured_sum"] = float(kept.sum())
    out["capture_ratio"] = float(kept.sum() / potential.sum()) if potential.sum() > 0 else np.nan
    out["given_back_mean"] = float(((potential - kept).clip(lower=0)).mean())
    out["share_mfe_gt_1pct"] = float((df["mfe"] > 0.01).mean())
    out["share_mae_gt_1pct"] = float((df["mae"] < -0.01).mean())
    return out

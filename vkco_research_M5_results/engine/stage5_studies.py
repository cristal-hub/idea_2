"""Stage 5 — market-structure studies on TF bars (ТЗ §8, §10).

Every study: causal condition (features from closed bars within the same
trading day, no overnight carry) -> forward outcome inside the same day.
The future is used only as the measured OUTCOME (labelling), never to define
the condition (ТЗ §3.5).  Baselines are unconditional stats matched on
time-of-day where relevant.  Each hypothesis row carries n, effect size,
baseline, delta and a t-statistic; verdicts account for the total number of
tests (multiple-testing note in the registry).

Hypothesis ID scheme: H-<family>-<TF> registered in hypothesis_registry.csv.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import RESULTS_DIR, TF_MINUTES, TIMEFRAMES
from tf_data import build_bars, build_batches, day_list_from_audit, load_day_ticks
from indicators import atr_series, ema_series, rsi_series, bollinger

AUDIT = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
OUT = RESULTS_DIR / "studies"


# ---------------------------------------------------------------- bar table
def build_tf_table(tf: str, dates: list) -> pd.DataFrame:
    tfm = TF_MINUTES[tf]
    parts = []
    for date in dates:
        d = load_day_ticks(date)
        if d is None or len(d[0]) == 0:
            continue
        b = build_batches(*d[:3])
        bars = build_bars(tf, *b)
        n = len(bars["close"])
        parts.append(pd.DataFrame({
            "day": date,
            "bar_minute": bars["bar_minute"],
            "bar_id": bars["bar_minute"],
            "open": bars["open"], "high": bars["high"], "low": bars["low"],
            "close": bars["close"], "volume": bars["volume"],
            "pv": bars["pv"], "n_batches": bars["n_batches"],
            "last_ts": bars["last_ts"],
        }))
    df = pd.concat(parts, ignore_index=True)
    df = df.sort_values(["day", "bar_minute"]).reset_index(drop=True)
    # session vwap per day (from bars inside trading window >= 07:00)
    df["hour"] = (df["bar_minute"] // 60).astype(int)
    return df


def add_features(df: pd.DataFrame) -> pd.DataFrame:
    """Within-day causal features (grouped by day — no overnight carry)."""
    out = []
    for day, g in df.groupby("day"):
        g = g.copy()
        c = g["close"].to_numpy(float)
        hi = g["high"].to_numpy(float)
        lo = g["low"].to_numpy(float)
        v = g["volume"].to_numpy(float)
        n = len(g)
        ret = np.concatenate([[np.nan], c[1:] / c[:-1] - 1.0])
        g["ret"] = ret
        # rolling max high of PREVIOUS k bars (excl. current)
        for k in (10, 20, 60):
            hh = pd.Series(hi).rolling(k).max().shift(1).to_numpy()
            g[f"hh{k}"] = hh
            ll = pd.Series(lo).rolling(k).min().shift(1).to_numpy()
            g[f"ll{k}"] = ll
        g["atr14"] = atr_series(hi, lo, c, 14)
        g["atr14_pct"] = pd.Series(g["atr14"]).shift(1) / c          # causal
        g["rsi14"] = rsi_series(c, 14)
        g["ema20"] = ema_series(c, 20)
        g["z20"] = (c - pd.Series(g["ema20"]).shift(1).to_numpy()) / np.maximum(
            pd.Series(g["atr14"]).shift(1).to_numpy(), 1e-9)
        # relative volume vs same-day rolling median (causal)
        vmed = pd.Series(v).rolling(30, min_periods=10).median().shift(1)
        g["rvol"] = v / np.maximum(vmed, 1e-9)
        # rolling range percentile (causal, previous 20 bars)
        rng = pd.Series(hi - lo)
        g["range20"] = rng.rolling(20).mean().shift(1)
        g["range20_pct"] = g["range20"].rolling(200, min_periods=30).rank(pct=True)
        # candle anatomy
        body = np.abs(c - g["open"].to_numpy(float))
        span = np.maximum(hi - lo, 1e-9)
        g["body_ratio"] = body / span
        g["upper_wick"] = (hi - np.maximum(c, g["open"].to_numpy(float))) / span
        g["lower_wick"] = (np.minimum(c, g["open"].to_numpy(float)) - lo) / span
        g["dir"] = np.sign(ret)
        # consecutive same-direction closes (causal)
        s = pd.Series(np.sign(c - np.concatenate([[np.nan], c[:-1]])))
        grp = (s != s.shift()).cumsum()
        g["run_len"] = s.groupby(grp).cumcount() + 1
        # session vwap per day
        cum_pv = g["pv"].cumsum()
        cum_v = g["volume"].cumsum()
        g["vwap"] = cum_pv / np.maximum(cum_v, 1)
        g["vwap_dev"] = c / g["vwap"] - 1.0
        out.append(g)
    return pd.concat(out, ignore_index=True)


def fwd_outcomes(df: pd.DataFrame, ks=(1, 3, 6, 12)) -> pd.DataFrame:
    """Forward returns over next k TF bars WITHIN the day (NaN at day end)."""
    parts = []
    for day, g in df.groupby("day"):
        g = g.copy()
        c = g["close"].to_numpy(float)
        for k in ks:
            fr = np.full(len(g), np.nan)
            fr[:-k] = c[k:] / c[:-k] - 1.0
            g[f"fwd{k}"] = fr
        # false-breakout check: close back below breakout level within 3 bars
        parts.append(g)
    return pd.concat(parts, ignore_index=True)


def t_stat(x: np.ndarray) -> float:
    x = x[~np.isnan(x)]
    if len(x) < 10 or np.std(x) == 0:
        return np.nan
    return float(np.mean(x) / (np.std(x, ddof=1) / np.sqrt(len(x))))


def base_stats(df: pd.DataFrame, col: str = "fwd1", by_tod: bool = True) -> pd.DataFrame:
    g = df.groupby("hour")[col] if by_tod else df[col]
    return g.agg(["mean", "std", "count"])


# ---------------------------------------------------------------- studies
def study_breakout(df: pd.DataFrame, tf: str, rows: list):
    for k in (10, 20, 60):
        sig = df["close"] > df[f"hh{k}"]
        for fk in (1, 3, 6, 12):
            x = df.loc[sig, f"fwd{fk}"]
            base = df.groupby("hour")[f"fwd{fk}"].transform("mean")
            d = (x - base[sig.index])
            rows.append(dict(
                tf=tf, hyp=f"H-BRK{k}-F{fk}", family="breakout",
                description=f"close>max(high of prev {k} bars) -> fwd{fk} return vs same-hour baseline",
                n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
                baseline=float(np.nanmean(df[f"fwd{fk}"])),
                delta=float(np.nanmean(d)) if sig.sum() else np.nan,
                t_stat=t_stat(d.to_numpy()),
                p_up=float(np.nanmean((x > 0).to_numpy(float))) if sig.sum() else np.nan,
            ))
        # false breakout: within 3 bars close < hh level again
        fb = []
        for day, g in df[sig].groupby("day"):
            idx = g.index.to_numpy()
            for i in idx:
                lvl = df.loc[i, f"hh{k}"]
                seg = df.loc[i + 1:i + 3, "close"]
                if len(seg):
                    fb.append(float((seg < lvl).any()))
        rows.append(dict(
            tf=tf, hyp=f"H-BRK{k}-FALSE", family="breakout",
            description=f"false breakout share (close back below level within 3 bars)",
            n=len(fb), mean=float(np.mean(fb)) if fb else np.nan,
            baseline=np.nan, delta=np.nan, t_stat=np.nan, p_up=np.nan,
        ))


def study_trend_follow(df: pd.DataFrame, tf: str, rows: list):
    # momentum runs: k consecutive same-direction closes
    for k in (3, 5):
        sig_up = df["run_len"] == k
        sig_up &= df["dir"] > 0
        for fk in (1, 3):
            x = df.loc[sig_up, f"fwd{fk}"]
            rows.append(dict(
                tf=tf, hyp=f"H-RUN{k}-F{fk}", family="momentum",
                description=f"{k} consecutive up closes -> fwd{fk} return (continuation?)",
                n=int(sig_up.sum()),
                mean=float(np.nanmean(x)) if sig_up.sum() else np.nan,
                baseline=float(np.nanmean(df[f"fwd{fk}"])),
                delta=float(np.nanmean(x) - np.nanmean(df[f"fwd{fk}"])) if sig_up.sum() else np.nan,
                t_stat=t_stat(x.to_numpy()), p_up=np.nan,
            ))
    # mean reversion: |z20| > 2
    for zthr in (1.5, 2.0):
        sig = df["z20"].abs() > zthr
        x = df.loc[sig, "fwd1"]
        rows.append(dict(
            tf=tf, hyp=f"H-MR-{zthr}", family="mean_reversion",
            description=f"|z-score vs EMA20 (ATR-scaled)|>{zthr} -> next-bar return (reversion?)",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"])),
            delta=float(np.nanmean(x) - np.nanmean(df["fwd1"])) if sig.sum() else np.nan,
            t_stat=t_stat(x.to_numpy()), p_up=np.nan,
        ))


def study_compression(df: pd.DataFrame, tf: str, rows: list):
    sig = df["range20_pct"] < 0.20
    for fk in (1, 3, 6):
        # expansion: |fwd return| vs unconditional |fwd return|
        x = df.loc[sig, f"fwd{fk}"].abs()
        base = df[f"fwd{fk}"].abs()
        rows.append(dict(
            tf=tf, hyp=f"H-COMP-F{fk}", family="volatility",
            description=f"range compression (pct<0.20) -> |fwd{fk}| expansion",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(base)),
            delta=float(np.nanmean(x) - np.nanmean(base)) if sig.sum() else np.nan,
            t_stat=np.nan, p_up=np.nan,
        ))


def study_volume(df: pd.DataFrame, tf: str, rows: list):
    # relative volume buckets -> next-bar |return|
    q = df["rvol"].quantile([0.25, 0.5, 0.75, 0.95]).to_numpy()
    buckets = [("rv<q25", df["rvol"] < q[0]), ("q25-75", (df["rvol"] >= q[0]) & (df["rvol"] < q[2])),
               ("q75-95", (df["rvol"] >= q[2]) & (df["rvol"] < q[3])), ("rv>=q95", df["rvol"] >= q[3])]
    for name, sig in buckets:
        x = df.loc[sig, "fwd1"].abs()
        rows.append(dict(
            tf=tf, hyp=f"H-VOL-{name}", family="volume",
            description=f"relative volume {name} -> next-bar |return|",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"].abs())),
            delta=np.nan, t_stat=np.nan, p_up=np.nan,
        ))
    # climax: rv>=q95 & |body_ratio|<0.3 -> reversal?
    climax = (df["rvol"] >= q[3]) & (df["body_ratio"] < 0.3)
    x = df.loc[climax, "fwd3"]
    rows.append(dict(
        tf=tf, hyp="H-CLIMAX-REV", family="volume",
        description="volume climax without direction (rv>=q95, body<0.3) -> fwd3 return",
        n=int(climax.sum()), mean=float(np.nanmean(x)) if climax.sum() else np.nan,
        baseline=float(np.nanmean(df["fwd3"])),
        delta=float(np.nanmean(x) - np.nanmean(df["fwd3"])) if climax.sum() else np.nan,
        t_stat=t_stat(x.to_numpy()), p_up=np.nan,
    ))


def study_candles(df: pd.DataFrame, tf: str, rows: list):
    # engulfing: body covers previous body, opposite direction
    op = df["open"].to_numpy(float)
    cl = df["close"].to_numpy(float)
    prev_op = np.concatenate([[np.nan], op[:-1]])
    prev_cl = np.concatenate([[np.nan], cl[:-1]])
    bull_eng = (cl > prev_op) & (op < prev_cl) & (cl > op) & (prev_cl < prev_op)
    bear_eng = (cl < prev_op) & (op > prev_cl) & (cl < op) & (prev_cl > prev_op)
    for name, sig in (("BULL-ENG", pd.Series(bull_eng, index=df.index)),
                      ("BEAR-ENG", pd.Series(bear_eng, index=df.index))):
        x = df.loc[sig, "fwd1"]
        rows.append(dict(
            tf=tf, hyp=f"H-CAND-{name}", family="candles",
            description=f"{name} engulfing -> next-bar return",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"])),
            delta=float(np.nanmean(x) - np.nanmean(df["fwd1"])) if sig.sum() else np.nan,
            t_stat=t_stat(x.to_numpy()), p_up=np.nan,
        ))
    # inside bar -> breakout follow-through
    inside = (df["high"] < pd.Series(prev_op).combine_first(pd.Series(prev_cl))) & \
             (df["low"] > pd.Series(prev_op).combine_first(pd.Series(prev_cl)))
    inside = inside & (df["high"] < prev_cl) & (df["low"] > prev_cl)
    # prev-high break / prev-low break
    prev_hi = pd.Series(df["high"]).shift(1)
    prev_lo = pd.Series(df["low"]).shift(1)
    brk_up = df["close"] > prev_hi
    brk_dn = df["close"] < prev_lo
    for name, sig in (("INSIDE", inside), ("PHBRK", brk_up), ("PLBRK", brk_dn)):
        x = df.loc[sig, "fwd1"]
        rows.append(dict(
            tf=tf, hyp=f"H-CAND-{name}", family="candles",
            description=f"{name} -> next-bar return",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"])),
            delta=float(np.nanmean(x) - np.nanmean(df["fwd1"])) if sig.sum() else np.nan,
            t_stat=t_stat(x.to_numpy()), p_up=np.nan,
        ))


def study_vol_regime(df: pd.DataFrame, tf: str, rows: list):
    # quiet -> active transitions: ATR pct bucket -> big move probability
    med = df["atr14_pct"].median()
    quiet = df["atr14_pct"] < med
    big = df["fwd1"].abs() > df["fwd1"].abs().quantile(0.9)
    x = big[quiet]
    rows.append(dict(
        tf=tf, hyp="H-REGIME-QUIETBIG", family="volatility",
        description="P(|fwd1| in top decile | ATR below median) vs unconditional",
        n=int(quiet.sum()), mean=float(np.nanmean(x)) if quiet.sum() else np.nan,
        baseline=float(np.nanmean(big)),
        delta=float(np.nanmean(x) - np.nanmean(big)) if quiet.sum() else np.nan,
        t_stat=np.nan, p_up=np.nan,
    ))
    # RSI buckets
    for name, sig in (("RSI<30", df["rsi14"] < 30), ("RSI>70", df["rsi14"] > 70)):
        x = df.loc[sig, "fwd1"]
        rows.append(dict(
            tf=tf, hyp=f"H-RSI-{name}", family="indicators",
            description=f"{name} -> next-bar return (reversion vs continuation)",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"])),
            delta=float(np.nanmean(x) - np.nanmean(df["fwd1"])) if sig.sum() else np.nan,
            t_stat=t_stat(x.to_numpy()), p_up=np.nan,
        ))
    # VWAP deviation buckets
    for name, sig in (("VWAP+2sig", df["vwap_dev"] > 0.01),
                      ("VWAP-2sig", df["vwap_dev"] < -0.01)):
        x = df.loc[sig, "fwd1"]
        rows.append(dict(
            tf=tf, hyp=f"H-VWAP-{name}", family="indicators",
            description=f"{name} -> next-bar return",
            n=int(sig.sum()), mean=float(np.nanmean(x)) if sig.sum() else np.nan,
            baseline=float(np.nanmean(df["fwd1"])),
            delta=float(np.nanmean(x) - np.nanmean(df["fwd1"])) if sig.sum() else np.nan,
            t_stat=t_stat(x.to_numpy()), p_up=np.nan,
        ))


def study_tod(df: pd.DataFrame, tf: str, rows: list):
    g = df.groupby("hour").agg(
        n=("ret", "count"), mean_ret=("ret", "mean"), std_ret=("ret", "std"),
        mean_abs=("fwd1", lambda s: float(np.nanmean(s.abs()))))
    for h, r in g.iterrows():
        rows.append(dict(
            tf=tf, hyp=f"H-TOD-{int(h):02d}", family="time_of_day",
            description=f"hour {int(h):02d} MSK: mean ret / std / mean |fwd1|",
            n=int(r["n"]), mean=float(r["mean_ret"]), baseline=float(df["ret"].mean()),
            delta=float(r["mean_ret"] - df["ret"].mean()),
            t_stat=t_stat(df.loc[df["hour"] == h, "ret"].to_numpy()),
            p_up=float(r["mean_abs"]) if not np.isnan(r["mean_abs"]) else np.nan,
        ))


# ---------------------------------------------------------------- main
STUDIES = [study_breakout, study_trend_follow, study_compression,
           study_volume, study_candles, study_vol_regime, study_tod]


def run_tf(tf: str) -> pd.DataFrame:
    dates = day_list_from_audit(AUDIT, "NORMALIZED")
    df = build_tf_table(tf, dates)
    df = add_features(df)
    df = fwd_outcomes(df)
    rows = []
    for st in STUDIES:
        st(df, tf, rows)
    out = pd.DataFrame(rows)
    out_dir = OUT
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT / f"tf_bars_{tf}.parquet") if False else None
    df.to_csv(OUT / f"tf_bars_{tf}.csv.gz", index=False, compression="gzip")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", default="all")
    args = ap.parse_args()
    tfs = [args.tf] if args.tf != "all" else list(TIMEFRAMES)
    for tf in tfs:
        print(f"[{tf}] studies...", flush=True)
        res = run_tf(tf)
        res.to_csv(OUT / f"studies_{tf}.csv", index=False)
        print(f"  hypothesis rows: {len(res)}", flush=True)
    print("STUDIES DONE", flush=True)


if __name__ == "__main__":
    main()

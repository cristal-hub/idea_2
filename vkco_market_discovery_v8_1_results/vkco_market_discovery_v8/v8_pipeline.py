"""V8 stages 2-4: episodes (ZigZag), precursor features + labels,
predictability models.  Checkpoint-safe; STRICT/NORMALIZED aware.

All decisions use ONLY trailing data.  Future prices are used solely for
historical labelling (forward windows), never as features.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V8 = REPO / "vkco_market_discovery_v8"
CACHE = V8 / "cache"
OUT = V8 / "reports"
OUT.mkdir(parents=True, exist_ok=True)
CFG = json.loads((V8 / "v8_config.json").read_text(encoding="utf-8"))

MSK_OFFSET = 3 * 3600  # seconds
SESSION_START = 7 * 3600            # 07:00 MSK
SESSION_END = 22 * 3600 + 59 * 60   # 22:59 MSK
GRID = np.arange(SESSION_START, SESSION_END + 1)  # per-day second grid

SAMPLE_STEP = CFG["prediction"]["sample_step_sec"]
THRESHOLDS = CFG["zigzag_thresholds_pct"]
HORIZONS = CFG["prediction"]["horizons_min"]
TARGETS = CFG["prediction"]["targets_pct"]
STOP = CFG["prediction"]["adverse_stop_pct"] / 100.0
W = CFG["prediction"]["feature_window_sec"]


def load_day(day: str) -> pd.DataFrame:
    z = np.load(CACHE / f"bars_{day}.npz")
    if not len(z.get("close", z.get("close ", np.array([])))):
        return None
    ts_sec = z["ts_sec"]
    df = pd.DataFrame({k: z[k] for k in z.files if k != "ts_sec"},
                      index=pd.to_datetime(ts_sec, unit="s", utc=True))
    # reindex to a complete MSK-second grid 07:00..22:59
    day0 = pd.Timestamp(day, tz="Etc/GMT-3")  # MSK = fixed +03
    grid = pd.date_range(day0 + pd.Timedelta(seconds=SESSION_START),
                         day0 + pd.Timedelta(seconds=SESSION_END),
                         freq="s", tz="Etc/GMT-3")
    df = df[~df.index.duplicated(keep="last")]
    df = df.reindex(grid)
    df["close"] = df["close"].ffill()
    for c in ("vol", "n_trades", "buy_vol", "sell_vol", "buy_n", "sell_n",
              "max_trade"):
        df[c] = df[c].fillna(0.0)
    df[["open", "high", "low"]] = df[["open", "high", "low"]].fillna(
        df["close"])
    return df


def zigzag(close: np.ndarray, thr: float):
    """Non-overlapping ZigZag legs on 1s closes; thr as a fraction.
    Returns list of (i_start, i_end, direction +1/-1)."""
    legs = []
    if len(close) < 2:
        return legs
    ext_i = 0
    ext_p = close[0]
    direction = 0
    for i in range(1, len(close)):
        p = close[i]
        if direction >= 0 and p >= ext_p * (1 + thr):
            if direction == 1:
                legs.append((ext_i, i, 1))
            ext_i, ext_p, direction = ext_i if direction == 1 else i, p, 1
            # start of an up leg: from the last down-extreme
            if direction == 1 and len(legs) and legs[-1][2] == 1:
                pass
        if direction <= 0 and p <= ext_p * (1 - thr):
            if direction == -1:
                legs.append((ext_i, i, -1))
            ext_i, ext_p, direction = ext_i if direction == -1 else i, p, -1
        # update extremes in the current leg direction
        if direction == 1 and p > ext_p:
            ext_i, ext_p = i, p
        elif direction == -1 and p < ext_p:
            ext_i, ext_p = i, p
        elif direction == 0:
            ext_i, ext_p = i, p
    return legs


def process_day(day: str) -> dict:
    df = load_day(day)
    if df is None or len(df) < 3000:
        return {}
    close = df["close"].to_numpy()
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    vol = df["vol"].to_numpy()
    ntr = df["n_trades"].to_numpy()
    bvol = df["buy_vol"].to_numpy()
    svol = df["sell_vol"].to_numpy()
    n = len(df)
    ret1 = np.diff(np.log(close), prepend=np.log(close[0]))
    ret1[0] = 0.0

    # ---- rolling trailing features (causal: window ends at current bar)
    f = {}
    f["ret_10s"] = pd.Series(np.log(close)).diff(10).to_numpy()
    f["ret_30s"] = pd.Series(np.log(close)).diff(30).to_numpy()
    f["ret_60s"] = pd.Series(np.log(close)).diff(60).to_numpy()
    f["ret_300s"] = pd.Series(np.log(close)).diff(300).to_numpy()
    s1 = pd.Series(ret1)
    f["rv_60s"] = s1.rolling(60).std().to_numpy()
    f["rv_300s"] = s1.rolling(300).std().to_numpy()
    hi300 = pd.Series(high).rolling(300).max().to_numpy()
    lo300 = pd.Series(low).rolling(300).min().to_numpy()
    hi60 = pd.Series(high).rolling(60).max().to_numpy()
    lo60 = pd.Series(low).rolling(60).min().to_numpy()
    f["range_ratio_60_300"] = np.where(hi300 > lo300,
                                       (hi60 - lo60) / np.maximum(hi300 - lo300, 1e-9), np.nan)
    rng300 = np.maximum(hi300 - lo300, 1e-9)
    f["range_pos_300"] = (close - lo300) / rng300
    tot = bvol + svol
    imb = np.where(tot > 0, (bvol - svol) / np.maximum(tot, 1e-9), 0.0)
    f["imb_60s"] = pd.Series(np.where(tot > 0, (bvol - svol) / np.maximum(tot, 1e-9), np.nan)).rolling(60).mean().to_numpy()
    f["vol_60s"] = pd.Series(vol).rolling(60).sum().to_numpy()
    f["vol_300s"] = pd.Series(vol).rolling(300).sum().to_numpy()
    f["ntr_60s"] = pd.Series(ntr).rolling(60).sum().to_numpy()
    f["ntr_300s"] = pd.Series(ntr).rolling(300).sum().to_numpy()
    f["avg_trade_60s"] = np.where(f["ntr_60s"] > 0, f["vol_60s"] / np.maximum(f["ntr_60s"], 1), np.nan)
    big = (pd.Series(vol).rolling(60).apply(lambda x: 0.0, raw=False) * 0)  # placeholder
    # large-trade share: max_trade rolling share of vol
    f["max_trade_share_60s"] = np.where(f["vol_60s"] > 0,
                                        pd.Series(df["max_trade"].to_numpy()).rolling(60).max().to_numpy() / np.maximum(f["vol_60s"], 1e-9), np.nan)
    # consecutive higher highs (1s closes vs close 10s ago, cumulative)
    up_step = (close[10:] > close[:-10])
    chh = np.zeros(n, dtype=int)
    run = 0
    for i in range(10, n):
        run = run + 1 if up_step[i - 10] else 0
        chh[i] = run
    f["consec_higher_10s"] = chh.astype(float)
    # session-relative time features
    mod = (df.index - df.index[0]).total_seconds().to_numpy() + SESSION_START
    f["minute_of_day"] = mod // 60
    f["day_of_week"] = df.index.dayofweek.to_numpy()[0]

    # ---- forward windows at sample points
    idx = np.arange(0, n, SAMPLE_STEP)
    idx = idx[(idx > W) & (idx < n - 3600)]
    samples = {"day": day, "sec_of_day": mod[idx],
               "minute_of_day": mod[idx] // 60,
               "close": close[idx]}
    for k, v in f.items():
        if k in ("day_of_week",):
            samples[k] = np.full(len(idx), v)
        else:
            samples[k] = v[idx]
    Hs = [h * 60 for h in HORIZONS]
    fwd = {}
    for H in Hs:
        s_rev = pd.Series(high[::-1])
        fwd[f"fwd_max_high_{H}s"] = s_rev.rolling(H, min_periods=1).max().to_numpy()[::-1][idx]
        l_rev = pd.Series(low[::-1])
        fwd[f"fwd_min_low_{H}s"] = l_rev.rolling(H, min_periods=1).min().to_numpy()[::-1][idx]
        # time of max high / min low within window (position of extreme)
        hm = pd.Series(high[::-1]).rolling(H, min_periods=1).apply(lambda x: len(x) - 1 - int(np.argmax(x)), raw=True).to_numpy()[::-1]
        lm = pd.Series(low[::-1]).rolling(H, min_periods=1).apply(lambda x: len(x) - 1 - int(np.argmin(x)), raw=True).to_numpy()[::-1]
        fwd[f"argmax_high_{H}s"] = hm[idx]
        fwd[f"argmin_low_{H}s"] = lm[idx]
    samples.update(fwd)
    return samples


def main():
    t0 = time.time()
    manifest = json.loads((REPO / "vkco_research_v7_1" / "reports" /
                           "dataset_summary.json").read_text(encoding="utf-8"))
    viol_days = set(manifest["chronology_violation_days"])
    import csv as _csv
    valid = []
    with open(REPO / "vkco_research_v7_1" / "reports" / "dataset_manifest.csv", encoding="utf-8-sig") as fh:
        for r in _csv.DictReader(fh):
            if r["kind"] == "tick" and r["classification"] in ("VALID", "VALID_WITH_FLAGS"):
                valid.append(r["day"])
    valid = sorted(valid)
    parts = []
    for i, day in enumerate(valid):
        res = process_day(day)
        if res:
            res["is_violating_day"] = day in viol_days
            res["split"] = ("TRAIN" if day <= CFG["splits"]["train_end"] else
                            "VALIDATION" if day <= CFG["splits"]["validation_end"] else
                            "HOLDOUT")
            parts.append(pd.DataFrame(res))
        if (i + 1) % 50 == 0:
            print(f"[feat] {i+1}/{len(valid)} ({time.time()-t0:.0f}s)", flush=True)
    big = pd.concat(parts, ignore_index=True)
    big.to_pickle(OUT / "prediction_dataset.pkl")
    print(f"[feat] dataset: {len(big)} samples x {len(big.columns)} cols "
          f"({time.time()-t0:.0f}s)")
    print(f"[feat] splits: {big['split'].value_counts().to_dict()}")


if __name__ == "__main__":
    main()

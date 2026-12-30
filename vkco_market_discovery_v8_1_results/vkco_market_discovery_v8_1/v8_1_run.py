"""V8.1 main driver: corrected labeling, models, metrics, comparison."""
import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V8 = REPO / "vkco_market_discovery_v8"
V81 = REPO / "vkco_market_discovery_v8_1"
CACHE = REPO / "vkco_market_discovery_v8" / "cache"
OUT = V81 / "reports"
OUT.mkdir(parents=True, exist_ok=True)
CFG = json.loads((V81 / "v8_1_config.json").read_text(encoding="utf-8"))
V8_CFG = json.loads((V8 / "v8_config.json").read_text(encoding="utf-8"))

sys.path.insert(0, str(V81))
from v8_1_labels import label_sample
from v8_1_metrics import full_metrics, block_bootstrap_ci

FEATURES = ["ret_10s", "ret_30s", "ret_60s", "ret_300s", "rv_60s", "rv_300s",
            "range_ratio_60_300", "range_pos_300", "imb_60s", "vol_60s",
            "vol_300s", "ntr_60s", "ntr_300s", "avg_trade_60s",
            "max_trade_share_60s", "consec_higher_10s", "minute_of_day"]


def log(m):
    print(m, flush=True)


def relabel_dataset(df: pd.DataFrame) -> pd.DataFrame:
    """Re-label with correct first-touch, day-by-day (efficient)."""
    bar_cache = {}
    for day in df["day"].unique():
        p = CACHE / f"bars_{day}.npz"
        if p.exists():
            z = np.load(p)
            if len(z.get("close", np.array([]))):
                bar_cache[day] = (z["high"], z["low"], z["close"])
    log(f"[relabel] bar cache: {len(bar_cache)} days")

    targets = CFG["prediction"]["targets_pct"]
    horizons = CFG["prediction"]["horizons_min"]
    stop = CFG["prediction"]["adverse_stop_pct"] / 100

    log(f"[relabel] processing {len(df)} rows day-by-day...")
    t0 = time.time()
    label_data = {}  # (day, sample_idx) -> {key: label}
    for day, day_group in df.groupby("day"):
        if day not in bar_cache:
            continue
        high, low, close_arr = bar_cache[day]
        n = len(close_arr)
        day_indices = day_group.index.to_numpy()
        # sec_of_day - SESSION_START = position in the reindexed grid
        # but bars npz only covers seconds WITH trades
        # we need to map sec_of_day back to bar indices
        # the bars npz has ts_sec (epoch seconds); sec_of_day is MSK seconds
        # since MSK = UTC+3, epoch_sec = day_start_epoch + sec_of_day
        # we need the actual ts_sec from the npz to map correctly
        # simplest: use searchsorted on the ts_sec array
        z = np.load(CACHE / f"bars_{day}.npz")
        ts_sec = z["ts_sec"]
        day_start_epoch = int(pd.Timestamp(day, tz="Etc/GMT-3").timestamp())
        for gidx, (df_idx, row) in zip(day_indices, day_group.iterrows()):
            sec_of_day = int(row["sec_of_day"])
            target_epoch = day_start_epoch + sec_of_day
            i = np.searchsorted(ts_sec, target_epoch)
            i = min(i, n - 1)
            for direction in ("LONG", "SHORT"):
                for tgt in targets:
                    for H in horizons:
                        key = f"{direction}_{tgt}_{H}"
                        lbl = label_sample(high, low, close_arr, i,
                                              close_arr[i] if i < len(close_arr) else close_arr[-1],
                                              tgt / 100, stop, H * 60,
                                              n - 1, direction)["label"]
                        label_data[df_idx] = label_data.get(df_idx, {})
                        label_data[df_idx][key] = lbl
        if len(label_data) % 5000 == 0 and len(label_data) > 0:
            log(f"  [relabel] {len(label_data)}/{len(df)} ({time.time()-t0:.0f}s)")
    # assign labels back
    for direction in ("LONG", "SHORT"):
        for tgt in targets:
            for H in horizons:
                key = f"{direction}_{tgt}_{H}"
                col = [label_data.get(idx, {}).get(key, "TIMEOUT")
                       for idx in df.index]
                df[f"v81_{key}"] = col
    log(f"[relabel] done in {time.time()-t0:.0f}s")
    return df


def main():
    t0 = time.time()
    # ---- load V8 dataset
    log("[v81] loading V8 prediction dataset...")
    df = pd.read_pickle(V8 / "reports" / "prediction_dataset.pkl")
    log(f"[v81] {len(df)} samples, {len(df.columns)} cols")
    log(f"[v81] splits: {df['split'].value_counts().to_dict()}")

    # ---- subsample to 30-second step (reduces to ~910k)
    step = CFG["prediction"]["sample_step_sec"]
    orig_step = 10
    sub_mask = np.arange(len(df)) % max(1, step // orig_step) == 0
    df_sub = df[sub_mask].copy().reset_index(drop=True)
    log(f"[v81] subsampled to {len(df_sub)} rows (step {step}s)")

    # ---- re-label with correct first-touch
    df_sub = relabel_dataset(df_sub)

    # ---- save corrected dataset
    df_sub.to_pickle(V81 / "prediction_dataset_v81.pkl")
    log("[v81] corrected dataset saved")

    # ---- train models and compute metrics
    results = []
    models_to_run = [("logreg",),
                     ("histgb",)]
    targets = CFG["prediction"]["targets_pct"]
    horizons = CFG["prediction"]["horizons_min"]
    stop = CFG["prediction"]["adverse_stop_pct"] / 100
    thr_qs = CFG["prediction"]["thresholds_quantile"]
    seed = CFG["prediction"]["seed"]
    H_seconds = {h: h * 60 for h in horizons}

    for direction in ("LONG", "SHORT"):
        for tgt in targets:
            for H in horizons:
                label_col = f"v81_{direction}_{tgt}_{H}"
                if label_col not in df_sub.columns:
                    continue
                sub = df_sub.copy()
                close = sub["close"].to_numpy()
                if direction == "LONG":
                    tgt_price = close * (1 + tgt / 100)
                    stp_price = close * (1 - stop)
                else:
                    tgt_price = close * (1 - tgt / 100)
                    stp_price = close * (1 + stop)
                Hcol = H * 60
                if direction == "LONG":
                    hit_tgt = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= tgt_price
                    hit_stp = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= stp_price
                else:
                    hit_tgt = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= tgt_price
                    hit_stp = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= stp_price
                # V8 old label (for comparison)
                if direction == "LONG":
                    v8_tgt_first = (sub[f"argmax_high_{Hcol}s"].to_numpy() <=
                                    sub[f"argmin_low_{Hcol}s"].to_numpy())
                else:
                    v8_tgt_first = (sub[f"argmin_low_{Hcol}s"].to_numpy() <=
                                    sub[f"argmax_high_{Hcol}s"].to_numpy())
                sub["v8_label"] = (hit_tgt & v8_tgt_first).astype(int)
                # V8.1 correct label
                v81_lbl = sub[label_col].to_numpy()
                sub["v81_label"] = np.isin(v81_lbl, ["TARGET_FIRST"]).astype(int)
                # V8 label with correct first-touch interpretation
                sub["v8_corrected"] = np.isin(v81_lbl, ["TARGET_FIRST"]).astype(int)

                for model_name in ("logreg", "histgb"):
                    for dataset, mask in (("NORMALIZED", slice(None)),
                                          ("STRICT", ~sub["is_violating_day"].astype(bool))):
                        sub_d = sub[mask]
                        for target_type in ("v81", "v8"):
                            y_col = (f"v81_label" if target_type == "v81"
                                     else "v8_label")
                            tr = sub_d[sub_d["split"] == "TRAIN"]
                            va = sub_d[sub_d["split"] == "VALIDATION"]
                            ho = sub_d[sub_d["split"] == "HOLDOUT"]
                            if len(tr) < 500 or tr[y_col].mean() <= 0:
                                continue
                            Xtr = tr[FEATURES].to_numpy()
                            Xva = va[FEATURES].to_numpy()
                            Xho = ho[FEATURES].to_numpy()
                            from sklearn.impute import SimpleImputer
                            from sklearn.preprocessing import StandardScaler
                            from sklearn.linear_model import LogisticRegression
                            from sklearn.ensemble import HistGradientBoostingClassifier
                            imp = SimpleImputer(strategy="median")
                            scl = StandardScaler()
                            Xtr_s = np.nan_to_num(scl.fit_transform(imp.fit_transform(Xtr)))
                            Xva_s = np.nan_to_num(scl.transform(imp.transform(Xva)))
                            Xho_s = np.nan_to_num(scl.transform(imp.transform(Xho)))
                            ytr = tr[y_col].to_numpy()
                            yva = va[y_col].to_numpy()
                            yho = ho[y_col].to_numpy()
                            if model_name == "logreg":
                                m = LogisticRegression(max_iter=300,
                                                       class_weight="balanced")
                            else:
                                m = HistGradientBoostingClassifier(
                                    max_iter=100, random_state=42)
                            m.fit(Xtr_s, ytr)
                            pv = m.predict_proba(Xva_s)[:, 1]
                            # operating point from VALIDATION
                            base_va = yva.mean()
                            best_thr = None
                            for q in thr_qs:
                                thr_v = np.quantile(pv, q)
                                sel = pv >= thr_v
                                if sel.sum() < 30:
                                    continue
                                prec = yva[sel].mean()
                                if prec > base_va and prec > 0:
                                    best_thr = thr_v
                            if best_thr is None:
                                op = "no_valid_op"
                                ho_m = {"precision": None, "recall": None,
                                        "f1": None, "lift": None}
                            else:
                                ph = m.predict_proba(Xho_s)[:, 1]
                                mets = full_metrics(yho, ph, best_thr)
                                ho_m = mets
                                op = f"thr={best_thr:.4f}"
                                # block bootstrap CI
                                days_ho = ho["day"].to_numpy()
                                lo, hi = block_bootstrap_ci(
                                    yho, ph, best_thr, days_ho, n_boot=200)
                                ho_m["precision_ci_bootstrap"] = json.dumps(
                                    [round(lo, 4), round(hi, 4)])
                            results.append({
                                "direction": direction, "target_pct": tgt,
                                "horizon_min": H, "dataset": dataset,
                                "model": model_name,
                                "label_type": target_type,
                                "op_point": op,
                                "base_rate_holdout": round(yho.mean(), 4),
                                "holdout_precision": ho_m.get("precision"),
                                "holdout_recall": ho_m.get("recall"),
                                "holdout_f1": ho_m.get("f1"),
                                "holdout_lift": ho_m.get("lift"),
                                "holdout_fpr": ho_m.get("fpr"),
                                "holdout_brier": ho_m.get("brier"),
                                "holdout_precision_ci": ho_m.get(
                                    "precision_ci_bootstrap", ""),
                                "n_signals_holdout": int((m.predict_proba(Xho_s)[:, 1] >= best_thr).sum()) if best_thr else 0,
                                "n_holdout": len(ho),
                            })
    res = pd.DataFrame(results)
    res.to_csv(OUT / "experiment_results.csv", index=False, encoding="utf-8-sig")
    log(f"[v81] {len(res)} experiment results saved ({time.time()-t0:.0f}s)")

    # ---- V8 vs V8.1 comparison
    compare_rows = []
    for direction in ("LONG", "SHORT"):
        for tgt in targets:
            for H in horizons:
                label_col = f"v81_{direction}_{tgt}_{H}"
                if label_col not in df_sub.columns:
                    continue
                sub = df_sub.dropna(subset=[label_col])
                v8_lbl = "TARGET_FIRST"
                v8_cnt = int((sub[label_col] == v8_lbl).sum())
                v81_cnt = v8_cnt  # same column, different counting below
                # actually compare V8 argmax method vs V8.1 first-touch
                close = sub["close"].to_numpy()
                Hcol = H * 60
                if direction == "LONG":
                    tgt_p = close * (1 + tgt / 100)
                    stp_p = close * (1 - stop)
                    hit_t = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= tgt_p
                    hit_s = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= stp_p
                    amx = sub[f"argmax_high_{Hcol}s"].to_numpy()
                    amn = sub[f"argmin_low_{Hcol}s"].to_numpy()
                else:
                    tgt_p = close * (1 - tgt / 100)
                    stp_p = close * (1 + stop)
                    hit_t = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= tgt_p
                    hit_s = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= stp_p
                    amx = sub[f"argmin_low_{Hcol}s"].to_numpy()
                    amn = sub[f"argmax_high_{Hcol}s"].to_numpy()
                v8_tgt_first = hit_t & (amx <= amn) & hit_s if False else \
                    hit_t & (amx <= amn)
                v81_tgt_first = (sub[label_col] == "TARGET_FIRST").to_numpy()
                v81_stop_first = (sub[label_col] == "STOP_FIRST").to_numpy()
                both_hit = hit_t & hit_s
                compare_rows.append({
                    "direction": direction, "target_pct": tgt,
                    "horizon_min": H,
                    "n_samples": len(sub),
                    "v8_target_first": int(v8_tgt_first.sum()),
                    "v81_target_first": int(v81_tgt_first.sum()),
                    "v81_stop_first": int(v81_stop_first.sum()),
                    "v81_timeout": int((sub[label_col] == "TIMEOUT").sum()),
                    "v81_timeout_session": int((sub[label_col] == "TIMEOUT_SESSION_END").sum()),
                    "v81_ambiguous": int((sub[label_col] == "AMBIGUOUS").sum()),
                    "v8_v81_target_first_change": int(v81_tgt_first.sum() - v8_tgt_first.sum()),
                    "both_barriers_hit": int(both_hit.sum()),
                })
    comp = pd.DataFrame(compare_rows)
    comp.to_csv(OUT / "v8_vs_v8_1.csv", index=False, encoding="utf-8-sig")
    comp.to_csv(OUT / "label_comparison.csv", index=False, encoding="utf-8-sig")
    log(f"[v81] comparison saved ({time.time()-t0:.0f}s)")

    # ---- confusion matrix
    cm_rows = []
    for direction in ("LONG", "SHORT"):
        for tgt in targets:
            for H in horizons:
                label_col = f"v81_{direction}_{tgt}_{H}"
                if label_col not in df_sub.columns:
                    continue
                sub = df_sub.dropna(subset=[label_col])
                close = sub["close"].to_numpy()
                Hcol = H * 60
                if direction == "LONG":
                    tgt_p = close * (1 + tgt / 100)
                    stp_p = close * (1 - stop)
                    hit_t = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= tgt_p
                    hit_s = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= stp_p
                    amx = sub[f"argmax_high_{Hcol}s"].to_numpy()
                    amn = sub[f"argmin_low_{Hcol}s"].to_numpy()
                else:
                    tgt_p = close * (1 - tgt / 100)
                    stp_p = close * (1 + stop)
                    hit_t = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= tgt_p
                    hit_s = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= stp_p
                    amx = sub[f"argmin_low_{Hcol}s"].to_numpy()
                    amn = sub[f"argmax_high_{Hcol}s"].to_numpy()
                v8_tf = hit_t & (amx <= amn)
                v81_tf = (sub[label_col] == "TARGET_FIRST").to_numpy()
                v81_sf = (sub[label_col] == "STOP_FIRST").to_numpy()
                cm_rows.append({
                    "direction": direction, "target_pct": tgt,
                    "horizon_min": H,
                    "v8_TARGET_and_v81_TARGET": int((v8_tf & v81_tf).sum()),
                    "v8_TARGET_and_v81_STOP": int((v8_tf & v81_sf).sum()),
                    "v8_TARGET_and_v81_TIMEOUT": int((v8_tf & ~v81_tf & ~v81_sf).sum()),
                    "v8_NOT_TARGET_and_v81_TARGET": int((~v8_tf & v81_tf).sum()),
                    "v8_NOT_TARGET_and_v81_NOT_TARGET": int((~v8_tf & ~v81_tf).sum()),
                })
    pd.DataFrame(cm_rows).to_csv(OUT / "label_confusion_matrix.csv",
                                 index=False, encoding="utf-8-sig")
    log(f"[v81] DONE in {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()

"""V8.1: train models on the ALREADY relabeled dataset (no relabeling)."""
import json, sys, time
from pathlib import Path
import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V81 = REPO / "vkco_market_discovery_v8_1"
OUT = V81 / "reports"
OUT.mkdir(parents=True, exist_ok=True)
CFG = json.loads((V81 / "v8_1_config.json").read_text(encoding="utf-8"))

FEATURES = ["ret_10s", "ret_30s", "ret_60s", "ret_300s", "rv_60s", "rv_300s",
            "range_ratio_60_300", "range_pos_300", "imb_60s", "vol_60s",
            "vol_300s", "ntr_60s", "ntr_300s", "avg_trade_60s",
            "max_trade_share_60s", "consec_higher_10s", "minute_of_day"]


def log(m): print(m, flush=True)


def full_metrics(y_true, y_prob, threshold):
    y_true = np.asarray(y_true); y_pred = (y_prob >= threshold).astype(int)
    n = len(y_true)
    tp = int(((y_true == 1) & (y_pred == 1)).sum())
    fp = int(((y_true == 0) & (y_pred == 1)).sum())
    fn = int(((y_true == 1) & (y_pred == 0)).sum())
    tn = int(((y_true == 0) & (y_pred == 0)).sum())
    base = float(y_true.mean())
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = 2*prec*rec/(prec+rec) if (prec+rec) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    lift = prec / base if base > 0 else 0.0
    return {"n": n, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "base_rate": round(base, 4), "signal_rate": round(float(y_pred.mean()), 4),
            "precision": round(prec, 4), "recall": round(rec, 4),
            "f1": round(f1, 4), "fpr": round(fpr, 4), "lift": round(lift, 4),
            "brier": round(float(np.mean((y_prob - y_true)**2)), 6)}


def main():
    t0 = time.time()
    log("[v81] loading relabeled dataset...")
    df = pd.read_pickle(V81 / "prediction_dataset_v81.pkl")
    log(f"[v81] {len(df)} rows, splits: {df['split'].value_counts().to_dict()}")

    targets = CFG["prediction"]["targets_pct"]
    horizons = CFG["prediction"]["horizons_min"]
    thr_qs = CFG["prediction"]["thresholds_quantile"]

    results = []
    compare_rows = []
    for direction in ("LONG", "SHORT"):
        for tgt in targets:
            for H in horizons:
                lbl_col = f"v81_{direction}_{tgt}_{H}"
                if lbl_col not in df.columns:
                    log(f"  WARNING: {lbl_col} not found, skipping")
                    continue
                close = df["close"].to_numpy()
                stop = CFG["prediction"]["adverse_stop_pct"] / 100
                Hcol = H * 60
                if direction == "LONG":
                    tgt_p = close * (1 + tgt / 100)
                    stp_p = close * (1 - stop)
                    hit_t = df[f"fwd_max_high_{Hcol}s"].to_numpy() >= tgt_p
                    hit_s = df[f"fwd_min_low_{Hcol}s"].to_numpy() <= stp_p
                    amx = df[f"argmax_high_{Hcol}s"].to_numpy()
                    amn = df[f"argmin_low_{Hcol}s"].to_numpy()
                else:
                    tgt_p = close * (1 - tgt / 100)
                    stp_p = close * (1 + stop)
                    hit_t = df[f"fwd_min_low_{Hcol}s"].to_numpy() <= tgt_p
                    hit_s = df[f"fwd_max_high_{Hcol}s"].to_numpy() >= stp_p
                    amx = df[f"argmin_low_{Hcol}s"].to_numpy()
                    amn = df[f"argmax_high_{Hcol}s"].to_numpy()

                v8_label = (hit_t & (amx <= amn)).astype(int)
                v81_label = (df[lbl_col] == "TARGET_FIRST").astype(int)
                v81_stop = (df[lbl_col] == "STOP_FIRST").astype(int)
                v81_timeout = df[lbl_col].isin(["TIMEOUT", "TIMEOUT_SESSION_END"]).astype(int)
                v81_ambig = (df[lbl_col] == "AMBIGUOUS").astype(int)

                compare_rows.append({
                    "direction": direction, "target_pct": tgt, "horizon_min": H,
                    "n_samples": len(df),
                    "v8_target_first": int(v8_label.sum()),
                    "v81_target_first": int(v81_label.sum()),
                    "v81_stop_first": int(v81_stop.sum()),
                    "v81_timeout": int(v81_timeout.sum()),
                    "v81_timeout_session_end": int((df[lbl_col] == "TIMEOUT_SESSION_END").sum()),
                    "v81_ambiguous": int(v81_ambig.sum()),
                    "v8_and_v81_target_first": int((v8_label & v81_label).sum()),
                    "v8_target_v81_stop": int((v8_label & v81_stop).sum()),
                    "v8_not_target_v81_target": int((~v8_label.astype(bool) & v81_label.astype(bool)).sum()),
                    "label_change_count": int((v8_label != v81_label).sum()),
                    "label_change_rate": round((v8_label != v81_label).mean(), 4),
                })

                for model_name in ("logreg", "histgb"):
                    for dataset, mask in (("NORMALIZED", np.ones(len(df), dtype=bool)),
                                          ("STRICT", ~df["is_violating_day"].astype(bool).to_numpy())):
                        sub = df[mask]
                        for label_type in ("v81_first_touch", "v8_argmax"):
                            if label_type == "v81_first_touch":
                                y_arr = (sub[lbl_col] == "TARGET_FIRST").astype(int).to_numpy()
                            else:
                                # reconstruct V8 argmax-based label from forward window data
                                if direction == "LONG":
                                    amx = sub[f"argmax_high_{Hcol}s"].to_numpy()
                                    amn = sub[f"argmin_low_{Hcol}s"].to_numpy()
                                    ht = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= sub["close"].to_numpy() * (1 + tgt / 100)
                                else:
                                    amx = sub[f"argmin_low_{Hcol}s"].to_numpy()
                                    amn = sub[f"argmax_high_{Hcol}s"].to_numpy()
                                    ht = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= sub["close"].to_numpy() * (1 - tgt / 100)
                                y_arr = (ht & (amx <= amn)).astype(int)
                            tr_m = sub["split"] == "TRAIN"
                            va_m = sub["split"] == "VALIDATION"
                            ho_m = sub["split"] == "HOLDOUT"
                            tr = sub[tr_m]; va = sub[va_m]; ho = sub[ho_m]
                            ytr = y_arr[tr_m.to_numpy()]
                            yva = y_arr[va_m.to_numpy()]
                            yho = y_arr[ho_m.to_numpy()]
                            if len(tr) < 500 or ytr.mean() <= 0:
                                continue
                            from sklearn.impute import SimpleImputer
                            from sklearn.preprocessing import StandardScaler
                            from sklearn.linear_model import LogisticRegression
                            from sklearn.ensemble import HistGradientBoostingClassifier
                            imp = SimpleImputer(strategy="median")
                            scl = StandardScaler()
                            Xtr = tr[FEATURES].to_numpy()
                            Xtr = np.nan_to_num(scl.fit_transform(imp.fit_transform(Xtr)))
                            Xva = np.nan_to_num(scl.transform(imp.transform(va[FEATURES].to_numpy())))
                            Xho = np.nan_to_num(scl.transform(imp.transform(ho[FEATURES].to_numpy())))
                            if model_name == "logreg":
                                m = LogisticRegression(max_iter=300, class_weight="balanced")
                            else:
                                m = HistGradientBoostingClassifier(max_iter=100, random_state=42)
                            m.fit(Xtr, ytr)
                            pv = m.predict_proba(Xva)[:, 1]
                            base_va = yva.mean()
                            best_thr = None
                            for q in CFG["prediction"]["thresholds_quantile"]:
                                thr_v = np.quantile(pv, q)
                                sel = pv >= thr_v
                                if sel.sum() < 30: continue
                                prec = yva[sel].mean()
                                if prec > base_va:
                                    best_thr = thr_v
                            if best_thr is None:
                                results.append({"direction": direction, "target_pct": tgt,
                                    "horizon_min": H, "dataset": dataset, "model": model_name,
                                    "label_type": label_type, "op_point": "no_valid_op",
                                    "base_rate_holdout": round(yho.mean(), 4)})
                                continue
                            ph = m.predict_proba(Xho)[:, 1]
                            mets = full_metrics(yho, ph, best_thr)
                            days_ho = ho["day"].to_numpy()
                            y_sig = (ph >= best_thr).astype(int)
                            precs = []
                            rng = np.random.RandomState(CFG["prediction"]["seed"])
                            unique_days = np.unique(days_ho)
                            for _ in range(CFG["prediction"].get("n_bootstrap", 200)):
                                idx = rng.choice(len(unique_days), size=len(unique_days), replace=True)
                                mask = np.isin(days_ho, unique_days[idx])
                                ys, ps = yho[mask], y_sig[mask]
                                if ps.sum() > 0:
                                    precs.append(ys[ps == 1].mean())
                            ci_lo = round(float(np.percentile(precs, 2.5)), 4) if precs else None
                            ci_hi = round(float(np.percentile(precs, 97.5)), 4) if precs else None
                            from sklearn.metrics import average_precision_score
                            try: pr_auc = round(float(average_precision_score(yho, ph)), 4)
                            except: pr_auc = None
                            results.append({"direction": direction, "target_pct": tgt,
                                "horizon_min": H, "dataset": dataset,
                                "model": model_name, "label_type": label_type,
                                "op_point": f"thr={best_thr:.4f}",
                                **mets,
                                "holdout_pr_auc": pr_auc,
                                "precision_ci_bootstrap": f"[{ci_lo},{ci_hi}]",
                                "n_days_holdout": len(unique_days)})
                    log(f"  [{direction} {tgt}% {H}m] done ({time.time()-t0:.0f}s)")

    res = pd.DataFrame(results)
    res.to_csv(OUT / "experiment_results.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(compare_rows).to_csv(OUT / "v8_vs_v8_1.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(compare_rows).to_csv(OUT / "label_comparison.csv", index=False, encoding="utf-8-sig")
    cm_rows = []
    for cr in compare_rows:
        cm_rows.append({"direction": cr["direction"], "target_pct": cr["target_pct"],
                        "horizon_min": cr["horizon_min"],
                        "v8_TARGET_and_v81_TARGET": cr["v8_and_v81_target_first"],
                        "v8_TARGET_and_v81_STOP": cr["v8_target_v81_stop"],
                        "v8_NOT_TARGET_and_v81_TARGET": cr["v8_not_target_v81_target"],
                        "v8_NOT_TARGET_and_v81_NOT_TARGET": cr["n_samples"] - cr["v8_target_first"] - cr["v8_not_target_v81_target"] + cr["v8_and_v81_target_first"]})
    pd.DataFrame(cm_rows).to_csv(OUT / "label_confusion_matrix.csv", index=False, encoding="utf-8-sig")
    log(f"[v81] ALL DONE in {time.time()-t0:.0f}s; {len(res)} results")


if __name__ == "__main__":
    main()

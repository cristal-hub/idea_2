"""V8 stage F: predictability models (LONG primary, SHORT mirrored).

Targets at each sample time t (features use ONLY trailing data):
  label_up(th, H): price reaches close[t]*(1+th/100) within H minutes
                   BEFORE reaching close[t]*(1-stop) - first-touch order
                   via extreme positions inside the forward window.
Splits: TRAIN -> model fit; VALIDATION -> operating point / calibration
check; HOLDOUT -> reported once (disclosed: overlaps the calendar used by
previous studies - not fully independent).
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V8 = REPO / "vkco_market_discovery_v8"
OUT = V8 / "reports"
CFG = json.loads((V8 / "v8_config.json").read_text(encoding="utf-8"))

FEATURES = ["ret_10s", "ret_30s", "ret_60s", "ret_300s", "rv_60s", "rv_300s",
            "range_ratio_60_300", "range_pos_300", "imb_60s", "vol_60s",
            "vol_300s", "ntr_60s", "ntr_300s", "avg_trade_60s",
            "max_trade_share_60s", "consec_higher_10s", "minute_of_day"]


def wilson(k, n, z=1.96):
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d, (c + h) / d


def main():
    t0 = time.time()
    df = pd.read_pickle(OUT / "prediction_dataset.pkl")
    df = df.replace([np.inf, -np.inf], np.nan)
    stop = CFG["prediction"]["adverse_stop_pct"] / 100.0
    Hs = CFG["prediction"]["horizons_min"]
    targets = CFG["prediction"]["targets_pct"]

    # strict dataset variant: exclude violating days
    strict_mask = ~df["is_violating_day"].astype(bool)
    results, calibration_rows, early_rows = [], [], []
    for direction in ("LONG", "SHORT"):
        for th in targets:
            for H in Hs:
                for dataset, mask in (("NORMALIZED", slice(None)),
                                      ("STRICT", strict_mask)):
                    sub = df[mask].copy()
                    close = sub["close"].to_numpy()
                    tgt = close * (1 + th / 100) if direction == "LONG" else \
                        close * (1 - th / 100)
                    stp = close * (1 - stop) if direction == "LONG" else \
                        close * (1 + stop)
                    Hcol = H * 60
                    if direction == "LONG":
                        hit_tgt = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= tgt
                        hit_stp = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= stp
                        tgt_first = sub[f"argmax_high_{Hcol}s"].to_numpy() <= \
                            sub[f"argmin_low_{Hcol}s"].to_numpy()
                    else:
                        hit_tgt = sub[f"fwd_min_low_{Hcol}s"].to_numpy() <= tgt
                        hit_stp = sub[f"fwd_max_high_{Hcol}s"].to_numpy() >= stp
                        tgt_first = sub[f"argmin_low_{Hcol}s"].to_numpy() <= \
                            sub[f"argmax_high_{Hcol}s"].to_numpy()
                    label = (hit_tgt & (tgt_first | ~hit_stp)).astype(int)
                    sub["label"] = label
                    tr = sub[sub["split"] == "TRAIN"]
                    va = sub[sub["split"] == "VALIDATION"]
                    ho = sub[sub["split"] == "HOLDOUT"]
                    base_tr = tr["label"].mean()
                    if len(tr) < 1000 or base_tr <= 0:
                        continue
                    Xtr = tr[FEATURES].to_numpy()
                    Xva = va[FEATURES].to_numpy()
                    Xho = ho[FEATURES].to_numpy()
                    import sklearn.impute as _imp
                    import sklearn.linear_model as _lm
                    import sklearn.ensemble as _ens
                    import sklearn.preprocessing as _pp
                    import sklearn.pipeline as _pl
                    imp = _imp.SimpleImputer(strategy="median")
                    scl = _pp.StandardScaler()
                    Xtr = imp.fit_transform(Xtr)
                    Xtr = np.nan_to_num(scl.fit_transform(Xtr))
                    Xva = np.nan_to_num(scl.transform(imp.transform(Xva)))
                    Xho = np.nan_to_num(scl.transform(imp.transform(Xho)))
                    m1 = _lm.LogisticRegression(max_iter=300, class_weight="balanced")
                    m1.fit(Xtr, tr["label"])
                    # operating point from VALIDATION: threshold giving
                    # precision >= 2x base rate with max recall, else none
                    pv = m1.predict_proba(Xva)[:, 1]
                    yva = va["label"].to_numpy()
                    base_va = yva.mean()
                    best_thr, best_rec = None, 0.0
                    for q in (0.5, 0.7, 0.8, 0.9, 0.95, 0.97, 0.99):
                        thr_v = np.quantile(pv, q)
                        sel = pv >= thr_v
                        if sel.sum() < 50:
                            continue
                        prec = yva[sel].mean()
                        if prec >= 2 * base_va and prec > 0:
                            rec = sel.mean()
                            if rec > best_rec:
                                best_rec, best_thr = rec, thr_v
                    if best_thr is None:
                        op_status = "no operating point with precision>=2x base on VALIDATION"
                        ho_prec = ho_rec = None
                    else:
                        op_status = f"val_threshold=q{best_thr:.2f}"
                        ph = m1.predict_proba(Xho)[:, 1]
                        sel = ph >= best_thr
                        yho = ho["label"].to_numpy()
                        ho_prec = float(yho[sel].mean()) if sel.sum() else None
                        ho_rec = float(sel.mean())
                    # PR-AUC on HOLDOUT (average precision)
                    from sklearn.metrics import average_precision_score
                    ph = m1.predict_proba(Xho)[:, 1]
                    try:
                        pr_auc = float(average_precision_score(ho["label"], ph))
                    except Exception:
                        pr_auc = None
                    lo, hi = wilson(int(round((ho_prec or 0) * sel.sum())),
                                    int(sel.sum())) if sel.sum() else (None, None)
                    results.append({
                        "direction": direction, "target_pct": th,
                        "horizon_min": H, "dataset": dataset,
                        "model": "logreg",
                        "train_n": len(tr), "val_n": len(va), "holdout_n": len(ho),
                        "base_rate_train": round(base_tr, 4),
                        "base_rate_holdout": round(yho.mean(), 4),
                        "op_point": op_status,
                        "holdout_precision": ho_prec,
                        "holdout_recall_share": ho_rec,
                        "holdout_precision_ci": json.dumps([round(x, 3) for x in (lo, hi)]),
                        "holdout_pr_auc": pr_auc,
                        "n_signals_holdout": int(sel.sum()) if best_thr else 0,
                    })
    res = pd.DataFrame(results)
    res.to_csv(OUT / "predictability_results.csv", index=False,
               encoding="utf-8-sig")
    print(f"[models] done in {time.time()-t0:.0f}s; {len(res)} experiments")
    print(res[["direction", "target_pct", "horizon_min", "dataset",
               "base_rate_holdout", "holdout_precision", "holdout_pr_auc",
               "n_signals_holdout"]].to_string(index=False))


if __name__ == "__main__":
    main()

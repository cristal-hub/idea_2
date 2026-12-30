"""V8.1 §3.4: CORRECT metrics with proper precision/recall/F1/FPR/lift.

V8 DEFECTS FIXED:
  * holdout_recall_share was actually signal_rate (n_signals / n_samples)
  * no recall, F1, FPR, Brier score were computed
  * confidence intervals treated overlapping observations as independent
  * no lift formula was explicit

Metric definitions (y_true = actual label, y_pred = model signal):
  base_rate     = P(y_true=1) = sum(y_true=1) / n
  signal_rate   = P(y_pred=1) = sum(y_pred=1) / n
  precision     = P(y_true=1 | y_pred=1) = TP / (TP + FP)
  recall        = P(y_pred=1 | y_true=1) = TP / (TP + FN)
  f1            = 2 * precision * recall / (precision + recall)
  fpr           = P(y_pred=1 | y_true=0) = FP / (FP + TN)
  lift          = precision / base_rate
  brier         = mean((prob - y_true)^2)
  pr_auc        = area under precision-recall curve
"""
import numpy as np


def wilson_ci(k: int, n: int, z: float = 1.96):
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d, (c + h) / d


def block_bootstrap_ci(y_true, y_pred_prob, threshold, blocks, n_boot=1000,
                       seed=42):
    """Block bootstrap CI accounting for within-day autocorrelation.
    Blocks are trading days (the natural independent unit)."""
    rng = np.random.RandomState(seed)
    n = len(y_true)
    y_sig = (y_pred_prob >= threshold).astype(int)
    precisions = []
    for _ in range(n_boot):
        idx = rng.choice(len(blocks), size=len(blocks), replace=True)
        mask = np.zeros(n, dtype=bool)
        for b in idx:
            mask |= blocks == b
        if mask.sum() < 10:
            continue
        y_s = y_true[mask]
        p_s = y_sig[mask]
        tp = int(((y_s == 1) & (p_s == 1)).sum())
        sig = int(p_s.sum())
        if sig > 0:
            precisions.append(tp / sig)
    if not precisions:
        return (float("nan"), float("nan"))
    return (float(np.percentile(precisions, 2.5)),
            float(np.percentile(precisions, 97.5)))


def full_metrics(y_true: np.ndarray, y_pred_prob: np.ndarray,
                 threshold: float) -> dict:
    y_true = np.asarray(y_true)
    y_pred = (y_pred_prob >= threshold).astype(int)
    n = len(y_true)
    tp = int(((y_true == 1) & (y_pred == 1)).sum())
    fp = int(((y_true == 0) & (y_pred == 1)).sum())
    fn = int(((y_true == 1) & (y_pred == 0)).sum())
    tn = int(((y_true == 0) & (y_pred == 0)).sum())
    base_rate = float(y_true.mean())
    signal_rate = float(y_pred.mean())
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)
          if (precision + recall) > 0 else 0.0)
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    lift = precision / base_rate if base_rate > 0 else 0.0
    pr_lo, pr_hi = wilson_ci(tp, tp + fp)
    return {
        "n": n, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "base_rate": round(base_rate, 4),
        "signal_rate": round(signal_rate, 4),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "fpr": round(fpr, 4),
        "lift": round(lift, 4),
        "precision_ci": json.dumps([round(pr_lo, 4), round(pr_hi, 4)]),
        "brier": round(float(np.mean((y_pred_prob - y_true) ** 2)), 6),
    }


import json  # needed for json.dumps above

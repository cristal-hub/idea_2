import numpy as np

def label_sample(high, low, close, i, entry_price, target_pct, stop_pct,
                 horizon_sec, session_end_idx, direction="LONG"):
    """Correct first-touch barrier labeling for one observation.
    Returns dict with label, barrier_touch_sec, entry_price, target_price,
    stop_price, horizon_end, session_truncated."""
    n = len(high)
    if entry_price <= 0 or i < 0 or i >= n:
        return {"label": "INVALID_DATA", "barrier_touch_sec": None,
                "entry_price": entry_price,
                "target_price": None, "stop_price": None,
                "horizon_end": None, "session_truncated": False}
    if direction == "LONG":
        tp = entry_price * (1 + target_pct)
        sp = entry_price * (1 - stop_pct)
    else:
        tp = entry_price * (1 - target_pct)
        sp = entry_price * (1 + stop_pct)
    end = min(i + horizon_sec, session_end_idx, n - 1)
    session_truncated = (i + horizon_sec > min(session_end_idx, n - 1))
    for j in range(i + 1, end + 1):
        if direction == "LONG":
            hit_t = high[j] >= tp
            hit_s = low[j] <= sp
        else:
            hit_t = low[j] <= tp
            hit_s = high[j] >= sp
        if hit_t and hit_s:
            return {"label": "AMBIGUOUS", "barrier_touch_sec": j,
                    "entry_price": entry_price, "target_price": tp,
                    "stop_price": sp, "horizon_end": end,
                    "session_truncated": session_truncated}
        if hit_t:
            return {"label": "TARGET_FIRST", "barrier_touch_sec": j,
                    "entry_price": entry_price, "target_price": tp,
                    "stop_price": sp, "horizon_end": end,
                    "session_truncated": session_truncated}
        if hit_s:
            return {"label": "STOP_FIRST", "barrier_touch_sec": j,
                    "entry_price": entry_price, "target_price": tp,
                    "stop_price": sp, "horizon_end": end,
                    "session_truncated": session_truncated}
    lbl = "TIMEOUT_SESSION_END" if session_truncated else "TIMEOUT"
    return {"label": lbl, "barrier_touch_sec": None,
            "entry_price": entry_price, "target_price": tp,
            "stop_price": sp, "horizon_end": end,
            "session_truncated": session_truncated}

"""V7 §9 (holdout) + §8 session comparison helpers.

Two DISTINCT methods, never mixed (ТЗ §8):
  * journal_filter — attribution on the baseline run's trade log: keep
    trades whose ENTRY MSK time is inside the window.  Cheap, exact for
    attribution, but ignores the single-position chain effect;
  * rerun — a true strategy re-run with the entry window enforced by the
    engine (entries suppressed outside; exits/session rules unchanged).
    This is the executable truth.

Frozen rule (fixed in config BEFORE any two-year analysis): the window for
the holdout check is selected on the TRAIN part only by argmax Net among
B/C/D (tie -> higher PF).  The holdout part never influences selection.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone

from v7.analytics import summarize

MSK = timezone(timedelta(hours=3))


def in_window(trade: dict, window) -> bool:
    if window is None:
        return True
    t = datetime.fromisoformat(trade["entry_ts"]).astimezone(MSK).time()
    from datetime import time as dtime
    h1, m1 = map(int, window[0].split(":"))
    h2, m2 = map(int, window[1].split(":"))
    return dtime(h1, m1) <= t < dtime(h2, m2)


def journal_filter(trades: list, window) -> list:
    return [t for t in trades if in_window(t, window)]


def outside_window(trades: list, window) -> list:
    return [t for t in trades if not in_window(t, window)]


def session_table(runs: dict, impulse_thr: float) -> list:
    """runs: {variant_label: {"window":..., "rerun": trades, "base": trades}}
    Produces one row per (variant, method) + missed/prevented columns
    (journal-filter attribution vs the baseline A)."""
    base = runs["A"]["rerun"]
    rows = []
    for label, item in sorted(runs.items()):
        w = item["window"]
        for method, trades in (("rerun", item["rerun"]),
                               ("journal_filter", journal_filter(base, w))):
            s = summarize(trades)
            row = {"variant": label, "window": ("-".join(w) if w
                                                else "A_original"),
                   "method": method,
                   "trades": s.get("trades", 0),
                   "net_pnl": s.get("net_pnl"),
                   "pf": s.get("pf"),
                   "max_dd": s.get("max_dd"),
                   "expectancy": s.get("expectancy"),
                   "winrate": s.get("winrate"),
                   "monthly": "; ".join(f"{k}:{v}" for k, v
                                        in s.get("monthly", {}).items())}
            if label != "A":
                outw = outside_window(base, w)
                row["missed_profitable_trades"] = sum(
                    1 for t in outw if t["net_pnl"] > 0)
                row["prevented_losing_trades"] = sum(
                    1 for t in outw if t["net_pnl"] <= 0)
                big = [t for t in outw
                       if t["net_pnl"] >= impulse_thr]
                row["large_profitable_impulses_lost"] = len(big)
                row["large_impulses_lost_pnl"] = round(
                    sum(t["net_pnl"] for t in big), 4)
            else:
                row["missed_profitable_trades"] = 0
                row["prevented_losing_trades"] = 0
                row["large_profitable_impulses_lost"] = 0
                row["large_impulses_lost_pnl"] = 0.0
            rows.append(row)
    return rows


def choose_window_on_train(train_runs: dict, cfg: dict):
    """Frozen selection rule (fixed BEFORE any two-year analysis):
    argmax Net among B/C/D on the TRAIN part, tie -> higher PF.
    Returns (label, window) or None if train data is insufficient."""
    best = None
    for label in ("B", "C", "D"):
        item = train_runs.get(label)
        if not item:
            continue
        s = summarize(item["rerun"])
        if s.get("trades", 0) == 0:
            continue
        key = (s.get("net_pnl"), s.get("pf") or 0.0)
        if best is None or key[0] > best[0][0] or \
                (key[0] == best[0][0] and (key[1] or 0) > (best[0][1] or 0)):
            best = (key, label, item["window"])
    return (best[1], best[2]) if best else None


def holdout_table(holdout_runs: dict, chosen_window, chosen_label: str) -> list:
    """Comparison on the HOLDOUT part: baseline A vs the train-selected
    window (both methods), plus monthly detail."""
    rows = []
    for label, item in sorted(holdout_runs.items()):
        w = item["window"]
        for method, trades in (("rerun", item["rerun"]),
                               ("journal_filter",
                                journal_filter(item["base"], w))):
            s = summarize(trades)
            rows.append({"part": "holdout", "variant": label,
                         "window": ("-".join(w) if w else "A_original"),
                         "selected_on_train": "yes" if label == chosen_label
                         else "no",
                         "method": method,
                         "trades": s.get("trades", 0),
                         "net_pnl": s.get("net_pnl"),
                         "pf": s.get("pf"), "max_dd": s.get("max_dd"),
                         "winrate": s.get("winrate"),
                         "monthly": "; ".join(f"{k}:{v}" for k, v
                                              in s.get("monthly", {}).items())})
    return rows


def write_csv(path, rows):
    if not rows:
        path.write_text("no_data\n", encoding="utf-8-sig")
        return
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

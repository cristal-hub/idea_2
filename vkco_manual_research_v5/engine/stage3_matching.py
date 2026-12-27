"""Stage 3: strict entry matching between robot variants and 10 manual entries.

For each movement:
- find the BST-flip-up instant nearest the manual entry (fresh flip)
- at that instant record: MST dir, MACD bull, price vs provisional mid
- compute for each variant the trigger time/price and strict match levels:
  same tick, <=1s, <=5s, <=15s, same minute; price diff in RUB and %
- classify: exact / close / too early / too late / missed / false match / insufficient
- count false attempts (robot stop-outs before manual entry time)

Outputs:
- reports/entry_matching_results.csv
- reports/entry_mismatch_reasons.csv
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK  # noqa: E402
import engine.stage2_reconstruct as s2  # noqa: E402

MOVES = s2.MOVES


def flip_events(snaps):
    """All fresh BST flip-up events (prev committed dir -1 -> preview dir 1)."""
    out = []
    prev_dir = None
    for s in snaps:
        if s["bst_dir"] == 1 and s["prev_bst_dir"] == -1:
            out.append(s)
    return out


def nearest_flip(flips, target):
    best, bd = None, None
    for f in flips:
        d = abs((f["ts_msk"] - target).total_seconds())
        if bd is None or d < bd:
            best, bd = f, d
    return best, bd


def first_trigger(snaps, start, end, variant):
    """First fresh BST flip in [start,end] satisfying variant conditions."""
    for s in snaps:
        t = s["ts_msk"]
        if t < start or t > end:
            continue
        fresh = s["bst_dir"] == 1 and s["prev_bst_dir"] == -1
        if not fresh:
            continue
        mid = (s["bar_high"] + s["bar_low"]) / 2
        above = s["price"] > mid
        macd_bull = s["macd"] > s["signal"]
        mst_up = s["mst_dir"] == 1
        if variant == "A" and (mst_up and macd_bull and above):
            return s
        if variant == "B" and above:
            return s
        if variant == "C" and (macd_bull and above):
            return s
        if variant == "D" and (mst_up and above):
            return s
    return None


def match_level(dt_sec):
    a = abs(dt_sec)
    if a < 0.001:
        return "same_tick"
    if a <= 1:
        return "le_1s"
    if a <= 5:
        return "le_5s"
    if a <= 15:
        return "le_15s"
    return "same_minute" if a <= 90 else "far"


def main():
    reports = V5 / "reports"
    results = []
    reasons = []
    for mid_, (day, t_entry, px_entry, t_exit, px_exit) in MOVES.items():
        warm_days = s2.prior_trading_days(day, k=10)
        ticks, snaps = s2.replay_with_snapshots(day, warm_days)
        entry_dt = datetime.fromisoformat(f"{day} {t_entry}").replace(tzinfo=MSK)
        flips = flip_events(snaps)
        f, dsec = nearest_flip(flips, entry_dt)
        mid = (f["bar_high"] + f["bar_low"]) / 2 if f else None
        base = {
            "movement_id": mid_, "date": day,
            "entry_time_manual": t_entry, "entry_price_manual": px_entry,
            "nearest_flip_time": f["ts_msk"].isoformat() if f else None,
            "nearest_flip_dist_sec": dsec,
            "flip_price": f["price"] if f else None,
            "flip_mst_dir": f["mst_dir"] if f else None,
            "flip_macd_bull": (f["macd"] > f["signal"]) if f else None,
            "flip_price_above_mid": (f["price"] > mid) if f else None,
            "flip_mid": round(mid, 3) if f else None,
        }
        # variants: first trigger in window [entry-30m, entry+15m]
        for variant in ("A", "B", "C", "D"):
            trig = first_trigger(snaps, entry_dt - timedelta(minutes=30),
                                 entry_dt + timedelta(minutes=15), variant)
            if trig:
                dt = (trig["ts_msk"] - entry_dt).total_seconds()
                dp = trig["price"] - px_entry
                lvl = match_level(dt)
                cls = ("exact" if lvl == "same_tick" else
                       "close" if lvl in ("le_1s", "le_5s", "le_15s") else
                       "same_minute" if lvl == "same_minute" else
                       ("too_early" if dt < 0 else "too_late"))
                results.append({**base, "variant": variant,
                                "trigger_time": trig["ts_msk"].isoformat(),
                                "trigger_price": trig["price"],
                                "dt_sec": round(dt, 3),
                                "d_price_rub": round(dp, 3),
                                "d_price_pct": round(dp / px_entry * 100, 4),
                                "match_level": lvl, "classification": cls})
            else:
                results.append({**base, "variant": variant,
                                "trigger_time": None, "trigger_price": None,
                                "dt_sec": None, "d_price_rub": None,
                                "d_price_pct": None, "match_level": None,
                                "classification": "missed"})
        # mismatch reasons for the closest-to-hypothesis variant A
        if f is not None:
            why = []
            if f["mst_dir"] != 1:
                why.append("MST not UP at flip instant")
            if not (f["macd"] > f["signal"]):
                why.append("MACD below signal at flip instant")
            if f["price"] <= mid:
                why.append("price below provisional mid at flip instant")
            if dsec > 90:
                why.append(f"nearest fresh BST flip {dsec:.0f}s away from manual entry")
            reasons.append({
                "movement_id": mid_, "variant_A_status": "trigger" if not why else "no_trigger_at_flip",
                "reasons": "; ".join(why) if why else "all conditions hold at nearest flip",
                "flip_time": f["ts_msk"].isoformat(),
                "manual_entry": f"{day} {t_entry} @ {px_entry}",
                "flip_price": f["price"],
                "price_diff_rub": round(f["price"] - px_entry, 3),
                "time_diff_sec": round(dsec, 1),
            })
        else:
            reasons.append({"movement_id": mid_, "variant_A_status": "no_flip_in_day",
                            "reasons": "no fresh BST flip-up event found",
                            "flip_time": None, "manual_entry": f"{day} {t_entry} @ {px_entry}",
                            "flip_price": None, "price_diff_rub": None, "time_diff_sec": None})

    with (reports / "entry_matching_results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)
    with (reports / "entry_mismatch_reasons.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(reasons[0].keys()))
        w.writeheader()
        w.writerows(reasons)
    # summary
    for variant in ("A", "B", "C", "D"):
        vs = [r for r in results if r["variant"] == variant]
        clss = [r["classification"] for r in vs]
        print(variant, "| exact", clss.count("exact"), "| close", clss.count("close"),
              "| same_minute", clss.count("same_minute"),
              "| early", clss.count("too_early"), "| late", clss.count("too_late"),
              "| missed", clss.count("missed"))
    print()
    for r in reasons:
        print(r["movement_id"], r["variant_A_status"], "|", r["reasons"])


if __name__ == "__main__":
    main()

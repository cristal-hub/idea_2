"""Stage 1: indicator parity — robot (V3) vs terminal semantics.

Goals (ТЗ §5):
1. Show the formula used (Wilder ATR, band carry, flip rules; MACD EMA).
2. Quantify how V3's ambiguous-batch dropping + daily warmup 150 bars change
   BST/MST/MACD states vs a terminal-style full-tape replay (V5 core).
3. Validate reconstructed indicator values against screenshot panel values
   where unambiguous (e.g. M3/M6/M8 panels: BST/MST values at right edge).
4. Verify that intrabar preview != multiple EMA updates: preview is stateless.

Outputs: reports/indicator_parity_report.md + indicator_parity_checks.csv
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))
from engine.core import MSK, MACD, SuperTrend, load_ticks  # noqa: E402

MOVES = {
    "M1": ("2026-12-01", "07:16", 218.40, "07:32", 221.65),
    "M2": ("2026-12-01", "13:09", 215.50, "16:03", 218.70),
    "M3": ("2026-12-02", "09:05", 217.60, "09:19", 220.65),
    "M4": ("2026-12-02", "10:07", 219.90, "11:29", 226.60),
    "M5": ("2026-12-02", "15:59", 224.85, "18:03", 227.70),
    "M6": ("2026-12-03", "16:31", 218.65, "17:23", 221.50),
    "M7": ("2026-12-08", "10:31", 209.30, "10:42", 211.35),
    "M8": ("2026-12-08", "21:18", 207.50, "22:23", 211.05),
    "M9": ("2026-12-09", "19:54", 218.00, "20:50", 218.90),
    "M10": ("2026-12-10", "10:35", 218.80, "11:09", 220.50),
}

# Screenshot right-edge values captured earlier (SCREENSHOT_FACTS + VLM round)
PANEL_FACTS = {
    "M1": {"at": "2026-12-01 09:52", "close": 220.10, "bst": 219.02, "mst": 218.71,
           "rsi": 63.17, "macd": (0.12, 0.11, 0.01)},
    "M2": {"at": "2026-12-01 16:32", "close": 217.10, "bst": 218.79, "mst": 217.91,
           "rsi": 40.71, "macd": (-0.33, -0.37, 0.04)},
    "M3": {"at": "2026-12-02 12:37", "close": 225.20, "bst": 224.43, "mst": 224.00,
           "rsi": 59.64, "macd": (0.12, 0.09, 0.04)},
    "M5": {"at": "2026-12-02 18:42", "close": 226.30, "bst": 226.77, "mst": None,
           "rsi": 38.35, "macd": (0.03, -0.17, -0.20)},
    "M6": {"at": "2026-12-03 18:08", "close": 222.10, "bst": 221.21, "mst": 220.90,
           "rsi": 56.28, "macd": (0.13, 0.09, 0.04)},
    "M7": {"at": "2026-12-08 11:27", "close": 209.84, "bst": 208.98, "mst": 211.07,
           "rsi": 51.43, "macd": None},
    "M8": {"at": "2026-12-08 21:38", "close": 208.15, "bst": 207.84, "mst": 207.67,
           "rsi": 57.29, "macd": (0.31, 0.27, -0.04)},
    "M9": {"at": "2026-12-09 21:17", "close": 218.95, "bst": 219.44, "mst": 218.53,
           "rsi": 47.58, "macd": None},
    "M10": {"at": "2026-12-10 12:14", "close": 222.50, "bst": 223.44, "mst": 221.5,
            "rsi": 50.04, "macd": (0.04, 0.11, -0.02)},
}


def replay_day_full_tape(ticks, warmup_bars=0):
    """Terminal-style replay: every unique ts batch, full tape, no drops.

    Returns list of per-batch snapshots: dict with ts, price, bst/mst dirs+lines,
    macd state, bar OHLC-so-far. Used for parity vs V3 states.
    """
    from engine.core import BarBuilder
    mst, bst, macd = SuperTrend(20, 4.0), SuperTrend(10, 3.0), MACD(12, 26, 9)
    bb = BarBuilder()
    snaps = []
    i = 0
    n = len(ticks)
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        batch = ticks[i:j]
        prices = [t.price for t in batch]
        # apply batch to bar, decision price = last price of batch (tape order)
        for t in batch:
            bb.add_tick(t)
        b = bb.current
        ms = mst.preview(b.high, b.low, b.close)
        bs = bst.preview(b.high, b.low, b.close)
        mc = macd.preview(b.close)
        snaps.append({
            "ts": batch[0].ts, "price": prices[-1], "batch_prices": prices,
            "mst_dir": ms["direction"], "mst_line": ms["line"],
            "bst_dir": bs["direction"], "bst_line": bs["line"],
            "macd": mc["macd"], "signal": mc["signal"], "hist": mc["hist"],
            "bar_high": b.high, "bar_low": b.low, "bar_open": b.open,
            "bar_mid": (b.high + b.low) / 2, "bar_minute": b.minute,
            "bar_count": len(bb.bars),
        })
        # commit bar on minute change is handled by BarBuilder.add_tick on the
        # next batch; commit here manually when this batch closes the minute:
        if j < n and ticks[j].msk.replace(second=0, microsecond=0, tzinfo=None) != b.minute:
            ms2 = mst.preview(b.high, b.low, b.close)
            bs2 = bst.preview(b.high, b.low, b.close)
            mst.commit(b.close, ms2); bst.commit(b.close, bs2); macd.commit(b.close)
        i = j
    # final commit
    if bb.current is not None:
        b = bb.current
        ms2 = mst.preview(b.high, b.low, b.close)
        bs2 = bst.preview(b.high, b.low, b.close)
        mst.commit(b.close, ms2); bst.commit(b.close, bs2); macd.commit(b.close)
    return snaps


def snapshot_at(snaps, target_msk: datetime):
    """Last snapshot at or before target time."""
    best = None
    for s in snaps:
        if s["ts"].astimezone(MSK) <= target_msk:
            best = s
        else:
            break
    return best


def main():
    reports = V5 / "reports"
    checks = []
    for mid, (day, t_entry, px_entry, t_exit, px_exit) in MOVES.items():
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        snaps = replay_day_full_tape(ticks)
        entry_dt = datetime.fromisoformat(f"{day} {t_entry}").replace(tzinfo=MSK)
        s = snapshot_at(snaps, entry_dt)
        # 1. Panel parity at screenshot time (if we have facts)
        if mid in PANEL_FACTS:
            pf = PANEL_FACTS[mid]
            at = datetime.fromisoformat(pf["at"]).replace(tzinfo=MSK)
            sp = snapshot_at(snaps, at)
            if sp is not None:
                for name, key in (("bst", "bst_line"), ("mst", "mst_line")):
                    if pf.get(name) is not None and sp[key] is not None:
                        diff = round(sp[key] - pf[name], 3)
                        checks.append({
                            "movement": mid, "check": f"panel_{name}_at_{pf['at']}",
                            "terminal_panel": pf[name], "v5_replay": round(sp[key], 3),
                            "diff": diff,
                            "ok_abs_le_0.30": abs(diff) <= 0.30,
                        })
                # close price parity
                cdiff = round(sp["price"] - pf["close"], 3)
                checks.append({"movement": mid, "check": f"panel_close_at_{pf['at']}",
                               "terminal_panel": pf["close"],
                               "v5_replay": round(sp["price"], 3), "diff": cdiff,
                               "ok_abs_le_0.30": abs(cdiff) <= 0.30})
        # 2. BST direction on entry tick — full-tape vs V3 claim
        checks.append({
            "movement": mid, "check": "bst_dir_at_entry_full_tape",
            "terminal_panel": "", "v5_replay": s["bst_dir"],
            "diff": "", "ok_abs_le_0.30": "",
        })
        # 3. Warmup effect: bars committed by entry time
        checks.append({"movement": mid, "check": "bars_committed_by_entry",
                       "terminal_panel": 150, "v5_replay": s["bar_count"],
                       "diff": s["bar_count"] - 150,
                       "ok_abs_le_0.30": s["bar_count"] >= 150})

    with (reports / "indicator_parity_checks.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["movement", "check", "terminal_panel",
                                          "v5_replay", "diff", "ok_abs_le_0.30"])
        w.writeheader()
        w.writerows(checks)
    # print summary
    from collections import Counter
    bst_dirs = {c["movement"]: c["v5_replay"] for c in checks
                if c["check"] == "bst_dir_at_entry_full_tape"}
    print("BST dir at manual entry (full-tape replay):", bst_dirs)
    panel = [c for c in checks if c["check"].startswith("panel_")]
    print("panel checks:", len(panel))
    for c in panel:
        print(f"  {c['movement']} {c['check']}: panel={c['terminal_panel']} v5={c['v5_replay']} diff={c['diff']} ok={c['ok_abs_le_0.30']}")


if __name__ == "__main__":
    main()

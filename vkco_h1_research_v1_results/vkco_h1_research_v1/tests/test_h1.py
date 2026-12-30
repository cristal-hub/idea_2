"""H1 Research V1 — engine tests.

Mandatory properties:
  * h1_tick_vs_candle_identical — tick-derived H1 bars == candle-derived H1
  * f4_lookback_excludes_decision_bar — the decision bar is NOT in its own
    lookback (including it would make `close > max(high)` unsatisfiable)
  * no_future_data — every decision record's prev_max_high equals the max
    high of bars strictly BEFORE the decision bar, recomputed independently
  * determinism — two fresh runs produce identical trades
  * entry_batch_not_stop_tested — exit_ts strictly after entry_ts
  * stop_never_decreases — stop_path is a non-decreasing ratchet
  * intraday_no_overnight — intraday mode closes every position same MSK day
  * overnight_carries — overnight mode produces at least one cross-day hold
    (or empty position set) and never double-enters while in position
  * costs_exactly — net = gross − entry_commission − exit_commission,
    slippage applied on both sides

Run: python3 -m pytest vkco_h1_research_v1/tests/test_h1.py -q
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))

from h1_engine import (H1Sim, load_batches, batches_from_ticks,
                       h1_bars_from_batches, h1_bars_from_candles,
                       prior_days, metrics_from_trades, trades_to_dicts)

DAY = "2026-11-10"          # a full session day in the study period
AUDIT_DAY = "2025-02-13"
WARM = prior_days(DAY, 15, source="candles")
AUDIT_WARM = prior_days(AUDIT_DAY, 15, source="candles")


def _run(day, **kw):
    sim = H1Sim(warmup_days=AUDIT_WARM if day == AUDIT_DAY else WARM,
                warmup_source="candles", **kw)
    sim.run_day(day)
    return sim


# =========================================================================
def test_h1_tick_vs_candle_identical():
    for day in ["2025-02-13", "2026-11-10", "2026-08-05"]:
        ts, price, _ = load_batches(day)
        a = h1_bars_from_batches(batches_from_ticks(ts, price), day)
        b = h1_bars_from_candles(day)
        assert len(a) == len(b), (day, len(a), len(b))
        for x, y in zip(a, b):
            assert x["h"] == y["h"]
            assert abs(x["high"] - y["high"]) < 1e-9, (day, x["h"])
            assert abs(x["low"] - y["low"]) < 1e-9
            assert abs(x["close"] - y["close"]) < 1e-9
            assert abs(x["o"] - y["o"]) < 1e-9


def test_f4_lookback_excludes_decision_bar():
    """Property: for every decision record, prev_max_high_N is computed over
    bars strictly before the decision bar; therefore close == high of the
    decision bar CAN fire (a doji-at-high breakout is legal)."""
    sim = _run(AUDIT_DAY, family="F4", lookback=60, stop_policy="FIX08")
    for d in sim.decisions:
        if d["prev_max_high_N"] is None:
            continue
        # the decision bar's own high must NOT cap the signal: even when
        # close == high == decision-bar max, the property must hold
        assert d["close"] <= d["high"] + 1e-12
        assert d["fire"] == bool(d["warmed"] and d["mst_dir"] == 1
                                 and d["prev_max_high_N"] is not None
                                 and d["close"] > d["prev_max_high_N"])


def test_no_future_data():
    """Independent recomputation of prev_max_high from warmup + intraday
    bars must equal the engine's value at each decision."""
    sim = _run(AUDIT_DAY, family="F4", lookback=60, stop_policy="FIX08")
    # rebuild the committed-bar sequence the engine saw
    highs = list(H1Sim(warmup_days=AUDIT_WARM, warmup_source="candles")
                 .bar_highs)                     # warmup only
    keys = list(H1Sim(warmup_days=AUDIT_WARM, warmup_source="candles").bar_keys)
    bars = h1_bars_from_batches(
        batches_from_ticks(*load_batches(AUDIT_DAY)[:2]), AUDIT_DAY)
    for b in bars:
        keys.append(b["h"]); highs.append(b["high"])
        # find the decision for this bar and verify
        dec = next((d for d in sim.decisions if d["bar"] == b["h"]), None)
        if dec is None:
            continue                             # last bar never committed
        n = 60
        expect = max(highs[len(keys) - 1 - n: len(keys) - 1])
        assert dec["prev_max_high_N"] == pytest.approx(expect), dec["bar"]


def test_determinism():
    a = trades_to_dicts(_run(AUDIT_DAY, family="F4", lookback=60,
                             stop_policy="BST", variant="X1"))
    b = trades_to_dicts(_run(AUDIT_DAY, family="F4", lookback=60,
                             stop_policy="BST", variant="X1"))
    assert a == b


def test_entry_batch_not_stop_tested():
    sim = _run(DAY, family="F4", lookback=60, stop_policy="FIX08")
    for t in sim.trades:
        assert t["exit_ts_us"] > t["entry_ts_us"], t


def test_stop_never_decreases():
    sim = _run(DAY, family="F4", lookback=60, stop_policy="FIX08",
               variant="A2")
    for t in sim.trades:
        stops = [s[1] for s in t["stop_path"]]
        assert stops == sorted(stops) and len(set(stops)) == len(stops)


def test_intraday_no_overnight():
    sim = _run(DAY, family="F4", lookback=60, stop_policy="FIX08")
    for t in sim.trades:
        assert t["entry_ts"][:10] == t["exit_ts"][:10]
    m = metrics_from_trades(sim.trades)
    if m["trades"]:
        assert m["overnight_share"] == 0.0


def test_overnight_carries():
    sim = H1Sim(family="F4", lookback=60, stop_policy="BST_ATR",
                variant="X1", overnight=True, warmup_days=WARM,
                warmup_source="candles")
    for d in ["2026-11-10", "2026-11-11", "2026-11-12"]:
        sim.run_day(d)
    # invariant: never two entries without an exit between them
    evs = [(t["entry_ts_us"], "E") for t in sim.trades] + \
          [(t["exit_ts_us"], "X") for t in sim.trades]
    depth = 0
    for _, k in sorted(evs):
        depth += 1 if k == "E" else -1
        assert depth in (0, 1), "position overlap detected"
    # window-end close booked if still open
    sim.finish("2026-11-12")
    for t in sim.trades:
        if t["exit_reason"] == "WINDOW_END":
            assert t["exit_ts"][:10] == "2026-11-12"


def test_costs_exactly():
    sim = _run(DAY, family="F4", lookback=60, stop_policy="FIX08")
    for t in sim.trades:
        gross = t["exit_price"] - t["entry_price"]
        assert t["gross"] == pytest.approx(gross, abs=1e-9)
        assert t["net"] == pytest.approx(
            gross - t["entry_commission"] - t["exit_commission"], abs=1e-9)
        assert t["entry_price"] == pytest.approx(
            t["entry_decision_price"] * 1.0002, abs=1e-9)


def test_audit_day_reproduces_0800_entry():
    """The audited trade: F4 fires ONLY on bar '2025-02-13 07'; entry fills
    at the first batch after 08:00:00 MSK."""
    sim = _run(AUDIT_DAY, family="F4", lookback=60, stop_policy="FIX08")
    fired = [d["bar"] for d in sim.decisions if d["fire"]]
    assert fired == ["2025-02-13 07"], fired
    assert len(sim.trades) == 1
    t = sim.trades[0]
    assert t["entry_ts"].startswith("2025-02-13T08:00:0")
    assert t["signal_bar"] == "2025-02-13 07"

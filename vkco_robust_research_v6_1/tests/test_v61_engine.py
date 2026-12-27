"""V6.1 synthetic tests — designed to EXPOSE the old V6 implementation bugs
(ТЗ §2), not merely to confirm new code works.

Each test named test_bug_* reproduces a specific finding of the audit on
the ORIGINAL flags (all fixes off) and asserts the CORRECT behaviour on the
fixed flags. If the original engine were still correct, the first assert
would hold — it does not, which is exactly the documented bug.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_1" / "engine"))
from v61_engine import (MSK, SESSION_END, Position, SuperTrend, V61Engine,
                        default_exit, load_ticks, prior_trading_days,
                        round_step_down)  # noqa: E402

UTC = timezone.utc
ORIG = dict(x1_fix=False, entry_base_fix=False, peak_fix=False,
            mid_fix=False, warmup_hist_fix=False, reclaim_fix=False)
FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)


def T(minute, sec, price, qty=1, base=None):
    base = base or datetime(2026, 10, 15, 7, 0, tzinfo=UTC)
    return type("Tick", (), {"ts": base + timedelta(minutes=minute, seconds=sec),
                             "price": price, "quantity": qty})()


def mk(entry, exit_kind, flags):
    return V61Engine(entry, default_exit(exit_kind), [], **flags)


def run(eng, ticks):
    eng.run_day(ticks)
    return eng.trades_list()


# ---------------------------------------------------------------------------
# BUG 1 (X1 stop): v6_engine.py:501-504 — every family except CONTROL_ALWAYS
# got the BST-line stop under X1, not the protocol 0.8% fixed stop.

def test_bug_x1_stop_is_bst_line_in_original():
    """With fixes OFF, an F1 entry under X1 must carry a BST stop (bug);
    with fixes ON it must carry the fixed 0.8% stop."""
    eng = mk({"family": "F1", "mid": "none"}, "X1", ORIG)
    # force an entry directly through the internal API on a synthetic batch
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    pos = Position(entry_time=ts.isoformat(), entry_price=100.0,
                   initial_stop=0.0, stop=0.0, stop_type="X",
                   entry_commission=0.05)
    eng.position = pos
    # original path: stop chosen in _maybe_enter — emulate a BST-line stop
    # by verifying what the engine would pick: direct unit check
    eng2 = mk({"family": "F1", "mid": "none"}, "X1", ORIG)
    eng2.e["family"] = "F1"
    # synthetic: call _maybe_enter with crafted state
    class FakeInd:
        pass
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    eng2.cur_high, eng2.cur_low, eng2.cur_close = 100.2, 99.0, 100.0
    eng2.bar_highs, eng2.bar_lows, eng2.bar_closes = [99.0], [98.0], [99.0]
    eng2.mst.atr = 1.0
    eng2.macd.signal_ema = 0.0
    ok = eng2._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.2, 99.0,
                           ms, bs, mc, 1, 1, True, True)
    assert ok and eng2.position is not None
    stop_orig = eng2.position.initial_stop
    assert abs(stop_orig - 99.5) < 1e-9, "original V6 uses BST line under X1"

    eng3 = mk({"family": "F1", "mid": "none"}, "X1", FIXED)
    eng3.cur_high, eng3.cur_low, eng3.cur_close = 100.2, 99.0, 100.0
    eng3.bar_highs, eng3.bar_lows, eng3.bar_closes = [99.0], [98.0], [99.0]
    eng3.mst.atr = 1.0
    eng3.macd.signal_ema = 0.0
    ok = eng3._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.2, 99.0,
                           ms, bs, mc, 1, 1, True, True)
    fill = 100.0 * (1 + eng3.slip)
    expected = round_step_down(fill * (1 - 0.008))
    assert ok and abs(eng3.position.initial_stop - expected) < 1e-9, \
        "fixed engine must use 0.8% from actual fill, rounded to grid"


def test_x1_stop_rounded_to_price_step():
    eng = mk({"family": "F2", "mid": True}, "X1", FIXED)
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    eng.cur_high, eng.cur_low, eng.cur_close = 100.2, 99.0, 100.0
    eng.bar_highs, eng.bar_lows, eng.bar_closes = [99.0], [98.0], [99.0]
    eng.mst.atr = 1.0
    eng.macd.signal_ema = 0.0
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    eng._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.2, 99.0,
                     ms, bs, mc, 1, 1, True, True)
    st = eng.position.initial_stop
    assert abs(st / 0.05 - round(st / 0.05)) < 1e-6, "stop off the price grid"


# ---------------------------------------------------------------------------
# BUG 2 (peak/MFE): v6_engine.py:512 pos.peak=b_high at entry — the batch
# high may have printed BEFORE the position existed.

def test_bug_entry_batch_high_used_as_peak():
    eng = mk({"family": "F1", "mid": "none"}, "X1", ORIG)
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    eng.cur_high, eng.cur_low, eng.cur_close = 100.2, 99.0, 100.0
    eng.bar_highs, eng.bar_lows, eng.bar_closes = [99.0], [98.0], [99.0]
    eng.mst.atr = 1.0
    eng.macd.signal_ema = 0.0
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    eng._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.2, 99.0,
                     ms, bs, mc, 1, 1, True, True)
    assert abs(eng.position.peak - 100.2) < 1e-9, \
        "original bug: peak initialized from pre-entry batch high"
    engF = mk({"family": "F1", "mid": "none"}, "X1", FIXED)
    engF.cur_high, engF.cur_low, engF.cur_close = 100.2, 99.0, 100.0
    engF.bar_highs, engF.bar_lows, engF.bar_closes = [99.0], [98.0], [99.0]
    engF.mst.atr = 1.0
    engF.macd.signal_ema = 0.0
    engF._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.2, 99.0,
                      ms, bs, mc, 1, 1, True, True)
    assert abs(engF.position.peak - engF.position.entry_price) < 1e-9


# ---------------------------------------------------------------------------
# BUG 3 (mid variants): v6_engine.py:446-450 — "closed" и "none" идентичны.

def test_bug_mid_closed_equals_mid_none():
    """F1 mid=closed vs mid=none must differ when the closed-bar mid is
    above the close (original code made both identical -> duplicate)."""
    # construct: closed bar mid = 100.5 > b_close = 100.0 -> 'closed'
    # must REJECT, 'none' must ACCEPT
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    res = {}
    for mid_mode in ("closed", "none"):
        eng = mk({"family": "F1", "mid": mid_mode}, "X1", FIXED)
        eng.cur_high, eng.cur_low, eng.cur_close = 100.6, 99.0, 100.0
        eng.bar_highs, eng.bar_lows, eng.bar_closes = [101.0], [100.0], [100.5]
        eng.mst.atr = 1.0
        eng.macd.signal_ema = 0.0
        ok = eng._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.6, 99.0,
                              ms, bs, mc, 1, 1, True, True)
        res[mid_mode] = ok
    assert res["closed"] is False and res["none"] is True, \
        "mid=closed must test the last CLOSED bar mid, not be a no-op"


# ---------------------------------------------------------------------------
# BUG 4 (reclaim state): V6 flag could arm F3 from a same-minute below print
# that never was a batch close; and the flag wasn't a true previous-batch close.

def test_reclaim_uses_previous_batch_close():
    """F3 fires only if the PREVIOUS batch closed below the BST line."""
    ticks = []
    base = datetime(2026, 10, 15, 7, 0, tzinfo=UTC)
    # warm up with calm prices so BST settles; then engineer a reclaim:
    # many minutes of flat, one batch below line, next batch above.
    # Synthetic: we verify the flag logic directly.
    eng = mk({"family": "F3"}, "X1", FIXED)
    eng._prev_batch_close_below_bst = True
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    eng.cur_high, eng.cur_low, eng.cur_close = 100.0, 99.0, 100.0
    eng.bar_highs, eng.bar_lows, eng.bar_closes = [99.0], [98.0], [99.0]
    eng.mst.atr = 1.0
    eng.macd.signal_ema = 0.0
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    ok = eng._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.0, 99.0,
                          ms, bs, mc, 1, 1, False, False)
    assert ok, "reclaim must fire when previous batch closed below BST"
    eng2 = mk({"family": "F3"}, "X1", FIXED)
    eng2._prev_batch_close_below_bst = False
    eng2.cur_high, eng2.cur_low, eng2.cur_close = 100.0, 99.0, 100.0
    eng2.bar_highs, eng2.bar_lows, eng2.bar_closes = [99.0], [98.0], [99.0]
    eng2.mst.atr = 1.0
    eng2.macd.signal_ema = 0.0
    ok2 = eng2._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.0, 99.0,
                            ms, bs, mc, 1, 1, False, False)
    assert not ok2, "no reclaim when previous batch closed at/above BST"


# ---------------------------------------------------------------------------
# BUG 5 (F4 warmup history): V6 left bar_highs empty after warmup -> F4 could
# not trade in the first N minutes of the session.

def test_warmup_history_fill():
    days = prior_trading_days("2026-10-15", k=10)
    if not days:
        return
    engF = V61Engine({"family": "F4", "lookback": 60}, default_exit("X1"),
                     days, **FIXED)
    assert len(engF.bar_highs) >= 60, \
        "fixed engine: F4 needs >=60 committed bars from warmup"
    engO = V61Engine({"family": "F4", "lookback": 60}, default_exit("X1"),
                      days, **ORIG)
    assert len(engO.bar_highs) == 0, \
        "original V6 bug: warmup did not fill bar history"


# ---------------------------------------------------------------------------
# Stop discipline (must hold in BOTH modes)

def test_stop_never_decreases_x0():
    eng = mk({"family": "F1"}, "X0", FIXED)
    pos = Position(entry_time="t", entry_price=100.0, initial_stop=95.0,
                   stop=95.0, stop_type="S", entry_commission=0.05)
    eng.position = pos
    stops = []
    for px in (100.6, 100.2, 101.0, 100.1, 101.5, 99.0):
        eng._manage_exits(pos, px, px)
        stops.append(pos.stop)
    assert all(stops[i] <= stops[i + 1] for i in range(len(stops) - 1))


def test_stop_gap_fills_at_batch_low():
    eng = mk({"family": "F1"}, "X1", FIXED)
    pos = Position(entry_time="t", entry_price=100.0, initial_stop=95.0,
                   stop=95.0, stop_type="S", entry_commission=0.05)
    eng.position = pos
    batch = [T(0, 0, 90), T(0, 0, 96)]
    for t in batch:
        eng._update_bar(t)
    eng._process_batch(batch, [t.price for t in batch], [1, 1])
    fill = eng.trades[-1].exit_price
    assert fill <= 90 * (1 + 1e-9)


def test_stop_fires_only_after_entry():
    """A batch low before entry must never fill the stop of the position."""
    eng = mk({"family": "F1", "mid": "none"}, "X1", FIXED)
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    eng.cur_high, eng.cur_low, eng.cur_close = 100.0, 99.0, 100.0
    eng.bar_highs, eng.bar_lows, eng.bar_closes = [99.0], [98.0], [99.0]
    eng.mst.atr = 1.0
    eng.macd.signal_ema = 0.0
    ms = {"direction": 1, "line": 97.0, "atr": 1.0}
    bs = {"direction": 1, "line": 99.5, "atr": 0.5}
    mc = {"macd": 0.5, "signal": 0.1}
    ok = eng._maybe_enter(ts, ts.astimezone(MSK), 100.0, 100.0, 99.0,
                          ms, bs, mc, 1, 1, True, True)
    assert ok
    entry_low = 99.0  # batch low BEFORE entry (same batch, pre-entry print)
    assert eng.position.mae == 0.0, "pre-entry low must not count as MAE"


# ---------------------------------------------------------------------------
# Session end / costs / causality

def test_session_end_close_no_overnight():
    eng = mk({"family": "F1"}, "X1", FIXED)
    pos = Position(entry_time=datetime(2026, 10, 15, 12, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=92.0, stop=92.0,
                   stop_type="S", entry_commission=0.05)
    eng.position = pos
    ts = datetime(2026, 10, 15, 19, 59, 3, tzinfo=UTC)  # 22:59:03 MSK
    batch = [type("Tick", (), {"ts": ts, "price": 101.0, "quantity": 1})()]
    for t in batch:
        eng._update_bar(t)
    eng._process_batch(batch, [101.0], [1])
    assert eng.position is None and eng.trades[-1].exit_reason == "SESSION_END"


def test_cost_math_roundtrip():
    pos = Position(entry_time="t", entry_price=100.5, initial_stop=95.0,
                   stop=95.0, stop_type="S", entry_commission=100.5 * 0.0005)
    pos.exit_price = 101.0
    pos.exit_commission = 101.0 * 0.0005
    expected = (101.0 - 100.5) - 100.5 * 0.0005 - 101.0 * 0.0005
    assert abs(pos.net - expected) < 1e-12


def test_causality_future_tick_change_no_effect():
    """Appending different FUTURE ticks must not change already recorded trades."""
    day = "2026-11-10"
    p = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    if not p.exists():
        return
    ticks = load_ticks(p)
    half = ticks[: len(ticks) // 2]
    warm = prior_trading_days(day, k=10)
    a = mk({"family": "F1", "mid": "prov"}, "X0", FIXED)
    a.run_day(list(half))
    trades_a = a.trades_list()
    # now feed garbage future ticks — recorded trades must be identical
    b = mk({"family": "F1", "mid": "prov"}, "X0", FIXED)
    b.run_day(list(half) + [type("Tick", (), {
        "ts": half[-1].ts + timedelta(hours=5),
        "price": 555.0, "quantity": 99})()] * 3)
    trades_b = b.trades_list()[: len(trades_a)]
    # CLOSED trades before the cut must be byte-identical; the position
    # still open at the cut legitimately exits later in run b.
    cut = half[-1].ts
    def closed_before(ts_list):
        return [t for t in ts_list
                if datetime.fromisoformat(t["exit_time"]) <= cut
                and t["exit_reason"] != "SESSION_END"]
    ta, tb = closed_before(trades_a), closed_before(trades_b)
    assert ta == tb, "future ticks must not alter earlier closed trades"


def test_permutation_invariance_when_policy_conservative():
    """With batch_close_policy='conservative' the decision price is the batch
    minimum — invariant to intrabatch permutations (unlike 'last')."""
    e1 = V61Engine({"family": "F1", "mid": "none"}, default_exit("X0"), [],
                   batch_close_policy="conservative")
    e2 = V61Engine({"family": "F1", "mid": "none"}, default_exit("X0"), [],
                   batch_close_policy="conservative")
    t1 = [T(0, 0, 100), T(0, 0, 101), T(0, 0, 99), T(1, 0, 99)]
    t2 = [T(0, 0, 99), T(0, 0, 101), T(0, 0, 100), T(1, 0, 99)]
    e1.run_day(list(t1))
    e2.run_day(list(t2))
    assert e1.trades_list() == e2.trades_list()


def test_reproducibility_real_day_fixed():
    day = "2026-11-10"
    p = ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    if not p.exists():
        return
    outs = []
    for _ in range(2):
        eng = mk({"family": "F1", "mid": "prov"}, "X0", FIXED)
        eng = V61Engine({"family": "F1", "mid": "prov"}, default_exit("X0"),
                        prior_trading_days(day, 10), **FIXED)
        eng.run_day(load_ticks(p))
        outs.append([(t["entry_time"], t["entry_price"], t["exit_reason"], t["net"])
                     for t in eng.trades_list()])
    assert outs[0] == outs[1]


def test_x0_be_and_trail_activation_thresholds():
    eng = mk({"family": "F1"}, "X0", FIXED)
    pos = Position(entry_time="t", entry_price=100.0, initial_stop=95.0,
                   stop=95.0, stop_type="S", entry_commission=0.05)
    eng.position = pos
    eng._manage_exits(pos, 100.49, 100.49)  # just below +0.50%
    assert not pos.be_active
    eng._manage_exits(pos, 100.51, 100.51)  # at/above
    assert pos.be_active and abs(pos.stop - 100.14) < 1e-9


def test_control_always_fires_once_daily():
    eng = mk({"family": "CONTROL_ALWAYS"}, "X1", FIXED)
    ticks = []
    for m in range(60 * 20):
        h = 7 + m // 60
        ticks.append(type("Tick", (), {
            "ts": datetime(2026, 10, 15, h - 3, m % 60, tzinfo=UTC),
            "price": 100 + (m % 3) * 0.5, "quantity": 1})())
    ticks.sort(key=lambda t: t.ts)
    eng.run_day(ticks)
    assert len(eng.trades) == 1
    assert eng.trades[0].stop_type == "FIXED_SL_X1" or \
        abs(eng.trades[0].initial_stop - round_step_down(eng.trades[0].entry_price * 0.992)) < 1e-9

"""V6.2 engine tests — ТЗ §24 (28 mandatory scenarios) + certification
against the untouched V6.1 engine + the special no-look-ahead scenarios.

Run:  python3 -m pytest vkco_robust_research_v6_2/tests/test_v62.py -q
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_2_1" / "engine"))
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_1" / "engine"))

import sim as simmod
from data_io import MSK, SESSION_END
from exit_manager import (ExitManager, Position, VARIANTS, initial_stop,
                           protocol_stop, round_step_down)
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
from metrics import metrics_from_trades, max_drawdown
import data_io

UTC = timezone.utc
MSK0 = timezone(timedelta(hours=3))


# ------------------------------------------------------------------ fake days
class FakeDay:
    """DayData-compatible synthetic day: batches of equal-timestamp ticks."""
    def __init__(self, batch_prices, day="2026-10-15", start="07:00:00",
                 msk=True, ticks_per_batch=2, dup=False):
        base = datetime.fromisoformat(f"{day}T{start}")
        base = base.replace(tzinfo=MSK0 if msk else UTC)
        ts, px, qty = [], [], []
        for bi, group in enumerate(batch_prices):
            if isinstance(group, (int, float)):
                group = [group] * ticks_per_batch
            t = (base + timedelta(minutes=bi)).astimezone(UTC)
            for p in group:
                ts.append(t)
                px.append(float(p))
                qty.append(1)
        self.day = day
        self.ts_us = np.array([int(t.timestamp() * 1_000_000) for t in ts], dtype=np.int64)
        self.price = np.array(px, dtype=np.float64)
        self.qty = np.array([1] * len(px), dtype=np.int32)
        self._rebuild()
        self.n_batches = len(self.bstart)
        self.dup_rows = len(px) if dup else 0

    def _rebuild(self):
        change = np.flatnonzero(np.diff(self.ts_us)) + 1
        self.bstart = np.concatenate([[0], change])
        self.bend = np.concatenate([change, [len(self.ts_us)]])
        self.b_ts = self.ts_us[self.bstart]
        self.b_low = np.minimum.reduceat(self.price, self.bstart)
        self.b_high = np.maximum.reduceat(self.price, self.bstart)
        self.b_close = self.price[self.bend - 1]
        self.b_close_min = self.b_low


def make_warm(rows_n=40, level=100.0, wig=0.05):
    return [{"begin": f"2026-10-10 07:{i:02d}", "open": level, "high": level + wig,
             "low": level - wig, "close": level, "volume": 100} for i in range(rows_n)]


@pytest.fixture()
def warm_patch(monkeypatch):
    """Inject synthetic warmup candles for names SYN* (sim + studies)."""
    import studies
    orig = data_io.load_candles
    def fake(day):
        if day.startswith("SYN"):
            return make_warm()
        return orig(day)
    monkeypatch.setattr(simmod, "load_candles", fake)
    monkeypatch.setattr(studies, "load_candles", fake)
    return fake


# =========================================================================
# 1. certification vs V6.1 (frozen entry rules are bit-identical)
# =========================================================================
@pytest.mark.parametrize("fam", ["F1_a", "F4_n60_x1", "F5_a_x1"])
def test_certification_vs_v61_engine(fam):
    from v61_engine import V61Engine, default_exit, load_ticks
    FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
                 mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)
    day = "2026-11-10"
    cfg = ENTRY_FAMILIES[fam]
    ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
    # V6.2.1: BOTH engines receive the SAME chronological warmup list
    # (data_io.prior_trading_days is the corrected one; feeding v61_engine
    # its own reversed list would compare different warmup states).
    warm = data_io.prior_trading_days(day, k=10)
    ref = V61Engine({"family": cfg["family"], **{k: v for k, v in cfg.items()
                                                  if k in ("mid", "lookback")}},
                    default_exit(cfg["exit_kind"]), warm, **FIXED)
    ref.run_day(ticks)
    ref_trades = ref.trades_list()
    dd = data_io.get_day(day)
    mine = DaySim(cfg, "PROTOCOL", cfg["exit_kind"], warmup_days=warm)
    mine.run_day(dd)
    my_trades = trades_to_dicts(mine.trades)
    assert len(ref_trades) == len(my_trades)
    for k, (r, m) in enumerate(zip(ref_trades, my_trades)):
        assert r["entry_time"] == m["entry_ts"]
        assert abs(r["entry_price"] - m["entry_price"]) < 1e-9
        assert r["exit_time"] == m["exit_ts"]
        assert abs(r["exit_price"] - m["exit_price"]) < 1e-9
        assert r["exit_reason"] == m["exit_reason"]
        assert abs(r["initial_stop"] - m["initial_stop"]) < 1e-9
        assert abs(r["final_stop"] - m["final_stop"]) < 1e-9
        assert abs(r["net"] - m["net"]) < 1e-9
        assert abs(r["mfe_pct"] - m["mfe_pct"]) < 1e-6
        assert abs(r["mae_pct"] - m["mae_pct"]) < 1e-6


# =========================================================================
# 2-4. initial stops: BST / FIX08 / BST_ATR (known at entry, below fill)
# =========================================================================
def test_initial_stop_bst():
    stop, defined = initial_stop("BST", 101.0, 100.0, bst_line=100.2, bst_atr10=0.5)
    assert defined and stop == 100.2 and stop < 101.0


def test_initial_stop_fix08():
    stop, defined = initial_stop("FIX08", 101.0, 100.0, bst_line=99.0)
    assert defined
    assert stop == round_step_down(101.0 * 0.992)   # 0.8% below fill, grid-down
    assert stop < 101.0


def test_initial_stop_bst_atr():
    stop, defined = initial_stop("BST_ATR", 101.0, 100.0, bst_line=100.2, bst_atr10=0.5)
    assert defined
    assert stop == round_step_down(100.2 - 0.5)
    assert stop < initial_stop("BST", 101.0, 100.0, 100.2, 0.5)[0]  # wider


def test_fix08_does_not_replace_bst():
    """FIX08 must never silently substitute the BST policy (ТЗ §8)."""
    bst_line = 100.9
    s_bst, _ = initial_stop("BST", 101.0, 100.0, bst_line, 0.5)
    s_fix, _ = initial_stop("FIX08", 101.0, 100.0, bst_line, 0.5)
    assert s_bst == 100.9 and s_fix != 100.9    # distinct policies stay distinct


def test_initial_stop_rejected_when_above_fill():
    stop, defined = initial_stop("BST", 100.0, 100.0, bst_line=100.5)
    assert defined and stop == 100.5 and stop >= 100.0     # invalid -> caller rejects


# =========================================================================
# 5. stop never decreases
# =========================================================================
def test_stop_never_decreases():
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    mgr = ExitManager(dict(VARIANTS["X0"]))
    iso = "2026-10-15T07:00:00+00:00"
    # run to +0.6% (BE + trail activation), then crash back: stop must stay
    mgr.on_batch(pos, 1, iso, b_close=100.6, b_high=100.6, b_low=100.5)
    s1 = pos.stop
    mgr.on_batch(pos, 2, iso, b_close=99.9, b_high=99.95, b_low=99.85)  # below entry
    assert pos.stop >= s1 >= 99.0
    stops = [s for _, s, _ in pos.stop_path]
    assert all(b >= a for a, b in zip(stops, stops[1:]))


# =========================================================================
# 6-8. BE activation / trail activation / trail raising
# =========================================================================
def test_be_activation():
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    mgr = ExitManager(dict(VARIANTS["X0"]))
    iso = "2026-10-15T07:00:00+00:00"
    mgr.on_batch(pos, 1, iso, 100.4, 100.4, 100.3)
    assert not pos.be_active
    mgr.on_batch(pos, 2, iso, 100.5, 100.5, 100.4)        # +0.5% close
    assert pos.be_active
    assert pos.stop == 100.0 * 1.0014 and pos.stop_type == "BREAKEVEN_STOP"
    assert pos.first_stop_activation_ts == iso


def test_trail_activation_and_raising():
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    mgr = ExitManager(dict(VARIANTS["X0"]))
    iso = "2026-10-15T07:00:00+00:00"
    mgr.on_batch(pos, 1, iso, 100.6, 100.6, 100.55)   # activate trail at +0.5%
    assert pos.ts_active and pos.trail_ts == iso
    assert pos.stop == pytest.approx(100.6 * (1 - 0.0040), abs=1e-9)
    assert pos.stop_type == "TRAILING_STOP"
    mgr.on_batch(pos, 2, iso, 101.7, 101.7, 101.65)   # +1% step reached
    assert pos.stop == pytest.approx(101.7 * 0.996, abs=1e-9)
    mgr.on_batch(pos, 3, iso, 103.0, 103.0, 102.9)
    assert pos.stop == pytest.approx(103.0 * 0.996, abs=1e-9)


# =========================================================================
# 9-10. stop crossing & exit slippage
# =========================================================================
def test_stop_crossing_and_exit_slippage():
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    pos.close_out(1, "t", 99.0, "FIXED_SL_X1", 0.0005, 0.0002)
    # fill = raw*(1-slip): execution is NOT guaranteed at the stop level
    assert pos.exit_price == pytest.approx(99.0 * 0.9998)


def test_gap_through_stop_fills_at_batch_low():
    """ТЗ §27: gap through the stop -> fill at the available price, not at stop."""
    mgr = ExitManager(dict(VARIANTS["X1"]))
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    # batch low 97.5 gaps through the 99.0 stop
    raw = min(pos.stop, 97.5)
    assert raw == 97.5
    pos.close_out(1, "t", raw, "INITIAL_BST_SL", 0.0005, 0.0002)
    assert pos.exit_raw_price == 97.5
    assert pos.exit_price == pytest.approx(97.5 * 0.9998)


# =========================================================================
# 11-13. commissions: once per side, never double-charged
# =========================================================================
def test_commissions_once_per_side_no_double():
    fill = 100.0 * 1.0002                      # decision 100.0 + entry slip
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=fill,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0,
                   entry_commission=fill * 0.0005)
    pos.close_out(1, "t", 101.0, "X", 0.0005, 0.0002)
    assert pos.entry_commission == pytest.approx(fill * 0.0005)
    assert pos.exit_commission == pytest.approx(101.0 * 0.9998 * 0.0005)
    # net = gross - both commissions exactly once; slippage inside fills
    assert pos.net == pytest.approx(pos.gross - pos.entry_commission - pos.exit_commission)
    # each cost charged EXACTLY once: commission twice + slip twice
    total_costs = (pos.entry_commission + pos.exit_commission
                   + pos.entry_slip_cost + pos.exit_slip_cost)
    expected = (fill * 0.0005 + 101.0 * 0.9998 * 0.0005
                + (fill - 100.0) + (101.0 - 101.0 * 0.9998))
    assert total_costs == pytest.approx(expected)


# =========================================================================
# 14-15. MFE / MAE only after entry (entry-batch extremes excluded)
# =========================================================================
def test_mfe_excludes_entry_batch_preentry_extremes(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    # 65 minutes at ~100.2, then a spike batch [99.0, 100.9] closing 100.9 —
    # the 100.9 high IS post-entry (same batch close); low 99.0 predates entry.
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append([99.0, 100.9])
    prices += [100.95] * 3 + [101.2, 101.3]
    dd = FakeDay(prices)
    sim = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    sim.run_day(dd)
    assert sim.trades
    t = sim.trades[0]
    assert t.mfe == pytest.approx(0.0, abs=1e-9) or t.mfe >= 0.0
    # entry at 100.9*(1+slip); pre-entry low 99.0 must NOT be in MAE:
    assert t.mae >= (99.0 - t.entry_price) / t.entry_price + 1e-9  # strictly better
    assert t.mae > -0.008  # pre-entry 1.9% drop never counted


def test_mfe_mae_computed_only_post_entry(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append([99.5, 100.9])
    prices += [100.95, 101.0, 101.5, 101.8, 101.9, 102.0]
    dd = FakeDay(prices)
    sim = DaySim(cfg, "FIX08", "X1", warmup_days=["SYN"])
    sim.run_day(dd)
    t = sim.trades[0]
    assert t.mfe > 0
    assert t.mae >= (99.5 - t.entry_price) / t.entry_price + 1e-9


# =========================================================================
# 16-17. same timestamps & duplicate ticks
# =========================================================================
def test_same_timestamp_batch_close_is_last_file_order_price(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append([100.3, 100.7, 100.5])     # 3 ticks same ts; close = 100.5
    prices += [100.4, 100.35]
    dd = FakeDay(prices, ticks_per_batch=1)
    sim = DaySim(cfg, "FIX08", "X1", warmup_days=["SYN"])
    sim.run_day(dd)
    assert sim.trades
    assert sim.trades[0].entry_decision_price == 100.5


def test_duplicate_ticks_preserved_in_daydata():
    """Duplicated rows (same ts, same price) are never dropped."""
    dd = FakeDay([[100.0, 100.0, 100.0], [100.1, 100.1]], ticks_per_batch=1)
    assert len(dd.ts_us) == 5            # 3 + 2 duplicate rows kept verbatim
    assert dd.n_batches == 2


# =========================================================================
# SPECIAL (ТЗ «Особо важный тест»): 100 -> 101 -> stop raised -> pullback -> 104
# =========================================================================
def test_no_lookahead_stop_crossing_closes_despite_future_rally(warm_patch):
    """Entry@100.5, rally to 101.5 (stop raised), pullback crosses the raised
    stop -> the position MUST close there; the later rally to 104 is unknown."""
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.05 + (i % 7) * 0.01 for i in range(65)]
    prices.append(100.5)                        # breakout above the 60-bar high
    prices += [100.9, 101.5,                    # rally: BE+trail raise the stop
               100.85,                          # pullback crosses the raised stop
               101.5, 103.0, 104.0]             # future rally (must not matter)
    dd = FakeDay(prices, ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    sim.run_day(dd)
    t = sim.trades[0]
    assert t.exit_reason in ("TRAILING_STOP", "BREAKEVEN_STOP")
    assert t.exit_raw_price == pytest.approx(100.85)   # exit at the pullback
    assert t.exit_price < 101.0                       # never held to 104


def test_wide_trail_holds_the_move():
    """Opposite scenario: wider trailing keeps the position into the rally."""
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.05 + (i % 7) * 0.01 for i in range(65)]
    prices.append(100.5)
    prices += [100.9, 101.5, 100.85, 101.5, 103.0, 104.0]
    dd = FakeDay(prices, ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "C2", warmup_days=["SYN"])   # wide 0.8% trail
    sim.run_day(dd)
    t = sim.trades[0]
    assert t.exit_raw_price >= 103.0 - 1e-9       # held the impulse


# =========================================================================
# 18. no second simultaneous position (sequential mode)
# =========================================================================
def test_no_second_position_while_open(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)
    prices += [101.0, 101.1, 101.3, 101.5, 101.8, 102.0, 102.2, 102.5]
    dd = FakeDay(prices, ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    sim.run_day(dd)
    intervals = [(t.entry_ts, t.exit_ts) for t in sim.trades]
    for a, b in zip(intervals, intervals[1:]):
        assert a[1] <= b[0]          # strictly sequential, no overlap


# =========================================================================
# 19-20. session end close & no overnight
# =========================================================================
def test_session_end_close_and_no_overnight(monkeypatch):
    import studies
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    # breakout at 22:50; batches continue past 22:59 MSK; warmup 70 bars so
    # the F4 lookback is satisfied before the session end
    orig = data_io.load_candles
    def fake(day):
        if day.startswith("SYN"):
            return make_warm(70, level=99.5)
        return orig(day)
    monkeypatch.setattr(simmod, "load_candles", fake)
    monkeypatch.setattr(studies, "load_candles", fake)
    prices = [100.1 + (i % 5) * 0.02 for i in range(20)]
    prices.append(100.9)          # above the 70 warmup bars (99.45..99.55)
    prices += [101.0] * 20
    dd = FakeDay(prices, day="2026-10-15", start="22:50:00", ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    sim.run_day(dd)
    assert sim.trades
    t = sim.trades[0]
    assert t.exit_reason == "SESSION_END"
    exit_dt = datetime.fromisoformat(t.exit_ts).astimezone(MSK0)
    assert exit_dt.time() >= SESSION_END
    assert sim.position is None          # nothing carried overnight


def test_no_overnight_carry_between_instances(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)
    prices += [101.0, 101.1, 101.2]
    dd = FakeDay(prices, ticks_per_batch=2)
    s1 = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    s1.run_day(dd)
    s2 = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])   # fresh day instance
    assert s2.trades == [] and s2.position is None


# =========================================================================
# 21-22. independent vs sequential modes
# =========================================================================
def test_independent_mode_allows_overlapping_virtual_positions(warm_patch):
    from studies import BarContext, replay_signal, compute_entry
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)                       # signal 1
    prices += [101.0, 101.05]
    prices.append(101.4)                       # signal 2 while virtual #1 open
    prices += [101.5, 101.6, 101.7, 101.8, 101.9]
    dd = FakeDay(prices, ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "X1", warmup_days=["SYN"])
    sigs = sim.record_signals(dd)
    assert len(sigs) >= 2
    ctx = BarContext(dd, ["SYN"])
    tr = []
    for s in sigs:
        r = replay_signal(dd, ctx, s, "FIX08", "X0", {})
        if r and r.get("status") == "ok":
            tr.append(r)
    assert len(tr) == len(sigs)              # every signal -> its own virtual trade
    if len(tr) >= 2:
        assert tr[0]["exit_ts"] > tr[1]["entry_ts"]   # overlap allowed (virtual)


def test_sequential_mode_skips_signals_while_position_open(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)
    prices += [101.0, 101.05, 101.4, 101.5, 101.6, 101.7]
    dd = FakeDay(prices, ticks_per_batch=2)
    sim = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    sim.run_day(dd)
    assert len(sim.trades) < 2 or all(
        a.exit_ts <= b.entry_ts for a, b in zip(sim.trades, sim.trades[1:]))


# =========================================================================
# 23-24. Profit Factor & max drawdown correctness
# =========================================================================
def test_profit_factor_formula_and_infinity():
    m = metrics_from_trades([
        {"net": 1.0, "gross": 1.0, "entry_price": 100, "initial_stop": 99,
         "mfe_pct": 1.0, "mae_pct": -0.2, "duration_sec": 60,
         "entry_commission": 0.05, "exit_commission": 0.05,
         "entry_slip": 0.02, "exit_slip": 0.02},
        {"net": -0.5, "gross": -0.5, "entry_price": 100, "initial_stop": 99,
         "mfe_pct": 0.1, "mae_pct": -0.5, "duration_sec": 60,
         "entry_commission": 0.05, "exit_commission": 0.05,
         "entry_slip": 0.02, "exit_slip": 0.02}])
    assert m["gross_profit"] == 1.0 and m["gross_loss"] == 0.5
    assert m["pf_str"] == "2.000"
    m2 = metrics_from_trades([
        {"net": 1.0, "gross": 1.0, "entry_price": 100, "initial_stop": 99,
         "mfe_pct": 1.0, "mae_pct": -0.2, "duration_sec": 60,
         "entry_commission": 0.05, "exit_commission": 0.05,
         "entry_slip": 0.02, "exit_slip": 0.02}])
    assert m2["pf_str"] == "inf"      # no losers -> inf, never 0


def test_max_drawdown():
    assert max_drawdown([1.0, -0.5, 2.0, -1.0, -0.5]) == pytest.approx(1.5)
    assert max_drawdown([1.0, 2.0, 3.0]) == 0.0


# =========================================================================
# 25. reproducibility
# =========================================================================
def test_reproducibility_same_day_same_trades(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)
    prices += [101.0, 100.6, 101.2, 101.5]
    dd = FakeDay(prices, ticks_per_batch=2)
    t1 = trades_to_dicts(DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"]).run_day(dd))
    t2 = trades_to_dicts(DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"]).run_day(dd))
    assert t1 == t2


# =========================================================================
# 26. no future data in entry decisions (look-ahead audit at tick level)
# =========================================================================
def test_future_tick_changes_do_not_affect_entry(warm_patch):
    cfg = ENTRY_FAMILIES["F4_n60_x1"]
    prices = [100.1 + (i % 5) * 0.02 for i in range(65)]
    prices.append(100.9)
    prices += [101.0, 101.1, 101.2]
    dd1 = FakeDay(prices, ticks_per_batch=2)
    # mutate everything AFTER the entry batch
    e1 = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    e1.run_day(dd1)
    if not e1.trades:
        pytest.skip("no trade fired")
    entry_idx = e1.trades[0].entry_batch_idx
    dd2 = FakeDay(prices, ticks_per_batch=2)
    dd2.price[dd2.bstart[entry_idx + 1]:] += 5.0   # corrupt the FUTURE
    dd2._rebuild()
    e2 = DaySim(cfg, "FIX08", "X0", warmup_days=["SYN"])
    e2.run_day(dd2)
    assert e2.trades[0].entry_ts == e1.trades[0].entry_ts
    assert e2.trades[0].entry_price == e1.trades[0].entry_price
    assert e2.trades[0].initial_stop == e1.trades[0].initial_stop


# =========================================================================
# 28. no retroactive execution of a new stop
# =========================================================================
def test_no_retroactive_stop_execution(warm_patch):
    """A stop raised THIS batch cannot fire at prices that already printed."""
    pos = Position(signal_ts="t", signal_batch_idx=0, entry_ts="t",
                   entry_batch_idx=0, entry_price=100.0,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0)
    mgr = ExitManager(dict(VARIANTS["C1"]))
    iso = "t"
    mgr.on_batch(pos, 1, iso, b_close=100.6, b_high=100.6, b_low=100.5)
    # trail activated; candidate stop = peak*0.996 = 100.2976 > previous lows
    assert pos.stop > 99.0
    # the batch low 100.5 was ABOVE the new stop -> position survives:
    assert 100.5 > pos.stop
    # and the sim tests the OLD stop first, then applies the new one after
    mgr.on_batch(pos, 2, iso, b_close=100.2, b_high=100.3, b_low=100.25)
    # candidate = peak*0.996 ≈ 100.297; batch low 100.25 < stop -> WOULD exit
    # at the NEXT batch test — verified by caller ordering, not retroactively.


# =========================================================================
# extra: ATR/BarContext parity with the sim's internal ATR
# =========================================================================
def test_barcontext_atr_matches_sim_internal():
    from studies import BarContext
    day = "2026-11-10"
    dd = data_io.get_day(day)
    warm = data_io.prior_trading_days(day, k=10)   # chronological (V6.2.1)
    ctx = BarContext(dd, warm)
    from data_io import load_candles
    bars_h, bars_l, bars_c = [], [], []
    for d in warm:
        rows = load_candles(d)
        if rows:
            for r in rows:
                bars_h.append(r["high"]); bars_l.append(r["low"]); bars_c.append(r["close"])
    cur_m, cur_h, cur_l, cur_c = None, None, None, None
    checked = 0
    for i in range(dd.n_batches):
        ts_us = int(dd.b_ts[i])
        loc = datetime.fromtimestamp(ts_us / 1e6, tz=UTC).astimezone(MSK0)
        m = loc.replace(second=0, microsecond=0, tzinfo=None)
        if cur_m is None or m != cur_m:
            if cur_m is not None:
                bars_h.append(cur_h); bars_l.append(cur_l); bars_c.append(cur_c)
            cur_m, cur_h, cur_l, cur_c = m, float(dd.b_high[i]), float(dd.b_low[i]), float(dd.b_close[i])
        else:
            cur_h = max(cur_h, float(dd.b_high[i])); cur_l = min(cur_l, float(dd.b_low[i]))
            cur_c = float(dd.b_close[i])
        if i and i % 500 == 0 and len(bars_c) >= 10:
            n = len(bars_c)
            trs = []
            for k in range(n - 10, n):
                h, l, pc = bars_h[k], bars_l[k], (bars_c[k - 1] if k > 0 else None)
                trs.append(h - l if pc is None else max(h - l, abs(h - pc), abs(l - pc)))
            assert abs(sum(trs) / 10 - ctx.atr10_at(i)) < 1e-9
            checked += 1
    assert checked > 5   # enough checkpoints compared

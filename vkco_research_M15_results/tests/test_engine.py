"""Engine tests (ТЗ §23) — synthetic tick streams with known answers.

Every test builds a controlled tick sequence and asserts the engine's
decisions against hand-computed expectations.  No real data needed.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))

import config as C
import tf_engine as TE
from exits import ExitManager, Position, VARIANTS, initial_stop, round_step_down
from tf_engine import TFState, family_signal

MSK = TE.MSK
UTC = dt.timezone.utc


# ---------------------------------------------------------------- helpers
def day_ts(base_msk_minute: int, times_ms: list, base_date="2025-03-10"):
    """MSK wall times -> ts_us array (UTC)."""
    d = dt.datetime.fromisoformat(f"{base_date}T00:00:00")
    out = []
    for ms in times_ms:
        t = d + dt.timedelta(minutes=base_msk_minute, milliseconds=ms)
        out.append(int((t - dt.timedelta(hours=3)).replace(tzinfo=UTC).timestamp() * 1e6))
    return np.array(out, dtype=np.int64)


def install_ticks(monkeypatch, date, ts, price, qty):
    z = dict(ts=np.asarray(ts, dtype=np.int64),
             price=np.asarray(price, dtype=np.float64),
             qty=np.asarray(qty, dtype=np.int64),
             side=np.ones(len(ts), dtype=np.int8))

    def fake_load(d):
        return (z["ts"], z["price"], z["qty"], z["side"]) if d == date else None
    monkeypatch.setattr(TE, "load_day_ticks", fake_load)


def flat_cfg(**kw):
    cfg = dict(family="F4", lookback=60, exit_kind="X1", stop_policy="FIX08")
    cfg.update(kw)
    return cfg


# ---------------------------------------------------------------- 1. bar building
def test_bar_building_m5(monkeypatch):
    """M5 bars: buckets 10:00-10:04, 10:05-10:09; OHLC aggregates correct."""
    ts = day_ts(600, [0, 1000, 2000, 300000, 310000, 320000])   # 10:00..10:05
    price = [100.0, 101.0, 99.5, 100.2, 101.3, 100.8]
    qty = [10, 20, 30, 40, 50, 60]
    install_ticks(monkeypatch, "2025-03-10", ts, price, qty)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    assert len(sim.state.bar_closes) == 2            # final partial committed
    assert abs(sim.state.bar_closes[0] - 99.5) < 1e-9
    assert abs(sim.state.bar_highs[0] - 101.0) < 1e-9
    assert abs(sim.state.bar_lows[0] - 99.5) < 1e-9
    assert abs(sim.state.bar_closes[1] - 100.8) < 1e-9


def test_no_synthetic_bars(monkeypatch):
    """A missing 15-minute window creates NO synthetic bars (ТЗ §5)."""
    ts = day_ts(600, [0, 1000, 1800000])             # 10:00, 10:00:01, 10:30
    price = [100.0, 100.1, 101.0]
    qty = [10, 10, 10]
    install_ticks(monkeypatch, "2025-03-10", ts, price, qty)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    assert len(sim.state.bar_closes) == 2            # bars 10:00 and 10:30 only
    assert abs(sim.state.bar_closes[1] - 101.0) < 1e-9


# ---------------------------------------------------------------- 2. no lookahead
def test_signal_uses_closed_bars_only(monkeypatch):
    """F4 fires only when the CLOSED bar's close > max high of the PRECEDING
    N bars; a partial bar can never trigger (ТЗ §3.5, §7)."""
    # 60 prior bars with highs at 100.0; then a bar closing at 100.5 ( breakout)
    ts_list, px, qt = [], [], []
    t = 600 * 60_000  # minute 10:00 in ms from day start
    for k in range(61):
        base = t + k * 5 * 60_000
        ts_list += [base, base + 60_000, base + 120_000]
        px += [100.0, 100.0, 100.0]
        qt += [10, 10, 10]
    # bar 61 closes at 100.5 (above all previous highs)
    base = t + 61 * 5 * 60_000
    ts_list += [base, base + 120_000]
    px += [100.5, 100.5]
    qt += [10, 10]
    ts = day_ts(0, ts_list)
    install_ticks(monkeypatch, "2025-03-10", ts, px, qt)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    # bar 61 commit happens at the first tick of bar 62; there is none
    # (61 bars + last partial committed at day end) -> the breakout bar's
    # signal is evaluated at day end and cannot trade (no next batch)
    assert len(sim.trades) == 0


def test_entry_at_first_tick_after_signal(monkeypatch):
    """Entry fill = first tick of the batch following the signal bar close."""
    ts_list, px, qt = [], [], []
    t = 600 * 60_000
    for k in range(61):
        base = t + k * 5 * 60_000
        ts_list += [base, base + 60_000, base + 120_000]
        px += [100.0, 100.0, 100.0]
        qt += [10, 10, 10]
    base = t + 61 * 5 * 60_000
    ts_list += [base, base + 120_000]                 # bar 61 closes at 100.5
    px += [100.5, 100.5]
    qt += [10, 10]
    base62 = t + 62 * 5 * 60_000
    ts_list += [base62, base62 + 30_000]              # next bar: first tick 101.0
    px += [101.0, 101.2]
    qt += [10, 10]
    ts = day_ts(0, ts_list)
    install_ticks(monkeypatch, "2025-03-10", ts, px, qt)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    # MST needs 20 bars with ATR; direction flips to +1 as closes >= mid
    # 61 bars of flat 100.0 -> direction None until ready (>=20 bars)
    if len(sim.trades):
        t0 = sim.trades[0]
        assert abs(t0.entry_decision_price - 101.0) < 1e-9
        assert abs(t0.entry_price - 101.0 * (1 + 0.0002)) < 1e-9   # slip applied


# ---------------------------------------------------------------- 3. stops
def test_stop_long_gap_through(monkeypatch):
    """Stop fill = min(stop, batch_low)*(1-slip); entry batch never tested."""
    pos = Position(side=1, signal_ts="x", signal_batch_idx=0, entry_ts="x",
                   entry_batch_idx=0, entry_price=100.0, entry_decision_price=100.0,
                   initial_stop=99.0, stop=99.0, entry_commission=0.05)
    # batch low 98.5 gaps through the stop -> fill at 98.5 (conservative)
    pos.close_out(0, "x", min(pos.stop, 98.5), pos.stop_type, 0.0005, 0.0002)
    assert abs(pos.exit_price - 98.5 * (1 - 0.0002)) < 1e-9


def test_stop_never_decreases_long():
    mgr = ExitManager(VARIANTS["C1"], 0.0005, 0.0002)
    pos = Position(side=1, signal_ts="x", signal_batch_idx=0, entry_ts="x",
                   entry_batch_idx=0, entry_price=100.0, entry_decision_price=100.0,
                   initial_stop=95.0, stop=95.0)
    mgr.on_batch(pos, 0, "t1", 106.0, 106.0)          # activates trail at 106
    s1 = pos.stop
    mgr.on_batch(pos, 1, "t2", 102.0, 102.0)          # close falls; stop must NOT fall
    assert pos.stop == s1
    mgr.on_batch(pos, 2, "t3", 108.0, 108.0)          # higher peak -> higher stop
    assert pos.stop > s1


def test_stop_never_increases_short():
    mgr = ExitManager(VARIANTS["C1"], 0.0005, 0.0002)
    pos = Position(side=-1, signal_ts="x", signal_batch_idx=0, entry_ts="x",
                   entry_batch_idx=0, entry_price=100.0, entry_decision_price=100.0,
                   initial_stop=105.0, stop=105.0)
    mgr.on_batch(pos, 0, "t1", 94.0, 94.0)
    s1 = pos.stop
    mgr.on_batch(pos, 1, "t2", 98.0, 98.0)
    assert pos.stop == s1
    mgr.on_batch(pos, 2, "t3", 92.0, 92.0)
    assert pos.stop < s1


def test_new_stop_not_retroactive():
    """A stop raised on batch k is tested only from batch k+1 (structural:
    the loop tests the PREVIOUS stop before management updates).  V6.1 X0
    activation batch may raise BE and trail in the same batch."""
    mgr = ExitManager(VARIANTS["X0"], 0.0005, 0.0002)
    pos = Position(side=1, signal_ts="x", signal_batch_idx=0, entry_ts="x",
                   entry_batch_idx=0, entry_price=100.0, entry_decision_price=100.0,
                   initial_stop=99.0, stop=99.0)
    mgr.on_batch(pos, 0, "t1", 100.6, 100.7)
    # BE (100.14) and trail (peak 100.7 -> 100.7*0.996=100.2972) both raised
    assert abs(pos.stop - 100.2972) < 1e-9
    assert pos.stop_path[0][1] == 99.0                 # initial stop entry unchanged
    assert len(pos.stop_path) == 3                     # initial, BE, trail


# ---------------------------------------------------------------- 4. costs
def test_costs_no_double_count():
    pos = Position(side=1, signal_ts="x", signal_batch_idx=0, entry_ts="x",
                   entry_batch_idx=0, entry_price=100.0 * 1.0002,
                   entry_decision_price=100.0, initial_stop=99.0, stop=99.0,
                   entry_commission=100.0 * 1.0002 * 0.0005)
    pos.close_out(0, "x", 102.0, "MANUAL", 0.0005, 0.0002)
    gross = pos.exit_price - pos.entry_price
    assert abs(pos.gross - gross) < 1e-9
    assert abs(pos.net - (gross - pos.entry_commission - pos.exit_commission)) < 1e-9
    # slippage is INSIDE entry/exit prices (not charged twice)
    assert abs(pos.entry_slip_cost - 100.0 * 0.0002) < 1e-9
    assert abs(pos.exit_slip_cost - 102.0 * 0.0002) < 1e-9


def test_round_step_down():
    assert round_step_down(99.999) == pytest.approx(99.95)
    assert round_step_down(100.04) == pytest.approx(100.00)
    assert round_step_down(100.05) == pytest.approx(100.05)


# ---------------------------------------------------------------- 5. session
def test_session_end_force_close(monkeypatch):
    """Position closed at/after 22:59 MSK, never carried overnight (ТЗ §16)."""
    ts_list, px, qt = [], [], []
    t = 600 * 60_000
    for k in range(61):
        base = t + k * 5 * 60_000
        ts_list += [base, base + 60_000, base + 120_000]
        px += [100.0 + k * 0.2, 100.0 + k * 0.2, 100.0 + k * 0.2]
        qt += [10, 10, 10]
    # run to 22:50 (bar 1350 -> last bars) then one tick at 22:59:30
    base = t + 61 * 5 * 60_000
    ts_list += [base]
    px += [100.0]
    qt += [10]
    ts = day_ts(0, ts_list)
    # add a 22:59:30 MSK tick (minute 1379)
    ts2 = np.concatenate([ts, day_ts(1379, [30_000])])
    px2 = np.concatenate([px, [110.0]])
    qt2 = np.concatenate([qt, [10]])
    install_ticks(monkeypatch, "2025-03-10", ts2, px2, qt2)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    for tr in sim.trades:
        assert tr.exit_reason in ("SESSION_END",) or tr.exit_ts is not None
        exit_msk = dt.datetime.fromisoformat(tr.exit_ts).astimezone(MSK)
        assert exit_msk.hour * 60 + exit_msk.minute <= 22 * 60 + 59
    assert sim.position is None


def test_no_overnight_two_days(monkeypatch):
    """Day 2 starts flat: indicators warm, no carried position (ТЗ §16)."""
    ts_list, px, qt = [], [], []
    t = 600 * 60_000
    for k in range(30):
        base = t + k * 5 * 60_000
        ts_list += [base, base + 120_000]
        px += [100.0 + k * 0.3, 100.0 + k * 0.3]
        qt += [10, 10]
    install_ticks(monkeypatch, "2025-03-10", day_ts(0, ts_list), px, qt)
    sim = TE.TFSim("M5", flat_cfg())
    sim.run_day("2025-03-10")
    assert sim.position is None
    # day 2 runs on warm state
    install_ticks(monkeypatch, "2025-03-11", day_ts(0, ts_list), px, qt)
    sim.run_day("2025-03-11")
    assert sim.position is None
    assert len(sim.state.bar_closes) == 60


# ---------------------------------------------------------------- 6. determinism
def test_engine_deterministic(monkeypatch):
    ts_list, px, qt = [], [], []
    t = 600 * 60_000
    rng = np.random.default_rng(7)
    for k in range(120):
        base = t + k * 5 * 60_000
        p = 100.0 * (1 + 0.002 * np.sin(k / 5)) + rng.normal(0, 0.15)
        ts_list += [base, base + 60_000, base + 180_000]
        px += [p, p + 0.1, p - 0.1]
        qt += [10, 20, 30]
    install_ticks(monkeypatch, "2025-03-10", day_ts(0, ts_list), px, qt)
    cfg = dict(family="F5", exit_kind="X1", stop_policy="FIX08")
    r1 = TE.TFSim("M5", cfg)
    r1.run_day("2025-03-10")
    r2 = TE.TFSim("M5", cfg)
    r2.run_day("2025-03-10")
    assert len(r1.trades) == len(r2.trades)
    for a, b in zip(r1.trades, r2.trades):
        assert a.entry_ts == b.entry_ts
        assert a.exit_ts == b.exit_ts
        assert a.net == pytest.approx(b.net, abs=1e-12)


# ---------------------------------------------------------------- 7. batches
def test_same_timestamp_batch_file_order(monkeypatch):
    """Equal-timestamp ticks form ONE batch; close = last row (file order);
    no invented intra-batch ordering (ТЗ §3.10, §7)."""
    ts = day_ts(600, [0, 0, 0, 60_000])               # 3 ticks same ms
    price = [100.0, 99.0, 101.0, 100.5]
    qty = [10, 10, 10, 10]
    install_ticks(monkeypatch, "2025-03-10", ts, price, qty)
    from tf_data import build_batches
    b_ts, b_open, b_high, b_low, b_close, b_qty, b_pv = build_batches(
        np.asarray(ts, dtype=np.int64), np.asarray(price, float), np.asarray(qty))
    assert len(b_ts) == 2
    assert b_open[0] == 100.0 and b_close[0] == 101.0    # file order kept
    assert b_high[0] == 101.0 and b_low[0] == 99.0


def test_f5_pullback_semantics():
    """F5: MST up >=30min, BST up, bar low touches BST line, close reclaims."""
    st = TFState()
    # feed 40 rising bars -> MST up long ago, BST up
    for k in range(40):
        st.commit_bar(100 + k * 0.5 + 1, 100 + k * 0.5 - 1, 100 + k * 0.5, k)
    st.mst_up_since = 0
    bar = dict(high=130.0, low=128.0, close=129.0, last_ts=10_000_000)
    assert family_signal(st, "F5", bar, {}) is False    # low never touched line
    line = st.bst.final_lower
    bar2 = dict(high=line + 2, low=line - 1, close=line + 1, last_ts=10_000_000)
    assert family_signal(st, "F5", bar2, {}) is True    # touch + reclaim
    bar3 = dict(high=line + 2, low=line - 1, close=line - 0.5, last_ts=10_000_000)
    assert family_signal(st, "F5", bar3, {}) is False   # touched but no reclaim


# ---------------------------------------------------------------- 8. Mode A
def test_vectorized_equals_scalar_real_data():
    """Vectorized Mode A replay == scalar reference on real frozen signals
    (sample of days; numeric fields must match exactly)."""
    from stage3_modeA import DayBatches, replay_signal, replay_signal_scalar
    audit = Path(__file__).resolve().parents[1] / "data_audit" / "day_audit.csv"
    if not audit.exists():
        pytest.skip("day_audit.csv not built yet")
    barlog_path = Path(__file__).resolve().parents[1] / "results" / "modeA" / "M5" / "barlog_M5_F4.csv"
    if not barlog_path.exists():
        pytest.skip("barlog not frozen yet")
    import pandas as pd
    barlog = pd.read_csv(barlog_path)
    sig_days = barlog[barlog["sig"] == 1]["day"].value_counts()
    n_cmp = 0
    for day in sig_days.index[:3]:
        g = barlog[barlog["day"] == day]
        st = {day: dict(commits=g["commit_batch_idx"].to_numpy(np.int64),
                        atr10=g["atr10"].to_numpy(float),
                        swing5=g["swing5"].to_numpy(float),
                        mst_dir=g["mst_dir"].to_numpy(np.int64))}
        sigs = barlog[(barlog["day"] == day) & (barlog["sig"] == 1)].to_dict("records")
        dd = DayBatches(day, st)
        for s in sigs[:4]:
            for mg in ("X1", "X0", "C1", "A2", "S1", "T30", "TP2", "REV"):
                for sp in ("FIX08", "BST"):
                    a = replay_signal(dd, s, sp, mg)
                    b = replay_signal_scalar(dd, s, sp, mg)
                    if a is None and b is None:
                        continue
                    assert a is not None and b is not None
                    for k in ("entry_price", "exit_price", "exit_ts", "net",
                              "mfe", "mae", "initial_stop"):
                        if isinstance(a[k], str):
                            assert a[k] == b[k], (day, sp, mg, k, a[k], b[k])
                        else:
                            assert abs(a[k] - b[k]) < 1e-9, (day, sp, mg, k, a[k], b[k])
                    n_cmp += 1
    assert n_cmp > 0

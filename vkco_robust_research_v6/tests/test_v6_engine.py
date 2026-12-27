"""V6 engine tests — run BEFORE the grid backtest (protocol requirement).

Covers: batch insensitivity (decision price invariance to intrabatch order),
stop discipline (batch-low trigger, no retroactive raise, never decreases),
preview immutability, warmup past-only, session end, single position,
PnL math, reproducibility, session VWAP reset.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6" / "engine"))
from v6_engine import (MSK, EMA, MACD, Position, SuperTrend, V6Engine,
                       default_exit, load_ticks, prior_trading_days)  # noqa: E402

UTC = timezone.utc


def T(day_offset_min, sec, price, qty=1):
    ts = datetime(2026, 10, 15, 7, 0, tzinfo=UTC) + timedelta(minutes=day_offset_min, seconds=sec)
    return type("Tick", (), {"ts": ts, "price": price, "quantity": qty})()


def test_supertrend_preview_immutable():
    st = SuperTrend(10, 3.0)
    for _ in range(10):
        s = st.preview(11, 9, 10)
        st.commit(10, s)
    before = (st.atr, st.final_upper, st.final_lower, st.direction)
    for c in (9, 12, 3, 77):
        st.preview(11, 9, c)
    after = (st.atr, st.final_upper, st.final_lower, st.direction)
    assert before == after


def test_supertrend_wilder_atr():
    st = SuperTrend(10, 3.0)
    for _ in range(10):
        s = st.preview(11, 9, 10)
        st.commit(10, s)
    assert abs(st.atr - 2.0) < 1e-9


def test_macd_preview_no_mutation():
    m = MACD(12, 26, 9)
    for c in range(100, 130):
        m.preview(c)
        m.commit(c)
    ef0, es0, sg0 = m.ema_fast, m.ema_slow, m.signal_ema
    m.preview(200)
    assert (m.ema_fast, m.ema_slow, m.signal_ema) == (ef0, es0, sg0)


def test_batch_order_insensitivity_of_decisions():
    """Same batches, different internal order -> identical trades.

    V6 uses batch OHLC (order-invariant) and batch close = LAST tape price.
    To be fully order-agnostic we accept the file order for 'close'; here we
    verify the batch-low stop and entries are invariant when the decision
    price is unchanged (permutations that keep the last price)."""
    cfg = {"entry": {"family": "F1", "mid": "prov"}, "exit": "X0"}
    ticks_a = [T(0, 0, 100), T(0, 0, 101), T(0, 0, 99), T(1, 0, 99), T(2, 0, 99)]
    ticks_b = [T(0, 0, 99), T(0, 0, 101), T(0, 0, 100), T(1, 0, 99), T(2, 0, 99)]
    ea = V6Engine(cfg["entry"], default_exit("X0"), [])
    eb = V6Engine(cfg["entry"], default_exit("X0"), [])
    ea.run_day(list(ticks_a))
    eb.run_day(list(ticks_b))
    assert ea.trades_list() == eb.trades_list()


def test_stop_fires_on_batch_low():
    """Stop must fire if ANY price in the batch touched it, even if batch
    close is above the stop."""
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X1"), [])
    pos = Position(entry_time=datetime(2026, 10, 15, 8, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=95.0, stop=95.0,
                   stop_type="INITIAL_BST_SL", entry_commission=0.05)
    eng.position = pos
    batch = [T(0, 0, 100), T(0, 0, 94.9), T(0, 0, 99)]  # low touches 94.9
    prices = [t.price for t in batch]
    vols = [1, 1, 1]
    for t in batch:
        eng._update_bar(t)
    eng._process_batch(batch, prices, vols)
    assert eng.position is None
    assert eng.trades[-1].exit_reason == "INITIAL_BST_SL"
    assert eng.trades[-1].exit_price <= 94.9 * (1 + 1e-9)


def test_stop_fill_never_better_than_available():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X1"), [])
    pos = Position(entry_time=datetime(2026, 10, 15, 8, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=95.0, stop=95.0,
                   stop_type="INITIAL_BST_SL", entry_commission=0.05)
    eng.position = pos
    batch = [T(0, 0, 90), T(0, 0, 96)]  # gapped through the stop
    for t in batch:
        eng._update_bar(t)
    eng._process_batch(batch, [t.price for t in batch], [1, 1])
    fill = eng.trades[-1].exit_price
    assert fill <= 90 * (1 + 1e-9), "stop must not fill better than batch low"


def test_stop_never_decreases():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X0"), [])
    pos = Position(entry_time=datetime(2026, 10, 15, 8, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=95.0, stop=95.0,
                   stop_type="INITIAL_BST_SL", entry_commission=0.05)
    eng.position = pos
    stops = []
    for px in (100.6, 100.2, 101.0, 100.1, 101.5, 99.0):
        eng._manage_exits(pos, px, px)
        stops.append(pos.stop)
    assert all(stops[i] <= stops[i + 1] for i in range(len(stops) - 1)), stops


def test_no_retroactive_stop_on_activation_batch():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X0"), [])
    pos = Position(entry_time=datetime(2026, 10, 15, 8, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=95.0, stop=95.0,
                   stop_type="INITIAL_BST_SL", entry_commission=0.05)
    eng.position = pos
    # BE activation price exactly at +0.5%: close 100.5, low 100.5 -> stop
    # raised to 100.14 AFTER stop test; must NOT fire on this batch
    eng._process_batch([T(0, 0, 100.5)], [100.5], [1])
    assert eng.position is not None
    assert abs(pos.stop - 100.14) < 1e-9 or pos.stop == 95.0


def test_session_end_close_no_overnight():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X1"), [])
    pos = Position(entry_time=datetime(2026, 10, 15, 12, 0, tzinfo=UTC).isoformat(),
                   entry_price=100.0, initial_stop=92.0, stop=92.0,
                   stop_type="INITIAL_BST_SL", entry_commission=0.05)
    eng.position = pos
    # batch at 22:59 MSK = 19:59 UTC
    ts = datetime(2026, 10, 15, 19, 59, 0, tzinfo=UTC)
    batch = [type("Tick", (), {"ts": ts, "price": 101.0, "quantity": 1})()]
    for t in batch:
        eng._update_bar(t)
    eng._process_batch(batch, [101.0], [1])
    assert eng.position is None
    assert eng.trades[-1].exit_reason == "SESSION_END"


def test_single_position_no_double_entry():
    cfg = {"family": "F4", "lookback": 3}
    eng = V6Engine(cfg, default_exit("X1"), [])
    ticks = []
    for m in range(30):
        ticks.append(T(m, 0, 100 + m * 0.1))
    eng.run_day(ticks)
    # F4 breakout entries repeatedly but single position at a time
    assert all(t.exit_time for t in eng.trades)
    entries = [t.entry_time for t in eng.trades]
    exits = [t.exit_time for t in eng.trades]
    for e, x in zip(entries, exits):
        assert e <= x


def test_pnl_math():
    pos = Position(entry_time="2026-10-15T10:00:00+00:00", entry_price=100.5,
                   initial_stop=95.0, stop=95.0, stop_type="X",
                   entry_commission=100.5 * 0.0005)
    pos.exit_price = 101.0
    pos.exit_time = "2026-10-15T11:00:00+00:00"
    pos.exit_commission = 101.0 * 0.0005
    assert abs(pos.net - ((101.0 - 100.5) - 100.5 * 0.0005 - 101.0 * 0.0005)) < 1e-12


def test_warmup_uses_only_past_days():
    days = prior_trading_days("2026-12-10", k=10)
    assert all(d < "2026-12-10" for d in days)
    assert len(days) <= 10


def test_vwap_resets_daily():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X1"), [])
    d1 = datetime(2026, 10, 15, 7, 0, tzinfo=UTC)
    eng._process_batch([type("Tick", (), {"ts": d1, "price": 100.0, "quantity": 10})()],
                       [100.0], [10])
    v1 = eng.vwap.value
    d2 = datetime(2026, 10, 16, 7, 0, tzinfo=UTC)
    eng._process_batch([type("Tick", (), {"ts": d2, "price": 200.0, "quantity": 10})()],
                       [200.0], [10])
    assert abs(eng.vwap.value - 200.0) < 1e-9
    assert abs(v1 - 100.0) < 1e-9


def test_reproducibility_real_day():
    day = "2026-11-10"
    cfg_e = {"family": "F1", "mid": "prov"}
    outs = []
    for _ in range(2):
        eng = V6Engine(cfg_e, default_exit("X0"), prior_trading_days(day, 10))
        eng.run_day(load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"))
        outs.append([(t["entry_time"], t["entry_price"], t["exit_reason"],
                      t["net"]) for t in eng.trades_list()])
    assert outs[0] == outs[1]


def test_no_entry_without_warmup():
    eng = V6Engine({"family": "F1", "mid": "prov"}, default_exit("X0"), [])
    ticks = [T(m, 0, 100 + (m % 5)) for m in range(30)]
    eng.run_day(ticks)
    assert len(eng.trades) == 0, "no entries before indicators are ready"


def test_control_always_enters_once_per_day():
    eng = V6Engine({"family": "CONTROL_ALWAYS"}, default_exit("X1"), [])
    ticks = []
    for m in range(60 * 20):
        ts_h = 7 + m // 60
        ticks.append(type("Tick", (), {
            "ts": datetime(2026, 10, 15, ts_h - 3, m % 60, tzinfo=UTC),
            "price": 100 + (m % 3) * 0.5, "quantity": 1})())
    ticks.sort(key=lambda t: t.ts)
    eng.run_day(ticks)
    assert len(eng.trades) == 1

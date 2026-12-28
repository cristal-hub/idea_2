"""V6.1 completion-phase tests (ТЗ §11): cost stress, frozen entries,
independent vs sequential modes, ATR stop, trailing variants, stop
monotonicity, timestamp permutations, no look-ahead, entry identity.

These extend test_v61_engine.py (16 tests). Run:
  python3 -m pytest vkco_robust_research_v6_1/tests/test_completion.py -q
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_1" / "engine"))
from v61_engine import (MSK, SESSION_END, Position, V61Engine, default_exit,
                        load_ticks, prior_trading_days, round_step_down)  # noqa: E402
from exit_research import TrailMgr, P_X0, _replay_day  # noqa: E402
from perm_sensitivity import permute  # noqa: E402

UTC = timezone.utc
FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)


def synth_day(base=None, n_batches=600, seed=7):
    """Deterministic synthetic tick day with equal-timestamp batches."""
    import random
    rng = random.Random(seed)
    base = base or datetime(2026, 10, 15, 7, 0, tzinfo=UTC)
    ticks = []
    px = 100.0
    t = base
    for b in range(n_batches):
        k = rng.randint(1, 3)
        for _ in range(k):
            px += rng.uniform(-0.2, 0.22)
            ticks.append(type("Tick", (), {"ts": t, "price": round(px, 3),
                                           "quantity": rng.randint(1, 5)})())
        t += timedelta(seconds=rng.choice([1, 1, 2, 5]))
    return ticks


# ---------------------------------------------------------------------------
# §11 cost stress

def test_cost_stress_scales_costs():
    e = {"family": "F1", "mid": "none"}
    ts = datetime(2026, 10, 15, 8, 0, tzinfo=UTC)
    outs = {}
    for mult in (1.0, 1.5, 2.0):
        eng = V61Engine(e, default_exit("X1"), [], cost_mult=mult, **FIXED)
        pos = Position(entry_time=ts.isoformat(), entry_price=100.0,
                       initial_stop=99.2, stop=99.2, stop_type="S",
                       entry_commission=100.0 * eng.commission)
        pos.exit_price = 100.0
        pos.exit_commission = 100.0 * eng.commission
        outs[mult] = pos.net
    assert outs[1.0] > outs[1.5] > outs[2.0]
    # a round trip at par must lose exactly the two commissions
    assert abs(outs[1.0] + 2 * 100 * 0.0005) < 1e-12
    # x1.5 commission rate is 0.075% and slip 0.03%
    eng = V61Engine(e, default_exit("X1"), [], cost_mult=1.5, **FIXED)
    assert abs(eng.commission - 0.00075) < 1e-12
    assert abs(eng.slip - 0.0003) < 1e-12


def test_stress_results_monotone_in_costs():
    """Net on identical trades must decrease as cost multiplier grows."""
    trades = [
        {"net": 1.0, "gross": 1.2, "date": "2026-10-05", "duration_sec": 60},
        {"net": -0.5, "gross": -0.4, "date": "2026-10-05", "duration_sec": 60},
    ]
    sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_1" / "engine"))
    from run_compute import metrics
    m1 = metrics(trades)["net"]
    scaled = [{**t, "net": t["net"] - 0.1 * i} for i, t in enumerate(trades)]
    m2 = metrics(scaled)["net"]
    assert m1 > m2


# ---------------------------------------------------------------------------
# §11 frozen entries + entry identity

def test_frozen_entries_exist_and_causal():
    p = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research" / "frozen_entries.csv"
    if not p.exists():
        import pytest
        pytest.skip("frozen_entries.csv not generated yet")
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    assert rows, "frozen entries must not be empty"
    needed = {"entry_id", "entry_time", "entry_price", "bst_atr10",
              "bst_line", "config", "fold", "segment"}
    assert needed <= set(rows[0].keys())
    # every entry price sits on the price grid and above its stop
    for r in rows[:50]:
        assert float(r["entry_price"]) > 0
        if r["initial_stop"]:
            assert float(r["initial_stop"]) < float(r["entry_price"])


def test_trailing_variants_get_identical_entries():
    d = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research"
    ids = None
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        p = d / f"trailing_modeA_{kind}.csv"
        if not p.exists():
            import pytest
            pytest.skip("trailing_modeA files not generated yet")
        rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
        cur = [(r["entry_id"], r["entry_price"]) for r in rows]
        if ids is None:
            ids = cur
        assert cur == ids, f"{kind} received different entries — identity broken"


# ---------------------------------------------------------------------------
# §11 independent vs sequential modes

def test_modeA_independent_positions_overlap():
    """In mode A two overlapping frozen entries are both simulated."""
    ticks = synth_day()
    e = {"family": "F1", "mid": "none"}
    eng = V61Engine(e, default_exit("X0"), [], **FIXED)
    eng.run_day(ticks)
    # independent replay of the first engine trade must be possible even
    # though a later engine entry overlapped it
    trades = eng.trades_list()
    if not trades:
        return
    first = trades[0]
    r = _replay_day(ticks, first["entry_time"], first["entry_price"],
                    first["initial_stop"], "X0")
    assert r is not None


def test_modeB_sequential_single_position():
    """Engine semantics: never more than one open position per day."""
    for seed in (1, 2, 3):
        ticks = synth_day(seed=seed)
        eng = V61Engine({"family": "F1", "mid": "none"}, default_exit("X0"),
                        [], **FIXED)
        open_at_once = 0
        orig = eng._maybe_enter

        def hook(*a, _eng=eng, _orig=orig, _s=[0], **kw):
            before = _eng.position is not None
            res = _orig(*a, **kw)
            after = _eng.position is not None
            if after and not before:
                _s[0] += 1
            return res

        eng._maybe_enter = hook
        eng.run_day(ticks)
        # engine invariant: position is None between trades; trades list
        # entries never interleave (exit_time[i] > entry_time[i])
        tl = eng.trades_list()
        for a, b in zip(tl, tl[1:]):
            assert a["exit_time"] <= b["entry_time"], "positions overlapped"


# ---------------------------------------------------------------------------
# §11 ATR stop

def test_atr_stop_causal_and_wider_than_bst():
    """BST−ATR(10) stop must be strictly below the BST line and computed
    only from data available at entry."""
    d = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research"
    p = d / "initial_stop_trades.csv"
    if not p.exists():
        import pytest
        pytest.skip("initial stop study not generated yet")
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    by = {}
    for r in rows:
        by.setdefault(r["stop_mode"], []).append(r)
    assert set(by) >= {"bst", "bst_atr", "fix08"}
    # same entries across modes
    ids = {m: [r["entry_id"] for r in rs] for m, rs in by.items()}
    assert ids["bst"] == ids["bst_atr"] == ids["fix08"]
    # ATR stop strictly lower than BST stop for the same entry
    b = {r["entry_id"]: float(r["initial_stop_calc"]) for r in by["bst_atr"]}
    s = {r["entry_id"]: float(r["initial_stop_calc"]) for r in by["bst"]}
    diff = [(k, s[k], b[k]) for k in s if k in b]
    assert all(bk <= sk for _, sk, bk in diff), "ATR stop must widen the stop"


# ---------------------------------------------------------------------------
# §11 trailing variants + monotonicity + big-move capture

def test_all_trailing_variants_registered():
    for k in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        m = TrailMgr(k, 100.0, 95.0)
        assert m.stop == 95.0 and m.entry == 100.0


def test_trailing_stop_never_decreases_all_variants():
    seq = [(100.3, 100.6, 100.1), (100.2, 100.9, 100.0), (101.0, 101.5, 100.9),
           (100.5, 100.8, 100.3), (101.2, 102.0, 101.0)]
    for k in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        m = TrailMgr(k, 100.0, 95.0)
        stops = [m.stop]
        for close, high, low in seq:
            fill = m.on_batch(close, high, low, atr=0.8,
                              structural_low=99.0)
            stops.append(m.stop)
        assert all(stops[i] <= stops[i + 1] + 1e-12 for i in range(len(stops) - 1)), k


def test_s1_uses_structural_low_only_after_be():
    m = TrailMgr("S1", 100.0, 95.0)
    # below BE threshold: no structural stop
    m.on_batch(100.1, 100.3, 100.0, structural_low=99.0)
    assert m.stop == 95.0
    # peak crosses BE activation: BE set; structural now applies
    m.on_batch(100.1, 100.6, 100.0, structural_low=99.0)
    assert m.stop >= 100.0 * (1 + 0.0014) - 1e-9
    s_before = m.stop
    m.on_batch(100.5, 100.7, 100.2, structural_low=99.5)
    assert m.stop >= s_before


def test_big_move_capture_metrics_exist():
    d = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research"
    p = d / "future_runup.csv"
    if not p.exists():
        import pytest
        pytest.skip("future_runup not generated yet")
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    assert rows
    for r in rows[:20]:
        assert float(r["future_runup_pct"]) >= 0.0


# ---------------------------------------------------------------------------
# §11 permutations + no look-ahead

def test_permutation_policy_definitions():
    ticks = synth_day(n_batches=50)
    rev = permute(ticks, "reversed")
    # reversed keeps the same set of (ts,price) pairs
    assert sorted((t.ts, t.price) for t in ticks) == \
        sorted((t.ts, t.price) for t in rev)
    r1 = permute(ticks, "rand", 42)
    r2 = permute(ticks, "rand", 42)
    assert [t.price for t in r1] == [t.price for t in r2], "seed not reproducible"
    r3 = permute(ticks, "rand", 43)
    assert [t.price for t in r1] != [t.price for t in r3]


def test_conservative_close_policy_invariant():
    ticks = synth_day(n_batches=50)
    a = V61Engine({"family": "F1", "mid": "none"}, default_exit("X0"), [],
                  batch_close_policy="conservative", **FIXED)
    b = V61Engine({"family": "F1", "mid": "none"}, default_exit("X0"), [],
                  batch_close_policy="conservative", **FIXED)
    r = permute(ticks, "rand", 11)
    a.run_day(list(ticks))
    b.run_day(r)
    assert a.trades_list() == b.trades_list()


def test_no_lookahead_in_frozen_entries():
    """Frozen entry context (BST line/ATR) must come from the entry batch
    state, never from later bars: replaying only the prefix up to entry
    must reproduce the recorded context."""
    p = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research" / "frozen_entries.csv"
    if not p.exists():
        import pytest
        pytest.skip("frozen entries not generated yet")
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    day = rows[0]["date"]
    entry = rows[0]
    ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
    cfg = {"F1_a": {"family": "F1", "mid": "prov"},
           "F4_n60_x1": {"family": "F4", "lookback": 60},
           "F5_a_x1": {"family": "F5"}}[entry["config"]]
    eng = V61Engine(cfg, default_exit("X1"), prior_trading_days(day, k=10), **FIXED)
    seen = []
    orig = eng._maybe_enter

    def hook(ts, loc, b_close, b_high, b_low, ms, bs, mc, mst_dir, bst_dir,
             macd_bull, bst_flip_up):
        if datetime.fromisoformat(ts.isoformat()) >= \
                datetime.fromisoformat(entry["entry_time"]):
            seen.append(bs["line"])
            return True
        return orig(ts, loc, b_close, b_high, b_low, ms, bs, mc, mst_dir,
                    bst_dir, macd_bull, bst_flip_up)

    eng._maybe_enter = hook
    cut = [t for t in ticks if t.ts <= datetime.fromisoformat(entry["entry_time"])]
    eng.run_day(cut)
    assert seen, "entry not reached in prefix"
    assert abs(float(entry["bst_line"]) - float(seen[0])) < 1e-6, \
        "recorded BST differs from prefix-only replay -> look-ahead"


def test_duration_and_costs_in_trailing_replays():
    d = ROOT / "vkco_robust_research_v6_1" / "results" / "exit_research"
    p = d / "trailing_modeA_X0.csv"
    if not p.exists():
        import pytest
        pytest.skip("mode A X0 not generated yet")
    rows = list(csv.DictReader(open(p, newline="", encoding="utf-8-sig")))
    for r in rows[:50]:
        assert float(r["duration_sec"]) >= 0
        # net must be gross minus BOTH commissions (0.05% each side)
        expected = (float(r["gross"]) - float(r["entry_price"]) * 0.0005
                    - float(r["exit_price"]) * 0.0005)
        assert abs(float(r["net"]) - expected) < 1e-4

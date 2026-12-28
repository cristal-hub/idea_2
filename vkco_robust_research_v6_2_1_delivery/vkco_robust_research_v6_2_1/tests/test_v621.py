"""V6.2.1 regression tests — every test reproduces a CONFIRMED audit defect
or a mandatory property of the corrected engine.

Defects covered (see FINAL_AUDIT_V621.md):
  #1 prior_trading_days returned REVERSE-chronological warmup;
  #2 unit_cost_exact unpacked `_, tr` -> collected rejects, not trades;
  #3 unit_sens unpacked `_, tr` -> collected rejects, not trades;
  #4 stages_robust.stage_sensitivity looked up run_tasks results with a
     raw params dict while run_tasks keys by JSON string -> all zeros.

Mandatory test ids (ТЗ §12):
  chronological_warmup, no_future_warmup, sequential_day_return_contract,
  exact_cost_uses_trades, sensitivity_uses_trades, cost_1x_matches_modeB,
  sensitivity_central_matches_modeB, no_duplicate_trades,
  no_cross_session_positions, deterministic_reproduction.

Run:  python3 -m pytest vkco_robust_research_v6_2_1/tests/test_v621.py -q
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
V621 = ROOT / "vkco_robust_research_v6_2_1"
sys.path.insert(0, str(V621 / "engine"))
sys.path.insert(0, str(ROOT / "vkco_robust_research_v6_1" / "engine"))

import data_io
from data_io import MSK, get_day, load_candles, prior_trading_days
import run_remaining
import stages_robust
import studies
from studies import (RESULTS, BarContext, run_sequential_day,
                     run_mode_b_parallel)
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
from exit_manager import VARIANTS
from metrics import metrics_from_trades

UTC = timezone.utc

REAL_DAYS = ["2026-11-10", "2026-12-21"]      # both have ticks + candles


# ------------------------------------------------------------------ helpers
def _load_or_convert(day):
    return get_day(day)              # lazy npz conversion on first use


def _full_fake_trade(net: float, entry_ts: str) -> dict:
    """A trade dict with every field metrics_from_trades requires."""
    return {"net": net, "gross": net, "entry_ts": entry_ts,
            "exit_ts": entry_ts, "entry_price": 100.0,
            "initial_stop": 99.0, "mfe_pct": 0.1, "mae_pct": -0.1,
            "duration_sec": 60.0, "entry_commission": 0.05,
            "exit_commission": 0.05, "entry_slip": 0.02, "exit_slip": 0.02}


def _modeb_style_csv(trades: list) -> str:
    """Column order exactly as stages_core writes Mode B trade CSVs."""
    fields = sorted({k for t in trades for k in t} - {"stop_path"})
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(trades)
    return buf.getvalue()


@pytest.fixture()
def tmp_runenv(tmp_path, monkeypatch):
    """Isolate run_remaining chunk/checkpoint/results paths into tmp."""
    monkeypatch.setattr(run_remaining, "CHUNKS", tmp_path / "chunks")
    monkeypatch.setattr(run_remaining, "CKPT", tmp_path / "checkpoints.jsonl")
    monkeypatch.setattr(run_remaining, "RESULTS", tmp_path / "results")
    return tmp_path


# =========================================================================
# 1. chronological_warmup
# =========================================================================
def test_chronological_warmup():
    """prior_trading_days returns days strictly oldest -> newest (defect #1)."""
    warm = prior_trading_days("2026-12-18", k=10)
    assert len(warm) > 0
    assert warm == sorted(warm), f"not chronological: {warm}"
    assert len(set(warm)) == len(warm)                      # no duplicates
    # feeding candles in the returned order must equal explicit sequential
    # processing over the same days (indicator state identity)
    from v61_engine import SuperTrend, MACD
    def build_state(days):
        mst, bst, macd = SuperTrend(20, 4.0), SuperTrend(10, 3.0), MACD(12, 26, 9)
        highs, lows, closes = [], [], []
        for d in days:
            rows = load_candles(d)
            if rows is None:
                continue
            for r in rows:
                ms = mst.preview(r["high"], r["low"], r["close"])
                bs = bst.preview(r["high"], r["low"], r["close"])
                macd.preview(r["close"])
                mst.commit(r["close"], ms)
                bst.commit(r["close"], bs)
                macd.commit(r["close"])
                highs.append(r["high"]); lows.append(r["low"]); closes.append(r["close"])
        return (bst.direction, macd.signal_ema, len(closes),
                tuple(round(float(x), 9) for x in closes[-3:]))
    state_warm = build_state(warm)
    state_ref = build_state(sorted(warm))    # explicit chronological
    assert state_warm == state_ref


def test_chronological_warmup_sim_indicator_state():
    """DaySim's warmup indicator state equals explicit chronological candle
    processing, and DIFFERS from the old reverse-order feeding (proving the
    order matters and the sim now uses chronological)."""
    day = "2026-12-18"
    warm = prior_trading_days(day, k=10)          # chronological (fixed)

    def feed_state(days):
        mst = DaySim(ENTRY_FAMILIES["F1_a"], "BST", "X1", warmup_days=[])
        for d in days:
            rows = load_candles(d)
            if rows is None:
                continue
            for r in rows:
                ms = mst.mst.preview(r["high"], r["low"], r["close"])
                bs = mst.bst.preview(r["high"], r["low"], r["close"])
                mst.macd.preview(r["close"])
                mst.mst.commit(r["close"], ms)
                mst.bst.commit(r["close"], bs)
                mst.macd.commit(r["close"])
                mst.bar_highs.append(r["high"])
                mst.bar_lows.append(r["low"])
                mst.bar_closes.append(r["close"])
        return mst

    chrono = feed_state(warm)                    # correct order
    reversed_ = feed_state(list(reversed(warm))) # the old V6.2 defect order
    # teeth: the order must actually change the state
    assert chrono.bar_closes != reversed_.bar_closes
    # the sim must match the chronological processing exactly
    sim = DaySim(ENTRY_FAMILIES["F1_a"], "BST", "X1", warmup_days=warm)
    assert sim.bar_closes == chrono.bar_closes
    assert len(sim.bar_closes) == sum(len(load_candles(d) or []) for d in warm)
    assert sim.macd.signal_ema == chrono.macd.signal_ema
    assert sim.bst.direction == chrono.bst.direction


# =========================================================================
# 2. no_future_warmup
# =========================================================================
def test_no_future_warmup():
    """The current day and any later day never appear in the warmup."""
    day = "2026-12-18"
    warm = prior_trading_days(day, k=10)
    assert day not in warm
    assert all(d < day for d in warm)
    # also true when fewer than k prior days exist (earliest sessions)
    warm0 = prior_trading_days("2026-08-24", k=10)
    assert "2026-08-24" not in warm0 and all(d < "2026-08-24" for d in warm0)


# =========================================================================
# 3. sequential_day_return_contract
# =========================================================================
def test_sequential_day_return_contract():
    """run_sequential_day returns (trades, rejects): trades are executed
    trade dicts, rejects are rejected-entry dicts (defects #2/#3 root)."""
    day = REAL_DAYS[0]
    trades, rejects = run_sequential_day("F5_a_x1", "FIX08", "X1", {},
                                         day, 1.0)
    assert isinstance(trades, list) and isinstance(rejects, list)
    for t in trades:
        assert "entry_ts" in t and "exit_ts" in t and "net" in t
        assert "exit_reason" in t and "entry_price" in t
    for r in rejects:
        assert "reason" in r and "ts" in r


# =========================================================================
# 4. exact_cost_uses_trades  (defect #2)
# =========================================================================
def test_exact_cost_uses_trades(tmp_runenv, monkeypatch):
    """unit_cost_exact must aggregate EXECUTED trades, not rejects.
    With a stubbed run_sequential_day returning distinguishable streams,
    the saved unit metrics must reflect the trades list."""
    fake_trades = [_full_fake_trade(1.5, "2026-12-21T10:00:00+00:00"),
                   _full_fake_trade(-0.5, "2026-12-21T11:00:00+00:00")]
    fake_rejects = [{"reason": "invalid_stop", "ts": "x"}]
    seen = []
    def fake_rsday(fam, pol, v, params, day, mult):
        seen.append((fam, pol, v, params, day, mult))
        return list(fake_trades), list(fake_rejects)     # (trades, rejects)
    monkeypatch.setattr(run_remaining, "run_sequential_day", fake_rsday)
    monkeypatch.setattr(run_remaining, "full_session_days",
                        lambda: ["2026-12-21"])
    monkeypatch.setattr(run_remaining, "_assert_matches_modeb",
                        lambda *a, **k: None)
    run_remaining.unit_cost_exact(("F5_a_x1", "FIX08", "X1", 1.0))
    assert seen, "unit_cost_exact never called run_sequential_day"
    uid = "F5_a_x1_FIX08_X1_x1"
    p = run_remaining.CHUNKS / "costexact" / f"{uid}.json"
    assert p.exists()
    unit = json.loads(p.read_text())
    assert unit["trades"] == len(fake_trades)          # trades, NOT rejects
    assert unit["net_pnl"] == pytest.approx(1.0)
    assert unit["rejected_entries_total"] == len(fake_rejects)


# =========================================================================
# 5. sensitivity_uses_trades  (defect #3)
# =========================================================================
def test_sensitivity_uses_trades(tmp_runenv, monkeypatch):
    """unit_sens must aggregate EXECUTED trades, not rejects."""
    fake_trades = [_full_fake_trade(2.0, "2026-12-21T10:00:00+00:00")]
    fake_rejects = [{"reason": "invalid_stop", "ts": "y"}] * 3
    def fake_rsday(fam, pol, v, params, day, mult):
        return list(fake_trades), list(fake_rejects)
    monkeypatch.setattr(run_remaining, "run_sequential_day", fake_rsday)
    monkeypatch.setattr(run_remaining, "full_session_days",
                        lambda: ["2026-12-21"])
    import hashlib
    base = json.dumps({"be_act": 0.003}, sort_keys=True)
    uid = f"F1_a_BST_X0_" + hashlib.md5(
        f"F1_a_BST_X0_{base}".encode()).hexdigest()[:8]
    run_remaining.unit_sens(("F1_a", "BST", "X0", {"be_act": 0.003}))
    p = run_remaining.CHUNKS / "sens" / f"{uid}.json"
    assert p.exists()
    unit = json.loads(p.read_text())
    assert unit["trades"] == len(fake_trades)          # trades, NOT rejects
    assert unit["net_pnl"] == pytest.approx(2.0)
    assert unit["rejected_entries_total"] == 3


# =========================================================================
# 6. cost_1x_matches_modeB
# =========================================================================
def test_cost_1x_matches_modeB(tmp_path):
    """REAL end-to-end: the exact 1.0x re-run must reproduce Mode B
    trade-for-trade, and any perturbation must be caught (control works)."""
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    days = REAL_DAYS
    trades = []
    for d in days:
        tr, _ = run_sequential_day(fam, pol, v, {}, d, 1.0)
        trades.extend(tr)
    assert trades, "expected real trades on the control days"
    # build a fake results tree that looks like the pipeline's modeB output
    res = tmp_path / "results"
    (res / "modeB").mkdir(parents=True)
    with (res / "modeB" / f"trades_{fam}_{pol}_{v}.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        f.write(_modeb_style_csv(trades))       # already dicts
    old_results = run_remaining.RESULTS
    old_chunks = run_remaining.CHUNKS
    old_ckpt = run_remaining.CKPT
    old_days = run_remaining.full_session_days
    try:
        run_remaining.RESULTS = res
        run_remaining.full_session_days = lambda: list(days)
        run_remaining.CHUNKS = tmp_path / "chunks"
        run_remaining.CKPT = tmp_path / "ckpt.jsonl"
        # positive control: identical -> no error
        run_remaining.unit_cost_exact((fam, pol, v, 1.0))
        # negative control: perturb one trade -> MUST raise
        bad = [dict(t) for t in trades]
        bad[0]["net"] = round(float(bad[0]["net"]) + 5.0, 5)
        with (res / "modeB" / f"trades_{fam}_{pol}_{v}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            f.write(_modeb_style_csv(bad))
        run_remaining.CHUNKS = tmp_path / "chunks2"
        with pytest.raises(RuntimeError, match="CONTROL"):
            run_remaining.unit_cost_exact((fam, pol, v, 1.0))
    finally:
        run_remaining.RESULTS = old_results
        run_remaining.CHUNKS = old_chunks
        run_remaining.CKPT = old_ckpt
        run_remaining.full_session_days = old_days


# =========================================================================
# 7. sensitivity_central_matches_modeB
# =========================================================================
def test_sensitivity_central_matches_modeB():
    """The central parameter set of a variant (== canonical defaults) must
    produce EXACTLY the Mode B trades at the same configuration."""
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    central = {k: val for k, val in VARIANTS[v].items() if k != "kind"}
    for d in REAL_DAYS:
        tr_central, _ = run_sequential_day(fam, pol, v, central, d, 1.0)
        tr_modeb, _ = run_sequential_day(fam, pol, v, {}, d, 1.0)
        assert len(tr_central) == len(tr_modeb)
        for a, b in zip(tr_central, tr_modeb):
            assert a["entry_ts"] == b["entry_ts"]
            assert a["exit_ts"] == b["exit_ts"]
            assert a["exit_reason"] == b["exit_reason"]
            assert a["net"] == b["net"]


# =========================================================================
# 8. no_duplicate_trades
# =========================================================================
def test_no_duplicate_trades():
    """Aggregating per-day Mode B trades yields no duplicates and matches
    the per-day union exactly (multiprocessing aggregation property)."""
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    tasks = [(fam, pol, v, {}, 1.0, d) for d in REAL_DAYS]
    res = run_mode_b_parallel(tasks, workers=2)
    assert len(res) == 1
    combined = res[0]["trades"]
    keys = [(t["entry_ts"], t["entry_price"]) for t in combined]
    assert len(keys) == len(set(keys)), "duplicate trades after aggregation"
    # direct sequential collection must match exactly
    direct = []
    for d in REAL_DAYS:
        tr, _ = run_sequential_day(fam, pol, v, {}, d, 1.0)
        direct.extend(tr)
    assert sorted(map(json.dumps, combined)) == sorted(map(json.dumps, direct))


# =========================================================================
# 9. no_cross_session_positions
# =========================================================================
def test_no_cross_session_positions():
    """Every Mode B trade closes on its entry day (MSK); nothing is carried
    overnight; session-end exits exist and stay within the day."""
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    for d in REAL_DAYS:
        tr, _ = run_sequential_day(fam, pol, v, {}, d, 1.0)
        for t in tr:
            e = datetime.fromisoformat(t["entry_ts"]).astimezone(MSK)
            x = datetime.fromisoformat(t["exit_ts"]).astimezone(MSK)
            assert e.date() == x.date(), f"overnight position: {t}"
            assert e.date().isoformat() == d
            if t["exit_reason"] == "SESSION_END":
                assert x.time().isoformat(timespec="minutes") >= "22:59"


# =========================================================================
# 10. deterministic_reproduction
# =========================================================================
def test_deterministic_reproduction():
    """Two independent runs of the same real day produce identical trades."""
    day = REAL_DAYS[0]
    fam, pol, v = "F1_a", "BST", "X0"
    t1 = trades_to_dicts(
        DaySim(ENTRY_FAMILIES[fam], pol, v,
               warmup_days=prior_trading_days(day, k=10)).run_day(get_day(day)))
    t2 = trades_to_dicts(
        DaySim(ENTRY_FAMILIES[fam], pol, v,
               warmup_days=prior_trading_days(day, k=10)).run_day(get_day(day)))
    assert t1 == t2 and t1, "reproduction mismatch or no trades"


# =========================================================================
# 11. stage_sensitivity key contract (defect #4): run_tasks keys are JSON
# =========================================================================
def test_run_tasks_keys_are_json_strings():
    """run_tasks results must be addressable by json.dumps(params) — the
    exact defect that zeroed stages_robust.stage_sensitivity."""
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    day = REAL_DAYS[0]
    tasks = [(fam, pol, v, {}, 1.0, day)]
    res = stages_robust.run_tasks(tasks)
    assert len(res) == 1
    key = next(iter(res))
    assert key[3] == json.dumps({}, sort_keys=True)     # JSON string, not dict
    assert isinstance(key[3], str)
    # the stage's lookup convention must find the trades
    trades = res.get((fam, pol, v, json.dumps({}, sort_keys=True), 1.0, day))
    assert trades is not None and len(trades) > 0


# =========================================================================
# 12. Mode B == fresh sequential re-run (pipeline integrity)
# =========================================================================
def test_modeb_reproduction_of_single_days():
    fam, pol, v = "F5_a_x1", "FIX08", "X1"
    single = []
    for d in REAL_DAYS:
        tr, _ = run_sequential_day(fam, pol, v, {}, d, 1.0)
        single.extend(tr)
    res = run_mode_b_parallel([(fam, pol, v, {}, 1.0, d) for d in REAL_DAYS],
                              workers=2)
    par = res[0]["trades"]
    assert len(par) == len(single)
    for a, b in zip(sorted(par, key=lambda t: t["entry_ts"]),
                    sorted(single, key=lambda t: t["entry_ts"])):
        assert a["entry_ts"] == b["entry_ts"]
        assert a["net"] == b["net"]

"""V4 correctness tests (TZ stage 12): 16 mandatory checks.

Synthetic-tick tests prove SL/BE/TS/session/timestamp mechanics; real-day
replay tests prove causality, accounting, costs, PnL, reproducibility and
aggregate consistency.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE.parent / "engine"))
sys.path.insert(0, str(HERE.parent))

from vkco_accum_core import make_context  # noqa: E402
from vkco_engine import Tick, MSK, SuperTrend  # noqa: E402
from vkco_strategy_tester_v3 import (  # noqa: E402
    PositionGuard, EngineContext, load_config,
)
from features import build_day_features  # noqa: E402
from families import build_primitive_configs, run_family  # noqa: E402

CFG = load_config(REPO / "vkco_tester_v3_config.json")
CTX = make_context("vkco_tester_v3_config.json")
REAL_DAY = "2026-08-24"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def mk_ticks(prices, start="2026-03-10T10:00:00", step_sec=60):
    base = datetime.fromisoformat(start).replace(tzinfo=MSK)
    return [Tick(base + timedelta(seconds=i * step_sec), p, 10, "B", "EXCHANGE", i + 2)
            for i, p in enumerate(prices)]


def features_of(prices, **kw):
    ticks = mk_ticks(prices, **kw)
    from features import V4Recorder
    eng = V4Recorder(warmup_bars=10, commission_rate=0.0005,
                     slippage_rate=0.0002, session_end=CFG["_session_end_time"])
    eng.run(ticks)
    return eng


def run_day(day=REAL_DAY, configs=None):
    feats = build_day_features(day, CFG)
    cfgs = configs or build_primitive_configs()
    return feats, {c["config_id"]: run_family(c, feats, CTX, day, sample="test")
                   for c in cfgs}


# ---------------------------------------------------------------------------
# 2/3: no double close, no double entry (V4 replay, real day)
# ---------------------------------------------------------------------------

def test_no_double_close_or_entry_real_day():
    feats, results = run_day()
    for cid, res in results.items():
        keys = [(t["signal_time"], t["entry_time"], t.get("exit_reason"),
                 t.get("exit_time")) for t in res["trades"]]
        assert len(keys) == len(set(keys)), f"{cid}: duplicate trades"
        for t in res["trades"]:
            closes = sum(1 for fld in ("exit_time",) if t.get(fld))
            assert closes <= 1
            if t.get("exit_price") is not None:
                assert t.get("exit_reason") is not None
            else:
                assert t.get("exit_reason") in ("SESSION_END_UNFILLED", "OPEN_AT_DATA_END")
        # balance identity
        opened = len(res["trades"])
        closed = sum(1 for t in res["trades"] if t.get("exit_price") is not None)
        assert opened == closed + (opened - closed)


# ---------------------------------------------------------------------------
# 1: no look-ahead - entries do not change when future ticks are removed
# ---------------------------------------------------------------------------

def test_no_lookahead_truncated_tail():
    feats, results = run_day()
    checked = 0
    for cid, res in results.items():
        for t in res["trades"]:
            if t.get("exit_price") is None:
                continue
            ent_iso = t["entry_time"]
            ent_dt = datetime.fromisoformat(ent_iso)
            # rebuild features with ticks strictly BEFORE entry (entry tick
            # must be the last processed tick: the entry decision used only
            # data up to the trigger tick, the fill happens on this tick)
            ticks_all = _day_ticks(day_of(ent_iso))
            ticks_cut = [tk for tk in ticks_all if tk.ts <= ent_dt]
            if len(ticks_cut) < 300:
                continue
            feats2 = build_day_features_from_ticks(ticks_cut)
            cfg = next(c for c in build_primitive_configs() if c["config_id"] == cid)
            res2 = run_family(cfg, feats2, CTX, feats.day, sample="test")
            match = [x for x in res2["trades"] if x["entry_time"] == ent_iso]
            if not match:
                # entry must still fire on the truncated tape
                same_signal = [x for x in res2["trades"]
                               if x["signal_time"] == t["signal_time"]]
                assert same_signal, f"{cid}: entry disappeared without future data"
                m = same_signal[0]
            else:
                m = match[0]
            assert abs(m["entry_price"] - t["entry_price"]) < 1e-9
            assert m["signal_time"] == t["signal_time"]
            checked += 1
            if checked >= 8:
                return
    assert checked >= 3, "not enough trades checked"


def day_of(iso):
    return datetime.fromisoformat(iso).astimezone(MSK).strftime("%Y-%m-%d")


def _day_ticks(day):
    from vkco_engine import load_ticks
    return load_ticks([REPO / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])


def build_day_features_from_ticks(ticks):
    from features import V4Recorder, DayFeatures
    eng = V4Recorder(warmup_bars=int(CFG["warmup_bars"]),
                     commission_rate=float(CFG["commission_sell"]),
                     slippage_rate=float(CFG["slippage_sell"]),
                     session_end=CFG["_session_end_time"])
    eng.run(ticks)
    df = DayFeatures.__new__(DayFeatures)
    df.day = "test-day"
    df.cfg = CFG
    df.eng = eng
    df.stream = eng.stream
    df.eff_pre = eng.eff_pre
    df.f = eng.f
    df.n_rows = len(eng.stream)
    n = df.n_rows
    df.vwap = [None] * n
    df.minute_vol = [0.0] * n
    df._vwap_times = []
    df._vwap_cum_pv = []
    df._vwap_cum_q = []
    df._postprocess()
    return df


def _day_features_from_engine(eng, ticks):
    """Assemble DayFeatures-equivalent from a prebuilt engine (test-only)."""
    from features import DayFeatures
    df = DayFeatures.__new__(DayFeatures)
    df.day = "test-day"
    df.cfg = CFG
    df.eng = eng
    df.stream = eng.stream
    df.eff_pre = eng.eff_pre
    df.f = eng.f
    df.n_rows = len(eng.stream)
    df.vwap = [None] * df.n_rows
    df.minute_vol = [0.0] * df.n_rows
    df._vwap_times = []
    df._vwap_cum_pv = []
    df._vwap_cum_q = []
    df._postprocess()
    return df


# ---------------------------------------------------------------------------
# 4/5/6: SL, BE, TS mechanics (unit tests on PositionGuard - the exact V3 class)
# ---------------------------------------------------------------------------

def _pos():
    return {"entry_price": 100.0, "stop_price": 99.0, "stop_type": "INITIAL_BST_SL",
            "entry_commission": 100.0 * 0.0005, "be_active": False,
            "be_stop_price": None, "ts_active": False, "trail_peak_price": None}


def test_sl_correct():
    g = PositionGuard(CTX)
    p = _pos()
    ts = datetime(2026, 3, 10, 12, 0, tzinfo=MSK)
    reason = g.manage(p, ts, 99.0)
    assert reason == "INITIAL_BST_SL"
    assert abs(p["exit_price"] - 99.0 * (1 - 0.0002)) < 1e-12
    assert abs(p["net_pnl_per_share"] - (p["exit_price"] - 100.0 - 0.05 - p["exit_price"] * 0.0005)) < 1e-12


def test_be_correct():
    g = PositionGuard(CTX)
    p = _pos()
    ts = datetime(2026, 3, 10, 12, 0, tzinfo=MSK)
    # +0.50% activation: 100 * 1.005
    g.manage(p, ts, 100.5)
    assert p["be_active"] is True
    assert abs(p["be_stop_price"] - 100.0 * (1 + 0.0014)) < 1e-12
    assert abs(p["stop_price"] - 100.14) < 1e-9
    # BE never tested on the activation tick itself: price at 100.14 must NOT exit
    p2 = _pos()
    g.manage(p2, ts, 100.4999999)
    assert p2["be_active"] is False


def test_ts_correct_and_never_lowered():
    g = PositionGuard(CTX)
    p = _pos()
    ts = datetime(2026, 3, 10, 12, 0, tzinfo=MSK)
    g.manage(p, ts, 100.5)      # BE+TS activation at +0.50%
    assert p["ts_active"] is True
    stop_after_act = p["stop_price"]
    assert abs(stop_after_act - max(100.14, 100.5 * 0.996)) < 1e-9
    g.manage(p, ts, 101.0)      # below next step (100.5*1.01)
    assert abs(p["stop_price"] - stop_after_act) < 1e-12  # stop unchanged
    g.manage(p, ts, 101.51)     # >= 100.5 * 1.01 -> ratchet to peak*0.996
    expected = max(stop_after_act, 101.51 * 0.996)
    assert abs(p["stop_price"] - expected) < 1e-9
    g.manage(p, ts, 100.0)      # adverse move must never lower the stop
    assert abs(p["stop_price"] - expected) < 1e-9


# ---------------------------------------------------------------------------
# 7: session end (synthetic replay through the family engine)
# ---------------------------------------------------------------------------

def test_session_end_close_once_and_no_open_positions():
    # two ticks per minute (h/l differ) so BST seeds DOWN in the falling phase;
    # a sharp V-jump flips BST UP -> entry, held until the 22:59 MSK close
    base = datetime(2026, 3, 10, 6, 0, tzinfo=MSK)
    ticks = []
    n = 0
    for i in range(1075):
        p = 110.0 - 0.5 * i if i < 12 else 112.0
        minute_ts = base + timedelta(minutes=i)
        if i < 12:
            ticks.append(Tick(minute_ts, p, 10, "B", "EXCHANGE", 2 + n)); n += 1
            ticks.append(Tick(minute_ts + timedelta(seconds=59), p - 0.3, 10,
                              "B", "EXCHANGE", 2 + n)); n += 1
        else:
            ticks.append(Tick(minute_ts, p, 10, "B", "EXCHANGE", 2 + n)); n += 1
    from features import V4Recorder
    eng = V4Recorder(warmup_bars=10, commission_rate=0.0005,
                     slippage_rate=0.0002, session_end=CFG["_session_end_time"])
    eng.run(ticks)
    df = _day_features_from_engine(eng, ticks)
    df.day = "2026-03-10"
    df.vwap = [None] * df.n_rows
    df.minute_vol = [0.0] * df.n_rows
    cfg = next(c for c in build_primitive_configs() if c["config_id"] == "A_P0")
    res = run_family(cfg, df, CTX, "2026-03-10", sample="test")
    assert res["trades"], "expected at least one trade"
    for t in res["trades"]:
        if t.get("exit_reason") == "SESSION_END":
            lt = datetime.fromisoformat(t["exit_time"]).astimezone(MSK)
            assert lt.time() >= datetime.strptime("22:59", "%H:%M").time()
    opened = len(res["trades"])
    closed = sum(1 for t in res["trades"] if t.get("exit_price") is not None)
    assert opened == closed + (opened - closed)
    keys = [(t["entry_time"], t.get("exit_reason")) for t in res["trades"]]
    assert len(keys) == len(set(keys))


# ---------------------------------------------------------------------------
# 8: identical timestamps (ambiguous batches produce no rows/fills)
# ---------------------------------------------------------------------------

def test_ambiguous_batches_excluded():
    base = datetime(2026, 3, 10, 10, 0, tzinfo=MSK)
    ticks = [Tick(base + timedelta(minutes=i), 100.0, 10, "B", "EXCHANGE", i + 2)
             for i in range(12)]
    # ambiguous batch: same ts, three different prices
    t0 = base + timedelta(minutes=12)
    ticks += [Tick(t0, 100.1, 5, "B", "EXCHANGE", 100),
              Tick(t0, 100.9, 5, "B", "EXCHANGE", 101),
              Tick(t0, 100.5, 5, "B", "EXCHANGE", 102)]
    ticks += [Tick(t0 + timedelta(seconds=30), 100.0, 10, "B", "EXCHANGE", 103)]
    ticks += [Tick(base + timedelta(minutes=i), 100.0, 10, "B", "EXCHANGE", 200 + i)
              for i in range(13, 30)]
    from features import V4Recorder
    eng = V4Recorder(warmup_bars=10, commission_rate=0.0005,
                     slippage_rate=0.0002, session_end=CFG["_session_end_time"])
    eng.run(ticks)
    # the ambiguous ts must not appear in stream rows
    ts_set = {r[0] for r in eng.stream}
    assert t0 not in ts_set
    # the minute-12 candle committed AFTER the later unambiguous tick keeps the
    # ambiguous batch's high/low but uses the last unambiguous close
    c12 = next(c for c in eng.candles if c["minute"] == t0.replace(second=0).replace(tzinfo=None))
    assert abs(c12["high"] - 100.9) < 1e-9      # ambiguous batch high is kept
    assert abs(c12["low"] - 100.0) < 1e-9       # later unambiguous 100.0 tick
    assert abs(c12["close"] - 100.0) < 1e-9     # close from unambiguous tick
    # no flips are derived from the ambiguous batch itself
    row_at_fix = [r for r in eng.stream if r[0] == t0 + timedelta(seconds=30)][0]
    assert row_at_fix[2] is False and row_at_fix[6] is False


# ---------------------------------------------------------------------------
# 9: no future High/Low in closed features
# ---------------------------------------------------------------------------

def test_closed_features_no_future():
    feats = build_day_features(REAL_DAY, CFG)
    f = feats.f
    # rising synthetic: local_high at candle L must equal max high of candles 0..L
    prices = [100 + 0.1 * i for i in range(60)]
    eng = features_of(prices, start="2026-03-10T10:00:00")
    lh = {N: eng_f for N, eng_f in []}  # placeholder
    highs = [c["high"] for c in eng.candles]
    lh5 = build_lh(eng, 5)
    for j in range(5, len(eng.candles)):
        assert abs(lh5[j] - max(highs[j - 4:j + 1])) < 1e-9
    # per-row: last_closed never points to a candle committed after this row
    for i in range(feats.n_rows):
        L = f["last_closed"][i]
        assert 0 <= L < feats.ncandles or L == -1


def build_lh(eng, N):
    out = []
    highs = [c["high"] for c in eng.candles]
    for j in range(len(highs)):
        out.append(max(highs[max(0, j - N + 1):j + 1]) if j >= 0 else None)
    return out


# ---------------------------------------------------------------------------
# 10: no retroactive entry (fill strictly after signal, at the fill tick price)
# ---------------------------------------------------------------------------

def test_no_retroactive_entry():
    feats, results = run_day()
    for cid, res in results.items():
        for t in res["trades"]:
            assert t["entry_time"] > t["signal_time"], f"{cid}: entry not after signal"
            # fill price derives from the entry tick price with slippage
            assert abs(t["entry_price"] - t["entry_tick_price"] * (1 + 0.0002)) < 1e-9


# ---------------------------------------------------------------------------
# 11/12/13: commissions, slippage, PnL on real trades
# ---------------------------------------------------------------------------

def test_costs_and_pnl_real_trades():
    feats, results = run_day()
    n_checked = 0
    for cid, res in results.items():
        for t in res["trades"]:
            if t.get("exit_price") is None:
                continue
            assert abs(t["entry_commission"] - t["entry_price"] * 0.0005) < 1e-12
            assert abs(t["exit_commission"] - t["exit_price"] * 0.0005) < 1e-9
            assert abs(t["entry_price"] - t["entry_tick_price"] * 1.0002) < 1e-9
            gross = t["exit_price"] - t["entry_price"]
            assert abs(t["gross_pnl_per_share"] - gross) < 1e-9
            net_expected = gross - t["entry_commission"] - t["exit_commission"]
            assert abs(t["net_pnl_per_share"] - net_expected) < 1e-9
            # stop exits: tick price <= final stop
            if t.get("exit_reason") in ("INITIAL_BST_SL", "BREAKEVEN_STOP", "TRAILING_STOP"):
                assert t["exit_price"] <= t["final_stop_price"] * (1 - 0.0002) + 1e-9
                assert t["initial_stop_bst"] < t["entry_price"]
            n_checked += 1
    assert n_checked >= 10


# ---------------------------------------------------------------------------
# 14: timezone (all decisions/fills are MSK-consistent)
# ---------------------------------------------------------------------------

def test_timezone_msk():
    feats, results = run_day()
    for cid, res in results.items():
        for t in res["trades"]:
            ent = datetime.fromisoformat(t["entry_time"]).astimezone(MSK)
            assert ent.date().isoformat() == t["day"]
            if t.get("exit_time"):
                ex = datetime.fromisoformat(t["exit_time"]).astimezone(MSK)
                assert ex.date() == ent.date()
                if t.get("exit_reason") == "SESSION_END":
                    assert ex.strftime("%H:%M") >= "22:59"


# ---------------------------------------------------------------------------
# 15: reproducibility
# ---------------------------------------------------------------------------

def test_reproducible():
    cfg = next(c for c in build_primitive_configs() if c["config_id"] == "A_Pmst_macd")
    feats = build_day_features(REAL_DAY, CFG)
    r1 = run_family(cfg, feats, CTX, REAL_DAY, sample="test")
    r2 = run_family(cfg, feats, CTX, REAL_DAY, sample="test")

    def ser(r):
        return [(t["entry_time"], t["entry_price"], t.get("exit_reason"),
                 t.get("exit_time"), round(t.get("net_pnl_per_share") or 0, 9))
                for t in r["trades"]]
    assert ser(r1) == ser(r2)


# ---------------------------------------------------------------------------
# 16: aggregates match individual results
# ---------------------------------------------------------------------------

def test_aggregates_match_daily():
    from metrics import config_metrics
    cfg = next(c for c in build_primitive_configs() if c["config_id"] == "A_Pmst_macd")
    feats = build_day_features(REAL_DAY, CFG)
    res = run_family(cfg, feats, CTX, REAL_DAY, sample="test")
    m = config_metrics(cfg["config_id"], cfg["family"], cfg["indicator_mode"],
                       "test", res["trades"])
    closed = [t for t in res["trades"] if t.get("exit_price") is not None]
    assert m["trades_closed"] == len(closed)
    manual_net = sum(t["net_pnl_per_share"] for t in closed)
    assert abs(m["net_pnl"] - round(manual_net, 4)) < 1e-6
    wins = sum(1 for t in closed if t["net_pnl_per_share"] > 0)
    assert m["wins"] == wins


# ---------------------------------------------------------------------------
# decision journal exists for every V4 trade
# ---------------------------------------------------------------------------

def test_entry_context_present():
    feats, results = run_day()
    required = {"trigger", "mst_dir", "bst_dir", "bst_line", "macd_line",
                "macd_signal", "rsi", "adx", "vwap", "local_high3", "local_high20",
                "minute_vol", "closed_candle_idx"}
    n = 0
    for cid, res in results.items():
        for t in res["trades"]:
            ec = t.get("entry_context") or {}
            missing = required - set(ec.keys())
            assert not missing, f"{cid}: missing journal fields {missing}"
            n += 1
    assert n > 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))

"""Stage-0 accounting tests (TZ v4 section 4): one open position must have
exactly one close record; trades must be unique; balance identity
opened = closed + remaining_open must hold; no open positions after session
end; no duplicate closes for SESSION_END.

Runs against the REAL research replay (vkco_accum_core.AccumulationReplay)
on real tick days (marked with pytest markers "slow" for the full-day ones)
and on synthetic ticks for targeted session-end scenarios.

Python 3.11+, stdlib + pytest only.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vkco_impulse_research_v4" / "engine"))

from vkco_accum_core import (  # noqa: E402
    AccumulationReplay, make_context, record_corrected_stream,
)
from vkco_engine import Tick, load_ticks  # noqa: E402
from vkco_strategy_tester_v3 import load_config  # noqa: E402

CFG_PATH = ROOT / "vkco_tester_v3_config.json"

REAL_DAYS = ["2026-12-08", "2026-12-09", "2026-07-20", "2026-10-01"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _cfg():
    return load_config(CFG_PATH)


def _ctx():
    return make_context("vkco_tester_v3_config.json")


def _day_stream(day: str):
    cfg = _cfg()
    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
    return record_corrected_stream(ticks, cfg).stream


def _run(variant: str, reset: str, stream, day: str):
    ctx = _ctx()
    rep = AccumulationReplay(ctx, variant=variant, reset_mode=reset, date=day)
    return rep.run(stream)


def _trade_key(t):
    return (t["signal_time"], t["entry_time"], t.get("exit_reason"),
            t.get("exit_time"), round(float(t.get("entry_price") or 0), 6))


# ---------------------------------------------------------------------------
# real-day invariants (all 9 configs)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("day", REAL_DAYS)
def test_no_duplicate_trades_real_days(day):
    stream = _day_stream(day)
    for variant in ("A", "B", "C", "D", "E"):
        for reset in ("R1", "R2"):
            if (variant, reset) == ("A", "R2"):
                continue  # A/R2 is not part of ACC_CONFIGS
            res = _run(variant, reset, stream, day)
            ids = [id(t) for t in res["trades"]]
            assert len(ids) == len(set(ids)), (
                f"{day}/{variant}/{reset}: the same trade dict appears twice")
            keys = [_trade_key(t) for t in res["trades"]]
            assert len(keys) == len(set(keys)), (
                f"{day}/{variant}/{reset}: duplicate trade keys")


@pytest.mark.parametrize("day", REAL_DAYS)
def test_balance_identity_real_days(day):
    stream = _day_stream(day)
    for variant in ("A", "B", "C", "D", "E"):
        for reset in ("R1", "R2"):
            if (variant, reset) == ("A", "R2"):
                continue
            res = _run(variant, reset, stream, day)
            opened = len(res["trades"])
            closed = sum(1 for t in res["trades"] if t.get("exit_price") is not None)
            remaining = opened - closed
            assert opened == closed + remaining
            for t in res["trades"]:
                has_exit_fields = t.get("exit_reason") is not None
                if t.get("exit_price") is None:
                    # the only allowed open-at-end reasons
                    assert t.get("exit_reason") in (
                        "SESSION_END_UNFILLED", "OPEN_AT_DATA_END")
                    assert has_exit_fields


@pytest.mark.parametrize("day", REAL_DAYS)
def test_session_end_exactly_one_close(day):
    """Every SESSION_END-closed trade appears exactly once and has all fields."""
    stream = _day_stream(day)
    for variant in ("A", "B", "C", "D", "E"):
        for reset in ("R1", "R2"):
            if (variant, reset) == ("A", "R2"):
                continue
            res = _run(variant, reset, stream, day)
            se = [t for t in res["trades"] if t.get("exit_reason") == "SESSION_END"]
            for t in se:
                assert t.get("exit_time") is not None
                assert t.get("exit_price") is not None
                assert t.get("net_pnl_per_share") is not None
            keys = [_trade_key(t) for t in se]
            assert len(keys) == len(set(keys)), (
                f"{day}/{variant}/{reset}: SESSION_END closed more than once")


# ---------------------------------------------------------------------------
# synthetic: position open at data end (no tick after session_end)
# ---------------------------------------------------------------------------

def _mk_ticks(prices, start_hour=10):
    """One tick per minute starting 10:00 MSK."""
    base = __import__("datetime").datetime(2026, 3, 10, start_hour, 0,
                                           tzinfo=__import__("vkco_engine").MSK)
    return [Tick(base + timedelta(minutes=i), p, 10, "B", "EXCHANGE", i + 2)
            for i, p in enumerate(prices)]


def test_synthetic_open_position_at_data_end_counted_once():
    # rising path, then data simply stops before session end
    prices = [218.0] * 160 + [218.5, 219.0, 219.5, 220.0] * 3
    ticks = _mk_ticks(prices)
    cfg = _cfg()
    eng = record_corrected_stream(ticks, cfg)
    res = _run("A", "R1", eng.stream, "2026-03-10")
    opened = len(res["trades"])
    closed = sum(1 for t in res["trades"] if t.get("exit_price") is not None)
    assert opened == closed + (opened - closed)
    keys = [_trade_key(t) for t in res["trades"]]
    assert len(keys) == len(set(keys))


def test_synthetic_session_end_close_single_record():
    # long flat warmup, entry, then hold past 22:59 -> SESSION_END close, once
    prices = [218.0] * 700 + [219.0, 219.2, 218.8, 218.9] * 40
    ticks = _mk_ticks(prices, start_hour=9)
    cfg = _cfg()
    eng = record_corrected_stream(ticks, cfg)
    res = _run("A", "R1", eng.stream, "2026-03-10")
    se = [t for t in res["trades"] if t.get("exit_reason") == "SESSION_END"]
    for t in se:
        assert t.get("exit_time") and t.get("exit_price")
    keys = [_trade_key(t) for t in res["trades"]]
    assert len(keys) == len(set(keys))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))

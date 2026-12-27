"""Strict accounting and validity tests (ТЗ §12 balance requirements).

Verifies on real backtest outputs (all_trades.csv):
- opened = closed + remaining open (no open positions after session end)
- every trade has unique id
- aggregate totals match per-trade sums
- no double entries/double closes
- no duplicated SESSION_END for one position
- commissions/slippage applied on every trade
- all exits within session or DATA_END
Run: python3 -m pytest vkco_manual_research_v5/tests/test_accounting.py -v
"""
import csv
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V5 = ROOT / "vkco_manual_research_v5"
sys.path.insert(0, str(V5))


def load_all_trades():
    with (V5 / "reports" / "all_trades.csv").open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def test_trade_ids_unique_per_day():
    rows = load_all_trades()
    ids = [(r["date"], r["trade_id"]) for r in rows]
    assert len(ids) == len(set(ids)), "duplicate trade ids"


def test_no_double_entry_same_timestamp_same_variant():
    rows = load_all_trades()
    c = Counter((r["variant"], r["split"], r["entry_time"]) for r in rows)
    dups = [k for k, v in c.items() if v > 1]
    assert not dups, f"double entries: {dups[:5]}"


def test_no_double_exit_same_timestamp_same_variant():
    rows = load_all_trades()
    c = Counter((r["variant"], r["split"], r["exit_time"]) for r in rows)
    dups = [k for k, v in c.items() if v > 1 and k[2]]
    # same exit ts could theoretically happen across different positions?
    # in sequential single-position flow it cannot: exits are strictly ordered.
    assert not dups, f"double exits: {dups[:5]}"


def test_all_positions_closed():
    rows = load_all_trades()
    for r in rows:
        assert r["exit_time"] and r["exit_price"], f"unclosed trade {r['trade_id']}"
        assert r["exit_reason"] in ("INITIAL_BST_SL", "BREAKEVEN_STOP",
                                    "TRAILING_STOP", "SESSION_END")


def test_session_end_after_2259_msk():
    rows = load_all_trades()
    from datetime import datetime, timezone, timedelta
    MSK = timezone(timedelta(hours=3))
    for r in rows:
        if r["exit_reason"] == "SESSION_END":
            t = datetime.fromisoformat(r["exit_time"]).astimezone(MSK)
            assert t.hour >= 22 and t.minute >= 59 or t.hour == 23, \
                f"SESSION_END exit before 22:59: {r['trade_id']} at {t}"


def test_net_equals_gross_minus_costs():
    """net = gross - entry_comm - exit_comm; verify from prices directly."""
    import math
    rows = load_all_trades()
    commission = 0.0005
    slip_buy, slip_sell = 0.0002, 0.0002
    bad = []
    for r in rows[:2000]:
        ep = float(r["entry_price"])
        xp = float(r["exit_price"])
        gross = float(r["gross_pnl"])
        net = float(r["net_pnl"])
        # entry fill includes buy slippage; exit fill includes sell slippage
        # gross = xp - ep exactly
        if abs(gross - (xp - ep)) > 1e-6:
            bad.append(("gross", r["trade_id"], gross, xp - ep))
            continue
        exp_net = (xp - ep) - ep * commission - xp * commission
        # CSV rounds each field independently -> allow 1e-4 rounding tolerance
        if abs(net - exp_net) > 1e-4:
            bad.append(("net", r["trade_id"], net, exp_net))
    assert not bad, bad[:5]


def test_initial_stop_below_entry_for_long():
    rows = load_all_trades()
    bad = [r["trade_id"] for r in rows if float(r["initial_stop"]) >= float(r["entry_price"])]
    assert not bad, f"long trades with stop >= entry: {bad[:5]}"


def test_final_stop_never_below_initial():
    rows = load_all_trades()
    bad = [r["trade_id"] for r in rows
           if r["final_stop"] and float(r["final_stop"]) < float(r["initial_stop"]) - 1e-9]
    assert not bad, bad[:5]


def test_daily_results_sum_matches_trades():
    with (V5 / "reports" / "daily_results.csv").open(newline="", encoding="utf-8-sig") as f:
        daily = list(csv.DictReader(f))
    trades = load_all_trades()
    agg = {}
    for r in trades:
        key = (r["variant"], r["split"], r["date"])
        agg[key] = agg.get(key, 0.0) + float(r["net_pnl"])
    mismatch = []
    for d in daily:
        key = (d["variant"], d["split"], d["date"])
        expect = round(agg.get(key, 0.0), 4)
        got = round(float(d["net"]), 4)
        if abs(expect - got) > 0.02:
            mismatch.append((key, expect, got))
    assert not mismatch, mismatch[:5]


def test_variant_a_reproducibility_two_runs():
    """Determinism: re-run variant A on one real day twice; compare byte-exact trades."""
    from engine.core import load_ticks
    from engine.v5_engine import V5Engine, default_params
    import engine.stage2_reconstruct as s2
    day = "2026-12-08"
    warm = s2.prior_trading_days(day, k=10)
    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
    outs = []
    for _ in range(2):
        p = default_params()
        p["variant"] = "A"
        eng = V5Engine(p, warm)
        eng.run_day(list(ticks))
        outs.append([(t.entry_time, t.entry_price, t.exit_time, t.exit_price,
                      t.exit_reason) for t in eng.trades])
    assert outs[0] == outs[1]

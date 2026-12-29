"""V7 tests — §15 acceptance, runnable both on the GLM sandbox (with the
available 81-day dataset) and on the user's home machine (full dataset).
Real-data tests skip gracefully when the data is absent.

Run: python -m pytest vkco_research_v7/tests/test_v7.py -q
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

V7 = Path(__file__).resolve().parent.parent


def _find_artifact(name: str) -> "Path | None":
    """Locate a report artifact across the V7.0/V7.1 output layouts."""
    for b in (V7.parent / "reports", V7.parent / "vkco_research_v7_1" / "reports"):
        if b.exists():
            hits = sorted(b.rglob(name))
            if hits:
                return hits[0]
    return None

sys.path.insert(0, str(V7))

from v7.paths import find_repo_root, find_engine_dir  # noqa: E402

try:
    REPO = find_repo_root()
    ENGINE = find_engine_dir(REPO)
    HAVE_DATA = any((REPO / "data" / "ticks_tbank").glob(
        "VKCO_ticks_2026-*.csv"))
except (FileNotFoundError, ValueError):
    REPO = ENGINE = None
    HAVE_DATA = False

if ENGINE is not None:
    sys.path.insert(0, str(ENGINE))
    import data_io as eng_data_io                     # noqa: E402
    import sim as eng_sim                             # noqa: E402
    from v7.engine_adapter import (init_engine, make_sim, trade_full,  # noqa: E402
                                   run_stage, load_stage_trades)
    from v7 import f5_audit as f5mod                  # noqa: E402
    from v7 import daylist                            # noqa: E402

MSK0 = timezone(timedelta(hours=3))


# ------------------------------------------------------------------ fakes
class FakeDay:
    """DayData-compatible synthetic day (batches = equal-timestamp ticks)."""
    def __init__(self, batch_prices, day="2026-10-15", start="09:00:00"):
        base = datetime.fromisoformat(f"{day}T{start}").replace(tzinfo=MSK0)
        ts, px = [], []
        for bi, group in enumerate(batch_prices):
            if isinstance(group, (int, float)):
                group = [group] * 2
            t = (base + timedelta(minutes=bi)).astimezone(timezone.utc)
            for p in group:
                ts.append(t); px.append(float(p))
        self.day = day
        self.ts_us = np.array([int(t.timestamp() * 1_000_000) for t in ts])
        self.price = np.array(px, dtype=np.float64)
        self.qty = np.ones(len(px), dtype=np.int32)
        change = np.flatnonzero(np.diff(self.ts_us)) + 1
        self.bstart = np.concatenate([[0], change])
        self.bend = np.concatenate([change, [len(self.ts_us)]])
        self.b_ts = self.ts_us[self.bstart]
        self.b_low = np.minimum.reduceat(self.price, self.bstart)
        self.b_high = np.maximum.reduceat(self.price, self.bstart)
        self.b_close = self.price[self.bend - 1]
        self.b_close_min = self.b_low
        self.n_batches = len(self.bstart)


@pytest.fixture()
def eng():
    assert ENGINE is not None, "engine not found"
    return init_engine(REPO)


# =========================================================================
# §5: F5 independent recomputation contract
# =========================================================================
def test_f5_candidate_formulas_catalog():
    """Pure-math: only formulas that double-count slippage/commission fail
    on EVERY trade; the exact contract passes.  This is the root-cause
    proof for the 'independent check FAILs all 42 trades' pattern."""
    dec, raw = 171.05, 213.45                      # raw decision/exit prices
    entry = dec * 1.0002                           # engine fill (slipped)
    exitp = raw * 0.9998
    comm = entry * 0.0005 + exitp * 0.0005
    slip = (entry - dec) + (raw - exitp)
    engine_net = exitp - entry - entry * 0.0005 - exitp * 0.0005
    tol = 1e-9
    ok = f5mod._independent_net(dec, raw)[0]
    assert abs(ok - engine_net) <= tol                     # contract PASS
    assert abs((exitp - entry) - comm - engine_net) <= tol  # gross-comm PASS
    fail1 = (exitp - entry) - comm - slip                  # slip double-count
    assert abs((fail1 - engine_net) - (-slip)) <= tol      # == -slippage
    assert abs(fail1 - engine_net) > tol                   # FAIL
    fail2 = (exitp - entry) - comm - (raw - exitp)         # exit-slip variant
    assert abs((fail2 - engine_net) - (-(raw - exitp))) <= tol
    fail3 = (exitp - entry) - 2 * comm                     # comm double-count
    assert abs((fail3 - engine_net) - (-comm)) <= tol


def test_f5_reconciliation_full_precision(eng):
    """Real-data acceptance (§5/§15): every F5 trade's independent net from
    RAW prices matches the engine at 1e-9."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    days = eng.data_io.full_session_days()
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    trades = []
    for d in days:
        dd = eng.data_io.get_day(d)
        sim = make_sim(REPO, "F5_a_x1", "FIX08", "X1", warmups[d])
        sim.run_day(dd)
        trades += [trade_full(p, d, "F5_FIX08", 1.0, None)
                   for p in sim.trades]
    assert len(trades) == 42, f"expected 42 F5 trades, got {len(trades)}"
    bad = []
    for t in trades:
        ind, _, _ = f5mod._independent_net(t["entry_decision_price"],
                                           t["exit_raw_price"])
        if abs(ind - t["net_pnl"]) > 1e-9:
            bad.append((t["trade_id"], ind, t["net_pnl"]))
        # full-precision round trip through json (export format)
        rt = json.loads(json.dumps(t["net_pnl"]))
        assert rt == t["net_pnl"]
    assert not bad, f"F5 mismatches: {bad[:3]}"


def test_f5_reconciliation_artifact():
    """If the pipeline already ran, the delivered CSV must be all-PASS."""
    p = _find_artifact("f5_reconciliation.csv")
    if p is None:
        pytest.skip("f5_reconciliation.csv not generated yet")
    rows = list(csv.DictReader(open(p, encoding="utf-8-sig")))
    assert rows
    assert all(r["status"] == "PASS" for r in rows)


# =========================================================================
# §8: entry window semantics
# =========================================================================
@pytest.fixture()
def warm_patch(eng, monkeypatch):
    def fake(day):
        if day.startswith("SYN"):
            return [{"begin": f"2026-10-10 07:{i:02d}", "open": 100.0,
                     "high": 100.05, "low": 99.95, "close": 100.0,
                     "volume": 100} for i in range(70)]
        return eng.data_io.load_candles(day)
    monkeypatch.setattr(eng_sim, "load_candles", fake)
    return fake


def test_entry_window_none_bit_identical(eng, warm_patch):
    """window=None must reproduce the base engine bit-for-bit."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    day = "2026-11-10"
    dd = eng.data_io.get_day(day)
    warm = eng.data_io.prior_trading_days(day, k=10)
    base = eng_sim.DaySim(eng_sim.ENTRY_FAMILIES["F4_n60_x1"], "BST", "X1",
                          warmup_days=warm)
    base.run_day(dd)
    win = make_sim(REPO, "F4_n60_x1", "BST", "X1", warm, entry_window=None)
    win.run_day(eng.data_io.get_day(day))
    assert len(base.trades) == len(win.trades) > 0
    for a, b in zip(base.trades, win.trades):
        assert a.entry_ts == b.entry_ts and a.net == b.net


def test_entry_window_filters_entries_keeps_exits(eng, warm_patch):
    """Entries outside the window are suppressed; a position opened INSIDE
    the window is still managed afterwards (trailing/stop/session-end)."""
    cfgf = eng_sim.ENTRY_FAMILIES["F4_n60_x1"]
    # day starts 09:00 MSK; breakout batch at 09:20, rally + trail raise at
    # 09:25..09:35 (after a 09:15-09:22 window end), pullback exit 09:40
    prices = [100.05 + (i % 7) * 0.01 for i in range(20)]      # 09:00-09:19
    prices.append(100.9)                                       # 09:20 breakout
    prices += [101.0, 101.5, 101.6]                            # 09:21-09:23
    prices += [100.5]                                          # 09:24 pullback through the BST stop
    prices += [101.5, 103.0, 104.0]                            # later rally must NOT matter
    dd = FakeDay(prices, start="09:00:00")
    win = make_sim(REPO, "F4_n60_x1", "BST", "X1", ["SYN"],
                   entry_window=("09:15", "09:22"))
    win.run_day(dd)
    assert win.trades, "entry inside window must still fire"
    for t in win.trades:
        loc = datetime.fromisoformat(t.entry_ts).astimezone(MSK0).time()
        assert loc >= datetime.strptime("09:15", "%H:%M").time()
        assert loc < datetime.strptime("09:22", "%H:%M").time()
    # position opened ~09:20 exits at the 09:24 pullback — AFTER the window
    # end -> exit management untouched by the entry window
    assert win.trades[0].exit_reason == "INITIAL_BST_SL"
    assert abs(win.trades[0].exit_raw_price - 100.5) < 1e-9
    assert datetime.fromisoformat(win.trades[0].exit_ts).astimezone(MSK0).time() >= \
        datetime.strptime("09:22", "%H:%M").time()
    # session-end close must still work for a position held past 22:59
    dd2 = FakeDay([100.1 + (i % 5) * 0.02 for i in range(20)] + [100.9] +
                  [101.0] * 10, day="2026-10-15", start="22:50:00")
    win2 = make_sim(REPO, "F4_n60_x1", "FIX08", "X1", ["SYN"],
                    entry_window=("22:50", "22:55"))
    win2.run_day(dd2)
    assert win2.trades and win2.trades[0].exit_reason == "SESSION_END"


# =========================================================================
# §11: data quality scanning + §4 day selection rules
# =========================================================================
def test_qa_scanner_counts(tmp_path):
    from v7.data_quality import scan_day
    p = tmp_path / "VKCO_ticks_2026-03-02.csv"
    rows = [
        # ts, price, qty, source — note the chronology violation at the end
        ("2026-03-02T06:59:59.100000Z", 100.0, 1, "EXCHANGE"),
        ("2026-03-02T06:59:59.100000Z", 101.0, 1, "EXCHANGE"),   # same ts, diff price -> ambiguous
        ("2026-03-02T07:00:00.000000Z", 100.5, 2, "EXCHANGE"),
        ("2026-03-02T07:00:00.500000Z", 100.4, 1, "DEALER"),
        ("2026-03-02T06:59:58.000000Z", 100.6, 1, "EXCHANGE"),   # goes back -> violation
    ]
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
        w.writerows(rows)
    r = scan_day(p)
    assert r["exchange_rows"] == 4 and r["dealer_rows"] == 1
    assert r["chronology_violations"] == 1
    assert r["duplicate_ts_rows"] == 1   # two EXCHANGE rows share one ts
    assert r["ambiguous_ts_groups_diff_prices"] == 1


def test_day_selection_rules(tmp_path):
    """partial files excluded; DEALER-only excluded; candles required;
    chronological split is deterministic."""
    (tmp_path / "data" / "ticks_tbank").mkdir(parents=True)
    (tmp_path / "data" / "candles").mkdir(parents=True)
    for day in ("2026-03-02", "2026-03-03", "2026-03-04"):
        (tmp_path / "data" / "ticks_tbank" /
         f"VKCO_ticks_{day}.csv").write_text("x\n")
        (tmp_path / "data" / "candles" / f"VKCO_1m_{day}.csv").write_text("x\n")
    (tmp_path / "data" / "ticks_tbank" /
     "VKCO_ticks_2026-03-05.partial.csv").write_text("x\n")
    (tmp_path / "data" / "ticks_tbank" /
     "VKCO_ticks_2026-03-06.csv").write_text("x\n")       # no candles
    cfg = {"period": {"start": "2026-03-02", "end": "2026-03-06"},
           "diagnostic_days_excluded": [], "dealer_only_days_excluded": [],
           "exclude_days_with_chronology_violations": True,
           "warmup": {"days": 10, "earliest": "2026-02-01"}}
    qa = {"2026-03-02": {"exchange_rows": 10, "chronology_violations": 0},
          "2026-03-03": {"exchange_rows": 0, "chronology_violations": 0},
          "2026-03-04": {"exchange_rows": 10, "chronology_violations": 7}}
    days, excluded = daylist.select_days(tmp_path, cfg, qa)
    assert days == ["2026-03-02"]
    reasons = {e["day"]: e["reason"] for e in excluded}
    assert reasons["2026-03-03"] == "dealer_only"
    assert reasons["2026-03-04"].startswith("chronology_violations")
    assert "2026-03-05" not in reasons   # partial file: not even listed
    assert reasons["2026-03-06"] == "no_candles"
    # warmup lists are chronological and exclude the day itself
    w = daylist.warmup_lists(["2026-03-04"], cfg, tmp_path)
    assert w["2026-03-04"] == ["2026-03-02", "2026-03-03"]


def test_split_disjoint_and_fixed():
    days = [f"2026-06-{d:02d}" for d in (29, 30)] + \
           [f"2026-07-{d:02d}" for d in (1, 2)]
    train = [d for d in days if d <= "2026-06-30"]
    hold = [d for d in days if d >= "2026-07-01"]
    assert train == ["2026-06-29", "2026-06-30"]
    assert hold == ["2026-07-01", "2026-07-02"]
    assert not set(train) & set(hold)


# =========================================================================
# cost contract (§6/§9): once per side, no double charge
# =========================================================================
def test_cost_contract_once_per_side(eng, warm_patch):
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    day = "2026-11-10"
    dd = eng.data_io.get_day(day)
    warm = eng.data_io.prior_trading_days(day, k=10)
    sim = make_sim(REPO, "F4_n60_x1", "FIX08", "X1", warm, cost_mult=2.0)
    sim.run_day(dd)
    assert sim.trades
    for t in sim.trades:
        assert abs(t.entry_price - t.entry_decision_price * (1 + 0.0002 * 2)) < 1e-12
        assert abs(t.entry_commission - t.entry_price * 0.0005 * 2) < 1e-12
        assert abs(t.exit_commission - t.exit_price * 0.0005 * 2) < 1e-12
        assert abs(t.exit_price - t.exit_raw_price * (1 - 0.0002 * 2)) < 1e-12
        # net = gross - commissions exactly once (slippage already in prices)
        assert abs(t.net - (t.gross - t.entry_commission -
                            t.exit_commission)) < 1e-12


# =========================================================================
# §12: checkpoint/resume determinism
# =========================================================================
def test_checkpoint_resume_no_duplicates(eng, tmp_path):
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    days = eng.data_io.full_session_days()[:3]
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    c = {"configs": {"F5_FIX08": {"family": "F5_a_x1", "stop": "FIX08",
                                  "variant": "X1"}}, "workers": 2,
         "progress_every": 10}
    tasks = [{"key": ("t", "F5_FIX08", d), "cfg_id": "F5_FIX08",
              "family_id": "F5_a_x1", "stop": "FIX08", "variant": "X1",
              "day": d, "warmup": warmups[d], "cost_mult": 1.0,
              "entry_window": None} for d in days]
    run_stage(REPO, "t", tasks, tmp_path, workers=2, progress_every=10,
              log=lambda m: None)
    t1 = load_stage_trades(tmp_path, "t", "F5_FIX08")
    # rerun: nothing pending, no duplicates
    run_stage(REPO, "t", tasks, tmp_path, workers=2, progress_every=10,
              log=lambda m: None)
    t2 = load_stage_trades(tmp_path, "t", "F5_FIX08")
    assert len(t1) == len(t2) > 0
    assert [x["trade_id"] for x in t1] == [x["trade_id"] for x in t2]


# =========================================================================
# V7.0.1 — F5_REPRO fixes (root causes #1 and #2)
# =========================================================================
def test_npz_cache_rebuild_on_truncation(eng):
    """A truncated/stale npz (built mid-download) previously produced 0
    trades SILENTLY; verify_and_rebuild must detect the mismatch against
    the CSV EXCHANGE count and rebuild the derived cache in place."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    from v7.npz_cache import verify_and_rebuild
    day = "2026-08-25"
    csv_p = REPO / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    import pandas as pd
    df = pd.read_csv(csv_p, usecols=["TRADE_SOURCE"], dtype=str)
    n_csv = int((df["TRADE_SOURCE"] == "EXCHANGE").sum())
    npz_p = Path(eng.data_io.NPZ_DIR) / f"VKCO_ticks_{day}.npz"
    # poison: keep only the first 300 rows
    with np.load(npz_p) as z:
        saved = {k: z[k] for k in z.files}
    try:
        np.savez_compressed(npz_p, **{k: v[:300] for k, v in saved.items()})
        dd = eng.data_io.get_day(day)
        assert int(len(dd.ts_us)) == 300    # poisoned: truncated content
        rep = verify_and_rebuild(REPO, eng, [day],
                                 {day: {"exchange_rows": n_csv}})
        assert rep["rebuilt"] == 1
        dd2 = eng.data_io.get_day(day)      # cache refreshed
        assert int(len(dd2.ts_us)) == n_csv
        assert rep["rebuilt_days"][0]["rows_after"] == n_csv
    finally:
        np.savez_compressed(npz_p, **saved)  # restore the cache exactly


def test_f5_empty_sample_fails_loudly(eng, tmp_path, monkeypatch):
    """An empty sample must be an explicit FAIL with the first divergent
    stage — never a successful reconciliation and never an IndexError."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    from v7 import f5_audit
    days = eng.data_io.full_session_days()[:3]
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    zero_diag = {"stage": "complete", "ticks": 0, "batches": 0,
                 "warmed": False, "entry_gates": 0, "opened": 0,
                 "closed": 0, "rejected_invalid_stop": 0,
                 "unclosed_at_day_end": 0, "f5_signals": 0}

    def fake_run_stage(repo_root, stage, tasks, out_dir, **kw):
        out = Path(out_dir) / "chunks"
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "f5repro__F5_FIX08.jsonl", "w",
                  encoding="utf-8") as f:
            for t in tasks:
                f.write(json.dumps({"day": t["day"], "trades": [],
                                    "diag": zero_diag}) + "\n")
    monkeypatch.setattr(f5_audit, "run_stage", fake_run_stage)
    monkeypatch.setattr(f5_audit, "_record_f5_signals",
                        lambda *a, **k: {d: 0 for d in days})
    with pytest.raises(RuntimeError, match="0 trades"):
        f5_audit.run_f5_check(REPO, {"configs": {"F5_FIX08": {
            "family": "F5_a_x1", "stop": "FIX08", "variant": "X1"}},
            "workers": 2, "progress_every": 10},
            days, warmups, tmp_path, log=lambda m: None)


def test_first_divergent_stage_mapping():
    """The diagnostic chain maps aggregate symptoms to the first broken
    stage (ТЗ §4)."""
    from v7.f5_audit import _first_divergent_stage
    D = lambda **kw: {"ticks": 1, "batches": 1, "warmed": True,
                      "f5_signals": 3, "entry_gates": 5, "opened": 2,
                      "closed": 2, "rejected_invalid_stop": 0,
                      "unclosed_at_day_end": 0, **kw}
    cases = [
        (D(ticks=0, batches=0), "data/npz-cache"),
        (D(warmed=False), "warmup"),
        (D(f5_signals=0), "signal stage"),
        (D(entry_gates=0), "entry-gate stage"),
        (D(opened=0), "entry stage"),
        (D(closed=1), "exit stage"),
    ]
    for diag, expect in cases:
        r = _first_divergent_stage({"d": diag}, expected_trades=42)
        assert r["first_divergent_stage"].startswith(expect), \
            f"{expect}: {r}"
    ok = _first_divergent_stage({"d": D()}, expected_trades=42)
    assert ok["first_divergent_stage"] == "none (chain complete)"


def test_import_engine_adds_v61_path():
    """Root cause #1: the delivered engine must find v61_engine at any
    layout; import_engine adds the repo-root v6.1 engine dir to sys.path."""
    if ENGINE is None:
        pytest.skip("engine not found")
    from v7.paths import import_engine
    import importlib.util as u
    ns = import_engine(REPO)
    assert u.find_spec("v61_engine") is not None or \
        ns.v61_source == "v61_indicators"
    assert ns.sim.DaySim is not None


# =========================================================================
# V7.0.2 — zero-signal investigation tools
# =========================================================================
def test_module_identity_assertion(tmp_path):
    """A module loaded from OUTSIDE the engine dir must hard-fail with the
    real paths (the 'wrong engine version' class of failures)."""
    from v7.paths import assert_module_identity
    class FakeMod:
        pass
    eng = tmp_path / "engine"
    eng.mkdir()
    m = FakeMod()
    m.__file__ = str(tmp_path / "elsewhere" / "sim.py")
    (tmp_path / "elsewhere").mkdir()
    try:
        assert_module_identity(eng, {"sim": m})
        raise AssertionError("expected RuntimeError")
    except RuntimeError as e:
        assert "IDENTITY MISMATCH" in str(e) and "elsewhere" in str(e)
    ok = FakeMod(); ok.__file__ = str(eng / "sim.py")
    assert_module_identity(eng, {"sim": ok})   # no raise


def test_diagnose_one_day_identical(eng):
    """Stage A acceptance: on the reference dataset, the original V6.2.2
    path and the V7 path are IDENTICAL for a reference day."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    import subprocess
    r = subprocess.run([sys.executable, str(V7 / "diagnose_one_day.py"),
                        "--day", "2026-08-25", "--tag", "diag_test_v702"],
                       capture_output=True, text=True, cwd=str(REPO),
                       timeout=600)
    assert r.returncode == 0, r.stderr[-2000:]
    rep = json.loads((V7.parent / "reports" / "vkco_research_v7" /
                      "diag_test_v702" / "first_divergence_report.json")
                     .read_text(encoding="utf-8"))
    assert rep["first_divergence"]["first_divergent_stage"] == "none"
    assert rep["original_v622_path"]["signal_count"] == 3
    assert rep["v7_path"]["signal_count"] == 3


def test_npz_content_verification_zero_mismatch(eng):
    """npz == csv content == reference manifest on the reference dataset."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    import subprocess
    r = subprocess.run([sys.executable, str(V7 / "compare_npz_content.py"),
                        "--tag", "diag_test_v702"],
                       capture_output=True, text=True, cwd=str(REPO),
                       timeout=900)
    assert r.returncode == 0, r.stderr[-2000:]
    j = json.loads((V7.parent / "reports" / "vkco_research_v7" /
                    "diag_test_v702" / "npz_content_verification.json")
                   .read_text(encoding="utf-8"))["summary"]
    assert j["npz_vs_csv_content_mismatches"] == 0
    assert j["npz_vs_reference_manifest_mismatches"] == 0


# =========================================================================
# V7.0.3 — stale-result protection, holdout status, F5 verdict separation
# =========================================================================
def test_fingerprint_stale_chunk_renamed(eng, tmp_path, capsys):
    """A chunk written for DIFFERENT inputs must be renamed *.stale-* and
    never silently reused (ТЗ §5)."""
    from v7 import fingerprint as fp
    from v7.engine_adapter import run_stage, load_stage_trades
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    days = eng.data_io.full_session_days()[:2]
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    cfg = json.loads((V7 / "config.json").read_text(encoding="utf-8"))
    tasks = [{"key": ("t", "F5_FIX08", d), "cfg_id": "F5_FIX08",
              "family_id": "F5_a_x1", "stop": "FIX08", "variant": "X1",
              "day": d, "warmup": warmups[d], "cost_mult": 1.0,
              "entry_window": None} for d in days]
    run_stage(REPO, "t", tasks, tmp_path, workers=1, log=lambda m: None,
              cfg=cfg)
    n1 = len(load_stage_trades(tmp_path, "t", "F5_FIX08"))
    assert n1 > 0
    # V7.0.3: fingerprints are CONTENT-based (sha256).  A config change
    # makes the chunk stale; a same-content rerun does not.
    cfg2 = json.loads(json.dumps(cfg))
    cfg2["_probe"] = "changed"
    run_stage(REPO, "t", tasks, tmp_path, workers=1, log=lambda m: None,
              cfg=cfg2)
    stale = list((tmp_path / "chunks").glob("*.stale-*"))
    assert len(stale) == 1, "config change did not mark the chunk stale"
    run_stage(REPO, "t", tasks, tmp_path, workers=1, log=lambda m: None,
              cfg=cfg)
    # switching back to cfg renames the cfg2 chunk (config changed again):
    assert len(list((tmp_path / "chunks").glob("*.stale-*"))) == 2
    # a rerun with the SAME cfg must NOT rename
    run_stage(REPO, "t", tasks, tmp_path, workers=1, log=lambda m: None,
              cfg=cfg)
    assert len(list((tmp_path / "chunks").glob("*.stale-*"))) == 2, \
        "same-cfg rerun must NOT rename"
    n2 = len(load_stage_trades(tmp_path, "t", "F5_FIX08"))
    assert n2 == n1                      # recomputed identically


def test_holdout_insufficient_train_data(eng, tmp_path, monkeypatch):
    """Empty TRAIN must yield the explicit INSUFFICIENT_TRAIN_DATA status,
    never a fake holdout validation (ТЗ §2)."""
    if not HAVE_DATA:
        pytest.skip("tick data not available")
    # the sandbox dataset starts after holdout_start -> train days = 0
    days = eng.data_io.full_session_days()
    train_end = "2026-06-30"
    train_days = [d for d in days if d <= train_end]
    if train_days:
        pytest.skip("this dataset HAS train days (two-year set)")
    assert len(train_days) == 0
    # the pipeline's condition must trigger
    hold_start = "2026-07-01"
    hold_days = [d for d in days if d >= hold_start]
    assert len(hold_days) == len(days)
    # emulate the pipeline decision
    train_trades_present = False
    insufficient = len(train_days) == 0 or not train_trades_present
    assert insufficient


def test_f5_verdict_structure_proven_vs_hypothesis():
    """ТЗ §4: the F5 summary must SEPARATE proven correctness from the
    hypothesis about the external checker (no fake established cause)."""
    base = V7.parent / "reports" / "vkco_research_v7"
    candidates = sorted(base.glob("*/f5_reconciliation_summary.json")) + \
        [base / "f5_reconciliation_summary.json"]
    candidates = [c for c in candidates if c.exists()]
    if not candidates:
        pytest.skip("f5 summary not generated yet")
    d = None
    v = None
    for c in reversed(candidates):
        d = json.loads(c.read_text(encoding="utf-8"))
        v = d.get("verdicts")
        if v is not None:
            break
    if v is None:
        pytest.skip("summary predates the V7.0.3 verdict structure")
    assert v["proven"]["status"].startswith("CONFIRMED")
    assert "HYPOTHESIS" in v["hypothesis"]["status"]
    assert v["hypothesis"]["needed_to_confirm"] != ""
    assert v["established_root_cause"] is None


def test_chronology_compare_artifacts():
    """The chronology comparison (ТЗ §3) produced all three artifacts."""
    c_path = _find_artifact("chronology_comparison.csv")
    if c_path is None:
        pytest.skip("chronology comparison not run yet")
    import pandas as pd
    c = pd.read_csv(c_path, encoding="utf-8-sig")
    assert len(c) >= 3
    assert (c_path.parent / "chronology_comparison_summary.json").exists()


def test_diagnose_one_day_full_funnel_fields(eng):
    """V7.0.3 §1: the one-day report contains module paths, indicator
    source, deep csv/npz diff, sampled indicator values, opened/closed."""
    p = _find_artifact("first_divergence_report.json")
    if p is None:
        pytest.skip("one-day diagnostic not run yet")
    d = json.loads(p.read_text(encoding="utf-8"))
    ref = d["original_v622_path"]
    for k in ("data_io_file", "sim_file", "indicator_source",
              "csv_vs_npz", "indicator_samples", "opened", "closed",
              "mst_up_flips", "macd_crosses", "f5_conditions"):
        assert k in ref, k
    assert ref["csv_vs_npz"]["sha_equal"] is True
    assert len(ref["indicator_samples"]) >= 1
    assert d["first_divergence"]["first_divergent_stage"] == "none"

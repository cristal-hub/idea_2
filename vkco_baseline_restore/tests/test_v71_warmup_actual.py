"""ТЗ 2026-12-30 item 4: tests pinning the ACTUAL warm-up behavior of the
original V7.1 and the F1 fix in the separate runner copy.

Pinned facts (from code, verified against the original run artifacts):
  * eng.data_io.prior_trading_days(d, k=10) has the HARDCODEED earliest
    2026-08-01: [] for every day <= 2026-08-01, a 0..9 ramp for
    2026-08-03..2026-08-14, full 10 days from 2026-08-17;
  * a candle FILE that exists but has no data rows (header-only) still
    occupies a warm-up slot (file-existence semantics);
  * the ORIGINAL runner (run_two_year.py) warmup_v71_effective disagrees
    with the engine EXACTLY on the 10 ramp trading days (finding F1);
  * the fixed separate copy (run_two_year_f1fix.py) takes the warmup from
    the engine function itself and is equivalent on every sim day;
  * the original run anchor: journal chunk v71_base__F4_BST day 2026-08-03
    (engine warmup = 0 prior days) and the independent local repro agree
    trade-for-trade, field-for-field.

Runnable with pytest, or directly: python test_v71_warmup_actual.py
Override the workspace via env VKCO_WS.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

WS = Path(os.environ.get("VKCO_WS", "/home/z/my-project/idea_2_main"))
RESTORE = WS / "vkco_baseline_restore"
CANDLES = WS / "data" / "candles"
sys.path.insert(0, str(RESTORE / "engine"))
sys.path.insert(0, str(RESTORE / "scripts" / "control2"))

import data_io                                    # noqa: E402
import invalidate_warmup_caches as inv            # noqa: E402

HAVE_DATA = ((CANDLES / "VKCO_1m_2024-12-26.csv").exists()
             and (CANDLES / "VKCO_1m_2026-08-17.csv").exists())


def point_engine(root: Path):
    """Point the engine module at a data root. set_data_root validates
    data/ticks_tbank; workspaces materialized without ticks (npz cache
    only) keep working via direct ROOT assignment - TEST-ONLY, the engine
    files themselves are never touched."""
    try:
        data_io.set_data_root(root)
    except (ValueError, FileNotFoundError):
        data_io.ROOT = Path(root)
        data_io.NPZ_DIR = Path(root) / "data" / "ticks_npz"


@pytest.fixture(scope="module", autouse=True)
def _engine_root():
    point_engine(WS)
    yield
    point_engine(WS)


def _cal_days():
    return sorted(p.stem.replace("VKCO_1m_", "")
                  for p in CANDLES.glob("VKCO_1m_*.csv"))


def _sim_days():
    return [d for d in _cal_days()
            if "2024-12-26" <= d <= "2026-12-25" and d not in data_io.DIAG_DAYS]


def _load_module(name, rel_path):
    spec = importlib.util.spec_from_file_location(
        name, str(RESTORE / "scripts" / rel_path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.skipif(not HAVE_DATA, reason="dataset candles not present")
class TestEngineActual:
    def test_ramp_golden_values(self):
        """Actual engine behavior on the real dataset: hardcoded earliest,
        0..9 ramp on 2026-08-03..14, full 10 days from 2026-08-17."""
        assert data_io.prior_trading_days("2024-12-26", k=10) == []
        assert data_io.prior_trading_days("2025-06-02", k=10) == []
        assert data_io.prior_trading_days("2026-08-01", k=10) == []
        assert data_io.prior_trading_days("2026-08-03", k=10) == []
        assert data_io.prior_trading_days("2026-08-05", k=10) == \
            ["2026-08-03", "2026-08-04"]
        assert data_io.prior_trading_days("2026-08-14", k=10) == [
            "2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06",
            "2026-08-07", "2026-08-10", "2026-08-11", "2026-08-12",
            "2026-08-13"]
        assert data_io.prior_trading_days("2026-08-17", k=10) == [
            "2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06",
            "2026-08-07", "2026-08-10", "2026-08-11", "2026-08-12",
            "2026-08-13", "2026-08-14"]
        assert data_io.prior_trading_days("2026-08-18", k=10) == [
            "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07",
            "2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13",
            "2026-08-14", "2026-08-17"]

    def test_ramp_length_mapping(self):
        # ramp over the TRADING days with data (08-08/09 are the weekend)
        ramp_days = [3, 4, 5, 6, 7, 10, 11, 12, 13, 14]
        ramp = {f"2026-08-{d:02d}": i for i, d in enumerate(ramp_days)}
        for day, n in ramp.items():
            w = data_io.prior_trading_days(day, k=10)
            assert len(w) == n, (day, len(w), n)
            assert w == sorted(w) and day not in w

    def test_weekend_days_have_no_candle_files(self):
        assert not (CANDLES / "VKCO_1m_2026-08-08.csv").exists()
        assert not (CANDLES / "VKCO_1m_2026-08-09.csv").exists()

    def test_engine_matches_reimplementation_on_all_sim_days(self):
        for day in _sim_days():
            assert data_io.prior_trading_days(day, k=10) == \
                inv.warmup_v71_engine(day, CANDLES), day


@pytest.mark.skipif(not HAVE_DATA, reason="dataset candles not present")
class TestF1:
    def test_original_runner_diverges_exactly_on_ramp_days(self):
        """F1 pinned against the actual committed runner code."""
        m = _load_module("run_two_year_orig", "run_two_year.py")
        cal_set = inv.candle_calendar(CANDLES)
        diffs = []
        for day in _sim_days():
            engine = data_io.prior_trading_days(day, k=10)
            runner = m.warmup_v71_effective(day, cal_set)
            if runner != engine:
                diffs.append((day, len(engine), len(runner)))
        ramp = [f"2026-08-{d:02d}" for d in (3, 4, 5, 6, 7, 10, 11, 12, 13, 14)]
        assert [d for d, _ne, _nr in diffs] == ramp
        assert all(ne < 10 and nr == 10 for _d, ne, nr in diffs), diffs

    def test_fixed_runner_is_engine_equivalent(self):
        m = _load_module("run_two_year_f1fix", "run_two_year_f1fix.py")
        assert not hasattr(m, "warmup_v71_effective"), \
            "the broken helper must be gone from the fixed copy"
        for day in _sim_days():
            assert m.warmup_v71_engine_equivalent(day, CANDLES) == \
                data_io.prior_trading_days(day, k=10), day


class TestEngineSemanticsSynthetic:
    def test_header_only_file_still_occupies_a_slot(self, tmp_path):
        """File-existence semantics, proven on a synthetic calendar (and
        mirrored by the pure reimplementation)."""
        root = tmp_path / "synth"
        (root / "data" / "ticks_tbank").mkdir(parents=True)
        (root / "data" / "ticks_tbank" / "VKCO_ticks_2026-08-05.csv") \
            .write_text("TRADE_TS,PRICE,QUANTITY,TRADE_SOURCE\n")
        cd = root / "data" / "candles"
        cd.mkdir(parents=True)
        hdr = "open,close,high,low,value,volume,begin,end\r\n"
        row = ("298,298,298,298,1.0,1,"
               "2026-01-01 10:00:00,2026-01-01 10:00:59\r\n")
        (cd / "VKCO_1m_2026-08-03.csv").write_text(hdr + row)   # Monday, data
        (cd / "VKCO_1m_2026-08-04.csv").write_text(hdr)         # HEADER-ONLY
        (cd / "VKCO_1m_2026-08-06.csv").write_text(hdr + row)   # Thursday
        point_engine(root)
        try:
            w = data_io.prior_trading_days("2026-08-07", k=10)
            # 08-04 has a candle FILE (header-only) -> still counted
            assert w == ["2026-08-03", "2026-08-04", "2026-08-06"]
            assert inv.warmup_v71_engine("2026-08-07", cd) == w
        finally:
            point_engine(WS)


@pytest.mark.skipif(not HAVE_DATA, reason="dataset artifacts not present")
class TestOriginalRunAnchor:
    def _day_record(self, path, day):
        rec = None
        with open(path, encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if r.get("day") == day:
                    rec = r
                    break
        return rec

    def test_journal_ramp_day_matches_independent_repro(self):
        """The original V7.1 run day 2026-08-03 (engine warmup = 0 prior
        days) equals the independent local repro byte-for-byte."""
        orig = self._day_record(
            WS / "vkco_research_v7_1_full" / "vkco_research_v7_1" / "reports"
            / "chunks" / "v71_base__F4_BST.jsonl", "2026-08-03")
        assert orig is not None
        assert orig["diag"]["warmed"] is True
        assert len(orig["trades"]) == 3
        rep = self._day_record(
            WS / "v71_repro_out" / "chunks" / "v71_base__F4_BST.jsonl",
            "2026-08-03")
        assert rep is not None
        assert rep["trades"] == orig["trades"]
        assert rep["diag"] == orig["diag"]

    def test_prehistory_scope_exactly_first_10_sim_days(self):
        """ТЗ item 3 scope, proven on the real calendar: adding the
        prehistory changes the v622 warmup list of EXACTLY the first 10
        sim days; the V7.1 engine store is independent (509 days)."""
        cal = inv.candle_calendar(CANDLES)
        cal_with = cal | set(inv.PREHISTORY_DAYS)
        changing = [day for day in sorted(
            d for d in cal if "2024-12-26" <= d <= "2026-12-25")
            if inv.warmup_v622(day, cal) != inv.warmup_v622(day, cal_with)]
        assert changing == ["2024-12-26", "2024-12-27", "2024-12-30",
                            "2025-01-03", "2025-01-06", "2025-01-08",
                            "2025-01-09", "2025-01-10", "2025-01-13",
                            "2025-01-14"]
        indep = inv.prehistory_independence(WS)
        assert indep["independent"] is True
        assert indep["days_checked"] == 509


if __name__ == "__main__":
    rc = pytest.main([__file__, "-v", "--tb=short"])
    sys.exit(rc)

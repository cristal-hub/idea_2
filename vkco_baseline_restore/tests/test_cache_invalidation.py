"""ТЗ 2026-12-30 item 3: tests for the warmup-cache invalidation.

Synthetic harness (no real data touched): a mini workspace with a small
candle calendar, per-day chunk caches for the ab_v622 store and the
restore-runner store, then:
  * before prehistory: nothing is stale;
  * after adding prehistory candle files: exactly the affected days are
    flagged, with stored vs expected warmup lists in the report;
  * --apply quarantines ONLY the stale chunks (evidence preserved) and a
    second check finds nothing stale;
  * the v2 A/B runner validation quarantines stale chunks the same way.

Runnable with pytest, or directly: python test_cache_invalidation.py
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

WS = Path(os.environ.get("VKCO_WS", "/home/z/my-project/idea_2_main"))
CONTROL2 = WS / "vkco_baseline_restore" / "scripts" / "control2"

spec = importlib.util.spec_from_file_location(
    "invalidate_warmup_caches", str(CONTROL2 / "invalidate_warmup_caches.py"))
inv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inv)

spec2 = importlib.util.spec_from_file_location(
    "ab_warmup_run_v2", str(CONTROL2 / "ab_warmup_run.py"))
runner_v2 = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(runner_v2)

HDR = "open,close,high,low,value,volume,begin,end\r\n"
ROW = ("298,298,298,298,1.0,1,%s 10:00:00,%s 10:00:59\r\n")

# synthetic calendar: Thu 12-12 .. Thu 01-16, weekends skipped, no 01-01/01-02
SYN_DAYS = ["2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17",
            "2024-12-18", "2024-12-19", "2024-12-20", "2024-12-23",
            "2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27",
            "2024-12-30", "2025-01-03", "2025-01-06", "2025-01-07",
            "2025-01-08", "2025-01-09", "2025-01-10", "2025-01-13",
            "2025-01-14", "2025-01-15", "2025-01-16"]
PREHIST = ["2024-12-12", "2024-12-13"]   # "prehistory" in the mini world


def put_candle(candles: Path, day: str):
    (candles / f"VKCO_1m_{day}.csv").write_text(
        HDR + (ROW % (day, day)), encoding="utf-8")


def make_chunk(ws: Path, cfg: str, day: str, warmup: list):
    p = ws / "v71_repro_out" / "ab_v622_chunks" / cfg / f"{day}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "mode": "v622", "cfg_id": cfg, "day": day,
        "warmup_days": warmup, "n_warmup": len(warmup),
        "trades": [], "diag": {}, "sim_seconds": 0.0}), encoding="utf-8")
    return p


def make_restore_chunk(ws: Path, cfg_id: str, day: str, warmup: list):
    p = (ws / "vkco_baseline_restore" / "results" / "two_year" / "chunks"
         / cfg_id / f"{day}.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "mode": "v622", "family": "F4_n60_x1", "stop_policy": "BST",
        "variant": "X1", "day": day, "warmup_days": warmup,
        "n_warmup": len(warmup), "trades": []}), encoding="utf-8")
    return p


def build_ws(tmp: Path, with_prehistory: bool, cfgs=("F4_BST",)):
    ws = tmp / "ws"
    candles = ws / "data" / "candles"
    candles.mkdir(parents=True)
    days = list(SYN_DAYS)
    if with_prehistory is False:
        days = [d for d in days if d not in PREHIST]
    for d in days:
        put_candle(candles, d)
    cal = inv.candle_calendar(candles)
    sim_days = [d for d in days if d >= "2024-12-24"]
    stored = {d: inv.warmup_v622(d, cal) for d in sim_days}
    paths = []
    for cfg in cfgs:
        for d in sim_days:
            paths.append(make_chunk(ws, cfg, d, stored[d]))
    make_restore_chunk(ws, "v622_F4_n60_x1_BST_X1", sim_days[0], stored[sim_days[0]])
    return ws, cal, stored, sim_days


def all_stale(res):
    return {(store, r["config"], r["day"]) for store, rows in res.items()
            for r in rows}


def test_no_stale_without_prehistory(tmp_path):
    ws, _cal, _stored, _days = build_ws(tmp_path, with_prehistory=False)
    res = inv.check_chunk_stores(ws)
    assert all_stale(res) == set()


def test_stale_exactly_affected_days_after_prehistory(tmp_path):
    ws, cal, stored, days = build_ws(tmp_path, with_prehistory=False)
    # add the mini-prehistory
    candles = ws / "data" / "candles"
    for d in PREHIST:
        put_candle(candles, d)
    res = inv.check_chunk_stores(ws)
    stale = all_stale(res)
    # affected days = those whose warmup list changes
    cal2 = inv.candle_calendar(candles)
    affected = {d for d in days if inv.warmup_v622(d, cal) != inv.warmup_v622(d, cal2)}
    assert affected == {"2024-12-24", "2024-12-25", "2024-12-26", "2024-12-27"}
    expected = {("ab_v622", "F4_BST", d) for d in affected}
    expected.add(("restore", "v622_F4_n60_x1_BST_X1", days[0]))
    assert stale == expected
    # order-sensitive mismatch is present in the report
    rec = [r for r in res["ab_v622"] if r["day"] == "2024-12-26"][0]
    assert rec["stored_warmup_days"] == ["2024-12-16", "2024-12-17",
                                         "2024-12-18", "2024-12-19",
                                         "2024-12-20", "2024-12-23",
                                         "2024-12-24", "2024-12-25"]
    assert rec["expected_warmup_days"] == ["2024-12-12", "2024-12-13",
                                           "2024-12-16", "2024-12-17",
                                           "2024-12-18", "2024-12-19",
                                           "2024-12-20", "2024-12-23",
                                           "2024-12-24", "2024-12-25"]
    # dry-run moved nothing
    assert all(p.exists() for p in [ws / "v71_repro_out" / "ab_v622_chunks"
                                    / "F4_BST" / "2024-12-26.json"])


def test_apply_quarantines_and_recheck_clean(tmp_path):
    ws, _cal, _stored, days = build_ws(tmp_path, with_prehistory=False)
    candles = ws / "data" / "candles"
    for d in PREHIST:
        put_candle(candles, d)
    res = inv.check_chunk_stores(ws)
    stale = [dict(r, store=s) for s, rows in res.items() for r in rows]
    moved = inv.quarantine(ws, stale, apply=True)
    assert len(moved) == len(stale)
    assert not (ws / "v71_repro_out" / "ab_v622_chunks" / "F4_BST"
                / "2024-12-26.json").exists()
    qdirs = list((ws / "v71_repro_out").glob("quarantine_warmup_*"))
    assert len(qdirs) == 1
    assert (qdirs[0] / "ab_v622" / "F4_BST" / "2024-12-26.json").exists()
    res2 = inv.check_chunk_stores(ws)
    assert all_stale(res2) == set()


def test_cli_dry_run_report(tmp_path):
    ws, _cal, _stored, _days = build_ws(tmp_path, with_prehistory=False)
    r = subprocess.run(
        [sys.executable, str(CONTROL2 / "invalidate_warmup_caches.py"),
         "--ws", str(ws)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    rep = (ws / "vkco_baseline_restore" / "reports"
           / "warmup_cache_invalidation_report.json")
    assert rep.exists()
    report = json.loads(rep.read_text(encoding="utf-8"))
    assert report["mode"] == "dry-run"
    assert report["stale_count"] == 0


def test_v2_runner_validation_quarantines(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_v2, "AB_DIR",
                        tmp_path / "ws" / "v71_repro_out" / "ab_v622_chunks")
    monkeypatch.setattr(runner_v2, "OUT", tmp_path / "ws" / "v71_repro_out")
    build_ws(tmp_path, with_prehistory=False)
    candles = tmp_path / "ws" / "data" / "candles"
    for d in PREHIST:
        put_candle(candles, d)
    cal2 = inv.candle_calendar(candles)
    expected = {d: inv.warmup_v622(d, cal2) for d in SYN_DAYS}
    stale = runner_v2.validate_cached_chunks(expected, apply=True)
    assert {d for _c, d, _s, _e in stale} == {"2024-12-24", "2024-12-25",
                                              "2024-12-26", "2024-12-27"}
    qdirs = list((tmp_path / "ws" / "v71_repro_out")
                 .glob("quarantine_warmup_auto_*"))
    assert len(qdirs) == 1
    assert (qdirs[0] / "F4_BST" / "2024-12-26.json").exists()
    assert runner_v2.validate_cached_chunks(expected, apply=True) == []


if __name__ == "__main__":
    rc = pytest.main([__file__, "-v", "--tb=short"])
    sys.exit(rc)

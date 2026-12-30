#!/usr/bin/env python3
"""A/B warmup experiment (control items 4-5) — the ONLY variable is warmup.
V2 (ТЗ 2026-12-30 item 3): correct cache invalidation on resume.

CHANGES vs control1/ab_warmup_run.py (V1, unchanged otherwise):
  * before reusing ANY cached day chunk, its stored warmup list is compared
    against the warmup recomputed from the CURRENT data/candles; a chunk is
    reused ONLY on an exact (order-sensitive) match;
  * a mismatched chunk is moved to OUT/quarantine_warmup_auto_<utc>/<cfg>/
    (evidence preserved, never deleted) and recomputed by the run;
  * a completeness warning is printed while the warm-up prehistory
    (2024-12-12..2024-12-25) is not fully present in data/candles.

Legs (same engine bytes, same data bytes, same configs, same 501 days,
same costs 1.0x, same execution rules):
  * v71_effective — the VERBATIM V7.1 run (repro chunks, already computed):
    engine prior_trading_days with hardcoded earliest=2026-08-01;
  * v622 — prior 10 trading days with candles, floor 2024-11-01 (the
    intended V7 protocol), computed here through the SAME v7 engine adapter
    (trade_full export, full precision), chunked/resumable.

Day set: restore-runner protocol — days with a data candle file inside
2024-12-26..2026-12-25, minus engine DIAG_DAYS (2026-12-01..04, 07..10) = 501.

NOTE: WS below is the sandbox workspace; adjust for another machine.
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from multiprocessing import Pool
from pathlib import Path

WS = Path("/home/z/my-project/idea_2_main")
sys.path.insert(0, str(WS / "vkco_research_v7_1_full/vkco_research_v7"))
REPO = WS
OUT = WS / "v71_repro_out"
AB_DIR = OUT / "ab_v622_chunks"
WARM_FLOOR = "2024-11-01"
SIM_START, SIM_END = "2024-12-26", "2026-12-25"
CFGS = {"F4_BST": ("F4_n60_x1", "BST", "X1"),
        "F4_BST_ATR": ("F4_n60_x1", "BST_ATR", "X1"),
        "F5_FIX08": ("F5_a_x1", "FIX08", "X1")}
PREHISTORY_DAYS = ["2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17",
                   "2024-12-18", "2024-12-19", "2024-12-20", "2024-12-23",
                   "2024-12-24", "2024-12-25"]


def trading_calendar():
    """Days with a candle file that has data (restore-runner semantics)."""
    cal = []
    for p in sorted((REPO / "data" / "candles").glob("VKCO_1m_*.csv")):
        day = p.stem.replace("VKCO_1m_", "")
        try:
            with p.open(encoding="utf-8-sig") as f:
                ok = f.readline().strip() != "" and f.readline().strip() != ""
        except Exception:
            continue
        if ok:
            cal.append(day)
    return cal


def diag_days():
    _init()                     # engine on sys.path first (identity check)
    from data_io import DIAG_DAYS  # same engine copy the legs run on
    return DIAG_DAYS


def warmup_v622(day, cal_set):
    d = datetime.fromisoformat(day).date()
    floor = datetime.fromisoformat(WARM_FLOOR).date()
    out = []
    while len(out) < 10 and d > floor:
        d -= timedelta(days=1)
        if d.isoformat() in cal_set:
            out.append(d.isoformat())
    out.reverse()
    return out


# ---------------------------------------------------------- v2 validation
def validate_cached_chunks(expected_warm_by_day, apply=True):
    """ТЗ 2026-12-30 item 3: a cached day result may be reused ONLY if its
    stored warmup list equals the warmup the CURRENT calendar produces.
    Returns the list of stale (cfg_id, day, stored, expected); stale chunk
    files are moved to quarantine_warmup_auto_<utc>/<cfg>/<day>.json."""
    stale = []
    for cfg_id in sorted(CFGS):
        d = AB_DIR / cfg_id
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.json")):
            day = p.stem
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:  # noqa: BLE001
                stale.append((cfg_id, day, None, f"unreadable: {e}"))
                continue
            stored = payload.get("warmup_days")
            expected = expected_warm_by_day.get(day)
            if stored != expected:
                stale.append((cfg_id, day, stored, expected))
    if stale and apply:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        q = OUT / f"quarantine_warmup_auto_{stamp}"
        for cfg_id, day, _stored, _expected in stale:
            src = AB_DIR / cfg_id / f"{day}.json"
            dst = q / cfg_id / f"{day}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.exists():
                os.replace(src, dst)
    return stale


_ENG = None


def _init():
    global _ENG
    from v7.engine_adapter import init_engine
    _ENG = init_engine(REPO)


def _run(task):
    cfg_id, day, warm = task
    cp = AB_DIR / cfg_id / f"{day}.json"
    if cp.exists():
        return cfg_id, day, "cached"
    from v7.engine_adapter import run_day
    fam, stop, variant = CFGS[cfg_id]
    t0 = time.time()
    trades, diag = run_day(REPO, {"cfg_id": cfg_id, "family_id": fam,
                                  "stop": stop, "variant": variant,
                                  "day": day, "warmup": warm,
                                  "cost_mult": 1.0, "entry_window": None})
    payload = {"mode": "v622", "cfg_id": cfg_id, "day": day,
               "warmup_days": warm, "n_warmup": len(warm),
               "trades": trades, "diag": diag,
               "sim_seconds": round(time.time() - t0, 3)}
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.rename(cp)
    return cfg_id, day, f"{len(trades)}"


def main():
    _init()
    cal = trading_calendar()
    dd = diag_days()
    days = [d for d in cal if SIM_START <= d <= SIM_END and d not in dd]
    cal_set = set(cal)
    print(f"[ab] days: {len(days)} ({days[0]}..{days[-1]}); "
          f"DIAG excluded: {sorted(dd)}", flush=True)

    missing = [d for d in PREHISTORY_DAYS
               if not (REPO / "data" / "candles" / f"VKCO_1m_{d}.csv").exists()]
    if missing:
        print(f"[ab] WARNING: warm-up prehistory incomplete, missing days: "
              f"{missing}; the first sim days will keep a partial warmup "
              f"(isolated by the >=2025-01-15 subset).", flush=True)
    else:
        print("[ab] prehistory 2024-12-12..25 complete in data/candles",
              flush=True)

    tasks = []
    warm_len_by_day = {}
    expected_warm_by_day = {}
    for cfg_id in sorted(CFGS):
        (AB_DIR / cfg_id).mkdir(parents=True, exist_ok=True)
        for day in days:
            warm = warmup_v622(day, cal_set)
            warm_len_by_day[day] = len(warm)
            expected_warm_by_day[day] = warm
            tasks.append((cfg_id, day, warm))
    # v2: invalidate stale caches BEFORE building the todo list
    stale = validate_cached_chunks(expected_warm_by_day, apply=True)
    if stale:
        days_stale = sorted({d for _c, d, _s, _e in stale})
        print(f"[ab] v2 cache validation: {len(stale)} stale chunks "
              f"(days: {days_stale}) moved to quarantine_warmup_auto_*; "
              f"they will be recomputed", flush=True)
    else:
        print("[ab] v2 cache validation: all cached chunks match the "
              "current-calendar warmup", flush=True)

    # persist warmup lists for the cross-check + report
    (OUT / "ab_v622_warmup.json").write_text(
        json.dumps({cfg_id: {d: w for (c, d, w) in tasks if c == cfg_id}
                    for cfg_id in sorted(CFGS)}, ensure_ascii=False))
    (OUT / "ab_v622_warm_lengths.json").write_text(
        json.dumps(warm_len_by_day, ensure_ascii=False))

    todo = [t for t in tasks
            if not (AB_DIR / t[0] / f"{t[1]}.json").exists()]
    print(f"[ab] tasks: {len(tasks)} total, {len(todo)} to run", flush=True)
    t0 = time.time()
    done = 0
    with Pool(2, initializer=_init) as pool:
        for cfg_id, day, res in pool.imap_unordered(_run, todo, chunksize=1):
            done += 1
            if done % 200 == 0 or done == len(todo):
                rate = done / max(time.time() - t0, 1e-9)
                print(f"[ab] {done}/{len(todo)} ({rate:.1f}/s, "
                      f"eta {int((len(todo)-done)/max(rate,1e-9)/60)} min, "
                      f"last={cfg_id}/{day}={res})", flush=True)
    print(f"[ab] chunks done in {(time.time()-t0)/60:.1f} min", flush=True)


if __name__ == "__main__":
    main()

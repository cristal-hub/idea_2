"""V9 s01 — preflight: sample fixation, warmup verification, engine fingerprint."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CALENDAR, DIAG_DAYS, EVAL_DAYS, EVAL_SIM_DAYS,
                       FIRST_10, ENGINE_DIR, R_DAYS, REPO, SIM_DAYS,
                       SIM_END, SIM_START, W_DAYS, WARM_FLOOR, dump_json,
                       log, tick_days, warmup_v622, warmup_v71_engine,
                       segment_of, EVAL_START, W_START, W_END)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ticks = tick_days()
    w_tick = [d for d in ticks
              if W_START <= d <= W_END and d not in DIAG_DAYS]
    warm_first_eval = warmup_v622(EVAL_START)

    # every simulated/evaluated day must have 10 prior candle days
    warmup_lt10_eval = []
    warmup_lt10_w = []
    for d in EVAL_DAYS:
        w = warmup_v622(d)
        if len(w) < 10:
            warmup_lt10_eval.append({"day": d, "n_warmup": len(w),
                                     "segment": segment_of(d)})
            if segment_of(d) == "W":
                warmup_lt10_w.append(d)

    eng_files = ["data_io.py", "sim.py", "exit_manager.py", "metrics.py",
                 "v61_indicators.py"]
    fingerprint = {f: sha256_file(ENGINE_DIR / f) for f in eng_files}

    rep = {
        "generated": __import__("datetime").datetime.now().isoformat(),
        "repo": str(REPO),
        "candle_days_total": len(CALENDAR),
        "candle_range": [CALENDAR[0], CALENDAR[-1]] if CALENDAR else None,
        "prehistory_2024_12_12_25_present": [d for d in CALENDAR
                                             if "2024-12-12" <= d <= "2024-12-25"],
        "first_10_trading_days": FIRST_10,
        "first10_matches_protocol": warm_first_eval == FIRST_10,
        "diagram_days": sorted(DIAG_DAYS),
        "simulated_days_total": len(SIM_DAYS),
        "evaluated_candle_days": len(EVAL_DAYS),
        "evaluated_days_expected": 499,
        "evaluated_simulated_days": len(EVAL_SIM_DAYS),
        "evaluated_simulated_expected": 491,
        "window_days": len(W_DAYS),
        "rest_days": len(R_DAYS),
        "eval_sample": [EVAL_START, SIM_END],
        "window_sample": [W_START, W_END],
        "warm_floor": WARM_FLOOR,
        "tick_days_total": len(ticks),
        "tick_days_window": len(w_tick),
        "tick_days_diag_extra": sorted(set(ticks) - set(w_tick)),
        "simulation_domain": ("tick-level exact: W (81 days) + DIAG diagnostics; "
                              "R (410 days): candles only (candle-resolution "
                              "diagnostics, labeled) - tick files absent in "
                              "sandbox, git history and GitHub (checked)"),
        "warmup_lt10_eval": warmup_lt10_eval,
        "warmup_lt10_w": warmup_lt10_w,
        "warmup_first_evaluated_day": warm_first_eval,
        "warmup_arm_equality_first_w_day": (
            warmup_v622(W_DAYS[0]) == warmup_v71_engine(W_DAYS[0])
            if W_DAYS else None),
        "engine_fingerprint_sha256": fingerprint,
    }
    ok = (rep["candle_days_total"] == 509
          and rep["evaluated_candle_days"] == 499
          and rep["evaluated_simulated_days"] == 491
          and rep["window_days"] == 81 and rep["rest_days"] == 410
          and rep["first10_matches_protocol"]
          and not warmup_lt10_w
          and rep["tick_days_window"] == 81)
    rep["status"] = "PASS" if ok else "FAIL"
    dump_json(Path(__file__).resolve().parents[1] / "verification" /
              "preflight_v9.json", rep)
    log(f"preflight: candles={rep['candle_days_total']} "
        f"eval_candle={rep['evaluated_candle_days']} "
        f"eval_sim={rep['evaluated_simulated_days']} "
        f"W={rep['window_days']} R={rep['rest_days']} "
        f"ticksW={rep['tick_days_window']} "
        f"first10_ok={rep['first10_matches_protocol']} "
        f"warmup_gaps={len(warmup_lt10_eval)} "
        f"warm_arm_eq={rep['warmup_arm_equality_first_w_day']} "
        f"-> {rep['status']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""Certification smoke test: V6.2 DaySim vs V6.1 V61Engine parity."""
import sys
from pathlib import Path

# V6.2.2: this engine dir first (self-contained), then the V6.1 engine of a
# repo-root layout when present (certification is only meaningful there).
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_ROOT = None
for _c in (_HERE, *_HERE.parents):
    if (_c / "data" / "ticks_tbank").is_dir():
        _ROOT = _c
        break
if _ROOT is not None:
    _V61 = _ROOT / "vkco_robust_research_v6_1" / "engine"
    if _V61.is_dir():
        sys.path.insert(0, str(_V61))

from data_io import ROOT          # V6.2.2: robust root detection
from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
from v61_engine import V61Engine, default_exit, load_ticks

FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)


def cert_day(day: str, fam_id: str):
    cfg = ENTRY_FAMILIES[fam_id]
    warm = prior_trading_days(day, k=10)
    dd = get_day(day)
    # --- V6.1 reference (engine untouched)
    ticks = load_ticks(ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
    ref = V61Engine({"family": cfg["family"], **{k: v for k, v in cfg.items()
                                                  if k in ("mid", "lookback")}},
                    default_exit(cfg["exit_kind"]), warm, **FIXED)
    ref.run_day(ticks)
    ref_trades = ref.trades_list()
    # --- V6.2 sim
    sim = DaySim(cfg, "PROTOCOL", cfg["exit_kind"], warmup_days=warm)
    sim.run_day(dd)
    my_trades = trades_to_dicts(sim.trades)

    keys = ["entry_time", "entry_price", "exit_time", "exit_price",
            "exit_reason", "initial_stop", "final_stop", "gross", "net",
            "mfe_pct", "mae_pct", "duration_sec"]
    n = min(len(ref_trades), len(my_trades))
    mism = 0
    for k in range(n):
        r, m = ref_trades[k], my_trades[k]
        for key in keys:
            rv, mv = r[key], m[{"entry_time": "entry_ts", "exit_time": "exit_ts"}.get(key, key)]
            if rv is None and mv is None:
                continue
            if isinstance(rv, str) or isinstance(mv, str):
                if str(rv) != str(mv):
                    print(f"  MISMATCH {day} {fam_id} trade#{k} {key}: ref={rv} mine={mv}")
                    mism += 1
                continue
            if (rv is None) != (mv is None) or abs(float(rv) - float(mv)) > 1e-9:
                print(f"  MISMATCH {day} {fam_id} trade#{k} {key}: ref={rv} mine={mv}")
                mism += 1
    print(f"{day} {fam_id}: ref_trades={len(ref_trades)} sim_trades={len(my_trades)} "
          f"mismatches={mism}")
    return len(ref_trades), len(my_trades), mism


if __name__ == "__main__":
    total_mism = 0
    for day in ["2026-11-10", "2026-10-28", "2026-12-16"]:
        for fam in ["F1_a", "F4_n60_x1", "F5_a_x1"]:
            _, _, m = cert_day(day, fam)
            total_mism += m
    print("TOTAL MISMATCHES:", total_mism)

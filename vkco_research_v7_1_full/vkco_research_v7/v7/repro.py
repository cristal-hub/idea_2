"""V7 §6 (acceptance): reproduce the V6.2.2 results on the SAME 81-day
period BEFORE any two-year run — proving the V7 infrastructure did not
change the trading mechanics.

Reference trade logs are read from (in order): the local
vkco_robust_research_v6_2_2 results, the delivered V6.2.1 layout (committed
at 4235b6e), or vkco_robust_research_v6_2_1.  Compared per matched trade
(ordered by entry_ts): entry_ts, entry_price, exit_ts, exit_price,
exit_reason, net (V6.2.2 CSVs are rounded: tolerance 1e-4 on prices/net —
the rounding budget of the OLD export; V7's own full-precision export is
what the two-year study uses).
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from v7.engine_adapter import (load_stage_trades, run_stage)

FIELDS = ["entry_ts", "entry_price", "exit_ts", "exit_price", "exit_reason",
          "net"]
PRICE_TOL = 1e-4


def find_reference(repo_root: Path, cfg: dict, fam, pol, v) -> Path:
    for rel in cfg["repro_reference"]:
        p = Path(repo_root) / rel / f"trades_{fam}_{pol}_{v}.csv"
        if p.exists():
            return p
    return None


def run_repro(repo_root: Path, cfg: dict, out_dir: Path, log=print) -> dict:
    eng_days_fn = None
    # the engine's own 81-day protocol (V6.2.2-exact)
    from v7.engine_adapter import init_engine
    eng = init_engine(Path(repo_root))
    days = eng.data_io.full_session_days()
    warmups = {d: eng.data_io.prior_trading_days(d, k=10) for d in days}
    tasks = []
    for cfg_id, c in cfg["configs"].items():
        tasks += [{"key": ("repro", cfg_id, d), "cfg_id": cfg_id,
                   "family_id": c["family"], "stop": c["stop"],
                   "variant": c["variant"], "day": d, "warmup": warmups[d],
                   "cost_mult": 1.0, "entry_window": None} for d in days]
    run_stage(repo_root, "repro", tasks, out_dir,
              workers=cfg.get("workers", 2),
              progress_every=cfg.get("progress_every", 10), log=log)
    results = {}
    all_ok = True
    for cfg_id, c in cfg["configs"].items():
        new = load_stage_trades(out_dir, "repro", cfg_id)
        ref_p = find_reference(repo_root, cfg, c["family"], c["stop"],
                               c["variant"])
        if ref_p is None:
            log(f"[repro] {cfg_id}: reference CSV not found — comparison "
                f"skipped (run needs the V6.2.x trade logs in the repo)")
            results[cfg_id] = {"status": "NO_REFERENCE", "v7_trades": len(new)}
            all_ok = False
            continue
        with open(ref_p, newline="", encoding="utf-8-sig") as f:
            ref = list(csv.DictReader(f))
        n = max(len(ref), len(new))
        mism = 0
        first = None
        # field-name map: the reference CSV uses the V6.2.2 rounded export
        # names; the V7 full-precision records use net_pnl
        v7_field = {"net": "net_pnl"}
        for i in range(n):
            a = ref[i] if i < len(ref) else None
            b = new[i] if i < len(new) else None
            if a is None or b is None:
                mism += 1
                first = first or f"trade#{i} only in one log"
                continue
            for k in FIELDS:
                va, vb = a.get(k), b.get(v7_field.get(k, k))
                try:
                    same = abs(float(va) - float(vb)) <= PRICE_TOL
                except (TypeError, ValueError):
                    same = str(va) == str(vb)
                if not same:
                    mism += 1
                    first = first or f"trade#{i} field {k}: {va} vs {vb}"
                    break
        ok = mism == 0 and len(ref) == len(new)
        all_ok = all_ok and ok
        results[cfg_id] = {"status": "IDENTICAL" if ok else "MISMATCH",
                           "reference_trades": len(ref),
                           "v7_trades": len(new),
                           "mismatched": mism,
                           "first_mismatch": first,
                           "reference": str(ref_p)}
        log(f"[repro] {cfg_id}: {results[cfg_id]['status']} "
            f"(ref {len(ref)} vs v7 {len(new)}, mismatches {mism})")
    summary = {"all_identical": all_ok, "period_days": len(days),
               "configs": results}
    (out_dir / "repro_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return summary

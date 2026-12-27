"""Control reproduction after the M9 fix (user request item 8).

Short test on M9 + control reproduction on 2 days (2026-12-08, 2026-12-09),
comparing against the previously saved research outputs:

  * stage-1 reconstruction rows (M7/M8 on Dec 8, M9 on Dec 9) must be
    IDENTICAL to the saved CSV (TickFlipReplay matched the true engine
    semantics; CorrectedRecorder reproduces exactly those events);
  * accumulation backtest A-E x R1/R2 on those days may legitimately change
    where the old RecorderEngine stream missed/phantomed events; the diff is
    written out explicitly.

Checkpointing + error log, as in the diagnostic script. Research only.
Outputs: reports/vkco_signal_accumulation/m9_control_reproduction.csv
         reports/vkco_signal_accumulation/m9_stage1_control_check.csv
"""
from __future__ import annotations

import csv
import json
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import (  # noqa: E402
    MSK, msk, load_day_rows, build_plain_candles, record_corrected_stream,
    AccumulationReplay, make_context, DIAG_DAYS,
)
from vkco_engine import load_ticks  # noqa: E402
from vkco_strategy_tester_v3 import load_config  # noqa: E402

OUT = ROOT / "reports" / "vkco_signal_accumulation"
CKPT = OUT / "m9_diag_checkpoint.json"
ERRLOG = OUT / "m9_diag_errors.log"

CONTROL_DAYS = ["2026-12-08", "2026-12-09"]
ACC_CONFIGS = [("A", "R1"), ("B", "R1"), ("C", "R1"), ("D", "R1"), ("E", "R1"),
               ("B", "R2"), ("C", "R2"), ("D", "R2"), ("E", "R2")]

STATE: Dict = {"stage": "init", "last_ts": None,
               "updated": datetime.now(MSK).isoformat()}


def save_ckpt() -> None:
    STATE["updated"] = datetime.now(MSK).isoformat()
    OUT.mkdir(parents=True, exist_ok=True)
    CKPT.write_text(json.dumps(STATE, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(exc: BaseException) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with ERRLOG.open("a", encoding="utf-8") as f:
        f.write(f"\n==== {datetime.now(MSK).isoformat()} stage={STATE['stage']} "
                f"last_ts={STATE['last_ts']} ====\n")
        f.write("".join(traceback.format_exception(exc)))
    save_ckpt()
    print(f"ERROR at stage={STATE['stage']}; traceback -> {ERRLOG}", file=sys.stderr)


def read_saved_csv(name: str) -> List[dict]:
    path = OUT / name
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = load_config(ROOT / "vkco_tester_v3_config.json")
    ctx = make_context()

    # ------------------------------------------------------------------
    # 1. stage-1 reconstruction control: corrected events vs saved rows
    # ------------------------------------------------------------------
    STATE["stage"] = "stage1_control"
    save_ckpt()
    sys.path.insert(0, str(ROOT))
    import run_vkco_signal_accumulation as rsa  # uses the corrected recorder

    # back up the saved stage-1 outputs before regenerating (they get overwritten)
    import shutil
    for name in ("user_entries_visual_reconstruction.csv", "user_entry_flip_candles.csv"):
        src = OUT / name
        if src.exists():
            shutil.copy2(src, OUT / ("pre_m9_fix_" + name))

    saved_s1 = {r["movement_id"]: r for r in read_saved_csv("user_entries_visual_reconstruction.csv")}
    s1_rows = []
    fresh = rsa.stage1_reconstruction(OUT)
    fresh_by_id = {r["movement_id"]: r for r in fresh["rows"]}
    identical = 0
    for mv_id, saved in saved_s1.items():
        got = fresh_by_id.get(mv_id)
        if got is None:
            continue
        same = all(str(saved.get(k, "")) == str(got.get(k, ""))
                   for k in saved.keys() if k in got)
        s1_rows.append({"movement_id": mv_id, "date": saved.get("date", ""),
                        "identical_to_saved": int(same)})
        identical += int(same)
    print(f"[1] stage-1 reconstruction rows identical to saved: {identical}/{len(s1_rows)} "
          f"(M1-M10 window rows M7/M8/M9 are the control subset)")

    with (OUT / "m9_stage1_control_check.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["movement_id", "date", "identical_to_saved"])
        w.writeheader()
        w.writerows(s1_rows)

    # ------------------------------------------------------------------
    # 2. accumulation backtest control on the two days (9 configs each)
    # ------------------------------------------------------------------
    STATE["stage"] = "accum_control"
    save_ckpt()
    saved_daily = read_saved_csv("accumulation_daily_results.csv")
    saved_daily_k = {(r["date"], r["variant"], r["reset_mode"]): r for r in saved_daily
                     if r.get("date") in CONTROL_DAYS}
    saved_trades = [t for t in read_saved_csv("accumulation_trades.csv")
                    if t.get("date") in CONTROL_DAYS]
    saved_trades_k: Dict[tuple, List[dict]] = {}
    for t in saved_trades:
        saved_trades_k.setdefault((t["date"], t["variant"], t["reset_mode"]), []).append(t)

    control_rows: List[dict] = []
    for day in CONTROL_DAYS:
        ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng = record_corrected_stream(ticks, cfg)
        stream = eng.stream
        STATE["last_ts"] = ticks[-1].ts.isoformat()
        save_ckpt()
        for variant, reset_mode in ACC_CONFIGS:
            rep = AccumulationReplay(ctx, variant=variant, reset_mode=reset_mode, date=day)
            res = rep.run(stream)
            closed = [t for t in res["trades"] if t.get("exit_price") is not None]
            net = sum(t.get("net_pnl_per_share", 0.0) for t in closed)
            saved = saved_daily_k.get((day, variant, reset_mode))
            old_net = float(saved["net"]) if saved else None
            old_trades = int(saved["closed"]) if saved else None
            old_entries = int(saved["entries"]) if saved else None
            old_signals = int(saved["signals"]) if saved else None
            old_key = sorted((t["signal_time"], t["entry_time"], t.get("exit_reason"))
                             for t in saved_trades_k.get((day, variant, reset_mode), []))
            new_key = sorted((t["signal_time"], t["entry_time"], t.get("exit_reason"))
                             for t in res["trades"])
            trades_changed = old_key != new_key
            control_rows.append({
                "date": day, "variant": variant, "reset_mode": reset_mode,
                "signals_old": old_signals, "signals_new": res["signals"],
                "entries_old": old_entries, "entries_new": len(res["trades"]),
                "closed_old": old_trades, "closed_new": len(closed),
                "net_old": old_net, "net_new": round(net, 4),
                "net_delta": round(net - old_net, 4) if old_net is not None else "",
                "trades_changed": int(trades_changed),
            })
        print(f"[2] {day}: control rows done")

    fields = ["date", "variant", "reset_mode", "signals_old", "signals_new",
              "entries_old", "entries_new", "closed_old", "closed_new",
              "net_old", "net_new", "net_delta", "trades_changed"]
    with (OUT / "m9_control_reproduction.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(control_rows)

    changed = [r for r in control_rows if r["trades_changed"]]
    print(f"[3] configs with changed trades on control days: {len(changed)}/{len(control_rows)}")
    for r in changed:
        print(f"    {r['date']} {r['variant']}/{r['reset_mode']}: "
              f"entries {r['entries_old']}->{r['entries_new']}, "
              f"net {r['net_old']}->{r['net_new']}")

    STATE["stage"] = "done"
    save_ckpt()
    print("[4] control reproduction written: m9_control_reproduction.csv, "
          "m9_stage1_control_check.csv")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit as e:
        rc = e.code
    except BaseException as e:  # noqa: BLE001
        fail(e)
        rc = 1
    sys.exit(rc)

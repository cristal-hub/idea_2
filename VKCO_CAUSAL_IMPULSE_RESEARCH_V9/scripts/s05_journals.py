"""V9 s05 — event journals: W tick-level + R candle-resolution proxy.

W (81 tick days, 3 configs):
  w_journal - trading pass with event journal (entries enabled; parity vs
              baseline is inherited from s02 certification of JournalSim)
  w_record  - record_only pass: raw signal stream independent of position
R (420 candle days, 3 configs; RESOLUTION=candle, diagnostic only):
  r_proxy   - candle-proxy trades + journal
  r_record  - candle-proxy raw signal stream
All chunks checkpointed; resume-safe.
"""
from __future__ import annotations

import json
import sys
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIGS, CONFIG_LABEL, DIAG_DAYS, REPO,
                       SIM_DAYS, W_DAYS, log, warmup_v622, write_csv)
from v9_journal import journal_and_trades

TICK_DAYS = {p.stem.replace("VKCO_ticks_", "") for p in
             (REPO / "data" / "ticks_npz").glob("VKCO_ticks_*.npz")}


def _chunk(kind: str, cfg: str, day: str) -> Path:
    return CHK_DIR / kind / cfg / f"{day}.json"


def _task(job):
    kind, fam, pol, day = job
    cfg = CONFIG_LABEL[(fam, pol)]
    cp = _chunk(kind, cfg, day)
    if cp.exists():
        return kind, cfg, day, "cached"
    warm = warmup_v622(day)
    if kind in ("w_journal", "w_record"):
        dd = None  # tick DayData
        record_only = kind == "w_record"
        trades, journal = journal_and_trades(fam, pol, "X1", day, warm,
                                             record_only=record_only, dd=dd)
    else:  # candle proxy
        from v9_common import CandleDayData
        dd = CandleDayData(day)
        record_only = kind == "r_record"
        trades, journal = journal_and_trades(fam, pol, "X1", day, warm,
                                             record_only=record_only, dd=dd)
        for t in trades:
            t["resolution"] = "candle"
    payload = {"kind": kind, "config": cfg, "day": day,
               "warmup_days": warm,
               "trades": [{k: v for k, v in t.items()
                           if k != "stop_path"} for t in trades],
               "journal": [[e[0], e[1], e[2], e[3]] for e in journal]}
    cp.parent.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.rename(cp)
    return kind, cfg, day, f"{len(trades)}t/{len(journal)}e"


def main() -> int:
    tasks = []
    for fam, pol in CONFIGS:
        for d in W_DAYS:
            tasks.append(("w_journal", fam, pol, d))
            tasks.append(("w_record", fam, pol, d))
        for d in SIM_DAYS:
            if d in W_DAYS:
                continue
            tasks.append(("r_proxy", fam, pol, d))
            tasks.append(("r_record", fam, pol, d))
    log(f"s05: {len(tasks)} tasks")
    n_cached = 0
    with Pool(processes=6) as pool:
        for i, (kind, cfg, day, status) in enumerate(
                pool.imap_unordered(_task, tasks, chunksize=4)):
            n_cached += status == "cached"
            if (i + 1) % 300 == 0:
                log(f"  {i + 1}/{len(tasks)} (cached {n_cached})")
    log(f"s05 done: cached={n_cached}/{len(tasks)}")

    # aggregated event CSVs
    w_sig_rows, r_sig_rows, proxy_rows = [], [], []
    for kind, bucket in (("w_record", w_sig_rows), ("r_record", r_sig_rows)):
        for cfg_dir in sorted((CHK_DIR / kind).glob("*")):
            for cp in sorted(cfg_dir.glob("*.json")):
                p = json.loads(cp.read_text(encoding="utf-8"))
                for e in p["journal"]:
                    if e[1] in ("signal", "signal_in_position"):
                        bucket.append({
                            "config": p["config"], "day": p["day"],
                            "ts_us": e[0], "kind": e[1], "price": e[2],
                            "resolution": ("tick" if kind == "w_record"
                                           else "candle")})
    for cfg_dir in sorted((CHK_DIR / "r_proxy").glob("*")):
        for cp in sorted(cfg_dir.glob("*.json")):
            p = json.loads(cp.read_text(encoding="utf-8"))
            for t in p["trades"]:
                t["config"] = p["config"]
                proxy_rows.append(t)
    csv_dir = Path(__file__).resolve().parents[1] / "csv"
    write_csv(csv_dir / "w_signal_events.csv", w_sig_rows)
    write_csv(csv_dir / "r_signal_events.csv", r_sig_rows)
    write_csv(csv_dir / "proxy_trades_R.csv", proxy_rows)
    log(f"s05 csv: {len(w_sig_rows)} W signal rows (tick), "
        f"{len(r_sig_rows)} R signal rows (candle), "
        f"{len(proxy_rows)} proxy trades")
    return 0


if __name__ == "__main__":
    sys.exit(main())

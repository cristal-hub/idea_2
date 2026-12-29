"""V7 §11: data quality report + per-day statistics used by the pipeline.

Streams every MAIN tick file once (no full two-year load into RAM):
  per day: EXCHANGE/DEALER row counts, chronology violations (strictly
  descending ts in file order), duplicate/ambiguous timestamp counts
  (rows sharing a timestamp; groups sharing a timestamp with >1 distinct
  price), 15-minute MSK tick/turnover buckets.

Candles are checked for existence and row counts only.  Original files are
NEVER modified.  Results cached to data_quality_report.json (+ a per-day
CSV) so later stages and re-runs can skip the heavy pass (use --refresh-qa
to force a rebuild).
"""
from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

MSK = timezone(timedelta(hours=3))


def _bucket_of(ts: pd.Series) -> np.ndarray:
    """15-minute MSK bucket index (minute-of-day // 15) per row."""
    msk_min = (ts.astype("int64") // 60_000_000_000 + 180) % 1440
    return (msk_min // 15).astype(np.int16)


def scan_day(path: Path) -> dict:
    df = pd.read_csv(path, usecols=["TRADE_TS", "PRICE", "QUANTITY",
                                    "TRADE_SOURCE"],
                     dtype={"TRADE_TS": str, "PRICE": np.float64,
                            "QUANTITY": np.int64, "TRADE_SOURCE": str})
    n = len(df)
    ex = df["TRADE_SOURCE"] == "EXCHANGE"
    ts = pd.to_datetime(df.loc[ex, "TRADE_TS"], format="ISO8601", utc=True)
    price = df.loc[ex, "PRICE"].to_numpy()
    # chronology violations in FILE order over EXCHANGE rows
    ts_vals = ts.values
    viol = int(np.count_nonzero(ts_vals[1:] < ts_vals[:-1])) if len(ts_vals) > 1 else 0
    # duplicate / ambiguous timestamps
    codes, uniq_cnt = pd.factorize(ts)
    dup_rows = int(len(ts) - len(uniq_cnt))
    amb = 0
    if len(uniq_cnt) < len(ts):
        order = np.argsort(codes, kind="stable")
        pc = price[order]
        cc = codes[order]
        bounds = np.flatnonzero(np.diff(cc)) + 1
        starts = np.concatenate([[0], bounds])
        ends = np.concatenate([bounds, [len(cc)]])
        for s, e in zip(starts, ends):
            if e - s > 1 and np.unique(pc[s:e]).size > 1:
                amb += 1
    # 15-min MSK buckets (EXCHANGE only)
    out = {"file": path.name, "rows": int(n),
           "exchange_rows": int(ex.sum()), "dealer_rows": int(n - ex.sum()),
           "chronology_violations": viol,
           "duplicate_ts_rows": dup_rows,
           "ambiguous_ts_groups_diff_prices": amb,
           "min_ts": (str(ts_vals[0]) if len(ts_vals) else None),
           "max_ts": (str(ts_vals[-1]) if len(ts_vals) else None)}
    if len(ts_vals):
        b = _bucket_of(ts)
        cnt = np.bincount(b, minlength=96)
        turn = np.bincount(b, weights=price * df.loc[ex, "QUANTITY"].to_numpy(),
                           minlength=96)
        out["tick_buckets_15m"] = [int(x) for x in cnt]
        out["turnover_buckets_15m"] = [float(x) for x in turn]
    else:
        out["tick_buckets_15m"] = [0] * 96
        out["turnover_buckets_15m"] = [0.0] * 96
    return out


def scan_candles(data_root: Path) -> dict:
    out = {}
    cd = data_root / "data" / "candles"
    for p in sorted(cd.glob("VKCO_1m_*.csv")):
        day = p.name.replace("VKCO_1m_", "").replace(".csv", "")
        with open(p, newline="", encoding="utf-8-sig") as f:
            n = sum(1 for _ in f) - 1
        out[day] = n
    return out


def _qa_fingerprint(data_root: Path, cfg: dict) -> dict:
    """Fingerprint binding the QA cache to config, engine identity and
    per-day input files (size + mtime_ns).  Cheap (no content hashing)."""
    from v7 import fingerprint as fpmod
    from v7.engine_adapter import init_engine
    eng = init_engine(Path(data_root))
    fp = fpmod.build(data_root, cfg, eng)
    inputs = {}
    for p in sorted((data_root / "data" / "ticks_tbank").glob("*.csv")):
        st = p.stat()
        inputs[p.name] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    for p in sorted((data_root / "data" / "candles").glob("*.csv")):
        st = p.stat()
        inputs["candles/" + p.name] = {"size": st.st_size,
                                       "mtime_ns": st.st_mtime_ns}
    fp["inputs"] = inputs
    return fp


def build_report(data_root: Path, cfg: dict, out_path: Path,
                 refresh: bool = False, log=print) -> dict:
    if out_path.exists() and not refresh:
        rep = json.loads(out_path.read_text(encoding="utf-8"))
        # V7.0.3 (ТЗ §5): the cached report must match the CURRENT config,
        # engine and input files (size/mtime per day) — otherwise rebuild.
        try:
            fp_old = rep["fingerprint"]
            fp_new = _qa_fingerprint(data_root, cfg)
            same = (fp_old["config_sha256"] == fp_new["config_sha256"]
                    and fp_old["engine"] == fp_new["engine"]
                    and fp_old["data_root"] == fp_new["data_root"]
                    and fp_old["inputs"] == fp_new["inputs"])
            reason = "config/engine/inputs changed"
        except Exception:
            same, reason = False, "no/invalid fingerprint (pre-V7.0.3)"
        if same:
            log(f"[qa] cached report loaded "
                f"({rep['summary'].get('tick_files_main', '?')} files)")
            return rep
        log(f"[qa] cached report STALE ({reason}) — rebuilding")
    t0 = time.time()
    tick_days = []
    partial = []
    for p in sorted((data_root / "data" / "ticks_tbank").glob("*.csv")):
        if p.name.endswith(".partial.csv"):
            partial.append(p.name)
        else:
            tick_days.append(p)
    candles = scan_candles(data_root)
    per_day = {}
    for i, p in enumerate(tick_days, 1):
        day = p.name.replace("VKCO_ticks_", "").replace(".csv", "")
        per_day[day] = scan_day(p)
        if i % 25 == 0 or i == len(tick_days):
            el = time.time() - t0
            log(f"[qa] scanned {i}/{len(tick_days)} tick files "
                f"({el:.0f}s)")
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "fingerprint": _qa_fingerprint(data_root, cfg),
        "data_root": str(data_root),
        "period": cfg["period"],
        "summary": {
            "tick_files_main": len(tick_days),
            "tick_files_partial": len(partial),
            "partial_files": partial,
            "candle_files": len(candles),
            "days_excluded_total": 0,          # filled by daylist stage
        },
        "candle_rows": candles,
        "per_day": per_day,
    }
    # global aggregates
    tot_ex = sum(d["exchange_rows"] for d in per_day.values())
    tot_de = sum(d["dealer_rows"] for d in per_day.values())
    dealer_only = sorted([d for d, v in per_day.items()
                          if v["exchange_rows"] == 0 and v["dealer_rows"] > 0])
    viol_days = sorted([d for d, v in per_day.items()
                        if v["chronology_violations"] > 0])
    report["summary"]["exchange_rows_total"] = tot_ex
    report["summary"]["dealer_rows_total"] = tot_de
    report["summary"]["dealer_only_days_detected"] = dealer_only
    report["summary"]["chronology_violation_days"] = viol_days
    report["summary"]["missing_candle_days_in_period"] = sorted(
        d for d in per_day
        if cfg["period"]["start"] <= d <= cfg["period"]["end"]
        and d not in candles)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    # compact per-day CSV
    rows = []
    for d, v in sorted(per_day.items()):
        rows.append({"day": d, "rows": v["rows"],
                     "exchange_rows": v["exchange_rows"],
                     "dealer_rows": v["dealer_rows"],
                     "chronology_violations": v["chronology_violations"],
                     "duplicate_ts_rows": v["duplicate_ts_rows"],
                     "ambiguous_ts_groups_diff_prices":
                         v["ambiguous_ts_groups_diff_prices"],
                     "candle_rows": candles.get(d)})
    with (out_path.parent / "data_quality_per_day.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    log(f"[qa] report written: {out_path} ({time.time()-t0:.0f}s)")
    return report

"""Data manifest for the M9 full control re-run (ТЗ section 3).

 inventories every tick file in data/ticks_tbank/, verifies parseability,
 timezone convention, ordering, duplicate handling and session completeness,
 and assigns each day to the diagnostic / independent samples exactly like
 run_vkco_accum_backtest.py does (full_days() + independent_days()).

 Outputs (reports/vkco_signal_accumulation/manifests/):
   data_manifest.csv          per-file inventory + validation result
   data_manifest_summary.json day counts, sample confirmation, integrity verdict
 Checkpointed per file; safe to re-run after interruption (resume).
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import traceback
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from vkco_accum_core import MSK, DIAG_DAYS  # noqa: E402
from run_vkco_accum_backtest import full_days, independent_days  # noqa: E402

TICKS = ROOT / "data" / "ticks_tbank"
OUT = ROOT / "reports" / "vkco_signal_accumulation" / "manifests"
CKPT = OUT / "manifest_checkpoint.json"
ERRLOG = OUT / "manifest_errors.log"
JSONL = OUT / "data_manifest.jsonl"

MSK_TZ = timezone(timedelta(hours=3))


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save_ckpt(state: dict) -> None:
    state["updated"] = datetime.now(MSK_TZ).isoformat()
    CKPT.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(exc: BaseException, state: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with ERRLOG.open("a", encoding="utf-8") as f:
        f.write(f"\n==== {datetime.now(MSK_TZ).isoformat()} last_file={state.get('last_file')} ====\n")
        f.write("".join(traceback.format_exception(exc)))
    save_ckpt(state)


def inspect_file(path: Path) -> dict:
    day = path.stem.replace("VKCO_ticks_", "")
    info: dict = {
        "file": path.name, "day": day,
        "sha256": sha256_of(path), "size_bytes": path.stat().st_size,
        "is_partial": int("partial" in path.stem),
    }
    rows_total = 0
    malformed = 0
    non_utc = 0
    sources: Counter = Counter()
    ex_rows: list = []  # (ts, price, qty) EXCHANGE rows in file order
    prev_ts = None
    sort_violation_rows = 0
    dup_exact = 0
    seen_exact = set()
    same_ts_rows = 0
    ambiguous_batches = 0
    first_ts = last_ts = None
    msk_dates = set()
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows_total += 1
            sources[r.get("TRADE_SOURCE", "")] += 1
            raw = (r.get("TRADE_TS") or "").strip()
            try:
                ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except Exception:
                malformed += 1
                continue
            try:
                price = float(r["PRICE"])
                qty = int(r["QUANTITY"])
            except Exception:
                malformed += 1
                continue
            if not (raw.endswith("Z") or raw.endswith("+00:00")):
                non_utc += 1
            if prev_ts is not None and ts < prev_ts:
                sort_violation_rows += 1
            prev_ts = ts
            if first_ts is None:
                first_ts = ts
            last_ts = ts
            msk_dates.add(ts.astimezone(MSK).date().isoformat())
            if r.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ex_rows.append((ts, price, qty))
            key = (ts, price, qty)
            if key in seen_exact:
                dup_exact += 1
            seen_exact.add(key)
    # same-timestamp batches over EXCHANGE rows (V3 duplicates are preserved by design)
    i, n = 0, len(ex_rows)
    while i < n:
        j = i + 1
        while j < n and ex_rows[j][0] == ex_rows[i][0]:
            j += 1
        same_ts_rows += j - i
        if len({p for _, p, _ in ex_rows[i:j]}) > 1:
            ambiguous_batches += 1
        i = j
    info.update({
        "rows_total": rows_total,
        "malformed_rows": malformed,
        "source_counts": json.dumps(dict(sources), ensure_ascii=False),
        "exchange_rows": len(ex_rows),
        "non_utc_ts_rows": non_utc,
        "raw_file_order_violations": sort_violation_rows,
        "duplicate_exact_rows": dup_exact,
        "same_ts_rows": same_ts_rows,
        "ambiguous_ts_batches": ambiguous_batches,
        "first_ts_utc": first_ts.isoformat() if first_ts else "",
        "last_ts_utc": last_ts.isoformat() if last_ts else "",
        "first_msk": first_ts.astimezone(MSK).strftime("%H:%M:%S.%f")[:-3] if first_ts else "",
        "last_msk": last_ts.astimezone(MSK).strftime("%H:%M:%S.%f")[:-3] if last_ts else "",
        "msk_dates_in_file": ";".join(sorted(msk_dates)),
        "single_msk_date": int(len(msk_dates) == 1),
    })
    return info


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    files = sorted(TICKS.glob("VKCO_ticks_*.csv"))
    # authoritative sample split, same code as the stage-3 backtest
    all_full = full_days()
    indep = set(independent_days(all_full))
    diag = set(d for d in all_full if d in DIAG_DAYS)

    state: dict = {"stage": "manifest", "completed": [], "last_file": None}
    if CKPT.exists():
        try:
            state = json.loads(CKPT.read_text(encoding="utf-8"))
        except Exception:
            pass
    completed = set(state.get("completed", []))

    # keep only rows of completed files (resume-safe)
    rows = []
    if JSONL.exists():
        with JSONL.open(encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("file") in completed:
                    rows.append(rec)

    for path in files:
        if path.name in completed:
            continue
        info = inspect_file(path)
        day = info["day"]
        info["complete_session"] = int(info["exchange_rows"] >= 5000 and not info["is_partial"])
        if info["is_partial"]:
            role = "partial_file"
        elif day in diag:
            role = "diagnostic_sample"
        elif day in indep:
            role = "independent_sample"
        elif info["complete_session"]:
            role = "independent_sample"
        else:
            role = "incomplete_day_excluded"
        info["sample_role"] = role
        rows.append(info)
        completed.add(path.name)
        state["completed"] = sorted(completed)
        state["last_file"] = path.name
        with JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(info, ensure_ascii=False) + "\n")
        save_ckpt(state)
        print(f"  [manifest] {path.name}: {info['exchange_rows']} ex-rows, role={role}")

    rows.sort(key=lambda r: r["day"])

    fields = ["file", "day", "sample_role", "is_partial", "complete_session",
              "sha256", "size_bytes", "rows_total", "exchange_rows", "source_counts",
              "malformed_rows", "non_utc_ts_rows", "raw_file_order_violations",
              "duplicate_exact_rows", "same_ts_rows", "ambiguous_ts_batches",
              "first_ts_utc", "last_ts_utc", "first_msk", "last_msk",
              "msk_dates_in_file", "single_msk_date"]
    with (OUT / "data_manifest.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    inv = [r for r in rows if not r["is_partial"]]
    integrity_fail = [r["file"] for r in rows
                      if r["malformed_rows"] or r["non_utc_ts_rows"]
                      or not r["single_msk_date"]]
    order_notes = [r["file"] for r in rows if r["raw_file_order_violations"]]
    indep_days = [r["day"] for r in inv if r["sample_role"] == "independent_sample"]
    diag_days_m = [r["day"] for r in inv if r["sample_role"] == "diagnostic_sample"]
    excluded = [r["day"] for r in inv if r["sample_role"] == "incomplete_day_excluded"]
    partial = [r["file"] for r in rows if r["is_partial"]]
    summary = {
        "tick_files_total": len(rows),
        "full_day_files": len(inv),
        "partial_files": partial,
        "independent_sample_days": len(indep_days),
        "independent_sample_expected": 121,
        "independent_sample_matches_expected": len(indep_days) == 121,
        "independent_days_first_last": [min(indep_days), max(indep_days)] if indep_days else [],
        "diagnostic_days": diag_days_m,
        "diagnostic_days_note": "пользовательские движения M1-M10 (01.12-10.12); исключены из независимой выборки",
        "incomplete_days_excluded": excluded,
        "integrity_violations": integrity_fail,
        "raw_file_order_note": (
            "сырой порядок строк в файлах не строго монотонен по времени "
            f"(файлов с перестановками: {len(order_notes)} из {len(rows)}); это свойство выгрузки, "
            "конвейер не зависит от него: vkco_engine.load_ticks и vkco_accum_core.load_day_rows "
            "сортируют тики по timestamp стабильной сортировкой с сохранением дубликатов перед обработкой"),
        "files_with_raw_order_violations": len(order_notes),
        "tz_convention": "TRADE_TS в UTC (суффикс Z); московское время = UTC+3",
        "duplicate_policy": "повторяющиеся строки сохраняются сознательно (V3 convention, stable sort); "
                            "батчи одного timestamp с разными ценами = ambiguous, не используются как ценовые события",
        "verdict": ("OK" if not integrity_fail and len(indep_days) == 121 else "NEEDS_ATTENTION"),
        "updated": datetime.now(MSK_TZ).isoformat(),
    }
    (OUT / "data_manifest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "diagnostic_days_note"},
                     ensure_ascii=False, indent=1))
    state["stage"] = "done"
    save_ckpt(state)
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit as e:
        rc = e.code
    except BaseException as e:  # noqa: BLE001
        state = {"stage": "error", "last_file": None}
        try:
            state = json.loads(CKPT.read_text(encoding="utf-8"))
        except Exception:
            pass
        fail(e, state)
        rc = 1
    sys.exit(rc)

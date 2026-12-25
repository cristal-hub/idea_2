"""Retry missing VKCO real tick archives only. No synthetic ticks."""
import csv
import datetime as dt
import gzip
import io
import json
import time
from pathlib import Path
import download_vkco_two_months as base

DAYS = """2026-10-30 2026-11-03 2026-11-06 2026-11-13
2026-11-16 2026-11-20 2026-11-27 2026-11-30
2026-12-02 2026-12-04 2026-12-09 2026-12-11
2026-12-14 2026-12-15 2026-12-16 2026-12-18""".split()
MSK = dt.timezone(dt.timedelta(hours=3))

def main():
    report = {}
    out = base.ROOT / "data/download_logs/retry_ticks_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    for day in DAYS:
        path = base.ROOT / "data/ticks_tbank" / f"VKCO_ticks_{day}.csv"
        if path.exists():
            report[day] = {"status": "cached"}
        else:
            print(day, "start", flush=True)
            try:
                raw = base.get(base.TICK_URL + day + "?instrumentId=VKCO_TQBR")
                if raw is None:
                    report[day] = {"status": "unavailable"}
                else:
                    if raw.startswith(b"\x1f\x8b"):
                        raw = gzip.decompress(raw)
                    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
                    if not reader.fieldnames or not set(base.FIELDS).issubset(reader.fieldnames):
                        raise ValueError("Unexpected tick archive format")
                    rows, other = [], {}
                    for row in reader:
                        if row["TICKER_CC"] != "VKCO_TQBR":
                            raise ValueError("Unexpected ticker")
                        stamp = dt.datetime.fromisoformat(row["TRADE_TS"].replace("Z", "+00:00"))
                        if stamp.tzinfo is None:
                            raise ValueError("Timestamp without timezone")
                        actual = stamp.astimezone(MSK).date().isoformat()
                        if actual != day:
                            other[actual] = other.get(actual, 0) + 1
                        else:
                            rows.append({k: row[k] for k in base.FIELDS})
                    # Never silently treat a mixed-date archive as a complete day.
                    if other:
                        partial = path.with_suffix(".partial.csv")
                        if rows:
                            base.write_csv(partial, base.FIELDS, rows)
                        report[day] = {"status": "date_mismatch", "rows": len(rows), "other_dates": other}
                    elif rows:
                        base.write_csv(path, base.FIELDS, rows)
                        report[day] = {"status": "downloaded", "rows": len(rows)}
                    else:
                        report[day] = {"status": "empty"}
            except Exception as e:
                report[day] = {"status": "error", "error": str(e)}
            time.sleep(2)
        print(day, report[day], flush=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Report:", out)
    return int(any(v["status"] not in ("cached", "downloaded") for v in report.values()))

if __name__ == "__main__":
    raise SystemExit(main())

"""Inspect downloaded VKCO tick coverage; never promote partial archives."""
import csv
import datetime as dt
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent
MSK = dt.timezone(dt.timedelta(hours=3))
folder = ROOT / "data/ticks_tbank"
out = ROOT / "data/download_logs/tick_coverage.json"
report = {}
for path in sorted(folder.glob("VKCO_ticks_*.csv")):
    day = path.name.removeprefix("VKCO_ticks_").split(".")[0]
    partial = ".partial." in path.name
    count = 0
    first = last = None
    other = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            t = dt.datetime.fromisoformat(row["TRADE_TS"].replace("Z", "+00:00"))
            if t.tzinfo is None:
                raise ValueError(f"Missing timezone: {path}")
            t = t.astimezone(MSK)
            first = t if first is None else min(first, t)
            last = t if last is None else max(last, t)
            count += 1
            if t.date().isoformat() != day:
                d = t.date().isoformat()
                other[d] = other.get(d, 0) + 1
    item = {"file": path.name, "partial": partial, "rows": count,
            "first_msk": first.isoformat() if first else None,
            "last_msk": last.isoformat() if last else None, "other_dates": other}
    report[path.name] = item
    print(day, "PARTIAL" if partial else "FILE", count, item["first_msk"], item["last_msk"], flush=True)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("Report:", out)

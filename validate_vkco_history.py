"""Read-only VKCO tick/candle coverage audit. No network or synthetic ticks."""
import argparse
import csv
import datetime as dt
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MSK = dt.timezone(dt.timedelta(hours=3))
def stamp(s, local=False):
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        if not local:
            raise ValueError("timestamp without timezone")
        t = t.replace(tzinfo=MSK)
    return t.astimezone(MSK)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="start", default="2026-10-24")
    p.add_argument("--to", dest="end", default="2026-12-23")
    args = p.parse_args()
    day, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    if day > end:
        p.error("invalid date range")
    report = {}
    while day <= end:
        d = day.isoformat()
        candle = ROOT / "data/candles" / f"VKCO_1m_{d}.csv"
        full = ROOT / "data/ticks_tbank" / f"VKCO_ticks_{d}.csv"
        part = full.with_name(full.stem + ".partial.csv")
        if day.weekday() >= 5 and not candle.exists() and not full.exists() and not part.exists():
            day += dt.timedelta(days=1)
            continue
        item = {"tick_file": None, "partial": False, "issues": []}
        issues = item["issues"]
        bars = {}
        try:
            if candle.exists():
                with candle.open(encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        t = stamp(r["begin"], True).replace(second=0, microsecond=0)
                        if t.date() != day:
                            issues.append("candle_wrong_date")
                            continue
                        if t in bars:
                            issues.append("duplicate_candle_minute")
                        bars[t] = (float(r["low"]), float(r["high"]))
            else:
                issues.append("missing_candles")
            path = full if full.exists() else part if part.exists() else None
            if path is None:
                issues.append("missing_ticks")
            else:
                item["tick_file"] = path.name
                item["partial"] = path == part
                minutes = set()
                count = wrong = outside = 0
                first = last = prev = None
                max_gap = 0
                gap_at = None
                with path.open(encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        t = stamp(r["TRADE_TS"])
                        if t.date() != day:
                            wrong += 1
                            continue
                        count += 1
                        first = t if first is None else min(first, t)
                        last = t if last is None else max(last, t)
                        # Archives may be reverse ordered; gap calculation below uses minute coverage.
                        m = t.replace(second=0, microsecond=0)
                        minutes.add(m)
                        price = float(r["PRICE"])
                        if m in bars and not (bars[m][0]-0.00001 <= price <= bars[m][1]+0.00001):
                            outside += 1
                item.update(rows=count, wrong_date_rows=wrong, first_msk=first.isoformat() if first else None,
                            last_msk=last.isoformat() if last else None, tick_minutes=len(minutes),
                            ticks_outside_candle_range=outside)
                if wrong: issues.append("wrong_tick_date")
                if not count: issues.append("empty_ticks")
                if outside: issues.append("price_outside_candle_range")
                missing = sorted(set(bars) - minutes)
                item["candle_minutes_without_ticks"] = len(missing)
                item["missing_minutes_sample"] = [t.strftime("%H:%M") for t in missing[:20]]
                if missing: issues.append("candle_minutes_without_ticks")
                ordered = sorted(minutes)
                gaps = [(int((b-a).total_seconds()/60)-1, a) for a,b in zip(ordered, ordered[1:])]
                if gaps:
                    n, a = max(gaps)
                    item["largest_empty_minute_gap"] = n
                    item["gap_after_msk"] = a.isoformat()
                item["tick_minutes_without_candle"] = len(minutes - set(bars))
            item["candle_minutes"] = len(bars)
        except Exception as e:
            issues.append("read_error: " + str(e))
        report[d] = item
        print(d, "PARTIAL" if item["partial"] else "FILE" if item["tick_file"] else "NO TICKS",
              "rows=", item.get("rows", 0), "missing_minutes=", item.get("candle_minutes_without_ticks", "?"),
              "issues=", ",".join(sorted(set(issues))) or "none", flush=True)
        day += dt.timedelta(days=1)
    out = ROOT / "data/download_logs/history_validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Report:", out)
    print("Coverage is not proof of tick completeness. No files changed except report.")

if __name__ == "__main__":
    main()

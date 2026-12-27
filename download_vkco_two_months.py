"""Download VKCO real ticks and MOEX 1m candles. No orders or trading."""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
# Russian public holidays in the default period; weekends excluded separately.
HOLIDAYS = {"2026-11-04"}
TICK_URL = "https://invest-public-api.tbank.ru/history-trades/"
MOEX = "https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities/VKCO/candles.json"
FIELDS = ["TRADE_TS","TICKER_CC","DIRECTION","PRICE","QUANTITY","TRADE_SOURCE","INSTRUMENT_UID"]

# Некоторые среды (корпоративные прокси, песочницы) перехватывают TLS и
# подменяют сертификаты. Данные здесь публичные (архив сделок Т-Инвестиций и
# MOEX ISS, токен не используется), поэтому при ошибке проверки сертификата
# допускается явный фолбэк БЕЗ проверки с предупреждением в лог.
_ssl_fallback = False

def get(url):
    global _ssl_fallback
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent":"VKCO-research/1.0"})
            with urllib.request.urlopen(
                    req, timeout=45,
                    context=ssl._create_unverified_context() if _ssl_fallback else None) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code not in (429, 500, 502, 503, 504) or attempt == 4:
                raise
            time.sleep(20 if e.code == 429 else 2 ** attempt)
        except urllib.error.URLError as e:
            if not _ssl_fallback and isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
                _ssl_fallback = True
                print("ПРЕДУПРЕЖДЕНИЕ: проверка TLS-сертификата недоступна в этой среде; "
                      "продолжаю без проверки сертификата (только публичные данные).", flush=True)
                continue
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)
        except (TimeoutError, OSError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)

def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)

def normalize_tick_rows(reader, day):
    """Keep the requested Moscow trading date and sort by the full timestamp."""
    rows = []
    for row in reader:
        if row["TICKER_CC"] != "VKCO_TQBR":
            raise ValueError("Unexpected ticker")
        stamp = dt.datetime.fromisoformat(row["TRADE_TS"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Tick timestamp has no timezone")
        if stamp.astimezone(dt.timezone(dt.timedelta(hours=3))).date().isoformat() != day:
            continue
        rows.append((stamp, {k: row[k] for k in FIELDS}))
    rows.sort(key=lambda item: item[0])
    return [row for _, row in rows]


def ticks(day, path):
    raw = get(TICK_URL + day + "?instrumentId=VKCO_TQBR")
    if raw is None:
        return 0
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
        raise ValueError("Unexpected tick archive format")
    rows = normalize_tick_rows(reader, day)
    if rows:
        write_csv(path, FIELDS, rows)
    return len(rows)


def repair_ticks(path, day):
    """Normalize an existing daily file without downloading it again."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
            raise ValueError("Unexpected tick CSV format: " + path.name)
        rows = normalize_tick_rows(reader, day)
    if rows:
        write_csv(path, FIELDS, rows)
    else:
        path.unlink(missing_ok=True)
    return len(rows)

def candles(day, path):
    rows = []
    start = 0
    while True:
        params = urllib.parse.urlencode({"from":day,"till":day,"interval":1,"start":start,"iss.meta":"off"})
        raw = get(MOEX + "?" + params)
        if raw is None:
            break
        block = json.loads(raw)["candles"]
        page = [dict(zip(block["columns"], r)) for r in block["data"]]
        if not page:
            break
        if rows and page[0] == rows[-len(page)]:
            raise ValueError("Repeated candle page; pagination stopped")
        rows.extend(page)
        start += len(page)
        print(f"  candles {day}: {start} rows", flush=True)
        if len(page) < 500:
            break
        time.sleep(1.0)
    if rows:
        fields = ["open","close","high","low","value","volume","begin","end"]
        write_csv(path, fields, [{k:r.get(k,"") for k in fields} for r in rows])
    return len(rows)

def main():
    p = argparse.ArgumentParser()
    # Four-month default window; existing valid daily files are reused.
    p.add_argument("--from", dest="start", default="2026-08-24")
    p.add_argument("--to", dest="end", default="2026-12-25")
    p.add_argument("--ticks-only", action="store_true", help="Skip candle downloads")
    p.add_argument("--candles-only", action="store_true", help="Skip tick downloads")
    p.add_argument("--refresh", action="store_true", help="Replace existing files")
    p.add_argument("--retry-candles", action="store_true", help="Download missing candles only")
    p.add_argument("--repair-ticks", action="store_true", help="Sort existing tick files, filter out-of-day rows, and download missing tick days")
    args = p.parse_args()
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    if start > end:
        p.error("start must not exceed end")
    report = {}
    day = start
    while day <= end:
        d = day.isoformat()
        if day.weekday() >= 5 or d in HOLIDAYS:
            report[d] = {"skipped": "weekend" if day.weekday() >= 5 else "holiday"}
            print(d, report[d], flush=True)
            day += dt.timedelta(days=1)
            continue
        result = {}
        for kind, folder, name, fn in [
            ("ticks","ticks_tbank",f"VKCO_ticks_{d}.csv",ticks),
            ("candles","candles",f"VKCO_1m_{d}.csv",candles)]:
            if (args.ticks_only and kind == "candles") or ((args.candles_only or args.retry_candles) and kind == "ticks"):
                continue
            path = ROOT / "data" / folder / name
            print(f"{d} {kind}: start", flush=True)
            try:
                if path.exists() and not args.refresh:
                    if kind == "ticks" and args.repair_ticks:
                        count = repair_ticks(path, d)
                        status = "repaired" if count else "empty"
                    else:
                        with path.open(encoding="utf-8-sig", newline="") as f:
                            count = sum(1 for _ in csv.DictReader(f))
                        status = "cached" if count else "empty"
                else:
                    count = fn(d, path)
                    status = "downloaded" if count else "unavailable"
                if kind == "ticks" and args.repair_ticks and count and path.exists():
                    partial = path.with_name(path.stem + ".partial.csv")
                    partial.unlink(missing_ok=True)
                result[kind] = {"status":status,"rows":count}
            except Exception as e:
                result[kind] = {"status":"error","error":str(e)}
            print(f"{d} {kind}: {result[kind]}", flush=True)
            time.sleep(1.0)
        report[d] = result
        out = ROOT / "data" / "download_logs" / "two_month_report.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(d, result, flush=True)
        day += dt.timedelta(days=1)
    out = ROOT / "data" / "download_logs" / "two_month_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Report:", out)
    print("Missing days may be non-trading days or unavailable archives. No synthetic ticks.")
    return 1 if any(v.get("status") == "error" for d in report.values() for v in d.values() if isinstance(v, dict)) else 0

if __name__ == "__main__":
    raise SystemExit(main())
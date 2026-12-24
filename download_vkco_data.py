
import truststore
truststore.inject_into_ssl()

import csv
import json
import sys
import time
from pathlib import Path
import requests


BASE = "https://iss.moex.com/iss"
SECURITY = "VKCO"
BOARD = "TQBR"
DATES = ["2026-12-21", "2026-12-22", "2026-12-23"]

ROOT = Path(__file__).resolve().parent
CANDLES_DIR = ROOT / "data" / "candles"
TICKS_DIR = ROOT / "data" / "ticks"
LOG_DIR = ROOT / "data" / "download_logs"

LIMIT = 500
TIMEOUT = 30

session = requests.Session()
session.headers.update({
    "User-Agent": "VKCO-Historical-Research-Downloader/1.0"
})


def get_json(url, params):
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def extract_block(payload, block_name):
    block = payload.get(block_name)
    if not block:
        return [], []

    columns = block.get("columns", [])
    rows = block.get("data", [])

    return columns, [
        dict(zip(columns, row))
        for row in rows
    ]


def save_csv(path, rows):
    if not rows:
        return 0

    # Объединяем поля, если состав записей различается.
    fields = list(dict.fromkeys(
        key for row in rows for key in row.keys()
    ))

    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    return len(rows)


def download_candles(day):
    url = (
        f"{BASE}/engines/stock/markets/shares/"
        f"boards/{BOARD}/securities/{SECURITY}/candles.json"
    )

    all_rows = []
    start = 0

    while True:
        payload = get_json(url, {
            "from": day,
            "till": day,
            "interval": 1,
            "start": start,
            "limit": LIMIT,
        })

        _, rows = extract_block(payload, "candles")

        if not rows:
            break

        all_rows.extend(rows)
        start += len(rows)

        if len(rows) < LIMIT:
            break

        time.sleep(0.15)

    path = CANDLES_DIR / f"{SECURITY}_1m_{day}.csv"
    count = save_csv(path, all_rows)

    print(f"  Свечи: {count} -> {path.relative_to(ROOT)}")
    return count


def download_ticks(day):
    # Архивный endpoint. Доступность исторических сделок
    # зависит от прав доступа MOEX ISS.
    url = (
        f"{BASE}/history/engines/stock/markets/shares/"
        f"boards/{BOARD}/securities/{SECURITY}/trades.json"
    )

    all_rows = []
    start = 0

    while True:
        payload = get_json(url, {
            "from": day,
            "till": day,
            "start": start,
            "limit": LIMIT,
        })

        _, rows = extract_block(payload, "trades")

        if not rows:
            break

        # Строго отбрасываем записи не за нужную дату.
        rows = [
            row for row in rows
            if str(row.get("TRADEDATE", day))[:10] == day
        ]

        if not rows:
            break

        all_rows.extend(rows)
        start += LIMIT
        time.sleep(0.15)

    if not all_rows:
        print(
            f"  ТИКИ: за {day} не получены. "
            "Возможно, исторический архив требует подписку."
        )
        return 0

    # Сортировка по времени и номеру сделки.
    all_rows.sort(key=lambda r: (
        str(r.get("TRADETIME", "")),
        str(r.get("TRADENO", ""))
    ))

    path = TICKS_DIR / f"{SECURITY}_ticks_{day}.csv"
    count = save_csv(path, all_rows)

    print(f"  Тики: {count} -> {path.relative_to(ROOT)}")
    return count


def main():
    CANDLES_DIR.mkdir(parents=True, exist_ok=True)
    TICKS_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    report = {
        "security": SECURITY,
        "board": BOARD,
        "dates": {},
    }

    print("Загрузка VKCO с MOEX ISS")
    print("Период: 21–23 декабря 2026")
    print()

    for day in DATES:
        print(day)

        day_result = {
            "candles": 0,
            "ticks": 0,
            "errors": [],
        }

        try:
            day_result["candles"] = download_candles(day)
        except Exception as exc:
            message = f"Candles error: {exc}"
            day_result["errors"].append(message)
            print(" ", message)

        try:
            day_result["ticks"] = download_ticks(day)
        except Exception as exc:
            message = f"Ticks error: {exc}"
            day_result["errors"].append(message)
            print(" ", message)

        report["dates"][day] = day_result
        print()

    report_path = LOG_DIR / "download_report.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    total_candles = sum(
        x["candles"] for x in report["dates"].values()
    )
    total_ticks = sum(
        x["ticks"] for x in report["dates"].values()
    )

    print("=" * 55)
    print(f"Всего минутных свечей: {total_candles}")
    print(f"Всего реальных сделок: {total_ticks}")
    print(f"Отчёт: {report_path.relative_to(ROOT)}")

    if total_ticks == 0:
        print()
        print("ВНИМАНИЕ: тиковые данные не получены.")
        print("Не запускай INTRABAR-тест без реальных тиков.")
        return 2

    if total_candles == 0:
        print("ОШИБКА: не получены минутные свечи.")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())

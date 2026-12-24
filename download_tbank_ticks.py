
import truststore
truststore.inject_into_ssl()

import requests
from pathlib import Path
from datetime import datetime
import gzip

DATES = [
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
]

INSTRUMENT = "VKCO_TQBR"

OUT = Path("data/ticks_tbank")
OUT.mkdir(parents=True, exist_ok=True)

BASE = "https://invest-public-api.tbank.ru/history-trades"

session = requests.Session()

for day in DATES:
    url = f"{BASE}/{day}"
    params = {"instrumentId": INSTRUMENT}

    print(f"\n{day}: загрузка...")

    try:
        response = session.get(
            url,
            params=params,
            timeout=120
        )

        print("HTTP:", response.status_code)

        if response.status_code == 404:
            print("Архив за дату не найден.")
            continue

        response.raise_for_status()

        content = response.content

        if not content:
            print("Пустой ответ.")
            continue

        # Сервис может отдавать gzip-архив.
        if content[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(content)
                suffix = ".csv"
            except Exception:
                raw = content
                suffix = ".csv.gz"
        else:
            raw = content
            suffix = ".csv"

        if len(raw) < 100:
            print("Ответ слишком мал, возможна ошибка API:")
            print(raw[:500].decode("utf-8", errors="replace"))
            continue

        path = OUT / f"VKCO_ticks_{day}{suffix}"
        path.write_bytes(raw)

        print("Сохранено:", path)
        print("Размер:", len(raw), "байт")
        print("Первые строки:")
        print(raw[:300].decode("utf-8", errors="replace"))

    except Exception as exc:
        print("ОШИБКА:", repr(exc))

print("\nЗагрузка завершена.")

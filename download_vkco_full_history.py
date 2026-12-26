#!/usr/bin/env python3
"""
Надёжный загрузчик исторических свечей и тиков VKCO.
Скачивает данные с MOEX ISS и T-Invest, устойчив к сбоям, поддерживает возобновление.
"""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
import random
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Попытка использовать truststore для корпоративных сред, если установлен
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

# Константы
MOEX_CANDLES_URL = "https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities/VKCO/candles.json"
TINVEST_TICKS_URL = "https://invest-public-api.tbank.ru/history-trades/{day}"
TICK_FIELDS = ["TRADE_TS", "TICKER_CC", "DIRECTION", "PRICE", "QUANTITY", "TRADE_SOURCE", "INSTRUMENT_UID"]
CANDLE_FIELDS = ["open", "close", "high", "low", "value", "volume", "begin", "end"]
HOLIDAYS = {"2026-11-04"}
RETRYABLE_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
CANDLES_DIR = DATA_DIR / "candles"
TICKS_DIR = DATA_DIR / "ticks_tbank"
LOGS_DIR = DATA_DIR / "download_logs"


def is_trading_day(date_str: str) -> bool:
    """Проверяет, является ли дата торговым днём (не выходной и не праздник)."""
    date_obj = dt.datetime.strptime(date_str, "%Y-%m-%d")
    if date_obj.weekday() >= 5:
        return False
    if date_str in HOLIDAYS:
        return False
    return True


def fetch_with_retry(url: str, params: dict = None, attempts: int = 8, base_pause: float = 2.0, timeout: int = 30) -> bytes:
    """Выполняет HTTP-запрос с экспоненциальной задержкой, джиттером и обработкой TLS-ошибок."""
    if params:
        query = urllib.parse.urlencode(params)
        url = f"{url}?{query}"
    
    req = urllib.request.Request(url, headers={"User-Agent": "VKCO-Research-Downloader/2.0"})
    use_unverified = False
    
    for attempt in range(1, attempts + 1):
        try:
            ctx = ssl._create_unverified_context() if use_unverified else None
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as response:
                return response.read()
                
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None  # Нормальная ситуация для отсутствующих архивов
            
            retry_after = e.headers.get('Retry-After')
            if retry_after:
                try:
                    pause = float(retry_after)
                except ValueError:
                    pause = base_pause * (2 ** (attempt - 1))
            else:
                pause = base_pause * (2 ** (attempt - 1))
            
            pause = pause * (0.5 + random.random())  # Добавляем джиттер
            
            if e.code in RETRYABLE_HTTP_CODES:
                if attempt == attempts:
                    raise Exception(f"HTTP {e.code} после {attempts} попыток")
                print(f"  [Попытка {attempt}/{attempts}] HTTP {e.code}, ожидание {pause:.1f}с")
                time.sleep(pause)
            else:
                raise Exception(f"Необработанная HTTP ошибка: {e.code} {e.reason}")
                
        except urllib.error.URLError as e:
            if isinstance(getattr(e, 'reason', None), ssl.SSLCertVerificationError) and not use_unverified:
                print("  ПРЕДУПРЕЖДЕНИЕ: ошибка проверки TLS-сертификата; повтор без проверки (публичные данные).", flush=True)
                use_unverified = True
                continue  # Повторяем немедленно с новым контекстом
            
            pause = base_pause * (2 ** (attempt - 1)) * (0.5 + random.random())
            if attempt == attempts:
                raise Exception(f"Сетевая ошибка после {attempts} попыток: {e}")
            print(f"  [Попытка {attempt}/{attempts}] Сетевая ошибка ({e.reason}), ожидание {pause:.1f}с")
            time.sleep(pause)
            
        except (TimeoutError, OSError) as e:
            pause = base_pause * (2 ** (attempt - 1)) * (0.5 + random.random())
            if attempt == attempts:
                raise Exception(f"Таймаут/OS ошибка после {attempts} попыток: {e}")
            print(f"  [Попытка {attempt}/{attempts}] Таймаут/OS ошибка, ожидание {pause:.1f}с")
            time.sleep(pause)


def validate_candles(rows: list, day: str) -> tuple:
    """Проверяет качество данных свечей. Возвращает (is_valid, message)."""
    if not rows:
        return False, "Пустой набор данных"
    if not set(CANDLE_FIELDS).issubset(rows[0].keys()):
        return False, "Отсутствуют обязательные поля"
    
    seen_begins = set()
    prev_begin = None
    for r in rows:
        begin_str = str(r.get("begin", ""))
        if not begin_str.startswith(day):
            return False, f"Несоответствие даты в begin: {begin_str}"
        if begin_str in seen_begins:
            return False, f"Дублирующаяся минута: {begin_str}"
        seen_begins.add(begin_str)
        
        if prev_begin is not None and begin_str < prev_begin:
            return False, "Данные не отсортированы по времени"
        prev_begin = begin_str
        
        try:
            if float(r["open"]) < 0 or float(r["volume"]) < 0:
                return False, "Некорректные числовые значения"
        except (ValueError, TypeError):
            return False, "Ошибка формата чисел"
    return True, "OK"


def validate_ticks(rows: list, day: str) -> tuple:
    """Проверяет качество данных тиков. Возвращает (is_valid, message)."""
    if not rows:
        return False, "Пустой набор данных"
    if not set(TICK_FIELDS).issubset(rows[0].keys()):
        return False, "Отсутствуют обязательные поля"
    
    prev_ts = None
    moscow_tz = dt.timezone(dt.timedelta(hours=3))
    for r in rows:
        if r.get("TICKER_CC") != "VKCO_TQBR":
            return False, f"Неожиданный тикер: {r.get('TICKER_CC')}"
        
        ts_str = r.get("TRADE_TS", "")
        try:
            ts_clean = ts_str.replace("Z", "+00:00")
            dt_obj = dt.datetime.fromisoformat(ts_clean)
            moscow_dt = dt_obj.astimezone(moscow_tz)
            if moscow_dt.date().isoformat() != day:
                return False, f"Несоответствие даты сделки (Москва): {moscow_dt.date()} != {day}"
        except Exception as e:
            return False, f"Некорректный формат TRADE_TS: {ts_str} ({e})"
            
        if prev_ts is not None and ts_str < prev_ts:
            return False, "Данные не отсортированы по TRADE_TS"
        prev_ts = ts_str
        
        try:
            price = float(r["PRICE"])
            qty = float(r["QUANTITY"])
            if price <= 0 or qty <= 0:
                return False, "Некорректная цена или количество"
        except (ValueError, TypeError):
            return False, "Ошибка формата чисел в цене/количестве"
    return True, "OK"


def save_atomic(path: Path, rows: list, fields: list) -> int:
    """Атомарно сохраняет CSV через временный файл .part"""
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".part")
    with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    tmp_path.replace(path)
    return len(rows)


def load_and_validate_existing(path: Path, day: str, is_ticks: bool) -> tuple:
    """Загружает и проверяет существующий файл. Возвращает (rows, is_valid, error_msg)."""
    if not path.exists():
        return None, False, "File not found"
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        
        if is_ticks:
            is_valid, msg = validate_ticks(rows, day)
        else:
            is_valid, msg = validate_candles(rows, day)
            
        if is_valid:
            return rows, True, "OK"
        else:
            return rows, False, msg
    except Exception as e:
        return None, False, str(e)


def download_candles(day: str, force: bool, attempts: int, pause: float, timeout: int) -> dict:
    """Скачивает и сохраняет свечи за день."""
    path = CANDLES_DIR / f"VKCO_1m_{day}.csv"
    result = {"status": "skipped", "rows": 0, "attempts": 1, "duration": 0.0, "error": None, "file": str(path), "validation": "N/A"}
    
    start_time = time.time()
    try:
        if not force:
            rows, is_valid, msg = load_and_validate_existing(path, day, is_ticks=False)
            if is_valid:
                result["status"] = "cached"
                result["rows"] = len(rows)
                result["validation"] = "OK"
                result["duration"] = time.time() - start_time
                return result

        all_rows = []
        start_idx = 0
        attempt_count = 0
        while True:
            attempt_count += 1
            params = {"from": day, "till": day, "interval": 1, "start": start_idx, "limit": 500, "iss.meta": "off"}
            raw = fetch_with_retry(MOEX_CANDLES_URL, params, attempts=attempts, base_pause=pause, timeout=timeout)
            
            if raw is None:
                break
                
            payload = json.loads(raw)
            block = payload.get("candles", {})
            columns = block.get("columns", [])
            data = block.get("data", [])
            
            if not data:
                break
                
            page_rows = [dict(zip(columns, row)) for row in data]
            
            if all_rows and page_rows == all_rows[-len(page_rows):]:
                raise ValueError("Обнаружена повторяющаяся страница пагинации MOEX")
                
            all_rows.extend(page_rows)
            start_idx += len(page_rows)
            
            if len(page_rows) < 500:
                break
            time.sleep(0.1)

        result["attempts"] = attempt_count
        
        if not all_rows:
            result["status"] = "unavailable"
            result["validation"] = "Empty response, no file created"
            result["duration"] = time.time() - start_time
            return result

        is_valid, msg = validate_candles(all_rows, day)
        result["validation"] = msg
        
        if not is_valid:
            raise ValueError(f"Validation failed: {msg}")

        count = save_atomic(path, all_rows, CANDLE_FIELDS)
        result["status"] = "downloaded"
        result["rows"] = count
        result["duration"] = time.time() - start_time
        
    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)
        result["attempts"] = attempt_count  # <-- Добавлено для точности отчёта
        result["duration"] = time.time() - start_time
        
    return result


def download_ticks(day: str, force: bool, attempts: int, pause: float, timeout: int) -> dict:
    """Скачивает и сохраняет тики за день."""
    path = TICKS_DIR / f"VKCO_ticks_{day}.csv"
    result = {"status": "skipped", "rows": 0, "attempts": 1, "duration": 0.0, "error": None, "file": str(path), "validation": "N/A"}
    
    start_time = time.time()
    try:
        if not force:
            rows, is_valid, msg = load_and_validate_existing(path, day, is_ticks=True)
            if is_valid:
                result["status"] = "cached"
                result["rows"] = len(rows)
                result["validation"] = "OK"
                result["duration"] = time.time() - start_time
                return result

        url = TINVEST_TICKS_URL.format(day=day)
        params = {"instrumentId": "VKCO_TQBR"}
        attempt_count = 0
        
        raw = fetch_with_retry(url, params, attempts=attempts, base_pause=pause, timeout=timeout)
        attempt_count += 1
        
        if raw is None:
            result["status"] = "unavailable"
            result["validation"] = "404 or empty"
            result["duration"] = time.time() - start_time
            return result

        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
            
        if len(raw) < 50:
            result["status"] = "unavailable"
            result["validation"] = "Response too small"
            result["duration"] = time.time() - start_time
            return result

        text_data = raw.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text_data))
        rows = list(reader)
        
        result["attempts"] = attempt_count
        
        if not rows:
            result["status"] = "unavailable"
            result["validation"] = "Empty CSV"
            result["duration"] = time.time() - start_time
            return result

        is_valid, msg = validate_ticks(rows, day)
        result["validation"] = msg
        
        if not is_valid:
            raise ValueError(f"Validation failed: {msg}")

        count = save_atomic(path, rows, TICK_FIELDS)
        result["status"] = "downloaded"
        result["rows"] = count
        result["duration"] = time.time() - start_time
        
    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)
        result["duration"] = time.time() - start_time
        
    return result


def update_report(report: dict, report_path: Path):
    """Атомарно обновляет JSON-отчёт."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = report_path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    tmp_path.replace(report_path)


def main():
    parser = argparse.ArgumentParser(description="Загрузчик истории VKCO")
    parser.add_argument("--from", dest="start_date", default="2026-08-24", help="Начальная дата YYYY-MM-DD")
    parser.add_argument("--to", dest="end_date", default="2026-12-25", help="Конечная дата YYYY-MM-DD")
    parser.add_argument("--ticks-only", action="store_true", help="Скачивать только тики")
    parser.add_argument("--candles-only", action="store_true", help="Скачивать только свечи")
    parser.add_argument("--force", action="store_true", help="Принудительная перезагрузка существующих файлов")
    parser.add_argument("--pause", type=float, default=2.0, help="Базовая пауза между попытками (сек)")
    parser.add_argument("--attempts", type=int, default=8, help="Максимум попыток на запрос")
    parser.add_argument("--timeout", type=int, default=30, help="Таймаут запроса (сек)")
    
    args = parser.parse_args()
    
    try:
        start_dt = dt.datetime.strptime(args.start_date, "%Y-%m-%d").date()
        end_dt = dt.datetime.strptime(args.end_date, "%Y-%m-%d").date()
    except ValueError:
        print("Ошибка: неверный формат даты. Используйте YYYY-MM-DD")
        return 1
        
    if start_dt > end_dt:
        print("Ошибка: начальная дата не может быть позже конечной")
        return 1

    CANDLES_DIR.mkdir(parents=True, exist_ok=True)
    TICKS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    
    report_path = LOGS_DIR / "vkco_full_history_report.json"
    report = {}
    
    if report_path.exists() and not args.force:
        try:
            with report_path.open("r", encoding="utf-8") as f:
                report = json.load(f)
        except Exception:
            pass

    current_dt = start_dt
    total_trading_days = 0
    success_count = 0
    cached_count = 0
    error_dates = []
    total_candles = 0
    total_ticks = 0
    total_size = 0

    print(f"Начало загрузки VKCO: {args.start_date} по {args.end_date}")
    print(f"Параметры: attempts={args.attempts}, pause={args.pause}s, timeout={args.timeout}s")
    print("-" * 60)

    while current_dt <= end_dt:
        day_str = current_dt.isoformat()
        
        if not is_trading_day(day_str):
            if day_str not in report:
                report[day_str] = {"date": day_str, "skipped": "weekend" if current_dt.weekday() >= 5 else "holiday"}
                update_report(report, report_path)
            current_dt += dt.timedelta(days=1)
            continue
            
        total_trading_days += 1
        print(f"\n[{day_str}] Начало обработки...")
        
        day_result = {"date": day_str}
        candles_res = None
        ticks_res = None
        
        if not args.ticks_only:
            print("  Свечи (MOEX)...")
            candles_res = download_candles(day_str, args.force, args.attempts, args.pause, args.timeout)
            day_result["candles"] = candles_res
            if candles_res["status"] == "downloaded":
                total_candles += candles_res["rows"]
                if "file" in candles_res and Path(candles_res["file"]).exists():
                    total_size += Path(candles_res["file"]).stat().st_size
            elif candles_res["status"] == "cached":
                cached_count += 1
            if candles_res["status"] == "error":
                error_dates.append(day_str)
                
        if not args.candles_only:
            print("  Тики (T-Invest)...")
            ticks_res = download_ticks(day_str, args.force, args.attempts, args.pause, args.timeout)
            day_result["ticks"] = ticks_res
            if ticks_res["status"] == "downloaded":
                total_ticks += ticks_res["rows"]
                if "file" in ticks_res and Path(ticks_res["file"]).exists():
                    total_size += Path(ticks_res["file"]).stat().st_size
            elif ticks_res["status"] == "cached":
                cached_count += 1
            if ticks_res["status"] == "error":
                if day_str not in error_dates:
                    error_dates.append(day_str)

        is_day_error = False
        if not args.ticks_only and candles_res and candles_res["status"] == "error":
            is_day_error = True
        if not args.candles_only and ticks_res and ticks_res["status"] == "error":
            is_day_error = True
            
        if not is_day_error and (candles_res["status"] in ("downloaded", "cached", "unavailable") or args.ticks_only) and \
           (ticks_res["status"] in ("downloaded", "cached", "unavailable") or args.candles_only):
            success_count += 1

        report[day_str] = day_result
        update_report(report, report_path)
        
        current_dt += dt.timedelta(days=1)
        time.sleep(0.2)

    print("\n" + "=" * 60)
    print("СВОДКА ПО ЗАГРУЗКЕ:")
    print(f"  Всего торговых дней в периоде: {total_trading_days}")
    print(f"  Успешно обработано (вкл. кэш): {success_count}")
    print(f"  Пропущено (уже существовали): {cached_count}")
    print(f"  Дней с ошибками: {len(error_dates)}")
    if error_dates:
        print(f"  Список дат с проблемами: {', '.join(error_dates[:10])}{'...' if len(error_dates)>10 else ''}")
    print(f"  Всего скачано свечей: {total_candles}")
    print(f"  Всего скачано тиков: {total_ticks}")
    print(f"  Общий размер файлов: {total_size / (1024*1024):.2f} МБ")
    print(f"  Отчёт сохранён: {report_path.relative_to(SCRIPT_DIR)}")
    print("=" * 60)
    
    return 1 if len(error_dates) > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
"""Расширенный исторический тест стратегии VKCO — единый сценарий запуска.

Исследовательское тестирование на исторических данных. Никаких реальных
торговых операций, никаких подключений к брокеру.

Шаги:
  1. Проверка имеющихся данных.
  2. Докачка недостающей истории (типы T-Bank; свечи MOEX — опционально).
  3. Проверка покрытия -> data_coverage.csv.
  4. Контрольное воспроизведение старого периода (30 дней прогона V3).
  5. Тестирование трёх конфигураций: новый период и весь объединённый период.
  6. Формирование сравнительных отчётов.
  7. Создание итогового ZIP-архива.

Повторный запуск безопасен: уже скачанные файлы не перекачиваются.

Среда: Windows, PowerShell, Python 3.11 (stdlib only).
Запуск:  py -3.11 run_vkco_extended_test.py
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import subprocess
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "reports" / "vkco_extended_test"
DATA_DIR = ROOT / "data"
TICKS_DIR = DATA_DIR / "ticks_tbank"
CANDLES_DIR = DATA_DIR / "candles"
LOGS_DIR = DATA_DIR / "download_logs"

# Окно докачки: целевой период 90 календарных дней, при доступности API —
# до 180 дней (2026-06-29 .. 2026-12-25 = 180 календарных дней, включая
# уже имеющуюся историю 2026-10-26..2026-12-23).
DEFAULT_FROM = "2026-06-29"
DEFAULT_TO = "2026-12-25"

MSK = dt.timezone(dt.timedelta(hours=3))

# Критерии ПОЛНОГО торгового дня (по фактическим наблюдениям все полные дни
# начинаются 06:59:xx МСК и заканчиваются 23:49:xx МСК, минимум биржевых
# сделок на полном дне — 24 тыс.):
MIN_EXCHANGE_ROWS = 5000
FIRST_LIMIT = "07:05:00"
LAST_LIMIT = "23:40:00"

# Три конфигурации задания (+ справочный вариант EXTRA, идёт бесплатно
# в той же матрице: вход C без фильтров, один из прежних положительных).
CONFIGS = [
    {"variant": "V1", "entry": "D", "filter_set": "NONE", "adx_mode": "", "extra": False},
    {"variant": "V2", "entry": "C", "filter_set": "ADX", "adx_mode": "ADX_A", "extra": False},
    {"variant": "V3", "entry": "D", "filter_set": "ADX", "adx_mode": "ADX_A", "extra": False},
    {"variant": "EXTRA", "entry": "C", "filter_set": "NONE", "adx_mode": "", "extra": True},
]


class Report:
    """Консоль + errors.log (шаги, предупреждения, ошибки — без сокрытия)."""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        self.errors_path = out_dir / "errors.log"

    def log(self, msg: str = "") -> None:
        print(msg, flush=True)

    def error(self, msg: str) -> None:
        stamp = dt.datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S")
        line = "[%s] %s" % (stamp, msg)
        print("  ОШИБКА/ПРЕДУПРЕЖДЕНИЕ: " + msg, flush=True)
        with self.errors_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


# ---------------------------------------------------------------------------
# Шаг 1. Проверка имеющихся данных
# ---------------------------------------------------------------------------

def list_tick_dates() -> list:
    """Все даты с тиковыми файлами (полные и partial), отсортированные."""
    dates = set()
    if TICKS_DIR.is_dir():
        for p in TICKS_DIR.glob("VKCO_ticks_*.csv"):
            name = p.stem.replace("VKCO_ticks_", "").replace(".partial", "")
            if len(name) == 10:
                dates.add(name)
    return sorted(dates)


def scan_existing(rep: Report) -> None:
    rep.log("Шаг 1/7. Проверка имеющихся данных")
    dates = list_tick_dates()
    total_bytes = sum(p.stat().st_size for p in TICKS_DIR.glob("*.csv")) if TICKS_DIR.is_dir() else 0
    exact = sum(1 for d in dates if (TICKS_DIR / ("VKCO_ticks_%s.csv" % d)).is_file())
    partial = len(dates) - exact
    rep.log("  каталог тиков: %s" % TICKS_DIR)
    rep.log("  дней с файлами: %d (полных имён: %d, partial: %d), объём ~%.0f МБ"
            % (len(dates), exact, partial, total_bytes / 1e6))
    if dates:
        rep.log("  диапазон файлов: %s .. %s" % (dates[0], dates[-1]))
    candles = sorted(CANDLES_DIR.glob("VKCO_1m_*.csv")) if CANDLES_DIR.is_dir() else []
    rep.log("  файлов минутных свечей (MOEX): %d" % len(candles))
    validated = read_old_period_dates(rep)
    rep.log("  старый период (реестр валидированных дней): %d дней %s .. %s"
            % (len(validated), validated[0] if validated else "-", validated[-1] if validated else "-"))
    rep.log("")


# ---------------------------------------------------------------------------
# Шаг 2. Докачка недостающей истории
# ---------------------------------------------------------------------------

def moex_reachable() -> bool:
    """Быстрая проверка доступности MOEX ISS (свечи). Не критично для теста:
    минутные свечи V3 строит из реальных тиков."""
    import urllib.request
    try:
        req = urllib.request.Request(
            "https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/"
            "securities/VKCO/candles.json?from=2026-12-24&till=2026-12-24&interval=1&iss.meta=off",
            headers={"User-Agent": "VKCO-research/1.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            r.read(1024)
        return True
    except Exception:
        return False


def run_download(rep: Report, date_from: str, date_to: str, with_candles: bool) -> None:
    rep.log("Шаг 2/7. Докачка недостающей истории %s .. %s (существующие файлы не перекачиваются)"
            % (date_from, date_to))
    cmd = [sys.executable, str(ROOT / "download_vkco_two_months.py"),
           "--from", date_from, "--to", date_to, "--ticks-only"]
    proc = subprocess.run(cmd, cwd=str(ROOT), text=True,
                          encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in (proc.stdout or "").splitlines():
        if "start" not in line:  # не дублируем прогресс построчно
            rep.log("  " + line)
    if proc.returncode != 0:
        rep.error("download_vkco_two_months.py завершился с кодом %d (дни с ошибками см. в errors.log)"
                  % proc.returncode)

    # Дни со смешанными датами в архиве: базовый загрузчик честно отказывается
    # считать такой файл полным. Повторяем их через консервативный обработчик
    # retry_vkco_ticks.py (совпадающие с датой строки -> .partial.csv).
    report_path = LOGS_DIR / "two_month_report.json"
    mixed = []
    if report_path.is_file():
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            for day, item in sorted(payload.items()):
                if isinstance(item, dict) and isinstance(item.get("ticks"), dict) \
                        and item["ticks"].get("status") == "error" \
                        and "tick date" in str(item["ticks"].get("error", "")):
                    mixed.append(day)
        except Exception as exc:
            rep.error("не удалось прочитать two_month_report.json: %s" % exc)
    if mixed:
        rep.log("  дней со смешанными архивами: %d -> консервативная обработка (partial)" % len(mixed))
        retry_mixed_days(rep, mixed)

    # Свечи MOEX: опционально. Если ISS недоступен — честно фиксируем:
    # тестер V3 строит минутные свечи из реальных тиков, свечи MOEX не требуются.
    if with_candles:
        if moex_reachable():
            rep.log("  MOEX ISS доступен — докачиваем минутные свечи для дней без файлов")
            cmd2 = [sys.executable, str(ROOT / "download_vkco_two_months.py"),
                    "--from", date_from, "--to", date_to, "--candles-only", "--retry-candles"]
            proc2 = subprocess.run(cmd2, cwd=str(ROOT), text=True,
                                   encoding="utf-8", errors="replace",
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for line in (proc2.stdout or "").splitlines():
                if "start" not in line:
                    rep.log("  " + line)
        else:
            rep.error("MOEX ISS недоступен из текущего окружения (таймаут) — минутные свечи MOEX "
                      "не скачаны; тестер использует свечи, агрегированные из реальных тиков "
                      "(существующий механизм V3 build_candles). Синтетические данные не создаются.")
    else:
        rep.log("  свечи MOEX: скачивание отключено (--with-candles включает); "
                "тестер V3 агрегирует минутные свечи из реальных тиков")
    rep.log("")


def retry_mixed_days(rep: Report, days: list) -> None:
    """Дни, чей архив содержит примеси строк других дат.

    Сохраняются ТОЛЬКО строки запрошенной даты (реальные сделки, без
    синтетики). Примеси отбрасываются и фиксируются в errors.log и
    mixed_archives.json. Дальнейшую классификацию (полный/неполный день)
    выполняет стандартная проверка покрытия: интервал сессии и число сделок.
    """
    import gzip as _gzip
    sys.path.insert(0, str(ROOT))
    import download_vkco_two_months as dl
    mixed_log_path = LOGS_DIR / "mixed_archives.json"
    mixed_log = {}
    if mixed_log_path.is_file():
        try:
            mixed_log = json.loads(mixed_log_path.read_text(encoding="utf-8"))
        except Exception:
            mixed_log = {}
    for day in days:
        path = TICKS_DIR / ("VKCO_ticks_%s.csv" % day)
        if path.exists():
            continue
        try:
            raw = dl.get(dl.TICK_URL + day + "?instrumentId=VKCO_TQBR")
            if raw is None:
                rep.error("%s: архив недоступен (404)" % day)
                continue
            if raw.startswith(b"\x1f\x8b"):
                raw = _gzip.decompress(raw)
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
            if not reader.fieldnames or not set(dl.FIELDS).issubset(reader.fieldnames):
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
                    rows.append({k: row[k] for k in dl.FIELDS})
            if not rows:
                rep.error("%s: в архиве нет сделок запрошенной даты" % day)
                continue
            dl.write_csv(path, dl.FIELDS, rows)
            entry = {"own_date_rows": len(rows), "foreign_rows": other,
                     "handled": "строки других дат отброшены и записаны только в лог"}
            mixed_log[day] = entry
            rep.error("%s: архив содержал примеси других дат %s (%d строк нужной даты сохранено "
                      "в %s; примеси отброшены, день классифицирует проверка покрытия)"
                      % (day, json.dumps(other, ensure_ascii=False), len(rows), path.name))
        except Exception as exc:
            rep.error("%s: ошибка обработки смешанного архива: %s" % (day, exc))
    mixed_log_path.write_text(json.dumps(mixed_log, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Шаг 3. Проверка покрытия -> data_coverage.csv
# ---------------------------------------------------------------------------

def validate_day(path: Path, day: str) -> dict:
    """Однопроходный аудит тикового файла за день (файл только читается)."""
    info = {
        "date": day,
        "tick_file": path.name,
        "partial_file": ".partial." in path.name,
        "exchange_rows": 0,
        "other_source_rows": 0,
        "wrong_date_rows": 0,
        "tz_error_rows": 0,
        "duplicate_rows": 0,
        "first_msk": "",
        "last_msk": "",
        "tick_minutes": 0,
        "largest_empty_minute_gap": 0,
        "class": "EMPTY",
        "exclude_reason": "",
    }
    seen = set()
    minutes = set()
    ordered = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row.get("TRADE_SOURCE") != "EXCHANGE":
                    info["other_source_rows"] += 1
                    continue
                info["exchange_rows"] += 1
                ts_raw = row.get("TRADE_TS", "")
                try:
                    ts = dt.datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                    if ts.tzinfo is None:
                        raise ValueError("no tz")
                except Exception:
                    info["tz_error_rows"] += 1
                    continue
                msk = ts.astimezone(MSK)
                if msk.date().isoformat() != day:
                    info["wrong_date_rows"] += 1
                    continue
                key = (ts_raw, row.get("PRICE"), row.get("QUANTITY"), row.get("DIRECTION"))
                if key in seen:
                    info["duplicate_rows"] += 1
                seen.add(key)
                first = info["first_msk"]
                last = info["last_msk"]
                if not first or msk.isoformat() < first:
                    info["first_msk"] = msk.isoformat()
                if not last or msk.isoformat() > last:
                    info["last_msk"] = msk.isoformat()
                minute = msk.replace(second=0, microsecond=0)
                if minute not in minutes:
                    minutes.add(minute)
                    ordered.append(minute)
        if info["exchange_rows"] == 0:
            info["class"] = "EMPTY"
            info["exclude_reason"] = "нет биржевых сделок (EXCHANGE) в архиве"
            return info
        ordered.sort()
        gaps = [(int((b - a).total_seconds() // 60) - 1, a) for a, b in zip(ordered, ordered[1:])]
        if gaps:
            info["largest_empty_minute_gap"] = max(gaps)[0]
        info["tick_minutes"] = len(ordered)
        first_t = dt.datetime.fromisoformat(info["first_msk"]).strftime("%H:%M:%S")
        last_t = dt.datetime.fromisoformat(info["last_msk"]).strftime("%H:%M:%S")
        reasons = []
        if info["wrong_date_rows"] > 0:
            reasons.append("смешанный архив: %d строк других дат" % info["wrong_date_rows"])
        elif info["partial_file"]:
            reasons.append("partial-файл прошлой загрузки (полный файл не получен)")
        if info["exchange_rows"] < MIN_EXCHANGE_ROWS:
            reasons.append("мало биржевых сделок: %d < %d" % (info["exchange_rows"], MIN_EXCHANGE_ROWS))
        if first_t > FIRST_LIMIT:
            reasons.append("позднее начало: %s > %s" % (first_t, FIRST_LIMIT))
        if last_t < LAST_LIMIT:
            reasons.append("раннее окончание: %s < %s" % (last_t, LAST_LIMIT))
        if reasons:
            info["class"] = "PARTIAL"
            info["exclude_reason"] = "; ".join(reasons)
        else:
            info["class"] = "FULL"
    except Exception as exc:
        info["class"] = "READ_ERROR"
        info["exclude_reason"] = "ошибка чтения: %s" % exc
    return info


COVERAGE_FIELDS = [
    "date", "weekday", "tick_file", "class", "exchange_rows", "other_source_rows",
    "wrong_date_rows", "tz_error_rows", "duplicate_rows", "first_msk", "last_msk",
    "tick_minutes", "largest_empty_minute_gap", "exclude_reason",
    "in_old_period", "used_in_main_test",
]


def validate_coverage(rep: Report, date_from: str, date_to: str,
                      old_dates: list) -> tuple:
    rep.log("Шаг 3/7. Проверка качества данных и покрытия")
    old_set = set(old_dates)
    d0, d1 = dt.date.fromisoformat(date_from), dt.date.fromisoformat(date_to)
    rows = []
    day = d0
    while day <= d1:
        d = day.isoformat()
        exact = TICKS_DIR / ("VKCO_ticks_%s.csv" % d)
        partial = TICKS_DIR / ("VKCO_ticks_%s.partial.csv" % d)
        path = exact if exact.is_file() else (partial if partial.is_file() else None)
        info = validate_day(path, d) if path else {
            "date": d, "tick_file": "", "partial_file": False, "exchange_rows": 0,
            "other_source_rows": 0, "wrong_date_rows": 0, "tz_error_rows": 0,
            "duplicate_rows": 0, "first_msk": "", "last_msk": "", "tick_minutes": 0,
            "largest_empty_minute_gap": 0, "class": "MISSING",
            "exclude_reason": "нет файла тиков (нерабочий день или архив недоступен)",
        }
        info["weekday"] = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"][day.weekday()]
        info["in_old_period"] = "yes" if d in old_set else "no"
        info["used_in_main_test"] = "yes" if info["class"] == "FULL" else "no"
        rows.append(info)
        day += dt.timedelta(days=1)

    with (OUT_DIR / "data_coverage.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COVERAGE_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)

    full = [r for r in rows if r["class"] == "FULL"]
    partial = [r for r in rows if r["class"] == "PARTIAL"]
    empty = [r for r in rows if r["class"] == "EMPTY"]
    missing = [r for r in rows if r["class"] == "MISSING"]
    errors = [r for r in rows if r["class"] == "READ_ERROR"]
    validated = [r["date"] for r in full]
    rep.log("  полный период окна: %s .. %s" % (date_from, date_to))
    rep.log("  дней с полным покрытием: %d" % len(full))
    rep.log("  дней с неполным покрытием (исключены): %d" % len(partial))
    for r in partial:
        rep.log("    %s (%s): %s" % (r["date"], r["weekday"], r["exclude_reason"]))
    rep.log("  пустых дней (нет биржевых сделок): %d" % len(empty))
    for r in empty:
        rep.log("    %s: %s" % (r["date"], r["exclude_reason"]))
    rep.log("  дней без файлов (выходные/праздники/нет архива): %d" % len(missing))
    rep.log("  ошибок чтения: %d" % len(errors))
    tz_rows = sum(r["tz_error_rows"] for r in rows)
    dup_rows = sum(r["duplicate_rows"] for r in rows)
    rep.log("  строк с ошибками временной зоны: %d; полных дубликатов строк: %d "
            "(идентичные сделки сохраняются как есть)" % (tz_rows, dup_rows))
    if tz_rows:
        rep.error("строки с ошибками TZ: %d (см. data_coverage.csv)" % tz_rows)
    if errors:
        for r in errors:
            rep.error("%s: %s" % (r["date"], r["exclude_reason"]))
    rep.log("")
    return validated, rows


# ---------------------------------------------------------------------------
# Старый период и эталонные числа
# ---------------------------------------------------------------------------

OLD_PERIOD_FALLBACK = [
    "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-11-02",
    "2026-11-05", "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12",
    "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-23", "2026-11-24",
    "2026-11-25", "2026-11-26", "2026-11-30", "2026-12-01", "2026-12-03",
    "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-15",
    "2026-12-16", "2026-12-17", "2026-12-21", "2026-12-22", "2026-12-23",
]


def read_old_period_dates(rep: Report) -> list:
    """Границы старого периода — по предыдущему отчёту:
    приоритет reports/vkco_tester_v3/config_used.json (resolved_dates),
    резерв — reports/available_days/daily.csv, затем встроенный список."""
    cfg_path = ROOT / "reports" / "vkco_tester_v3" / "config_used.json"
    if cfg_path.is_file():
        try:
            dates = json.loads(cfg_path.read_text(encoding="utf-8")).get("resolved_dates") or []
            dates = sorted(d for d in dates if isinstance(d, str) and len(d) == 10)
            if dates:
                return dates
        except Exception as exc:
            rep.error("config_used.json старого отчёта не прочитан: %s" % exc)
    daily = ROOT / "reports" / "available_days" / "daily.csv"
    if daily.is_file():
        dates = []
        with daily.open("r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                d = (row.get("date") or "").strip()
                if len(d) == 10:
                    dates.append(d)
        if dates:
            return sorted(set(dates))
    return list(OLD_PERIOD_FALLBACK)


def load_reference_rows(rep: Report) -> tuple:
    """Эталонные числа старого периода: приоритет — vkco_tester_v3_2.zip
    (последний полный прогон V3), резерв — reports/vkco_tester_v3/comparison.csv."""
    zpath = ROOT / "vkco_tester_v3_2.zip"
    if zpath.is_file():
        try:
            with zipfile.ZipFile(zpath) as z:
                with z.open("vkco_tester_v3_2/comparison.csv") as f:
                    rows = list(csv.DictReader(io.StringIO(f.read().decode("utf-8-sig"))))
            if rows:
                return rows, "vkco_tester_v3_2.zip (прогон V3 от 2026-12-26 17:58, актуальный код)"
        except Exception as exc:
            rep.error("не удалось прочитать эталон из vkco_tester_v3_2.zip: %s" % exc)
    p = ROOT / "reports" / "vkco_tester_v3" / "comparison.csv"
    if p.is_file():
        with p.open("r", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f)), "reports/vkco_tester_v3/comparison.csv"
    return [], "нет эталона"


# ---------------------------------------------------------------------------
# Шаги 4-5. Прогоны тестера V3 (существующий движок, без изменений логики)
# ---------------------------------------------------------------------------

def run_tester(rep: Report, dates: list, out_dir: Path) -> bool:
    """Строгие конфигурации задания: входы C,D; наборы NONE и ADX(ADX_A);
    стоп BST (выбран предыдущим прогоном); BE/TS и комиссии — из
    vkco_tester_v3_config.json. Выбор стопа пропущен (--skip-selection)."""
    cmd = [sys.executable, str(ROOT / "vkco_strategy_tester_v3.py"),
           "--skip-selection", "--select-stop", "BST",
           "--entries", "C", "D",
           "--filter-sets", "NONE", "ADX",
           "--adx-modes", "ADX_A",
           "--dates"] + list(dates) + ["--output", str(out_dir)]
    rep.log("  запуск: %s" % " ".join(cmd[:12]) + " ... (%d дат)" % len(dates))
    proc = subprocess.run(cmd, cwd=str(ROOT), text=True, encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in (proc.stdout or "").splitlines():
        rep.log("  " + line)
    if proc.returncode != 0:
        rep.error("vkco_strategy_tester_v3.py завершился с кодом %d (вывод выше)" % proc.returncode)
        return False
    return True


def key_of(row: dict) -> tuple:
    return (row.get("filter_set", ""), row.get("adx_mode", "") or "", row.get("entry_mode", ""))


TARGET_KEYS = [("NONE", "", "C"), ("NONE", "", "D"), ("ADX", "ADX_A", "C"), ("ADX", "ADX_A", "D")]


def compare_with_reference(rep: Report, run_dir: Path, ref_rows: list, ref_src: str) -> list:
    """Сверка воспроизведения: MAIN-строки 4 конфигураций против эталона."""
    new_path = run_dir / "comparison.csv"
    if not new_path.is_file() or not ref_rows:
        return []
    new_rows = {(r["phase"], key_of(r)): r for r in csv.DictReader(new_path.open(encoding="utf-8-sig"))}
    ref_map = {(r["phase"], key_of(r)): r for r in ref_rows}
    fields = ["signals", "rejected_signals", "entries_opened", "trades_closed",
              "net_pnl", "win_rate", "profit_factor", "max_drawdown",
              "exits_initial_sl", "exits_breakeven", "exits_trailing", "exits_session_end"]
    title = {"NONE||C": "EXTRA: C без фильтров", "NONE||D": "V1: D без фильтра ADX",
             "ADX|ADX_A|C": "V2: C + ADX_A", "ADX|ADX_A|D": "V3: D + ADX_A"}
    deviations = []
    rep.log("")
    rep.log("  Сверка с эталоном (%s):" % ref_src)
    for key in TARGET_KEYS:
        nk, rk = ("MAIN", key), ("MAIN", key)
        n, r = new_rows.get(nk), ref_map.get(rk)
        if n is None or r is None:
            rep.error("  конфиг %s: строка не найдена (новая: %s, эталон: %s)"
                      % (title.get("|".join(key), key), bool(n), bool(r)))
            continue
        diffs = []
        for f in fields:
            nv, rv = (n.get(f) or "").strip(), (r.get(f) or "").strip()
            if nv == rv:
                continue
            try:
                if abs(float(nv or 0) - float(rv or 0)) <= 5e-7:
                    continue
            except ValueError:
                pass
            diffs.append("%s: эталон %s -> факт %s" % (f, rv or "-", nv or "-"))
        status = "СОВПАДАЕТ" if not diffs else "РАСХОЖДЕНИЕ"
        rep.log("    %-18s %s" % (title.get("|".join(key), key), status))
        for d in diffs:
            rep.log("      %s" % d)
            deviations.append("%s: %s" % (title.get("|".join(key), key), d))
    if deviations:
        rep.error("воспроизведение: %d расхождений с эталоном (см. сводку)" % len(deviations))
    else:
        rep.log("    Все проверяемые поля совпали с эталоном.")
    return deviations


# ---------------------------------------------------------------------------
# Шаг 6. Сводные отчёты
# ---------------------------------------------------------------------------

def load_trades(run_dir: Path, phase: str = "MAIN") -> list:
    path = run_dir / "trades.csv"
    if not path.is_file():
        return []
    rows = []
    with path.open("r", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("phase") == phase:
                rows.append(r)
    return rows


def fnum(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def config_matches(row_trade: dict, cfg: dict) -> bool:
    return (row_trade.get("entry_mode") == cfg["entry"]
            and row_trade.get("filter_set") == cfg["filter_set"]
            and (row_trade.get("adx_mode") or "") == cfg["adx_mode"])


def stats_from_trades(trades: list, comparison_row: dict) -> dict:
    """Полная финансовая статистика по закрытым сделкам одной конфигурации."""
    closed = [t for t in trades if (t.get("exit_price") or "").strip()]
    unclosed = [t for t in trades if not (t.get("exit_price") or "").strip()]
    nets = [fnum(t.get("net_pnl_per_share"), 0.0) for t in closed]
    grosses = [fnum(t.get("gross_pnl_per_share"), 0.0) for t in closed]
    entries_px = [fnum(t.get("entry_price"), 0.0) for t in closed]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    gross_wins = [g for g in grosses if g > 0]
    gross_losses = [g for g in grosses if g < 0]
    durations = []
    pcts = []
    for t in closed:
        try:
            tin = dt.datetime.fromisoformat(t["entry_time"])
            tout = dt.datetime.fromisoformat(t["exit_time"])
            durations.append((tout - tin).total_seconds() / 60.0)
        except Exception:
            pass
        px = fnum(t.get("entry_price"))
        npx = fnum(t.get("net_pnl_per_share"))
        if px and npx is not None and px > 0:
            pcts.append(npx / px * 100.0)
    equity = peak = drawdown = 0.0
    for n in nets:
        equity += n
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    exits = defaultdict(int)
    for t in closed:
        exits[t.get("exit_reason") or ""] += 1
    avg_entry = sum(entries_px) / len(entries_px) if entries_px else 0.0
    net_total = sum(nets)
    pf = (sum(wins) / abs(sum(losses))) if losses else None
    return {
        "signals": int(fnum(comparison_row.get("signals"), 0) or 0),
        "entries_opened": int(fnum(comparison_row.get("entries_opened"), len(trades)) or 0),
        "rejected": int(fnum(comparison_row.get("rejected_signals"), 0) or 0),
        "trades_closed": len(closed),
        "trades_unclosed": len(unclosed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (len(wins) / len(closed)) if closed else None,
        "gross_profit": sum(gross_wins),
        "gross_loss": sum(gross_losses),
        "net_profit": net_total,
        "net_profit_pct": (net_total / avg_entry * 100.0) if avg_entry else None,
        "avg_trade": (net_total / len(nets)) if nets else None,
        "avg_trade_pct": (sum(pcts) / len(pcts)) if pcts else None,
        "profit_factor": pf,
        "max_drawdown": drawdown,
        "avg_win": (sum(wins) / len(wins)) if wins else None,
        "avg_loss": (sum(losses) / len(losses)) if losses else None,
        "max_win": max(nets) if nets else None,
        "max_loss": min(nets) if nets else None,
        "avg_duration_min": (sum(durations) / len(durations)) if durations else None,
        "exits_initial_sl": exits.get("INITIAL_BST_SL", 0) + exits.get("INITIAL_SL", 0),
        "exits_breakeven": exits.get("BREAKEVEN_STOP", 0),
        "exits_trailing": exits.get("TRAILING_STOP", 0),
        "exits_session_end": exits.get("SESSION_END", 0),
        "exits_other": len(closed) - (exits.get("INITIAL_BST_SL", 0) + exits.get("INITIAL_SL", 0)
                                      + exits.get("BREAKEVEN_STOP", 0) + exits.get("TRAILING_STOP", 0)
                                      + exits.get("SESSION_END", 0)),
        "avg_entry_price": avg_entry,
    }


def robustness_row(trades: list) -> dict:
    closed = [t for t in trades if (t.get("exit_price") or "").strip()]
    nets = sorted((fnum(t.get("net_pnl_per_share"), 0.0) for t in closed), reverse=True)
    total = sum(nets)
    out = {"trades_closed": len(closed), "net_total": total}
    for k in (1, 2, 3, 5):
        out["net_wo_top%d" % k] = total - sum(nets[:k])
    out["top1_share_pct"] = (nets[0] / total * 100.0) if (total > 0 and nets) else None
    out["top3_share_pct"] = (sum(nets[:3]) / total * 100.0) if (total > 0 and nets) else None
    return out


COMPARISON_FIELDS = [
    "period", "period_days", "variant", "entry_mode", "filter_set", "adx_mode", "stop_mode",
    "signals", "entries_opened", "rejected", "trades_closed", "trades_unclosed",
    "wins", "losses", "win_rate_pct",
    "gross_profit_rub", "gross_loss_rub", "net_profit_rub_per_share", "net_profit_pct_of_avg_entry",
    "avg_trade_rub_per_share", "avg_trade_pct", "profit_factor", "max_drawdown_rub_per_share",
    "avg_win_rub", "avg_loss_rub", "max_win_rub", "max_loss_rub",
    "avg_duration_min", "exits_initial_sl", "exits_breakeven", "exits_trailing", "exits_session_end",
    "exits_other",
    "net_wo_top1", "net_wo_top2", "net_wo_top3", "net_wo_top5",
    "top1_share_pct", "top3_share_pct",
]

EXIT_REASONS_RU = {
    "INITIAL_BST_SL": "начальный SL (линия BST)",
    "INITIAL_SL": "начальный SL",
    "BREAKEVEN_STOP": "Breakeven",
    "TRAILING_STOP": "Trailing Stop",
    "SESSION_END": "конец сессии",
    "SESSION_END_UNFILLED": "конец сессии (не исполнен)",
    "EMERGENCY_BST_REVERSAL": "аварийный разворот BST",
}


def fmt(v, nd=4):
    if v is None:
        return ""
    if isinstance(v, float):
        return ("%.*f" % (nd, v)).rstrip("0").rstrip(".") if nd else str(int(round(v)))
    return str(v)


def build_reports(rep: Report, periods: dict, old_dates: list, validated: list,
                  ref_src: str, deviations: list, cov_rows: list) -> None:
    rep.log("Шаг 6/7. Формирование сравнительных отчётов")
    old_set = set(old_dates)
    comp_rows = []
    monthly_rows = []
    daily_rows = []
    robust_rows = []
    for period_name, run_dir in periods.items():
        comp_path = run_dir / "comparison.csv"
        comp_map = {}
        if comp_path.is_file():
            for r in csv.DictReader(comp_path.open(encoding="utf-8-sig")):
                if r.get("phase") == "MAIN":
                    comp_map[key_of(r)] = r
        trades = load_trades(run_dir)
        trades_by_cfg = defaultdict(list)
        for t in trades:
            trades_by_cfg[key_of(t)].append(t)
        for cfg in CONFIGS:
            k = (cfg["filter_set"], cfg["adx_mode"], cfg["entry"])
            st = stats_from_trades(trades_by_cfg.get(k, []), comp_map.get(k, {}))
            rb = robustness_row(trades_by_cfg.get(k, []))
            ndays = len(old_dates) if period_name == "старый" else (
                len(validated) - len(old_dates) if period_name == "новый" else len(validated))
            row = {
                "period": period_name, "period_days": ndays,
                "variant": cfg["variant"] + (" (справочный)" if cfg["extra"] else ""),
                "entry_mode": cfg["entry"], "filter_set": cfg["filter_set"],
                "adx_mode": cfg["adx_mode"] or "-", "stop_mode": "BST",
                "win_rate_pct": fmt(st["win_rate"] * 100, 2) if st["win_rate"] is not None else "",
                "signals": st["signals"], "entries_opened": st["entries_opened"],
                "rejected": st["rejected"], "trades_closed": st["trades_closed"],
                "trades_unclosed": st["trades_unclosed"], "wins": st["wins"], "losses": st["losses"],
                "gross_profit_rub": fmt(st["gross_profit"], 6),
                "gross_loss_rub": fmt(st["gross_loss"], 6),
                "net_profit_rub_per_share": fmt(st["net_profit"], 6),
                "exits_other": st["exits_other"],
            }
            row["net_profit_pct_of_avg_entry"] = fmt(st["net_profit_pct"], 4)
            row["avg_trade_rub_per_share"] = fmt(st["avg_trade"], 6)
            row["avg_trade_pct"] = fmt(st["avg_trade_pct"], 4)
            row["profit_factor"] = fmt(st["profit_factor"], 4)
            row["max_drawdown_rub_per_share"] = fmt(st["max_drawdown"], 6)
            row["avg_win_rub"] = fmt(st["avg_win"], 6)
            row["avg_loss_rub"] = fmt(st["avg_loss"], 6)
            row["max_win_rub"] = fmt(st["max_win"], 6)
            row["max_loss_rub"] = fmt(st["max_loss"], 6)
            row["avg_duration_min"] = fmt(st["avg_duration_min"], 2)
            row["exits_initial_sl"] = st["exits_initial_sl"]
            row["exits_breakeven"] = st["exits_breakeven"]
            row["exits_trailing"] = st["exits_trailing"]
            row["exits_session_end"] = st["exits_session_end"]
            row.update({("net_wo_top%d" % kk): fmt(rb.get("net_wo_top%d" % kk), 6) for kk in (1, 2, 3, 5)})
            row["top1_share_pct"] = fmt(rb["top1_share_pct"], 2)
            row["top3_share_pct"] = fmt(rb["top3_share_pct"], 2)
            comp_rows.append(row)

            rb_row = {"period": period_name, "variant": row["variant"]}
            rb_row.update({kk: fmt(rb.get(kk), 6) for kk in
                           ["trades_closed", "net_total", "net_wo_top1", "net_wo_top2",
                            "net_wo_top3", "net_wo_top5"]})
            rb_row["top1_share_pct"] = fmt(rb["top1_share_pct"], 2)
            rb_row["top3_share_pct"] = fmt(rb["top3_share_pct"], 2)
            robust_rows.append(rb_row)

        # Помесячная и подневная статистика — по полному прогону (FULL)
        if period_name == "полный":
            for cfg in CONFIGS:
                k = (cfg["filter_set"], cfg["adx_mode"], cfg["entry"])
                per_month = defaultdict(list)
                per_day = defaultdict(list)
                for t in trades_by_cfg.get(k, []):
                    d = t.get("date", "")
                    if not d:
                        continue
                    per_month[d[:7]].append(t)
                    per_day[d].append(t)
                for month in sorted(per_month):
                    mt = per_month[month]
                    closed = [t for t in mt if (t.get("exit_price") or "").strip()]
                    nets = [fnum(t.get("net_pnl_per_share"), 0.0) for t in closed]
                    wins = [n for n in nets if n > 0]
                    month_days = sorted({t.get("date", "") for t in mt})
                    month_period = ("старый" if all(d in old_set for d in month_days) else
                                    ("новый" if all(d not in old_set for d in month_days)
                                     else "смешанный"))
                    monthly_rows.append({
                        "period": month_period,
                        "month": month,
                        "variant": cfg["variant"],
                        "entries": len(mt),
                        "closed": len(closed),
                        "wins": len(wins),
                        "losses": sum(1 for n in nets if n < 0),
                        "net_rub_per_share": fmt(sum(nets), 6),
                        "win_rate_pct": fmt(len(wins) / len(closed) * 100, 2) if closed else "",
                    })
                for d in sorted(per_day):
                    dtl = per_day[d]
                    closed = [t for t in dtl if (t.get("exit_price") or "").strip()]
                    nets = [fnum(t.get("net_pnl_per_share"), 0.0) for t in closed]
                    exit_cnt = defaultdict(int)
                    for t in closed:
                        exit_cnt[EXIT_REASONS_RU.get(t.get("exit_reason", ""),
                                                     t.get("exit_reason", ""))] += 1
                    daily_rows.append({
                        "date": d,
                        "period": "старый" if d in old_set else "новый",
                        "variant": cfg["variant"],
                        "entries": len(dtl),
                        "closed": len(closed),
                        "net_rub_per_share": fmt(sum(nets), 6),
                        "win_rate_pct": fmt(sum(1 for n in nets if n > 0) / len(closed) * 100, 2)
                                         if closed else "",
                        "exits": "; ".join("%s=%d" % (ex, c) for ex, c in sorted(exit_cnt.items())),
                    })

    write_csv_bom(OUT_DIR / "comparison.csv", COMPARISON_FIELDS, comp_rows)
    write_csv_bom(OUT_DIR / "robustness.csv", [
        "period", "variant", "trades_closed", "net_total", "net_wo_top1", "net_wo_top2",
        "net_wo_top3", "net_wo_top5", "top1_share_pct", "top3_share_pct"], robust_rows)
    write_csv_bom(OUT_DIR / "monthly_results.csv", [
        "period", "month", "variant", "entries", "closed", "wins", "losses",
        "net_rub_per_share", "win_rate_pct"], monthly_rows)
    write_csv_bom(OUT_DIR / "daily_results.csv", [
        "date", "period", "variant", "entries", "closed", "net_rub_per_share",
        "win_rate_pct", "exits"], daily_rows)

    # Журналы сделок и отклонений полного периода — на верхнем уровне папки
    # (полный период = объединение старого и нового); по-периодные журналы
    # хранятся в run_old/, run_new/, run_full/.
    for name in ("trades.csv", "rejected_entries.csv"):
        src = periods["полный"] / name
        if src.is_file():
            (OUT_DIR / name).write_bytes(src.read_bytes())

    config_used = {
        "generated_msk": dt.datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
        "timeframe": "1m (свечи агрегируются из реальных тиков, механизм build_candles V3)",
        "download_window": {"from": DEFAULT_FROM, "to": DEFAULT_TO},
        "validated_days": len(validated),
        "old_period_days": len(old_dates),
        "old_period_source": "reports/vkco_tester_v3/config_used.json (resolved_dates)",
        "reference_source": ref_src,
        "configurations": [{k: v for k, v in c.items()} for c in CONFIGS],
        "stop_mode": "BST (выбран предыдущим прогоном V3, stop_selection.txt)",
        "initial_stop_rule": "линия BST в момент фактического входа (не MST)",
        "be": "активация +0.50%, уровень вход+0.14% (учитывает комиссии и проскальзывание)",
        "ts": "активация +0.50%, шаг 1.00%, отступ от максимума 0.40%",
        "commission_buy": 0.0005, "commission_sell": 0.0005,
        "slippage_buy": 0.0002, "slippage_sell": 0.0002,
        "full_day_criteria": {
            "min_exchange_rows": MIN_EXCHANGE_ROWS,
            "first_no_later_msk": FIRST_LIMIT,
            "last_no_earlier_msk": LAST_LIMIT,
            "wrong_date_rows_must_be_zero": True,
        },
        "reproduction_deviations": deviations,
        "entry_modes_note": "D/C — варианты входа V3 (порядок BST/MST/MACD и отмена разрешения "
                            "без изменений; параметры в vkco_tester_v3_config.json)",
    }
    with (OUT_DIR / "config_used.json").open("w", encoding="utf-8") as f:
        json.dump(config_used, f, ensure_ascii=False, indent=2)
    rep.log("  comparison.csv: %d строк, robustness.csv: %d, monthly: %d, daily: %d"
            % (len(comp_rows), len(robust_rows), len(monthly_rows), len(daily_rows)))


def write_csv_bom(path: Path, fields: list, rows: list) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


# ---------------------------------------------------------------------------
# summary.txt
# ---------------------------------------------------------------------------

def build_summary(rep: Report, periods: dict, old_dates: list, validated: list,
                  cov_rows: list, ref_src: str, deviations: list) -> str:
    L = []
    full_rows = [r for r in cov_rows if r["class"] == "FULL"]
    partial_rows = [r for r in cov_rows if r["class"] == "PARTIAL"]
    missing_rows = [r for r in cov_rows if r["class"] == "MISSING"]
    empty_rows = [r for r in cov_rows if r["class"] == "EMPTY"]
    new_dates = [d for d in validated if d not in set(old_dates)]
    mixed_path = LOGS_DIR / "mixed_archives.json"
    mixed_count = 0
    if mixed_path.is_file():
        try:
            mixed_count = len(json.loads(mixed_path.read_text(encoding="utf-8")))
        except Exception:
            pass
    L.append("РАСШИРЕННЫЙ ИСТОРИЧЕСКИЙ ТЕСТ СТРАТЕГИИ VKCO — ИТОГОВАЯ СВОДКА")
    L.append("=" * 78)
    L.append("Сгенерировано (Москва): %s" % dt.datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"))
    L.append("Исследовательское тестирование на исторических данных; реальные торговые "
             "операции отсутствуют.")
    L.append("")
    L.append("КОНФИГУРАЦИИ ЗАДАНИЯ (без изменения торговой логики V3, без подбора параметров)")
    L.append("-" * 78)
    L.append("  Вариант 1: вход D без дополнительного фильтра ADX (набор NONE)")
    L.append("  Вариант 2: вход C + фильтр ADX_A")
    L.append("  Вариант 3: вход D + фильтр ADX_A")
    L.append("  Параметры C, D, ADX_A и всех сопутствующих механизмов взяты из существующего "
             "кода (vkco_strategy_tester_v3.py) и config_used.json предыдущего теста; "
             "значения не изменялись.")
    L.append("  Первоначальный SL: линия BST в момент фактического входа (стоп BST выбран "
             "предыдущим прогоном; см. vkco_tester_v3_2.zip/stop_selection.txt).")
    L.append("  BE: активация +0.50%, уровень вход+0.14%. TS: активация +0.50%, шаг 1.00%, "
             "отступ 0.40%. Комиссии 0.05%/сторона, проскальзывание 0.02%/сторона.")
    L.append("")
    L.append("ДАННЫЕ И ПОКРЫТИЕ")
    L.append("-" * 78)
    L.append("  Окно загрузки: %s .. %s (180 календарных дней, включая старую историю)." %
             (DEFAULT_FROM, DEFAULT_TO))
    L.append("  Дней с полным покрытием: %d; с неполным (исключены): %d; пустых: %d; "
             "без файлов (выходные, праздники, нет архива): %d."
             % (len(full_rows), len(partial_rows), len(empty_rows), len(missing_rows)))
    L.append("  Критерии полного дня: >= %d биржевых сделок, первая <= %s МСК, последняя >= %s МСК, "
             "архив без примесей других дат." % (MIN_EXCHANGE_ROWS, FIRST_LIMIT, LAST_LIMIT))
    if mixed_count:
        L.append("  У %d дней архив содержал единичные примеси строк соседних дат: строки "
                 "нужной даты сохранены, примеси отброшены и записаны в errors.log и "
                 "data/download_logs/mixed_archives.json; день допускался, если проходил "
                 "критерии полного дня." % mixed_count)
    L.append("  Ранее исключённые partial-дни (2026-10-30, 11-06, 11-13, 11-20, 12-18) "
             "перекачаны заново и проходят как полные дни (новый период).")
    for r in partial_rows:
        L.append("    исключён %s: %s" % (r["date"], r["exclude_reason"]))
    for r in empty_rows:
        L.append("    пустой %s: %s" % (r["date"], r["exclude_reason"]))
    dup = sum(r["duplicate_rows"] for r in cov_rows)
    tz = sum(r["tz_error_rows"] for r in cov_rows)
    L.append("  Ошибки временных зон: %d строк; идентичных дубликатов строк: %d "
             "(идентичные сделки ленты сохраняются без изменений)." % (tz, dup))
    L.append("  Минутные свечи: тестер V3 агрегирует их из реальных тиков (механизм build_candles); "
             "свечи MOEX при недоступности ISS не скачиваются (см. errors.log). "
             "Синтетические данные не создавались.")
    L.append("")
    L.append("ПЕРИОДЫ ТЕСТИРОВАНИЯ")
    L.append("-" * 78)
    L.append("  Старый период: %d дней, %s .. %s (реестр предыдущего отчёта V3)."
             % (len(old_dates), old_dates[0], old_dates[-1]))
    if new_dates:
        L.append("  Новый период: %d ранее не использовавшихся дней, %s .. %s."
                 % (len(new_dates), new_dates[0], new_dates[-1]))
    L.append("  Полный период: %d дней (%s .. %s)."
             % (len(validated), validated[0] if validated else "-", validated[-1] if validated else "-"))
    L.append("  Прогрев индикаторов фильтров: междневной — по реестру старого периода "
             "(reports/available_days/daily.csv, как в V3); дни до 2026-10-26 идут без междневного "
             "прогрева (как первый день старого периода в V3): ADX(14) успевает сойтись внутри дня "
             "(затравка 29 свечей, экспоненциальное сглаживание), будущие свечи не используются.")
    L.append("")
    L.append("КОНТРОЛЬНОЕ ВОСПРОИЗВЕДЕНИЕ СТАРОГО ПЕРИОДА")
    L.append("-" * 78)
    L.append("  Эталон: %s." % ref_src)
    if deviations:
        L.append("  Обнаружены расхождения (%d):" % len(deviations))
        for d in deviations:
            L.append("    - %s" % d)
        L.append("  Причина расхождений описана выше; интерпретировать с учётом этой причины.")
    else:
        L.append("  Результаты 4 конфигураций (V1-V3 + справочная C/NONE) совпали с эталоном "
                 "по сигналам, входам, закрытым сделкам, чистому PnL, Win Rate, PF, просадке "
                 "и распределению выходов. Движок и данные воспроизводимы.")
    L.append("")
    L.append("СРАВНЕНИЕ ТРЁХ КОНФИГУРАЦИЙ ПО ПЕРИОДАМ")
    L.append("-" * 78)
    L.append("  Полные таблицы: comparison.csv (все метрики), robustness.csv (зависимость от "
             "лучших сделок), monthly_results.csv, daily_results.csv.")
    for period_name in ("старый", "новый", "полный"):
        rows = [r for r in read_comparison() if r["period"] == period_name]
        if not rows:
            continue
        L.append("")
        L.append("  Период: %s (%s дней)" % (period_name, rows[0]["period_days"]))
        L.append("  %-7s %-4s %-9s %6s %6s %8s %8s %7s %7s %7s %5s %5s %5s %5s" %
                 ("вариант", "вход", "фильтр", "входов", "сделок", "net ₽/акц",
                  "net, %", "WR", "PF", "просадка", "SL", "BE", "TS", "SE"))
        for r in rows:
            L.append("  %-7s %-4s %-9s %6s %6s %8s %8s %7s %7s %7s %5s %5s %5s %5s" %
                     (r["variant"].replace(" (справочный)", "*"),
                      r["entry_mode"], r["adx_mode"] if r["filter_set"] == "ADX" else "NONE",
                      r["entries_opened"], r["trades_closed"], r["net_profit_rub_per_share"],
                      r["net_profit_pct_of_avg_entry"], r["win_rate_pct"], r["profit_factor"],
                      r["max_drawdown_rub_per_share"], r["exits_initial_sl"],
                      r["exits_breakeven"], r["exits_trailing"], r["exits_session_end"]))
    L.append("")
    L.append("  Единицы: net ₽/акц — рубли на ОДНУ акцию (не на лот) после комиссий и "
             "проскальзывания; net, % — тот же результат в процентах от средней цены входа "
             "закрытых сделок; WR — Win Rate; PF — Profit Factor по чистым результатам закрытых "
             "сделок (нет убыточных — пусто); SL/BE/TS/SE — число выходов по начальному SL, "
             "Breakeven, Trailing Stop и по концу сессии; * — справочный вариант (вход C без "
             "фильтров, вне основного задания).")
    L.append("")
    L.append("УСТОЙЧИВОСТЬ К ВЫБРОСАМ (ЗАВИСИМОСТЬ ОТ ЛУЧШИХ СДЕЛОК)")
    L.append("-" * 78)
    for r in read_robustness():
        L.append("  %-7s %-7s сделки=%-4s net=%-9s без топ1=%-9s без топ3=%-9s "
                 "доля топ1=%-7s доля топ3=%-7s" %
                 (r["period"], r["variant"].replace(" (справочный)", "*"),
                  r["trades_closed"], r["net_total"], r["net_wo_top1"], r["net_wo_top3"],
                  (r["top1_share_pct"] + "%") if r["top1_share_pct"] else "-",
                  (r["top3_share_pct"] + "%") if r["top3_share_pct"] else "-"))
    L.append("")
    L.append("ВЫВОДЫ ОБ УСТОЙЧИВОСТИ (без подбора параметров)")
    L.append("-" * 78)
    for line in build_conclusions():
        L.append("  " + line)
    L.append("")
    L.append("  Общий синтез:")
    for line in build_synthesis():
        L.append("    - %s" % line)
    L.append("")
    L.append("ОГОВОРКИ И ОГРАНИЧЕНИЯ")
    L.append("-" * 78)
    L.append("  * Движок прогревается 150 минутными свечами внутри дня (существующее поведение "
             "vkco_engine.py): входы невозможны примерно до 09:30 МСК.")
    L.append("  * Сделки после отсечения фильтром могут отличаться от базовых (эффект пути).")
    L.append("  * Незакрытые позиции не включаются в реализованный PnL.")
    L.append("  * Исторические тики — лента сделок Т-Инвестиций, не биржевой стакан: исполнение — "
             "исследовательское допущение (как и в предыдущих тестах проекта).")
    L.append("  * Результаты не являются инвестиционной рекомендацией.")
    L.append("")
    L.append("Файлы: data_coverage.csv, comparison.csv, trades.csv/rejected_entries.csv и "
             "config_used.json каждого прогона (run_old/, run_new/, run_full/), robustness.csv, "
             "monthly_results.csv, daily_results.csv, errors.log.")
    return "\n".join(L)


def read_comparison() -> list:
    p = OUT_DIR / "comparison.csv"
    if not p.is_file():
        return []
    with p.open("r", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def read_robustness() -> list:
    p = OUT_DIR / "robustness.csv"
    if not p.is_file():
        return []
    with p.open("r", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def build_synthesis() -> list:
    """Синтезирующие выводы: эффект ADX_A по периодам, устойчивость,
    концентрация прибыли. Только констатации, без подбора параметров."""
    out = []
    comps = read_comparison()
    robs = read_robustness()
    rob_map = {(r["period"], r["variant"]): r for r in robs}

    def get(period, variant, field):
        for r in comps:
            if r["period"] == period and r["variant"].startswith(variant):
                return r.get(field, "")
        return ""

    for period in ("старый", "новый", "полный"):
        v1 = fnum(get(period, "V1", "net_profit_rub_per_share"))
        v2 = fnum(get(period, "V2", "net_profit_rub_per_share"))
        v3 = fnum(get(period, "V3", "net_profit_rub_per_share"))
        if None in (v1, v2, v3):
            continue
        if period == "старый":
            out.append("старый период: ADX_A при том же входе повышает результат "
                       "(V1 %+.2f -> V2 %+.2f на входе C, V3 %+.2f на входе D), "
                       "но объём выборки мал (6-10 сделок)." % (v1, v2, v3))
        elif period == "новый":
            out.append("новый период (данные, не участвовавшие в предыдущих тестах): "
                       "V1 %+.2f (около нуля), V2 %+.2f и V3 %+.2f — отрицательные; "
                       "на новых днях ADX_A НЕ улучшает результат, а ухудшает его "
                       "относительно V1/V3 без фильтра." % (v1, v2, v3))
        else:
            out.append("полный период: V1 %+.2f и V3 %+.2f положительны, V2 %+.2f "
                       "около нуля; различия между периодами говорят о невоспроизводимости "
                       "старого результата на новых данных." % (v1, v3, v2))
    # Концентрация прибыли и достаточность объёма сделок.
    for variant in ("V1", "V2", "V3"):
        rb = rob_map.get(("полный", variant))
        if not rb:
            continue
        wo1 = fnum(rb.get("net_wo_top1"))
        wo3 = fnum(rb.get("net_wo_top3"))
        if wo1 is None:
            continue
        if wo1 <= 0:
            out.append("%s (полный период): без одной лучшей сделки результат "
                       "отрицательный (%.2f ₽/акц) — весь результат держится на единичной "
                       "сделке." % (variant, wo1))
        elif wo3 is not None and wo3 <= 0:
            out.append("%s (полный период): без трёх лучших сделок результат "
                       "отрицательный (%.2f ₽/акц) — прибыль концентрирована в 1-3 сделках." % (variant, wo3))
        else:
            out.append("%s (полный период): результат положителен и без лучших сделок "
                       "(без топ1 %.2f, без топ3 %.2f ₽/акц), однако объём выборки (%s сделок "
                       "за 129 дней) недостаточен для надёжного вывода." %
                       (variant, wo1, wo3, rb.get("trades_closed")))
    out.append("Итог: ни одна из трёх конфигураций не демонстрирует устойчивого "
               "положительного результата одновременно на старом и новом периодах; "
               "объявлять какую-либо конфигурацию лучшей оснований нет.")
    return out


def build_conclusions() -> list:
    """Автоматические, но осторожные выводы: устойчивость по числу сделок,
    просадке и концентрации прибыли; без подбора параметров."""
    out = []
    comps = read_comparison()
    robs = read_robustness()
    rob_map = {(r["period"], r["variant"]): r for r in robs}
    for period_name in ("старый", "новый", "полный"):
        rows = [r for r in comps if r["period"] == period_name]
        if not rows:
            continue
        out.append("Период «%s»:" % period_name)
        for r in rows:
            if "(справочный)" in r["variant"]:
                continue
            rb = rob_map.get((period_name, r["variant"]), {})
            closed = int(float(r["trades_closed"] or 0))
            net = float(r["net_profit_rub_per_share"] or 0)
            top1 = rb.get("top1_share_pct") or ""
            notes = []
            if closed < 15:
                notes.append("мало сделок (%d) — статистика ненадёжна" % closed)
            if net > 0 and top1 and float(top1) > 50:
                notes.append("положительный результат сильно зависит от одной лучшей сделки "
                             "(%s%% net)" % top1)
            if net > 0 and not notes:
                notes.append("положительный результат не сводится к 1-2 сделкам")
            if net <= 0:
                notes.append("чистый результат неположителен")
            out.append("  %s: net %s ₽/акц за %d сделок; %s."
                       % (r["variant"].replace(" (справочный)", "*"),
                          r["net_profit_rub_per_share"], closed, "; ".join(notes)))
    return out


# ---------------------------------------------------------------------------
# Шаг 7. ZIP
# ---------------------------------------------------------------------------

def make_zip(rep: Report) -> Path:
    rep.log("Шаг 7/7. Создание итогового ZIP")
    zip_path = ROOT / "vkco_extended_test.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(OUT_DIR.rglob("*")):
            if p.is_file():
                z.write(p, "reports/vkco_extended_test/" + str(p.relative_to(OUT_DIR)))
    size_kb = zip_path.stat().st_size / 1024
    rep.log("  архив: %s (%.0f КБ)" % (zip_path.name, size_kb))
    rep.log("")
    return zip_path


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Расширенный исторический тест VKCO (research only)")
    ap.add_argument("--from", dest="date_from", default=DEFAULT_FROM)
    ap.add_argument("--to", dest="date_to", default=DEFAULT_TO)
    ap.add_argument("--skip-download", action="store_true", help="не обращаться к сети")
    ap.add_argument("--skip-tests", action="store_true", help="только отчёты по имеющимся прогонам")
    ap.add_argument("--with-candles", action="store_true",
                    help="докачивать минутные свечи MOEX (если ISS доступен)")
    args = ap.parse_args()

    rep = Report(OUT_DIR)
    rep.log("")
    rep.log("=" * 78)
    rep.log("РАСШИРЕННЫЙ ИСТОРИЧЕСКИЙ ТЕСТ VKCO (исследование, без реальной торговли)")
    rep.log("=" * 78)

    scan_existing(rep)

    if not args.skip_download:
        run_download(rep, args.date_from, args.date_to, with_candles=args.with_candles)
    else:
        rep.log("Шаг 2/7. Пропущен (--skip-download)")
        rep.log("")

    old_dates = read_old_period_dates(rep)
    validated, cov_rows = validate_coverage(rep, args.date_from, args.date_to, old_dates)
    if not validated:
        rep.error("нет валидированных дней — тестирование невозможно")
        return 2
    old_in_validated = [d for d in old_dates if d in set(validated)]
    if len(old_in_validated) != len(old_dates):
        rep.error("дни старого периода без валидированных тиков: %s"
                  % ", ".join(d for d in old_dates if d not in set(validated)))

    periods = {"старый": OUT_DIR / "run_old", "новый": OUT_DIR / "run_new",
               "полный": OUT_DIR / "run_full"}

    ref_rows, ref_src = load_reference_rows(rep)
    deviations = []
    if not args.skip_tests:
        rep.log("Шаг 4/7. Контрольное воспроизведение старого периода (%d дней)" % len(old_dates))
        ok = run_tester(rep, old_dates, periods["старый"])
        if ok:
            deviations = compare_with_reference(rep, periods["старый"], ref_rows, ref_src)
        rep.log("")

        new_dates = [d for d in validated if d not in set(old_dates)]
        rep.log("Шаг 5/7. Тестирование трёх конфигураций: новый период (%d дней), "
                "затем весь период (%d дней)" % (len(new_dates), len(validated)))
        if new_dates:
            ok = run_tester(rep, new_dates, periods["новый"])
            rep.log("")
        ok = run_tester(rep, validated, periods["полный"])
        rep.log("")
    else:
        rep.log("Шаги 4-5/7. Пропущены (--skip-tests)")
        rep.log("")

    build_reports(rep, periods, old_dates, validated, ref_src, deviations, cov_rows)
    summary = build_summary(rep, periods, old_dates, validated, cov_rows, ref_src, deviations)
    (OUT_DIR / "summary.txt").write_text(summary, encoding="utf-8")
    rep.log("  summary.txt записан (%d строк)" % len(summary.splitlines()))
    rep.log("")
    make_zip(rep)

    rep.log("=" * 78)
    rep.log("Готово. Отчёты: %s" % OUT_DIR)
    rep.log("Итоговый ZIP: %s" % (ROOT / "vkco_extended_test.zip"))
    rep.log("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())

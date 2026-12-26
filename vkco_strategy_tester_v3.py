# -*- coding: utf-8 -*-
"""VKCO Strategy Tester V3 — исторический тестер на 1-минутном таймфрейме.

Только исторические данные и виртуальные сделки. Никаких реальных заявок,
подключения к брокеру и торговли реальными деньгами. Только стандартная
библиотека Python 3.11 (без pandas/numpy/TA-Lib), запуск на Windows/PowerShell.

Ключевые отличия от V2 (см. VKCO_TESTER_V3_README.md):
  * торговый таймфрейм — строго 1 минута; БСТ=SuperTrend(10,3.0),
    МСТ=SuperTrend(20,4.0), MACD(12,26,9) считаются на минутных свечах,
    собранных из тиков (движок vkco_engine.py не изменяется);
  * таймфреймы 5m/15m не используются;
  * фильтры EMA 50/200, RSI(14) Wilder, VWAP и ADX(14) Wilder рассчитываются
    на закрытых минутных свечах и проверяются непосредственно перед входом,
    только по данным, уже доступным в этот момент;
  * 4 режима ADX: ADX_A (старый порог >25), ADX_B (растущий), ADX_C
    (устойчивый рост два интервала), ADX_D (мягкий растущий);
  * новый безубыток: активация +0.50%, перенос стопа на вход +0.14%;
  * новый трейлинг: активация +0.50%, шаг 1.00% (ровно один процент),
    отступ от максимума 0.40%; стоп никогда не движется вниз; BE и TS
    совместно удерживают максимум защитного уровня (max начального, BE и TS);
  * первоначальный стоп выбирается автоматически из базового прогона
    5 входов x 4 стопа по правилу: минимум срабатываний SL, минимум
    суммарных потерь, приемлемая просадка, положительный итог после
    расходов, сопоставимое число сделок; выбор документируется
    в stop_selection.txt вместе с данными прошлых отчётов;
  * контрольный прогон без фильтров со старыми параметрами сопровождения
    (дефолты vkco_engine.py: BE 0.30%/0.14%, TS 0.40%/0.50%/0.40%).

Запуск (примеры — см. VKCO_TESTER_V3_README.md):
    py -3.11 vkco_strategy_tester_v3.py
    py -3.11 vkco_strategy_tester_v3.py --skip-selection --select-stop BST
    py -3.11 vkco_strategy_tester_v3.py --list-dates
Тесты:
    py -3.11 -m unittest test_vkco_strategy_tester_v3.py
"""

from __future__ import annotations

import os
import sys

# Embedded (portable) Python не добавляет каталог скрипта в sys.path —
# добавляем принудительно, чтобы import vkco_engine работал из корня репозитория.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import argparse
import bisect
import csv
import json
import math
from datetime import datetime, timedelta, time as dtime, timezone
from pathlib import Path
from statistics import mean, median
from typing import Dict, List, Optional, Sequence, Tuple

# Существующий движок не изменяем и не дублируем: используем как есть.
from vkco_engine import IntrabarEngine, Tick, load_ticks, MSK

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

ENTRY_MODES = ("A", "B", "C", "D", "E")
STOP_MODES = ("BST", "OPEN", "OPEN_MINUS_002", "OPEN_MINUS_005")
PULLBACK_MODES = ("B", "C", "D")
PULLBACK_THRESHOLD = {"B": 0.0005, "C": 0.0010, "D": 0.0015}

FILTER_NAMES = ("EMA", "RSI", "VWAP", "ADX")
FILTER_SET_NONE = "NONE"
TRADING_TF = "1m"
TRADING_TF_MIN = 1

# Порядок наборов — как в ТЗ (раздел 6).
FILTER_SET_ORDER = (
    FILTER_SET_NONE, "EMA", "RSI", "VWAP", "ADX",
    "EMA+RSI", "EMA+VWAP", "RSI+VWAP", "RSI+ADX", "VWAP+ADX",
    "EMA+RSI+VWAP", "RSI+VWAP+ADX", "EMA+RSI+VWAP+ADX",
)

ADX_MODES = ("ADX_A", "ADX_B", "ADX_C", "ADX_D")
ADX_MODE_TITLES = {
    "ADX_A": "старый фильтр ADX(14) > 25",
    "ADX_B": "ADX >= 20 и выше предыдущего закрытого значения (растущий)",
    "ADX_C": "ADX >= 20 и рост два последовательных минутных интервала",
    "ADX_D": "ADX >= 20 и (выше предыдущего ИЛИ (ADX >= 25 и не снижается))",
}

# Варианты сопровождения позиции.
BE_TS_NEW = "NEW"             # ТЗ V3: BE +0.50%/+0.14%, TS +0.50%/шаг 1.00%/отступ 0.40%
BE_TS_OLD = "OLD_CONTROL"     # контроль: дефолты vkco_engine.py (BE 0.30%/0.14%, TS 0.40%/0.50%/0.40%)

# Причины отклонений (журнал отклонённых входов)
R_UNKNOWN_SIGNAL_OPEN = "UNKNOWN_SIGNAL_OPEN"
R_INVALID_STOP = "INVALID_STOP"
R_INVALID_STOP_UNKNOWN = "INVALID_STOP_UNKNOWN"
R_PERMISSION_RESET = "PERMISSION_RESET"
R_BST_DOWN = "BST_DOWN"
R_TIMEOUT_5MIN = "TIMEOUT_5MIN"
R_DISTANCE_FROM_LOW = "DISTANCE_FROM_LOW"
R_SESSION_END = "SESSION_END"
R_EMA_FILTER_FAILED = "EMA_FILTER_FAILED"
R_RSI_TOO_LOW = "RSI_TOO_LOW"
R_RSI_TOO_HIGH = "RSI_TOO_HIGH"
R_VWAP_FILTER_FAILED = "VWAP_FILTER_FAILED"
R_ADX_TOO_LOW = "ADX_TOO_LOW"
R_ADX_NOT_RISING = "ADX_NOT_RISING"
R_ADX_NOT_SUSTAINED = "ADX_NOT_SUSTAINED_RISE"
R_ADX_NOT_SOFT = "ADX_NOT_SOFT_RISING"
R_EMA_NOT_READY = "EMA_NOT_READY"
R_RSI_NOT_READY = "RSI_NOT_READY"
R_VWAP_NOT_READY = "VWAP_NOT_READY"
R_ADX_NOT_READY = "ADX_NOT_READY"
R_SECOND_SIGNAL = "SECOND_SIGNAL_SKIPPED"

EXIT_INITIAL_BST_SL = "INITIAL_BST_SL"
EXIT_INITIAL_SL = "INITIAL_SL"
EXIT_BREAKEVEN = "BREAKEVEN_STOP"
EXIT_TRAILING = "TRAILING_STOP"
EXIT_SESSION_END = "SESSION_END"
EXIT_SESSION_END_UNFILLED = "SESSION_END_UNFILLED"
EXIT_OPEN_AT_DATA_END = "OPEN_AT_DATA_END"

# Поля журнала сделок — порядок фиксирован.
TRADE_FIELDS = [
    "phase", "date", "entry_mode", "stop_mode", "timeframe",
    "filter_set", "adx_mode",
    "signal_time", "entry_time", "entry_price", "signal_open", "signal_low",
    "bst_line", "initial_stop", "initial_risk_pct",
    "ema50", "ema200", "rsi14", "vwap",
    "adx14", "adx_prev1", "adx_prev2", "plus_di", "minus_di",
    "exit_time", "exit_price", "exit_reason",
    "gross_pnl_per_share", "commission_buy", "commission_sell",
    "net_pnl_per_share", "be_active", "ts_active",
    "be_stop_price", "final_stop_price", "final_stop_type", "trail_peak_price",
]

# Поля журнала отклонённых входов.
REJECT_FIELDS = [
    "phase", "date", "signal_time", "reject_time", "entry_mode", "stop_mode",
    "filter_set", "adx_mode", "reasons", "price_at_eval",
    "signal_open", "signal_low", "bst_line", "entry_price_would_be",
    "initial_stop_would_be",
    "ema50", "ema200", "rsi14", "vwap",
    "adx14", "adx_prev1", "adx_prev2", "plus_di", "minus_di",
]

# Поля comparison.csv (все конфигурации).
COMPARISON_FIELDS = [
    "phase", "timeframe", "be_ts_variant", "filter_set", "adx_mode",
    "entry_mode", "stop_mode",
    "signals", "rejected_signals",
    "rejected_ema", "rejected_rsi", "rejected_vwap", "rejected_adx",
    "rejected_matrix",
    "entries_opened", "trades_closed",
    "trades_unclosed",
    "win_rate", "gross_pnl", "net_pnl", "net_pnl_per_trade_avg",
    "profit_factor", "max_drawdown", "avg_win", "avg_loss", "max_loss_streak",
    "exits_initial_sl", "exits_breakeven", "exits_trailing", "exits_session_end",
    "unclosed_total",
    "baseline_trades", "baseline_net_pnl",
    "trades_removed", "baseline_wins_removed", "baseline_losses_removed",
    "added_after_filter", "pnl_difference",
    "baseline_profit_factor", "filtered_profit_factor",
    "baseline_drawdown", "filtered_drawdown",
]

# Поля adx_comparison.csv (сравнение режимов ADX).
ADX_COMPARISON_FIELDS = [
    "adx_mode", "filter_set", "entry_mode", "scope",
    "baseline_signals", "baseline_entries", "filtered_entries",
    "entries_blocked", "added_after_filter",
    "wins_removed", "losses_removed", "net_removed", "rejected_by_adx",
    "baseline_net_pnl", "filtered_net_pnl", "pnl_difference",
    "baseline_win_rate", "filtered_win_rate",
    "baseline_profit_factor", "filtered_profit_factor",
    "baseline_max_drawdown", "filtered_max_drawdown",
]

DEFAULT_CONFIG_PATH = "vkco_tester_v3_config.json"

DEFAULT_CONFIG: Dict = {
    "dates": "all_validated",   # "all_validated" или список YYYY-MM-DD
    "timeframes": ["1m"],
    "entry_modes": list(ENTRY_MODES),
    "selection_stop_modes": list(STOP_MODES),
    "selected_stop": None,      # None -> автоп_SELECTION по базовому прогону
    "filter_sets": list(FILTER_SET_ORDER),
    "adx_modes": list(ADX_MODES),
    "filters": {
        "ema": {"fast": 50, "slow": 200, "mode": "price_above_ema200",
                "warmup_min": 200, "enabled": True},
        "rsi": {"period": 14, "min": 50.0, "max": 70.0, "enabled": True},
        "vwap": {"enabled": True},
        "adx": {"period": 14, "enabled": True,
                "adx_a_min": 25.0, "adx_b_min": 20.0, "adx_c_min": 20.0,
                "adx_d_min": 20.0, "adx_d_strong": 25.0},
    },
    "entry_e_max_dist_pct": 0.0010,
    "pullback_timeout_sec": 300,
    "warmup_bars": 150,
    "session_end": "22:59",
    "commission_buy": 0.0005,
    "commission_sell": 0.0005,
    "slippage_buy": 0.0002,
    "slippage_sell": 0.0002,
    # Новое сопровождение (ТЗ V3, разделы 3 и 4).
    "be_activation_pct": 0.0050,
    "be_stop_level_pct": 0.0014,
    "trail_activation_pct": 0.0050,
    "trail_step_pct": 0.0100,      # шаг 1.00% — ровно один процент
    "trail_offset_pct": 0.0040,
    # Контроль (старая механика vkco_engine.py) для сравнения стар/нов.
    "old_be_activation_pct": 0.0030,
    "old_be_stop_level_pct": 0.0014,
    "old_trail_activation_pct": 0.0040,
    "old_trail_step_pct": 0.0050,
    "old_trail_offset_pct": 0.0040,
    # Правило выбора стопа.
    "selection_min_trades": 10,
    "output": "reports/vkco_tester_v3",
    "data_dir": "data",
}

EMA_MODES = ("price_above_ema200", "ema50_above_ema200")


class ConfigError(ValueError):
    """Ошибка конфигурации с понятным сообщением."""


def load_config(path: Optional[str]) -> Dict:
    """Загружает конфигурацию, заполняя отсутствующие ключи значениями по умолчанию."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # глубокая копия
    if path:
        p = Path(path)
        if not p.is_file():
            raise ConfigError("Файл конфигурации не найден: %s" % p)
        with p.open("r", encoding="utf-8-sig") as f:
            user = json.load(f)
        for key, value in user.items():
            if key == "filters" and isinstance(value, dict):
                for fname, fvals in value.items():
                    if fname not in cfg["filters"]:
                        raise ConfigError("Неизвестная группа фильтров: %s" % fname)
                    if not isinstance(fvals, dict):
                        raise ConfigError("filters.%s должен быть объектом" % fname)
                    cfg["filters"][fname].update(fvals)
            else:
                cfg[key] = value
    _validate_config(cfg)
    return cfg


def _validate_config(cfg: Dict) -> None:
    if list(cfg["timeframes"]) != ["1m"]:
        raise ConfigError("V3 торгует строго на 1m; timeframes должен быть [\"1m\"]")
    d = cfg["dates"]
    if isinstance(d, str):
        if d != "all_validated":
            raise ConfigError("dates должен быть \"all_validated\" или списком дат")
    else:
        for date in d:
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                raise ConfigError("Некорректная дата в конфигурации: %r" % date)
    for mode in cfg["entry_modes"]:
        if mode not in ENTRY_MODES:
            raise ConfigError("Неизвестный вариант входа: %r" % mode)
    for stop in cfg["selection_stop_modes"]:
        if stop not in STOP_MODES:
            raise ConfigError("Неизвестный вариант стопа: %r" % stop)
    if cfg["selected_stop"] is not None and cfg["selected_stop"] not in STOP_MODES:
        raise ConfigError("selected_stop должен быть одним из: %s" % ", ".join(STOP_MODES))
    for mode in cfg["adx_modes"]:
        if mode not in ADX_MODES:
            raise ConfigError("Неизвестный режим ADX: %r (допустимо: %s)" % (mode, ", ".join(ADX_MODES)))
    for fs in cfg["filter_sets"]:
        parse_filter_set(fs)
    ema = cfg["filters"]["ema"]
    if ema["mode"] not in EMA_MODES:
        raise ConfigError("filters.ema.mode должен быть одним из: %s" % (", ".join(EMA_MODES)))
    if int(ema["fast"]) <= 0 or int(ema["slow"]) <= int(ema["fast"]):
        raise ConfigError("filters.ema: требуется 0 < fast < slow")
    if int(ema["warmup_min"]) < int(ema["slow"]):
        raise ConfigError("filters.ema.warmup_min не может быть меньше slow (EMA%d)" % int(ema["slow"]))
    rsi = cfg["filters"]["rsi"]
    if not (0.0 <= float(rsi["min"]) <= float(rsi["max"]) <= 100.0):
        raise ConfigError("filters.rsi: требуется 0 <= min <= max <= 100")
    adx = cfg["filters"]["adx"]
    if int(adx["period"]) <= 0:
        raise ConfigError("filters.adx.period должен быть положительным")
    for key in ("adx_a_min", "adx_b_min", "adx_c_min", "adx_d_min", "adx_d_strong"):
        if not (0.0 <= float(adx[key]) <= 100.0):
            raise ConfigError("filters.adx.%s должен быть в диапазоне 0..100" % key)
    hh, mm = str(cfg["session_end"]).split(":")
    cfg["_session_end_time"] = dtime(int(hh), int(mm))
    if int(cfg["warmup_bars"]) < 0:
        raise ConfigError("warmup_bars не может быть отрицательным")
    for key in ("be_activation_pct", "be_stop_level_pct", "trail_activation_pct",
                "trail_step_pct", "trail_offset_pct",
                "old_be_activation_pct", "old_be_stop_level_pct",
                "old_trail_activation_pct", "old_trail_step_pct", "old_trail_offset_pct"):
        if float(cfg[key]) <= 0.0:
            raise ConfigError("%s должен быть положительным" % key)
    if int(cfg["selection_min_trades"]) < 1:
        raise ConfigError("selection_min_trades должен быть >= 1")


def parse_filter_set(spec: str) -> str:
    """'EMA+RSI' -> каноническое имя набора. Валидирует имена и дубли."""
    if spec.upper() == FILTER_SET_NONE:
        return FILTER_SET_NONE
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    if not parts:
        raise ConfigError("Пустой набор фильтров: %r" % spec)
    for p in parts:
        if p not in FILTER_NAMES:
            raise ConfigError("Неизвестный фильтр %r в наборе %r" % (p, spec))
    if len(set(parts)) != len(parts):
        raise ConfigError("Дублирование фильтров в наборе: %r" % spec)
    return "+".join(parts)


def enabled_filters_for_set(filter_set: str, cfg: Dict) -> Tuple[str, ...]:
    """Набор фильтров -> кортеж реально активных групп.

    Группа должна быть включена в filters.<name>.enabled, иначе тестер
    останавливается с понятной ошибкой (тихо игнорировать включение нельзя).
    """
    if filter_set == FILTER_SET_NONE:
        return ()
    active = []
    for name in filter_set.split("+"):
        fcfg = cfg["filters"][name.lower()]
        if not fcfg.get("enabled", True):
            raise ConfigError(
                "Набор %s требует фильтр %s, но filters.%s.enabled=false" % (filter_set, name, name.lower()))
        active.append(name)
    return tuple(active)


def filter_set_contains_adx(filter_set: str) -> bool:
    return filter_set != FILTER_SET_NONE and "ADX" in filter_set.split("+")


def resolve_filter_sets(specs: Optional[Sequence[str]], cfg: Dict) -> List[str]:
    """CLI/конфиг -> канонически упорядоченный список наборов без дублей."""
    if not specs:
        specs = cfg.get("filter_sets") or [FILTER_SET_NONE]
    resolved: List[str] = []
    for spec in specs:
        resolved.append(parse_filter_set(spec))
    seen = set()
    unique = []
    for fs in resolved:
        if fs not in seen:
            seen.add(fs)
            unique.append(fs)
    unique.sort(key=FILTER_SET_ORDER.index)
    return unique


# ---------------------------------------------------------------------------
# Загрузка данных
# ---------------------------------------------------------------------------

def iter_exchange_rows(path: Path):
    """Потоковое чтение биржевых сделок из тикового CSV.

    Возвращает (ts_aware, price, quantity) в порядке файла. Файл не
    изменяется. Строки с TRADE_SOURCE != EXCHANGE пропускаются — как в
    существующем загрузчике vkco_engine.load_ticks.
    """
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ts_raw = row["TRADE_TS"]
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            yield ts, float(row["PRICE"]), int(row["QUANTITY"])


def _msk_naive(ts: datetime) -> datetime:
    """Московское время (UTC+3) как naive datetime. Москва без переходов на
    летнее время, поэтому для меток в UTC допускается быстрый сдвиг на 3 часа."""
    if ts.tzinfo is None:
        return ts
    if ts.utcoffset() == timedelta(0):
        return ts.replace(tzinfo=None) + timedelta(hours=3)
    return ts.astimezone(MSK).replace(tzinfo=None)


def find_tick_file(data_dir: Path, date_str: str) -> Optional[Path]:
    """Ищет файл тиков за дату (включая .partial-файлы как запасной вариант)."""
    exact = data_dir / "ticks_tbank" / ("VKCO_ticks_%s.csv" % date_str)
    if exact.is_file():
        return exact
    partial = data_dir / "ticks_tbank" / ("VKCO_ticks_%s.partial.csv" % date_str)
    if partial.is_file():
        return partial
    return None


def available_tick_dates(data_dir: Path) -> List[str]:
    """Все даты с тиковыми файлами (полные и partial), отсортированные."""
    dates = set()
    for p in (data_dir / "ticks_tbank").glob("VKCO_ticks_*.csv"):
        name = p.stem.replace("VKCO_ticks_", "").replace(".partial", "")
        try:
            datetime.strptime(name, "%Y-%m-%d")
        except ValueError:
            continue
        dates.add(name)
    return sorted(dates)


def validated_full_dates(data_dir: Path) -> List[str]:
    """Полные валидированные торговые дни.

    Источник истины — reports/available_days/daily.csv (результат проверки
    доступных дней в репозитории). Если файла нет — все непартиальные
    тиковые файлы. Partial-дни исключены: неполная сессия искажает
    статистику стопов и закрытий по концу дня.
    """
    daily = data_dir.parent / "reports" / "available_days" / "daily.csv"
    if daily.is_file():
        dates = []
        with daily.open("r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                d = (row.get("date") or "").strip()
                if d:
                    dates.append(d)
        if dates:
            return sorted(set(dates))
    dates = []
    for d in available_tick_dates(data_dir):
        p = data_dir / "ticks_tbank" / ("VKCO_ticks_%s.csv" % d)
        if p.is_file():
            dates.append(d)
    return sorted(dates)


def resolve_dates(cfg: Dict, data_dir: Path) -> List[str]:
    """Конфиг -> список торговых дней."""
    d = cfg["dates"]
    if isinstance(d, str) and d == "all_validated":
        return validated_full_dates(data_dir)
    return sorted(set(d))


# ---------------------------------------------------------------------------
# Минутные свечи из тиков (правила честности — как в V2/движке)
# ---------------------------------------------------------------------------

def build_candles(rows: Sequence[Tuple[datetime, float, int]], tf_min: int) -> List[Dict]:
    """Агрегирует сделки в свечи заданного таймфрейма (границы по Москве, UTC+3).

    Правила честности:
      * сделки с одинаковым timestamp образуют "батч"; порядок внутри батча
        не придумывается: open свечи известен, только если ПЕРВЫЙ батч
        однозначный (одна цена), close известен, только если ПОСЛЕДНИЙ батч
        однозначный; high/low/объём известны всегда;
      * пропуски не заполняются вымышленными свечами;
      * свечи с неизвестным close не используются индикаторами.
    Свеча покрывает интервал [start, start+tf) московского времени;
    end = start + tf — момент, когда свеча полностью закрыта.
    """
    candles: Dict[Tuple[str, int], Dict] = {}
    order: List[Tuple[str, int]] = []
    prev_ts: Optional[datetime] = None
    batch_prices: List[float] = []
    batch_qty = 0
    tf_delta = timedelta(minutes=tf_min)

    def flush_batch(ts: datetime, prices: List[float], qty_total: int) -> None:
        local = _msk_naive(ts)
        day = local.strftime("%Y-%m-%d")
        minute_of_day = local.hour * 60 + local.minute
        start_min = minute_of_day - (minute_of_day % tf_min)
        key = (day, start_min)
        candle = candles.get(key)
        if candle is None:
            candle = {
                "date": day,
                "start_min": start_min,
                "end": datetime.combine(local.date(), dtime(0)) + timedelta(minutes=start_min) + tf_delta,
                "open": None, "high": -math.inf, "low": math.inf,
                "close": None, "volume": 0,
                "open_known": True, "close_known": True,
                "n_ticks": 0, "n_batches": 0, "n_ambiguous_batches": 0,
            }
            candles[key] = candle
            order.append(key)
        candle["n_batches"] += 1
        candle["n_ticks"] += len(prices)
        candle["volume"] += qty_total
        hi = max(prices)
        lo = min(prices)
        if hi > candle["high"]:
            candle["high"] = hi
        if lo < candle["low"]:
            candle["low"] = lo
        single = len(set(prices)) == 1
        if candle["n_batches"] == 1:
            # первый батч свечи определяет open
            if single:
                candle["open"] = prices[0]
            else:
                candle["open"] = None
                candle["open_known"] = False
        if single:
            candle["close"] = prices[-1]
            candle["close_known"] = True
        else:
            candle["close_known"] = False
            candle["n_ambiguous_batches"] += 1

    for ts, price, qty in rows:
        if prev_ts is None or ts != prev_ts:
            if prev_ts is not None:
                flush_batch(prev_ts, batch_prices, batch_qty)
            batch_prices = [price]
            batch_qty = qty
            prev_ts = ts
        else:
            batch_prices.append(price)
            batch_qty += qty
    if prev_ts is not None:
        flush_batch(prev_ts, batch_prices, batch_qty)

    out = []
    for key in order:
        c = candles[key]
        c["high"] = None if c["high"] == -math.inf else c["high"]
        c["low"] = None if c["low"] == math.inf else c["low"]
        out.append(c)
    return out


class CandleHistory:
    """Свечное хранилище по дням. Свечи строятся один раз и переиспользуются
    всеми конфигурациями. Данные только читаются."""

    def __init__(self, data_dir: Path, tf_min: int):
        self.data_dir = data_dir
        self.tf_min = tf_min
        self._candles_by_date: Dict[str, List[Dict]] = {}

    def ensure_date(self, date_str: str) -> List[Dict]:
        if date_str in self._candles_by_date:
            return self._candles_by_date[date_str]
        path = find_tick_file(self.data_dir, date_str)
        if path is None:
            self._candles_by_date[date_str] = []
            return []
        rows = list(iter_exchange_rows(path))
        rows.sort(key=lambda x: x[0])  # стабильная сортировка, одинаковые ts сохраняются
        candles = build_candles(rows, self.tf_min)
        self._candles_by_date[date_str] = candles
        return candles
# ---------------------------------------------------------------------------
# Индикаторы фильтров (инкрементальные, готовность по числу закрытых свечей)
# ---------------------------------------------------------------------------

class EMAIndicator:
    """EMA с SMA-затравкой: значение появляется после period закрытых свечей."""

    def __init__(self, period: int):
        self.period = int(period)
        self.value: Optional[float] = None
        self._seed: List[float] = []
        self.count = 0

    def update(self, close: float) -> Optional[float]:
        self.count += 1
        if self.value is None:
            self._seed.append(close)
            if len(self._seed) >= self.period:
                self.value = sum(self._seed) / self.period
                self._seed = []
            return self.value
        alpha = 2.0 / (self.period + 1.0)
        self.value += alpha * (close - self.value)
        return self.value


class RSIWilder:
    """RSI по Уайлдеру. Готов после period+1 закрытых свечей."""

    def __init__(self, period: int):
        self.period = int(period)
        self.prev: Optional[float] = None
        self.avg_gain: Optional[float] = None
        self.avg_loss: Optional[float] = None
        self._gains: List[float] = []
        self._losses: List[float] = []
        self.count = 0
        self.value: Optional[float] = None

    def update(self, close: float) -> Optional[float]:
        self.count += 1
        if self.prev is None:
            self.prev = close
            return None
        change = close - self.prev
        self.prev = close
        gain = change if change > 0.0 else 0.0
        loss = -change if change < 0.0 else 0.0
        if self.avg_gain is None:
            self._gains.append(gain)
            self._losses.append(loss)
            if len(self._gains) >= self.period:
                self.avg_gain = sum(self._gains) / self.period
                self.avg_loss = sum(self._losses) / self.period
                self._gains = []
                self._losses = []
                self.value = self._rsi()
            return self.value
        self.avg_gain = (self.avg_gain * (self.period - 1) + gain) / self.period
        self.avg_loss = (self.avg_loss * (self.period - 1) + loss) / self.period
        self.value = self._rsi()
        return self.value

    def _rsi(self) -> float:
        if self.avg_loss == 0.0:
            return 100.0 if self.avg_gain > 0.0 else 50.0
        rs = self.avg_gain / self.avg_loss
        return 100.0 - 100.0 / (1.0 + rs)


class ADXWilder:
    """ADX/+DI/-DI по Уайлдеру.

    Готовность: +DI/-DI при count >= period+1 (на этой свече затравка DI),
    ADX при count >= 2*period+1 (period значений DX начиная со свечи period+2).
    """

    def __init__(self, period: int):
        self.period = int(period)
        self.prev_high: Optional[float] = None
        self.prev_low: Optional[float] = None
        self.prev_close: Optional[float] = None
        self._trs: List[float] = []
        self._pdms: List[float] = []
        self._ndms: List[float] = []
        self.atr: Optional[float] = None
        self.pdm_s: Optional[float] = None
        self.ndm_s: Optional[float] = None
        self.pdi: Optional[float] = None
        self.ndi: Optional[float] = None
        self._dxs: List[float] = []
        self.adx: Optional[float] = None
        self.count = 0

    def update(self, high: float, low: float, close: float) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        self.count += 1
        if self.prev_high is None:
            self.prev_high, self.prev_low, self.prev_close = high, low, close
            return None, None, None
        up_move = high - self.prev_high
        down_move = self.prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr = max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        self.prev_high, self.prev_low, self.prev_close = high, low, close

        if self.atr is None:
            self._trs.append(tr)
            self._pdms.append(plus_dm)
            self._ndms.append(minus_dm)
            if len(self._trs) >= self.period:
                self.atr = sum(self._trs)
                self.pdm_s = sum(self._pdms)
                self.ndm_s = sum(self._ndms)
                self.pdi, self.ndi = self._di()
                self._trs = []
                self._pdms = []
                self._ndms = []
            return self.adx, self.pdi, self.ndi

        self.atr = self.atr - self.atr / self.period + tr
        self.pdm_s = self.pdm_s - self.pdm_s / self.period + plus_dm
        self.ndm_s = self.ndm_s - self.ndm_s / self.period + minus_dm
        self.pdi, self.ndi = self._di()
        denom = self.pdi + self.ndi
        dx = 100.0 * abs(self.pdi - self.ndi) / denom if denom > 0.0 else 0.0
        if self.adx is None:
            self._dxs.append(dx)
            if len(self._dxs) >= self.period:
                self.adx = sum(self._dxs) / self.period
                self._dxs = []
            return self.adx, self.pdi, self.ndi
        self.adx = (self.adx * (self.period - 1) + dx) / self.period
        return self.adx, self.pdi, self.ndi

    def _di(self) -> Tuple[float, float]:
        if self.atr == 0.0:
            return 0.0, 0.0
        return 100.0 * self.pdm_s / self.atr, 100.0 * self.ndm_s / self.atr


class TFIndicatorSeries:
    """Ряд снапшотов индикаторов по закрытым минутным свечам.

    Строится один раз на дату (свечи дней прогрева + тестового дня) и
    переиспользуется всеми конфигурациями. Значение на момент времени T —
    последний снапшот с end <= T (end — момент закрытия свечи), т.е. будущие
    свечи принципиально не могут попасть в решение.

    Для режимов ADX_B/C/D снапшот хранит также два предыдущих закрытых
    значения ADX (adx_prev1, adx_prev2; None, если ещё неготовы).
    """

    def __init__(self, tf_min: int, cfg: Dict):
        self.tf_min = tf_min
        self.ema_fast = EMAIndicator(int(cfg["filters"]["ema"]["fast"]))
        self.ema_slow = EMAIndicator(int(cfg["filters"]["ema"]["slow"]))
        self.rsi = RSIWilder(int(cfg["filters"]["rsi"]["period"]))
        self.adx = ADXWilder(int(cfg["filters"]["adx"]["period"]))
        self.ends: List[datetime] = []
        self.snaps: List[Dict] = []
        self.candles_total = 0
        self.candles_used = 0
        self.candles_skipped_unknown_close = 0
        self._adx_hist: List[Optional[float]] = []  # последние значения ADX

    def feed_candles(self, candles: Sequence[Dict]) -> None:
        for c in candles:
            self.candles_total += 1
            if not c["close_known"] or c["close"] is None:
                self.candles_skipped_unknown_close += 1
                continue
            self.candles_used += 1
            ema_f = self.ema_fast.update(c["close"])
            ema_s = self.ema_slow.update(c["close"])
            rsi_v = self.rsi.update(c["close"])
            adx_v, pdi_v, ndi_v = self.adx.update(c["high"], c["low"], c["close"])
            self._adx_hist.append(adx_v)
            adx_prev1 = self._adx_hist[-2] if len(self._adx_hist) >= 2 else None
            adx_prev2 = self._adx_hist[-3] if len(self._adx_hist) >= 3 else None
            self.ends.append(c["end"])
            self.snaps.append({
                "end": c["end"],
                "n": self.candles_used,
                "close": c["close"],
                "ema_fast": ema_f,
                "ema_slow": ema_s,
                "rsi": rsi_v,
                "adx": adx_v,
                "adx_prev1": adx_prev1,
                "adx_prev2": adx_prev2,
                "pdi": pdi_v,
                "ndi": ndi_v,
            })

    def snapshot_at(self, t_msk_naive: datetime) -> Optional[Dict]:
        idx = bisect.bisect_right(self.ends, t_msk_naive) - 1
        if idx < 0:
            return None
        return self.snaps[idx]


# ---------------------------------------------------------------------------
# VWAP торгового дня (накопительный по тикам, сброс на каждую сессию)
# ---------------------------------------------------------------------------

class VwapDay:
    """Накопительный VWAP за сессию по фактическим ценам и объёмам сделок:
    VWAP(t) = SUM(price*qty по сделкам с ts<=t) / SUM(qty). Будущие объёмы
    не используются; при нулевом объёме VWAP считается неготовым."""

    def __init__(self, rows: Sequence[Tuple[datetime, float, int]]):
        self.times: List[datetime] = []
        self.cum_pv: List[float] = []
        self.cum_q: List[float] = []
        pv = 0.0
        q = 0.0
        for ts, price, qty in rows:
            pv += price * qty
            q += qty
            self.times.append(ts)
            self.cum_pv.append(pv)
            self.cum_q.append(q)

    def at(self, ts: datetime) -> Optional[float]:
        idx = bisect.bisect_right(self.times, ts)
        if idx == 0:
            return None
        q = self.cum_q[idx - 1]
        if q <= 0.0:
            return None
        return self.cum_pv[idx - 1] / q


# ---------------------------------------------------------------------------
# Оценка фильтров на момент фактического входа
# ---------------------------------------------------------------------------

def adx_mode_verdict(adx_mode: str, snap: Dict, cfg: Dict) -> List[str]:
    """Проверка режима ADX по закрытым значениям на момент входа.

    ADX показывает силу тренда, а не направление цены: направление входа
    (только лонг) определяется основной стратегией БСТ/МСТ/MACD и не
    зависит от режима ADX. Все значения берутся из снапшота последней
    ЗАКРЫТОЙ минутной свечи — будущие свечи недоступны по построению.
    """
    adxcfg = cfg["filters"]["adx"]
    adx = snap.get("adx")
    prev1 = snap.get("adx_prev1")
    prev2 = snap.get("adx_prev2")
    if adx is None:
        return [R_ADX_NOT_READY]
    if adx_mode == "ADX_A":
        # ADX_A — старый фильтр: ADX(14) > 25.
        if adx <= float(adxcfg["adx_a_min"]):
            return [R_ADX_TOO_LOW]
        return []
    if adx_mode == "ADX_B":
        # ADX_B — растущий ADX: ADX >= 20 и текущее закрытое значение выше
        # предыдущего закрытого значения.
        if adx < float(adxcfg["adx_b_min"]):
            return [R_ADX_TOO_LOW]
        if prev1 is None or not (adx > prev1):
            return [R_ADX_NOT_RISING]
        return []
    if adx_mode == "ADX_C":
        # ADX_C — устойчивый рост: ADX >= 20 и рост два последовательных
        # минутных интервала (adx > prev1 > prev2).
        if adx < float(adxcfg["adx_c_min"]):
            return [R_ADX_TOO_LOW]
        if prev1 is None or prev2 is None or not (adx > prev1 > prev2):
            return [R_ADX_NOT_SUSTAINED]
        return []
    if adx_mode == "ADX_D":
        # ADX_D — мягкий растущий: ADX >= 20 и (выше предыдущего ИЛИ
        # (ADX >= 25 и не снижается, т.е. adx >= prev1)).
        if adx < float(adxcfg["adx_d_min"]):
            return [R_ADX_TOO_LOW]
        if prev1 is not None and adx > prev1:
            return []
        if adx >= float(adxcfg["adx_d_strong"]) and prev1 is not None and adx >= prev1:
            return []
        if prev1 is None:
            return [R_ADX_NOT_SOFT]
        return [R_ADX_NOT_SOFT]
    raise ConfigError("Неизвестный режим ADX: %r" % adx_mode)


def evaluate_filters(active: Sequence[str], price: float, ts: datetime,
                     snap: Optional[Dict], vwap_day: Optional[VwapDay],
                     cfg: Dict, adx_mode: Optional[str] = None
                     ) -> Tuple[Dict[str, Optional[float]], List[str]]:
    """Проверяет активные фильтры непосредственно перед входом.

    Возвращает (значения индикаторов для журнала, список причин отказа).
    Отказы ВСЕХ непрошедших фильтров собираются вместе. Значения, которых
    нет на этот момент, остаются None (в CSV — пусто).
    """
    vals: Dict[str, Optional[float]] = {
        "ema50": None, "ema200": None, "rsi14": None,
        "vwap": None, "adx14": None, "adx_prev1": None, "adx_prev2": None,
        "plus_di": None, "minus_di": None,
    }
    reasons: List[str] = []
    ema_cfg = cfg["filters"]["ema"]
    rsi_cfg = cfg["filters"]["rsi"]

    if "EMA" in active:
        warm_min = int(ema_cfg["warmup_min"])
        if snap is None or snap["n"] < warm_min or snap["ema_slow"] is None:
            reasons.append(R_EMA_NOT_READY)
        else:
            vals["ema200"] = snap["ema_slow"]
            # EMA50 рассчитывается и записывается, даже если режим использует
            # только EMA200.
            if snap["ema_fast"] is not None:
                vals["ema50"] = snap["ema_fast"]
            if ema_cfg["mode"] == "price_above_ema200":
                ok = price > snap["ema_slow"]
            else:  # ema50_above_ema200
                ok = (vals["ema50"] is not None
                      and price > snap["ema_slow"]
                      and vals["ema50"] > snap["ema_slow"])
            if not ok:
                reasons.append(R_EMA_FILTER_FAILED)

    if "RSI" in active:
        if snap is None or snap["rsi"] is None:
            reasons.append(R_RSI_NOT_READY)
        else:
            vals["rsi14"] = snap["rsi"]
            if snap["rsi"] <= float(rsi_cfg["min"]):
                reasons.append(R_RSI_TOO_LOW)
            elif snap["rsi"] > float(rsi_cfg["max"]):
                reasons.append(R_RSI_TOO_HIGH)

    if "VWAP" in active:
        vwap_v = vwap_day.at(ts) if vwap_day is not None else None
        if vwap_v is None:
            reasons.append(R_VWAP_NOT_READY)
        else:
            vals["vwap"] = vwap_v
            if not (price > vwap_v):
                reasons.append(R_VWAP_FILTER_FAILED)

    if "ADX" in active:
        if snap is None:
            reasons.append(R_ADX_NOT_READY)
        else:
            vals["adx14"] = snap["adx"]
            vals["adx_prev1"] = snap["adx_prev1"]
            vals["adx_prev2"] = snap["adx_prev2"]
            vals["plus_di"] = snap["pdi"]
            vals["minus_di"] = snap["ndi"]
            reasons.extend(adx_mode_verdict(adx_mode or "ADX_A", snap, cfg))

    return vals, reasons


# ---------------------------------------------------------------------------
# Состояние ожидания входа для вариантов A-E
# ---------------------------------------------------------------------------

class WaitState:
    """Ожидающий сигнал одного варианта входа.

    A — вход на следующем уникальном тике после сигнала.
    B/C/D — отслеживание максимума, ожидание отката на порог (0.05% / 0.10%
    / 0.15%), затем вход на первом тике, цена которого выше предыдущего
    тика; тайм-аут (по умолчанию 5 минут) проверяется на каждом тике после
    сигнала.
    E — решение на первом тике после сигнала: вход разрешён, если цена не
    превышает минимум сигнальной свечи более чем на entry_e_max_dist_pct.
    """

    __slots__ = ("ts", "price", "bar_open", "bar_low", "peak", "previous", "pulled")

    def __init__(self, ts: datetime, price: float, bar_open: Optional[float], bar_low: float):
        self.ts = ts
        self.price = price
        self.bar_open = bar_open
        self.bar_low = bar_low
        self.peak = price
        self.previous = price
        self.pulled = False

    def on_entry_tick(self, mode: str, ts: datetime, price: float,
                      e_dist: float, timeout_sec: float) -> Tuple[str, Optional[str]]:
        """Возвращает ("enter", None) | ("cancel", reason) | ("wait", None)."""
        if mode == "A":
            return "enter", None
        if mode == "E":
            if price > self.bar_low * (1.0 + e_dist):
                return "cancel", R_DISTANCE_FROM_LOW
            return "enter", None
        # B/C/D
        if (ts - self.ts).total_seconds() > timeout_sec:
            return "cancel", R_TIMEOUT_5MIN
        self.peak = max(self.peak, price)
        enter = False
        if self.pulled:
            enter = price > self.previous
        elif (self.peak - price) / self.peak >= PULLBACK_THRESHOLD[mode]:
            self.pulled = True
        self.previous = price
        if enter:
            return "enter", None
        return "wait", None


def stop_for_mode(stop_mode: str, bar_open: Optional[float], bst_line: Optional[float],
                  fill_price: float) -> Tuple[Optional[float], Optional[str]]:
    """Начальный стоп по варианту. Возвращает (stop, reason_or_None).

    Стоп не подставляется искусственно: если источник неизвестен — стоп None.
    """
    if stop_mode == "BST":
        if bst_line is None:
            return None, R_INVALID_STOP_UNKNOWN
        return bst_line, None
    if bar_open is None:
        return None, R_UNKNOWN_SIGNAL_OPEN
    if stop_mode == "OPEN":
        return bar_open, None
    if stop_mode == "OPEN_MINUS_002":
        return bar_open * (1.0 - 0.0002), None
    if stop_mode == "OPEN_MINUS_005":
        return bar_open * (1.0 - 0.0005), None
    raise ConfigError("Неизвестный вариант стопа: %r" % stop_mode)


# ---------------------------------------------------------------------------
# Контекст параметров
# ---------------------------------------------------------------------------

class EngineContext:
    """Неизменяемые параметры прогона, общие для всех конфигураций фазы."""

    __slots__ = (
        "cfg", "session_end", "warmup_bars", "e_dist", "timeout_sec",
        "commission_buy", "commission_sell", "slippage_buy", "slippage_sell",
        "be_activation_pct", "be_stop_level_pct",
        "trail_activation_pct", "trail_step_pct", "trail_offset_pct",
        "verbose_events",
    )

    def __init__(self, cfg: Dict, be_ts_variant: str = BE_TS_NEW, verbose_events: bool = False):
        self.cfg = cfg
        self.session_end = cfg["_session_end_time"]
        self.warmup_bars = int(cfg["warmup_bars"])
        self.e_dist = float(cfg["entry_e_max_dist_pct"])
        self.timeout_sec = float(cfg["pullback_timeout_sec"])
        self.commission_buy = float(cfg["commission_buy"])
        self.commission_sell = float(cfg["commission_sell"])
        self.slippage_buy = float(cfg["slippage_buy"])
        self.slippage_sell = float(cfg["slippage_sell"])
        if be_ts_variant == BE_TS_OLD:
            # Контрольный прогон: прежние параметры сопровождения
            # (дефолты vkco_engine.py на момент V2).
            self.be_activation_pct = float(cfg["old_be_activation_pct"])
            self.be_stop_level_pct = float(cfg["old_be_stop_level_pct"])
            self.trail_activation_pct = float(cfg["old_trail_activation_pct"])
            self.trail_step_pct = float(cfg["old_trail_step_pct"])
            self.trail_offset_pct = float(cfg["old_trail_offset_pct"])
        else:
            self.be_activation_pct = float(cfg["be_activation_pct"])
            self.be_stop_level_pct = float(cfg["be_stop_level_pct"])
            self.trail_activation_pct = float(cfg["trail_activation_pct"])
            self.trail_step_pct = float(cfg["trail_step_pct"])
            self.trail_offset_pct = float(cfg["trail_offset_pct"])
        self.verbose_events = bool(verbose_events)


# ---------------------------------------------------------------------------
# Управление открытой позицией: SL / Breakeven / Trailing / конец сессии.
# Порт логики IntrabarEngine._manage_position_tick и _close_at_session_end
# из vkco_engine.py — порядок проверок не изменён, изменены только параметры.
# ---------------------------------------------------------------------------

class PositionGuard:
    def __init__(self, ctx: EngineContext):
        self.ctx = ctx

    def manage(self, position: Dict, ts: datetime, price: float) -> Optional[str]:
        """Проверки на уникальном тике. Возвращает причину выхода или None.

        Порядок как в базовом движке: сначала проверяется СТАРЫЙ стоп,
        только потом активируются BE/TS (новый стоп сработает на следующем
        уникальном тике). Стоп никогда не понижается: stop_price = max(старый,
        BE-уровень, TS-уровень); механизм BE не может ухудшить защитный
        уровень, установленный TS, и наоборот."""
        ctx = self.ctx
        entry = position["entry_price"]
        active_stop = position["stop_price"]
        if price <= active_stop:
            exit_price = price * (1.0 - ctx.slippage_sell)
            gross = exit_price - entry
            reason = position.get("stop_type", EXIT_INITIAL_BST_SL)
            position.update({
                "exit_time": ts.isoformat(),
                "exit_price": exit_price,
                "exit_reason": reason,
                "gross_pnl_per_share": gross,
                "commission_sell": exit_price * ctx.commission_sell,
                "net_pnl_per_share": gross - position["entry_commission"] - exit_price * ctx.commission_sell,
                "final_stop_price": active_stop,
                "final_stop_type": reason,
            })
            return reason

        # Breakeven — одноразовый храповик, на текущем тике не проверяется.
        if not position.get("be_active") and price >= entry * (1.0 + ctx.be_activation_pct):
            be_stop = entry * (1.0 + ctx.be_stop_level_pct)
            old = position["stop_price"]
            position["be_active"] = True
            position["be_stop_price"] = be_stop
            position["stop_price"] = max(old, be_stop)
            if position["stop_price"] > old:
                position["stop_type"] = EXIT_BREAKEVEN

        # Trailing: активация, затем шаги от хай-уотермарки.
        if not position.get("ts_active") and price >= entry * (1.0 + ctx.trail_activation_pct):
            position["ts_active"] = True
            position["trail_peak_price"] = price
            position["trail_step_anchor"] = price
            ts_stop = price * (1.0 - ctx.trail_offset_pct)
            old = position["stop_price"]
            position["stop_price"] = max(old, ts_stop)
            if position["stop_price"] > old:
                position["stop_type"] = EXIT_TRAILING
            position["trail_next_step_price"] = price * (1.0 + ctx.trail_step_pct)
        elif position.get("ts_active"):
            position["trail_peak_price"] = max(position["trail_peak_price"], price)
            if price >= position["trail_next_step_price"]:
                old = position["stop_price"]
                ts_stop = position["trail_peak_price"] * (1.0 - ctx.trail_offset_pct)
                position["stop_price"] = max(old, ts_stop)
                if position["stop_price"] > old:
                    position["stop_type"] = EXIT_TRAILING
                position["trail_step_anchor"] = position["trail_peak_price"]
                position["trail_next_step_price"] = position["trail_step_anchor"] * (1.0 + ctx.trail_step_pct)
        return None

    def close_session_end(self, position: Dict, ts: datetime, price: float) -> None:
        """Закрытие по окончании сессии на первом уникальном тике после cutoff."""
        ctx = self.ctx
        fill = price * (1.0 - ctx.slippage_sell)
        gross = fill - position["entry_price"]
        position.update({
            "exit_time": ts.isoformat(),
            "exit_price": fill,
            "exit_reason": EXIT_SESSION_END,
            "gross_pnl_per_share": gross,
            "commission_sell": fill * ctx.commission_sell,
            "net_pnl_per_share": gross - position["entry_commission"] - fill * ctx.commission_sell,
        })

    def mark_unfilled(self, position: Dict, cutoff_iso: str, reason: str) -> None:
        position.update({
            "exit_time": None,
            "exit_price": None,
            "exit_reason": EXIT_SESSION_END_UNFILLED,
            "session_end_time": cutoff_iso,
            "session_end_status": reason,
        })
# ---------------------------------------------------------------------------
# Запись «сырого» потока базового движка (один прогон на день)
# ---------------------------------------------------------------------------

class RecorderEngine(IntrabarEngine):
    """Один прогон IntrabarEngine на торговый день.

    Записывает для каждого уникального тика «сырые» индикаторные события
    (mst_up/mst_down, macd_up/macd_down, bst_up, направление и линию БСТ,
    open/low текущей минуты, признаки прогрева и сессии). Эти события НЕ
    зависят от того, есть ли позиция: вычисляются только из индикаторов.
    Поток затем многократно используется матричным движком для всех
    конфигураций без повторного пересчёта SuperTrend/MACD.

    Важно:
      * собственные позиции базового движка на записанный поток не влияют;
      * линия и направление БСТ берутся из preview ТЕКУЩЕГО тика (ровно как
        в базовом движке при заполнении): SuperTrend.preview не имеет
        побочных эффектов (см. vkco_engine.py);
      * признак прогрева берётся ПОСЛЕ возможного коммита бара на этом тике —
        именно так его видит блок триггера базового движка.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.stream: List[Tuple] = []
        # Состояние на последнем обработанном тике — для диагностики.
        self.last_preview: Dict = {}

    def _one_price(self, ts: datetime, price: float) -> None:
        pre_mst = self.mst_event
        pre_bst = self.bst_event
        pre_macd = self.macd_event
        super()._one_price(ts, price)
        post_mst = self.mst_event          # = ms["direction"] этого тика
        post_bst = self.bst_event          # = bs["direction"] этого тика
        post_macd = self.macd_event        # = (mc["macd"], mc["signal"]) этого тика
        cur = self.current
        bar_open = cur.open if cur is not None else None
        bar_low = cur.low if cur is not None else None
        bst_line = None
        mst_line = None
        if cur is not None and cur.close is not None:
            # Preview на том же состоянии бара, на котором его считал базовый
            # движок внутри этого тика (side-effect-free).
            bst_pv = self.bst.preview(cur.high, cur.low, cur.close)
            bst_line = bst_pv["line"]
            mst_pv = self.mst.preview(cur.high, cur.low, cur.close)
            mst_line = mst_pv["line"]
        local_naive = _msk_naive(ts)
        warmed = self.bar_count >= self.warmup_bars
        self.stream.append((
            ts, price,
            pre_mst != 1 and post_mst == 1,           # 2: mst_up
            pre_mst == 1 and post_mst == -1,          # 3: mst_down
            pre_macd is not None and pre_macd[0] <= pre_macd[1] and post_macd[0] > post_macd[1],   # 4: macd_up
            pre_macd is not None and pre_macd[0] >= pre_macd[1] and post_macd[0] < post_macd[1],   # 5: macd_down
            pre_bst != 1 and post_bst == 1,           # 6: bst_up
            post_bst,                                  # 7: bst_dir (preview этого тика)
            bst_line,                                  # 8
            bar_open, bar_low,                         # 9, 10
            warmed,                                    # 11
            local_naive.time() < self.session_end,     # 12: before_session_end
            local_naive,                               # 13
        ))
        self.last_preview = {
            "ts": ts.isoformat(),
            "price": price,
            "mst_dir": post_mst,
            "mst_line": mst_line,
            "bst_dir": post_bst,
            "bst_line": bst_line,
            "macd_line": None if post_macd is None else post_macd[0],
            "macd_signal": None if post_macd is None else post_macd[1],
            "bar_count": self.bar_count,
            "warmed": warmed,
        }


def record_day_stream(ticks: List[Tick], cfg: Dict) -> RecorderEngine:
    eng = RecorderEngine(
        warmup_bars=int(cfg["warmup_bars"]),
        commission_rate=float(cfg["commission_sell"]),
        slippage_rate=float(cfg["slippage_sell"]),
        session_end=cfg["_session_end_time"],
    )
    eng.run(ticks)
    return eng


def event_indices(stream: Sequence[Tuple]) -> List[int]:
    """Индексы тиков-событий (любое событие разрешений/сигнала).

    Пока у конфигурации нет позиции и ожидающего сигнала, её состояние
    может измениться только на тике-событии: армирование разрешений и
    сигналы возможны только на mst_up/mst_down/macd_up/macd_down/bst_up.
    Это позволяет матричному движку перескакивать «пустые» тики без
    изменения результатов."""
    idx = []
    for i, rec in enumerate(stream):
        if rec[2] or rec[3] or rec[4] or rec[5] or rec[6]:
            idx.append(i)
    return idx


# ---------------------------------------------------------------------------
# Матричный движок (replay по записанному потоку)
# ---------------------------------------------------------------------------

class DayResult:
    """Результат прогона одной конфигурации на одном дне."""

    __slots__ = ("date", "trades", "rejects", "signals", "events", "open_at_end",
                 "reject_counts", "rejected_count")

    def __init__(self, date: str):
        self.date = date
        self.trades: List[Dict] = []
        self.rejects: List[Dict] = []
        self.signals = 0
        self.events: List[Dict] = []
        self.open_at_end = 0
        # Счётчики причин отклонений: заполняются при потоковой записи журнала
        # (сами строки отклонений в память не накапливаются).
        self.reject_counts: Dict[str, int] = {}
        self.rejected_count = 0  # число строк, а не сумма причин


class MatrixReplay:
    """Матрица входов/стопов/фильтров поверх записанного потока движка.

    Воспроизводит семантику IntrabarEngine (entry_mode='baseline'):
      * разрешения (MST/MACD), армирование сигнала и сбросы — без изменений;
      * собственный вход базового движка подавлен: позиции открывает только
        матрица, двойных входов нет;
      * управление позицией (SL/BE/TS/конец сессии) — логика базового движка;
      * фильтры проверяются на тике фактического входа по закрытым свечам.
    """

    def __init__(self, ctx: EngineContext, entry_mode: str, stop_mode: str,
                 filter_set: str, active_filters: Sequence[str],
                 adx_mode: Optional[str], phase: str,
                 date_str: str, series: Optional[TFIndicatorSeries],
                 vwap_day: Optional[VwapDay]):
        self.ctx = ctx
        self.entry_mode = entry_mode
        self.stop_mode = stop_mode
        self.filter_set = filter_set
        self.active_filters = tuple(active_filters)
        self.adx_mode = adx_mode
        self.phase = phase
        self.date = date_str
        self.series = series
        self.vwap_day = vwap_day
        self.guard = PositionGuard(ctx)

    # --- служебные -----------------------------------------------------

    def _reject_row(self, wait: Optional[WaitState], ts: datetime, price: float,
                    reasons: List[str], bst_line: Optional[float] = None,
                    entry_would: Optional[float] = None,
                    stop_would: Optional[float] = None) -> Dict:
        vals = diagnostic_values(self.series, self.vwap_day, price, ts,
                                 self.active_filters, self.ctx.cfg, self.adx_mode)
        row = {
            "phase": self.phase,
            "date": self.date,
            "signal_time": wait.ts.isoformat() if wait is not None else ts.isoformat(),
            "reject_time": ts.isoformat(),
            "entry_mode": self.entry_mode,
            "stop_mode": self.stop_mode,
            "filter_set": self.filter_set,
            "adx_mode": self.adx_mode or "",
            "reasons": ";".join(reasons),
            "price_at_eval": round(price, 6),
            "signal_open": None if (wait is None or wait.bar_open is None) else round(wait.bar_open, 6),
            "signal_low": None if wait is None else round(wait.bar_low, 6),
            "bst_line": None if bst_line is None else round(bst_line, 6),
            "entry_price_would_be": None if entry_would is None else round(entry_would, 6),
            "initial_stop_would_be": None if stop_would is None else round(stop_would, 6),
        }
        row.update({k: (None if v is None else round(v, 6)) for k, v in vals.items()})
        return row

    # --- основной цикл -------------------------------------------------

    def run(self, stream: Sequence[Tuple], ev_idx: Sequence[int]) -> DayResult:
        result = DayResult(self.date)
        ctx = self.ctx
        session_end = ctx.session_end
        timeout_sec = ctx.timeout_sec
        e_dist = ctx.e_dist
        slip_buy = ctx.slippage_buy

        trades = result.trades
        rejects = result.rejects
        mst_ready = False
        macd_ready = False
        wait: Optional[WaitState] = None
        position: Optional[Dict] = None
        last_local: Optional[datetime] = None

        i = 0
        n = len(stream)
        while i < n:
            rec = stream[i]
            (ts, price, mst_up, mst_down, macd_up, macd_down,
             bst_up, bst_dir, bst_line, bar_open, bar_low,
             warmed, bse, local_naive) = rec
            last_local = local_naive
            entered_this_tick = False

            # 1. Закрытие позиции по окончании сессии (как в базовом движке).
            if position is not None and local_naive.time() >= session_end:
                self.guard.close_session_end(position, ts, price)
                finalize_trade_row(position)
                position = None
                mst_ready = False
                macd_ready = False

            # 2. Разрешения: сброс по MST/MACD вниз, накопление по вверх.
            if position is None:
                if mst_down or macd_down:
                    mst_ready = False
                    macd_ready = False
                    if wait is not None:
                        rejects.append(self._reject_row(wait, ts, price, [R_PERMISSION_RESET], bst_line))
                        wait = None
                elif warmed and bse:
                    if mst_up:
                        mst_ready = True
                    if macd_up:
                        macd_ready = True

            # 3. Армирование сигнала: БСТ вверх последним/одновременно при
            #    готовых МСТ и MACD (entry_mode='baseline' базового движка).
            if position is None and warmed and bse and bst_up and mst_ready and macd_ready:
                if wait is None:
                    result.signals += 1
                    if self.stop_mode != "BST" and bar_open is None:
                        # Стоп требует открытия сигнальной свечи, а оно неизвестно
                        # (минута началась с неоднозначного батча) — отмена варианта.
                        rejects.append(self._reject_row(None, ts, price, [R_UNKNOWN_SIGNAL_OPEN], bst_line))
                    else:
                        wait = WaitState(ts, price, bar_open, bar_low)
                else:
                    # Повторный сигнал при активном ожидании не используется повторно.
                    result.signals += 1
                    rejects.append(self._reject_row(wait, ts, price, [R_SECOND_SIGNAL], bst_line))

            # 4. Обработка ожидающего сигнала (тики строго после сигнального).
            if wait is not None and ts > wait.ts:
                if bst_dir != 1:
                    rejects.append(self._reject_row(wait, ts, price, [R_BST_DOWN], bst_line))
                    wait = None
                elif local_naive.time() >= session_end:
                    rejects.append(self._reject_row(wait, ts, price, [R_SESSION_END], bst_line))
                    wait = None
                else:
                    decision, reason = wait.on_entry_tick(self.entry_mode, ts, price,
                                                          e_dist, timeout_sec)
                    if decision == "cancel":
                        rejects.append(self._reject_row(wait, ts, price, [reason], bst_line))
                        wait = None
                    elif decision == "enter":
                        fill = price * (1.0 + slip_buy)
                        snap = self.series.snapshot_at(local_naive) if self.series is not None else None
                        vals, freasons = evaluate_filters(self.active_filters, price, ts,
                                                          snap, self.vwap_day, self.ctx.cfg,
                                                          self.adx_mode)
                        if freasons:
                            row = self._reject_row(wait, ts, price, freasons, bst_line,
                                                   entry_would=fill)
                            stop_probe, _ = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                            if stop_probe is not None:
                                row["initial_stop_would_be"] = round(stop_probe, 6)
                            rejects.append(row)
                            wait = None
                        else:
                            stop, stop_reason = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                            if stop is None:
                                rejects.append(self._reject_row(wait, ts, price,
                                                                [stop_reason or R_INVALID_STOP_UNKNOWN],
                                                                bst_line, entry_would=fill))
                            elif stop >= fill:
                                rejects.append(self._reject_row(wait, ts, price, [R_INVALID_STOP],
                                                                bst_line, entry_would=fill,
                                                                stop_would=stop))
                            else:
                                position = self._open_position(wait, ts, price, fill, stop,
                                                               bst_line, vals)
                                trades.append(position)
                                wait = None
                                entered_this_tick = True

            # 5. Управление открытой позицией (SL/BE/TS) — только на тиках
            #    после тика входа (как в базовом движке).
            if position is not None and not entered_this_tick:
                reason = self.guard.manage(position, ts, price)
                if reason is not None:
                    finalize_trade_row(position)
                    position = None
                    mst_ready = False
                    macd_ready = False

            # Перескок «пустых» тиков: пока нет позиции и ожидающего сигнала,
            # состояние может измениться только на тике-событии.
            if position is None and wait is None:
                j = bisect.bisect_right(ev_idx, i)
                if j >= len(ev_idx):
                    break
                i = ev_idx[j]
            else:
                i += 1

        # Конец дня: позиция может остаться незакрытой.
        if position is not None:
            if last_local is not None and last_local.time() >= session_end:
                self.guard.mark_unfilled(position,
                                         datetime.combine(last_local.date(), session_end).isoformat(),
                                         "NO_UNAMBIGUOUS_TICK_BEFORE_DATA_END")
            else:
                position["exit_reason"] = EXIT_OPEN_AT_DATA_END
                result.open_at_end = 1
            finalize_trade_row(position)
            position = None

        return result

    # --- вход в позицию ------------------------------------------------

    def _open_position(self, wait: WaitState, ts: datetime, price: float,
                       fill: float, stop: float, bst_line: Optional[float],
                       vals: Dict[str, Optional[float]]) -> Dict:
        ctx = self.ctx
        risk_pct = (fill - stop) / fill * 100.0 if fill else None
        position = {
            "phase": self.phase,
            "date": self.date,
            "entry_mode": self.entry_mode,
            "stop_mode": self.stop_mode,
            "timeframe": TRADING_TF,
            "filter_set": self.filter_set,
            "adx_mode": self.adx_mode or "",
            "signal_time": wait.ts.isoformat(),
            "entry_time": ts.isoformat(),
            "entry_price": fill,
            "signal_open": wait.bar_open,
            "signal_low": wait.bar_low,
            "bst_line": bst_line,
            "initial_stop": stop,
            "initial_risk_pct": risk_pct,
            "ema50": vals.get("ema50"),
            "ema200": vals.get("ema200"),
            "rsi14": vals.get("rsi14"),
            "vwap": vals.get("vwap"),
            "adx14": vals.get("adx14"),
            "adx_prev1": vals.get("adx_prev1"),
            "adx_prev2": vals.get("adx_prev2"),
            "plus_di": vals.get("plus_di"),
            "minus_di": vals.get("minus_di"),
            # рабочие поля, совместимые с IntrabarEngine
            "initial_stop_bst": stop,
            "stop_price": stop,
            "stop_type": EXIT_INITIAL_BST_SL if self.stop_mode == "BST" else EXIT_INITIAL_SL,
            "entry_commission": fill * ctx.commission_buy,
            "slippage_buy_applied": ctx.slippage_buy,
            "be_active": False,
            "be_stop_price": None,
            "ts_active": False,
            "trail_peak_price": None,
            "trail_step_anchor": None,
            "trail_next_step_price": None,
        }
        return position


def diagnostic_values(series: Optional[TFIndicatorSeries], vwap_day: Optional[VwapDay],
                      price: float, ts: datetime, active_filters: Sequence[str] = (),
                      cfg: Optional[Dict] = None, adx_mode: Optional[str] = None
                      ) -> Dict[str, Optional[float]]:
    """Значения всех индикаторов на момент времени — для журнала отклонений.
    Неготовые значения остаются None."""
    vals: Dict[str, Optional[float]] = {
        "ema50": None, "ema200": None, "rsi14": None,
        "vwap": None, "adx14": None, "adx_prev1": None, "adx_prev2": None,
        "plus_di": None, "minus_di": None,
    }
    if series is not None:
        snap = series.snapshot_at(_msk_naive(ts))
        if snap is not None:
            vals["ema50"] = snap["ema_fast"]
            vals["ema200"] = snap["ema_slow"]
            vals["rsi14"] = snap["rsi"]
            vals["adx14"] = snap["adx"]
            vals["adx_prev1"] = snap["adx_prev1"]
            vals["adx_prev2"] = snap["adx_prev2"]
            vals["plus_di"] = snap["pdi"]
            vals["minus_di"] = snap["ndi"]
    if vwap_day is not None:
        vals["vwap"] = vwap_day.at(ts)
    return vals


def finalize_trade_row(trade: Dict) -> None:
    """Нормализует строку журнала после закрытия/маркировки позиции."""
    if "commission_buy" not in trade:
        trade["commission_buy"] = trade.get("entry_commission")
    if "commission_sell" not in trade and "exit_commission" in trade:
        trade["commission_sell"] = trade["exit_commission"]
    trade.setdefault("exit_reason", None)
    trade.setdefault("exit_time", None)
    trade.setdefault("exit_price", None)
    trade.setdefault("gross_pnl_per_share", None)
    trade.setdefault("net_pnl_per_share", None)
    trade["be_active"] = bool(trade.get("be_active", False))
    trade["ts_active"] = bool(trade.get("ts_active", False))


# ---------------------------------------------------------------------------
# Финансовые метрики
# ---------------------------------------------------------------------------

def _duration_minutes(trade: Dict) -> Optional[float]:
    try:
        et = datetime.fromisoformat(trade["entry_time"])
        xt = datetime.fromisoformat(trade["exit_time"])
        return (xt - et).total_seconds() / 60.0
    except (KeyError, TypeError, ValueError):
        return None


def compute_metrics(day_results: List[DayResult]) -> Dict:
    """Считает метрики отчёта по закрытым сделкам.

    Незакрытые сделки не смешиваются с реализованным результатом.
    Profit Factor считается по ЧИСТЫМ результатам закрытых сделок;
    при отсутствии убыточных сделок возвращается None. Просадка — по
    последовательности закрытых сделок в хронологическом порядке.
    max_loss_streak — максимальная серия убыточных закрытых сделок подряд.
    """
    trades = [t for dr in day_results for t in dr.trades]
    rejects = [r for dr in day_results for r in dr.rejects]
    signals = sum(dr.signals for dr in day_results)
    closed = [t for t in trades if t.get("exit_price") is not None]
    unclosed = [t for t in trades if t.get("exit_price") is None]
    # Отклонения при потоковой записи не хранятся в памяти: строки ушли в CSV,
    # в DayResult остались только счётчики причин.
    reject_total = sum(len(dr.rejects) + dr.rejected_count for dr in day_results)

    nets = [t["net_pnl_per_share"] for t in closed]
    grosses = [t["gross_pnl_per_share"] for t in closed]
    wins = [n for n in nets if n > 0.0]
    losses = [n for n in nets if n < 0.0]
    zero = [n for n in nets if n == 0.0]

    equity = 0.0
    peak = 0.0
    drawdown = 0.0
    streak = 0
    max_streak = 0
    for n_ in nets:  # хронологический порядок: day_results и trades упорядочены
        equity += n_
        if equity > peak:
            peak = equity
        if peak - equity > drawdown:
            drawdown = peak - equity
        if n_ < 0.0:
            streak += 1
            if streak > max_streak:
                max_streak = streak
        else:
            streak = 0

    risks = [t["initial_risk_pct"] for t in trades if t.get("initial_risk_pct") is not None]
    durations = [d for d in (_duration_minutes(t) for t in closed) if d is not None]

    exit_counts = {
        "exits_initial_sl": 0,
        "exits_breakeven": 0,
        "exits_trailing": 0,
        "exits_session_end": 0,
    }
    initial_sl_loss_sum = 0.0
    for t in closed:
        reason = t.get("exit_reason")
        if reason in (EXIT_INITIAL_BST_SL, EXIT_INITIAL_SL):
            exit_counts["exits_initial_sl"] += 1
            net = t.get("net_pnl_per_share") or 0.0
            if net < 0.0:
                initial_sl_loss_sum += net
        elif reason == EXIT_BREAKEVEN:
            exit_counts["exits_breakeven"] += 1
        elif reason == EXIT_TRAILING:
            exit_counts["exits_trailing"] += 1
        elif reason == EXIT_SESSION_END:
            exit_counts["exits_session_end"] += 1
    unclosed_unfilled = sum(1 for t in unclosed if t.get("exit_reason") == EXIT_SESSION_END_UNFILLED)
    unclosed_open = len(unclosed) - unclosed_unfilled

    rejected_by_reason: Dict[str, int] = {}
    for dr in day_results:
        if dr.rejects:
            # строки ещё в памяти (используется тестами)
            for r in dr.rejects:
                for code in (r.get("reasons") or "").split(";"):
                    if code:
                        rejected_by_reason[code] = rejected_by_reason.get(code, 0) + 1
        else:
            for code, cnt in getattr(dr, "reject_counts", {}).items():
                rejected_by_reason[code] = rejected_by_reason.get(code, 0) + cnt

    loss_sum = sum(losses)
    profit_factor = (sum(wins) / abs(loss_sum)) if losses else None

    return {
        "signals": signals,
        "entries_opened": len(trades),
        "rejected_signals": reject_total,
        "trades_closed": len(closed),
        "trades_unclosed": len(unclosed),
        "profitable_trades": len(wins),
        "losing_trades": len(losses),
        "breakeven_trades": len(zero),
        "win_rate": (len(wins) / len(closed)) if closed else None,
        "gross_pnl_per_share_total": round(sum(grosses), 6) if closed else 0.0,
        "net_pnl_per_share_total": round(sum(nets), 6) if closed else 0.0,
        "net_pnl_per_trade_avg": round(mean(nets), 6) if nets else None,
        "avg_win": round(mean(wins), 6) if wins else None,
        "avg_loss": round(mean(losses), 6) if losses else None,
        "profit_factor": round(profit_factor, 6) if profit_factor is not None else None,
        "profit_factor_note": ("нет убыточных сделок среди закрытых" if (closed and not losses) else None),
        "max_drawdown_per_share": round(drawdown, 6),
        "max_loss_streak": max_streak,
        "mean_initial_risk_pct": round(mean(risks), 4) if risks else None,
        "median_initial_risk_pct": round(median(risks), 4) if risks else None,
        "avg_duration_min": round(mean(durations), 3) if durations else None,
        **exit_counts,
        "initial_sl_loss_sum": round(initial_sl_loss_sum, 6),
        "unclosed_session_end_unfilled": unclosed_unfilled,
        "unclosed_open_at_data_end": unclosed_open,
        "rejected_by_reason": rejected_by_reason,
    }
# ---------------------------------------------------------------------------
# Запись отчётов (UTF-8 с BOM, читается в Excel)
# ---------------------------------------------------------------------------

def fmt_csv(value) -> str:
    """None -> пустая строка (не ноль!), bool -> yes/no, float -> до 6 знаков."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return ("%f" % round(value, 6)).rstrip("0").rstrip(".")
    return str(value)


def write_csv_bom(path: Path, fields: Sequence[str], rows: Sequence[Dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: fmt_csv(row.get(k)) for k in fields})


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)


def round_metrics(metrics: Dict) -> Dict:
    out = {}
    for k, v in metrics.items():
        if isinstance(v, float):
            out[k] = round(v, 6)
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Данные прошлых отчётов (для обоснования выбора стопа)
# ---------------------------------------------------------------------------

def previous_reports_stop_evidence(root: Path) -> Tuple[List[Dict], List[str]]:
    """Собирает статистику стопов из ПРЕДЫДУЩИХ отчётов репозитория.

    Источники (если существуют, файлы не изменяются):
      * reports/vkco_tester_v2/comparison.csv — матрица 640 конфигураций
        на 5m/15m за 2 дня (V2);
      * reports/available_days/daily.csv — базовые прогоны движка по дням
        (стоп BST, старые параметры BE);
      * reports/latest_intrabar/engine_summary.json — прогон движка
        2026-12-21..2026-12-23 (стоп BST, дефолтные BE/TS).
    Возвращает (таблица агрегатов по стопам, список примечаний).
    """
    notes: List[str] = []
    per_stop: Dict[str, Dict] = {}

    def acc(stop: str, **kw) -> None:
        d = per_stop.setdefault(stop, {
            "stop_mode": stop, "trades_closed": 0, "entries_opened": 0,
            "exits_initial_sl": 0, "exits_breakeven": 0, "exits_trailing": 0,
            "exits_session_end": 0, "net_pnl": 0.0, "max_drawdown": 0.0,
            "source": [],
        })
        for k, v in kw.items():
            if k in ("source",):
                d[k].append(v)
            elif isinstance(v, (int, float)):
                d[k] = d.get(k, 0) + v

    cmp_csv = root / "reports" / "vkco_tester_v2" / "comparison.csv"
    if cmp_csv.is_file():
        with cmp_csv.open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        n = 0
        for r in rows:
            s = r.get("stop_mode")
            if s not in STOP_MODES:
                continue
            n += 1
            acc(s,
                trades_closed=int(float(r.get("trades_closed") or 0)),
                entries_opened=int(float(r.get("entries_opened") or 0)),
                exits_initial_sl=int(float(r.get("exits_initial_sl") or 0)),
                exits_breakeven=int(float(r.get("exits_breakeven") or 0)),
                exits_trailing=int(float(r.get("exits_trailing") or 0)),
                exits_session_end=int(float(r.get("exits_session_end") or 0)),
                net_pnl=float(r.get("net_pnl") or 0.0),
                max_drawdown=float(r.get("max_drawdown") or 0.0))
        if n:
            for s in per_stop.values():
                s["source"].append("reports/vkco_tester_v2/comparison.csv (5m/15m, 2 дня, 640 конфигураций)")
            notes.append("V2: всего %d строк матрицы учтено (по каждой конфигурации суммированы сделки и PnL)." % n)

    daily = root / "reports" / "available_days" / "daily.csv"
    if daily.is_file():
        with daily.open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        trades = sum(int(float(r.get("trades") or 0)) for r in rows)
        net = sum(float(r.get("net_pnl") or 0.0) for r in rows)
        notes.append(
            "Базовые прогоны движка по %d дням (reports/available_days/daily.csv, стоп BST, "
            "старые BE-параметры): %d сделок, суммарный net %.4f руб/акцию." % (len(rows), trades, net))
        acc("BST", trades_closed=0, net_pnl=0.0)  # источник описан в notes, сделки V2 не дублируем

    latest = root / "reports" / "latest_intrabar" / "engine_summary.json"
    if latest.is_file():
        try:
            payload = json.loads(latest.read_text(encoding="utf-8"))
            notes.append(
                "Прогон IntrabarEngine 2026-12-21..2026-12-23 (reports/latest_intrabar, стоп BST, "
                "дефолтные BE/TS): %d сделок, net %.4f руб/акцию." % (
                    payload.get("trades_closed", 0), payload.get("net_pnl_per_share_sum", 0.0)))
        except (ValueError, OSError):
            pass

    out = []
    for s in STOP_MODES:
        if s in per_stop:
            out.append(per_stop[s])
        else:
            out.append({"stop_mode": s, "trades_closed": 0, "entries_opened": 0,
                        "exits_initial_sl": 0, "exits_breakeven": 0, "exits_trailing": 0,
                        "exits_session_end": 0, "net_pnl": 0.0, "max_drawdown": 0.0,
                        "source": []})
    return out, notes


# ---------------------------------------------------------------------------
# Выбор первоначального стопа
# ---------------------------------------------------------------------------

def select_stop(stop_rows: List[Dict], min_trades: int
                ) -> Tuple[Optional[str], List[str]]:
    """Выбирает стоп по правилу ТЗ (раздел 2).

    Правило: среди вариантов с достаточным числом сделок и положительным
    итогом после расходов выбирается вариант с минимальным числом
    срабатываний первоначального SL, затем с минимальными суммарными
    потерями по этим срабатываниям, затем с минимальной просадкой.
    Прибыль сама по себе не является критерием максимизации.
    Возвращает (stop_or_None, список строк обоснования).
    """
    lines: List[str] = []
    eligible = [r for r in stop_rows
                if r["trades_closed"] >= min_trades and r["net_pnl"] > 0.0]
    lines.append("Правило выбора (раздел 2 ТЗ):")
    lines.append("  1) достаточная выборка: закрытых сделок >= %d;" % min_trades)
    lines.append("  2) положительный итоговый результат после комиссий и проскальзывания;")
    lines.append("  3) минимальное количество срабатываний первоначального SL;")
    lines.append("  4) минимальные суммарные потери по срабатываниям SL;")
    lines.append("  5) приемлемая (минимальная) просадка.")
    lines.append("")
    if not eligible:
        lines.append("Ни один вариант не удовлетворяет пунктам 1-2 одновременно.")
        other = [r for r in stop_rows if r["trades_closed"] > 0]
        if other:
            other.sort(key=lambda r: (r["exits_initial_sl"], abs(r["initial_sl_loss_sum"]),
                                      r["max_drawdown"], -r["net_pnl"]))
            best = other[0]
            lines.append(
                "Резервный выбор по пунктам 3-5 без требования прибыли: %s "
                "(сделок %d, срабатываний SL %d, суммарные потери по SL %.4f, "
                "просадка %.4f, net %.4f)." % (
                    best["stop_mode"], best["trades_closed"], best["exits_initial_sl"],
                    best["initial_sl_loss_sum"], best["max_drawdown"], best["net_pnl"]))
            lines.append(
                "ВНИМАНИЕ: положительного итога после расходов нет ни у одного варианта "
                "с достаточной выборкой — выбранный стоп минимизирует риск, но сам по себе "
                "не делает стратегию прибыльной. Это честно фиксируется в отчёте.")
            return best["stop_mode"], lines
        lines.append("Закрытых сделок нет ни у одного варианта — выбирается BST как "
                     "единственный вариант со статистикой в прошлых отчётах.")
        return "BST", lines

    eligible.sort(key=lambda r: (r["exits_initial_sl"], abs(r["initial_sl_loss_sum"]),
                                 r["max_drawdown"], -r["net_pnl"]))
    best = eligible[0]
    lines.append("Элегибельные варианты (пункты 1-2 выполнены): %s" % ", ".join(
        "%s (сделок %d, SL %d, потери по SL %.4f, просадка %.4f, net %.4f)" % (
            r["stop_mode"], r["trades_closed"], r["exits_initial_sl"],
            r["initial_sl_loss_sum"], r["max_drawdown"], r["net_pnl"])
        for r in eligible))
    lines.append("")
    lines.append(
        "ВЫБРАН: %s — минимум срабатываний SL (%d), суммарные потери по SL %.4f, "
        "просадка %.4f, net %.4f руб/акцию при %d закрытых сделках." % (
            best["stop_mode"], best["exits_initial_sl"], best["initial_sl_loss_sum"],
            best["max_drawdown"], best["net_pnl"], best["trades_closed"]))
    return best["stop_mode"], lines


# ---------------------------------------------------------------------------
# Строки comparison.csv
# ---------------------------------------------------------------------------

def build_comparison_row(phase: str, be_ts_variant: str, filter_set: str, adx_mode: Optional[str],
                         entry: str, stop: str, metrics: Dict,
                         base_metrics: Optional[Dict],
                         base_closed: List[Dict], filtered_closed: List[Dict]) -> Dict:
    """Одна строка comparison.csv: конфигурация + сравнение с базовой
    (та же пара вход/стоп, тот же вариант BE/TS, без фильтров).

    Совпадение сделок с базой — по точному совпадению (дата, signal_time):
    изменение последовательности входов может менять последующие сделки,
    поэтому сделки с близким, но не идентичным сигналом не считаются
    одинаковыми."""

    def pf(x):
        return None if x is None else round(x, 6)

    # Отклонённые входы по группам причин (раздел 8 ТЗ: сколько входов
    # отклонил каждый фильтр). Причины фильтров начинаются с имени фильтра.
    rej = metrics.get("rejected_by_reason", {})
    by_prefix = {"EMA_": 0, "RSI_": 0, "VWAP_": 0, "ADX_": 0}
    matrix_total = 0
    for code, cnt in rej.items():
        hit = False
        for pref in by_prefix:
            if code.startswith(pref):
                by_prefix[pref] += cnt
                hit = True
                break
        if not hit:
            matrix_total += cnt

    row = {
        "phase": phase,
        "timeframe": TRADING_TF,
        "be_ts_variant": be_ts_variant,
        "filter_set": filter_set,
        "adx_mode": adx_mode or "",
        "entry_mode": entry,
        "stop_mode": stop,
        "signals": metrics["signals"],
        "rejected_signals": metrics["rejected_signals"],
        "rejected_ema": by_prefix["EMA_"],
        "rejected_rsi": by_prefix["RSI_"],
        "rejected_vwap": by_prefix["VWAP_"],
        "rejected_adx": by_prefix["ADX_"],
        "rejected_matrix": matrix_total,
        "entries_opened": metrics["entries_opened"],
        "trades_closed": metrics["trades_closed"],
        "trades_unclosed": metrics["trades_unclosed"],
        "win_rate": pf(metrics["win_rate"]),
        "gross_pnl": metrics["gross_pnl_per_share_total"],
        "net_pnl": metrics["net_pnl_per_share_total"],
        "net_pnl_per_trade_avg": pf(metrics["net_pnl_per_trade_avg"]),
        "profit_factor": pf(metrics["profit_factor"]),
        "max_drawdown": metrics["max_drawdown_per_share"],
        "avg_win": pf(metrics["avg_win"]),
        "avg_loss": pf(metrics["avg_loss"]),
        "max_loss_streak": metrics["max_loss_streak"],
        "exits_initial_sl": metrics["exits_initial_sl"],
        "exits_breakeven": metrics["exits_breakeven"],
        "exits_trailing": metrics["exits_trailing"],
        "exits_session_end": metrics["exits_session_end"],
        "unclosed_total": metrics["trades_unclosed"],
    }
    if base_metrics is None or filter_set == FILTER_SET_NONE:
        row.update({
            "baseline_trades": metrics["trades_closed"],
            "baseline_net_pnl": metrics["net_pnl_per_share_total"],
            "trades_removed": 0,
            "baseline_wins_removed": 0,
            "baseline_losses_removed": 0,
            "added_after_filter": 0,
            "pnl_difference": 0.0,
            "baseline_profit_factor": pf(metrics["profit_factor"]),
            "filtered_profit_factor": pf(metrics["profit_factor"]),
            "baseline_drawdown": metrics["max_drawdown_per_share"],
            "filtered_drawdown": metrics["max_drawdown_per_share"],
        })
        return row

    base_map = {(t.get("date"), t.get("signal_time")): t for t in base_closed}
    filtered_map = {(t.get("date"), t.get("signal_time")): t for t in filtered_closed}
    removed = [t for key, t in base_map.items() if key not in filtered_map]
    added = [key for key in filtered_map if key not in base_map]
    wins_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) > 0.0)
    losses_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) < 0.0)
    row.update({
        "baseline_trades": base_metrics["trades_closed"],
        "baseline_net_pnl": base_metrics["net_pnl_per_share_total"],
        "trades_removed": len(removed),
        "baseline_wins_removed": wins_removed,
        "baseline_losses_removed": losses_removed,
        "added_after_filter": len(added),
        "pnl_difference": round(metrics["net_pnl_per_share_total"] - base_metrics["net_pnl_per_share_total"], 6),
        "baseline_profit_factor": pf(base_metrics["profit_factor"]),
        "filtered_profit_factor": pf(metrics["profit_factor"]),
        "baseline_drawdown": base_metrics["max_drawdown_per_share"],
        "filtered_drawdown": metrics["max_drawdown_per_share"],
    })
    return row


# ---------------------------------------------------------------------------
# adx_comparison.csv — сравнение режимов ADX
# ---------------------------------------------------------------------------

def build_adx_comparison_rows(main_results: Dict, cfg: Dict, entries: List[str],
                              adx_modes: List[str], adx_filter_sets: List[str],
                              baseline_results: Dict) -> List[Dict]:
    """Строки сравнения ADX_A/B/C/D.

    Уровни: scope=SET — (adx_mode, набор с ADX, конкретный вход);
    scope=SET_TOTAL — (adx_mode, набор с ADX, все входы);
    scope=TOTAL — (adx_mode, все наборы с ADX, все входы).
    baseline — тот же вход/стоп без фильтров (набор NONE, NEW BE/TS).
    Отсечения считаются по точному совпадению (дата, signal_time):
    отсечённые сделки базы, отсутствующие в варианте с фильтром."""
    rows: List[Dict] = []

    def mk(adx_mode, fs, entry, scope, base_m, base_closed, filt_m, filt_closed, rej_adx):
        # В ключ сопоставления входит entry_mode: при агрегации по вариантам
        # входа один и тот же сигнал даёт сделки у нескольких конфигураций,
        # и сравнивать их надо по каждой паре (дата, сигнал, вход).
        def tkey(t):
            return (t.get("date"), t.get("signal_time"), t.get("entry_mode"))
        base_map = {tkey(t): t for t in base_closed}
        filt_map = {tkey(t): t for t in filt_closed}
        removed = [t for key, t in base_map.items() if key not in filt_map]
        added = sum(1 for key in filt_map if key not in base_map)
        # Честная метрика отсечения: суммарный net базовых сделок, которых
        # нет в варианте с фильтром (положительное значение = отсечены убыточные).
        net_removed = sum((t.get("net_pnl_per_share") or 0.0) for t in removed)
        wins_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) > 0.0)
        losses_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) < 0.0)

        def pf(x):
            return None if x is None else round(x, 6)

        def wr(m):
            return None if (m["trades_closed"] == 0) else m["profitable_trades"] / m["trades_closed"]

        return {
            "adx_mode": adx_mode,
            "filter_set": fs,
            "entry_mode": entry,
            "scope": scope,
            "baseline_signals": base_m["signals"],
            "baseline_entries": base_m["entries_opened"],
            "filtered_entries": filt_m["entries_opened"],
            "entries_blocked": len(removed),
            "added_after_filter": added,
            "wins_removed": wins_removed,
            "losses_removed": losses_removed,
            "net_removed": round(net_removed, 6),
            "rejected_by_adx": rej_adx,
            "baseline_net_pnl": base_m["net_pnl_per_share_total"],
            "filtered_net_pnl": filt_m["net_pnl_per_share_total"],
            # Разница net честна только для scope=SET (тот же вход, та же база).
            # Для агрегатов SET_TOTAL/TOTAL стороны содержат разное число
            # конфигураций — там разница не заполняется.
            "pnl_difference": (round(filt_m["net_pnl_per_share_total"] - base_m["net_pnl_per_share_total"], 6)
                               if scope == "SET" else None),
            "baseline_win_rate": pf(wr(base_m)),
            "filtered_win_rate": pf(wr(filt_m)),
            "baseline_profit_factor": pf(base_m["profit_factor"]),
            "filtered_profit_factor": pf(filt_m["profit_factor"]),
            "baseline_max_drawdown": base_m["max_drawdown_per_share"],
            "filtered_max_drawdown": filt_m["max_drawdown_per_share"],
        }

    for adx_mode in adx_modes:
        for fs in adx_filter_sets:
            for entry in entries:
                fkey = ("MAIN", fs, adx_mode, entry)
                bkey = ("MAIN", FILTER_SET_NONE, None, entry)
                if fkey not in main_results or bkey not in baseline_results:
                    continue
                filt_days = main_results[fkey]
                base_days = baseline_results[bkey]
                filt_m = compute_metrics(filt_days)
                base_m = compute_metrics(base_days)
                filt_closed = [t for dr in filt_days for t in dr.trades if t.get("exit_price") is not None]
                base_closed = [t for dr in base_days for t in dr.trades if t.get("exit_price") is not None]
                rej_adx = sum(v for k, v in filt_m["rejected_by_reason"].items()
                              if k.startswith("ADX_"))
                rows.append(mk(adx_mode, fs, entry, "SET", base_m, base_closed, filt_m, filt_closed, rej_adx))
            # SET_TOTAL по набору
            fkey_days = []
            for entry in entries:
                fkey_days.extend(main_results.get(("MAIN", fs, adx_mode, entry), []))
            if fkey_days:
                filt_m = compute_metrics(fkey_days)
                base_days = []
                for entry in entries:
                    base_days.extend(baseline_results.get(("MAIN", FILTER_SET_NONE, None, entry), []))
                base_m = compute_metrics(base_days)
                filt_closed = [t for dr in fkey_days for t in dr.trades if t.get("exit_price") is not None]
                base_closed = [t for dr in base_days for t in dr.trades if t.get("exit_price") is not None]
                rej_adx = sum(v for k, v in filt_m["rejected_by_reason"].items()
                              if k.startswith("ADX_"))
                rows.append(mk(adx_mode, fs, "ALL", "SET_TOTAL", base_m, base_closed, filt_m, filt_closed, rej_adx))
        # TOTAL по режиму ADX
        fkey_days = []
        for fs in adx_filter_sets:
            for entry in entries:
                fkey_days.extend(main_results.get(("MAIN", fs, adx_mode, entry), []))
        if fkey_days:
            filt_m = compute_metrics(fkey_days)
            base_days = []
            for entry in entries:
                base_days.extend(baseline_results.get(("MAIN", FILTER_SET_NONE, None, entry), []))
            base_m = compute_metrics(base_days)
            filt_closed = [t for dr in fkey_days for t in dr.trades if t.get("exit_price") is not None]
            base_closed = [t for dr in base_days for t in dr.trades if t.get("exit_price") is not None]
            rej_adx = sum(v for k, v in filt_m["rejected_by_reason"].items()
                          if k.startswith("ADX_"))
            rows.append(mk(adx_mode, "ALL_ADX_SETS", "ALL", "TOTAL", base_m, base_closed, filt_m, filt_closed, rej_adx))
    return rows
# ---------------------------------------------------------------------------
# Агрегированные метрики с точной хронологией (для сумм по конфигурациям)
# ---------------------------------------------------------------------------

def compute_metrics_sorted(day_results: List[DayResult]) -> Dict:
    """Как compute_metrics, но просадка/серия убытков считаются по сделкам,
    отсортированным по (дата, время входа) — корректно при суммировании
    нескольких конфигураций (разные варианты входа чередуются во времени)."""
    trades = sorted((t for dr in day_results for t in dr.trades),
                    key=lambda t: (t.get("date") or "", t.get("entry_time") or ""))
    closed = [t for t in trades if t.get("exit_price") is not None]
    nets = [t["net_pnl_per_share"] for t in closed]
    equity = 0.0
    peak = 0.0
    drawdown = 0.0
    streak = 0
    max_streak = 0
    for n_ in nets:
        equity += n_
        if equity > peak:
            peak = equity
        if peak - equity > drawdown:
            drawdown = peak - equity
        if n_ < 0.0:
            streak += 1
            if streak > max_streak:
                max_streak = streak
        else:
            streak = 0
    metrics = compute_metrics(day_results)
    metrics["max_drawdown_per_share"] = round(drawdown, 6)
    metrics["max_loss_streak"] = max_streak
    return metrics


def stop_stats_from_trades(trades_by_stop: Dict[str, List[Dict]]) -> List[Dict]:
    """Агрегат по каждому варианту стопа для выбора и отчёта.

    Сделки всех вариантов входа объединяются и сортируются по времени;
    считаются: срабатывания первоначального SL, суммарные потери по ним,
    общие потери, просадка, win rate, чистый результат."""
    rows = []
    for stop in STOP_MODES:
        trades = trades_by_stop.get(stop, [])
        closed = [t for t in trades if t.get("exit_price") is not None]
        closed_sorted = sorted(closed, key=lambda t: (t.get("date") or "", t.get("entry_time") or ""))
        nets = [t["net_pnl_per_share"] for t in closed_sorted]
        wins = [n for n in nets if n > 0.0]
        losses = [n for n in nets if n < 0.0]
        equity = 0.0
        peak = 0.0
        drawdown = 0.0
        for n_ in nets:
            equity += n_
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        sl_hits = 0
        sl_loss = 0.0
        for t in closed_sorted:
            if t.get("exit_reason") in (EXIT_INITIAL_BST_SL, EXIT_INITIAL_SL):
                sl_hits += 1
                net = t.get("net_pnl_per_share") or 0.0
                if net < 0.0:
                    sl_loss += net
        rows.append({
            "stop_mode": stop,
            "entries_opened": len(trades),
            "trades_closed": len(closed),
            "exits_initial_sl": sl_hits,
            "initial_sl_loss_sum": round(sl_loss, 6),
            "total_loss_sum": round(sum(losses), 6),
            "net_pnl": round(sum(nets), 6),
            "max_drawdown": round(drawdown, 6),
            "win_rate": round(len(wins) / len(closed), 6) if closed else None,
            "profit_factor": (round(sum(wins) / abs(sum(losses)), 6) if (wins and losses) else None),
        })
        # серия убытков
        streak = 0
        mx = 0
        for n_ in nets:
            if n_ < 0.0:
                streak += 1
                mx = max(mx, streak)
            else:
                streak = 0
        rows[-1]["max_loss_streak"] = mx
    return rows


# ---------------------------------------------------------------------------
# summary.txt
# ---------------------------------------------------------------------------

def build_summary_text(meta: Dict, warnings: List[str], filter_agg: List[Dict],
                       entry_agg: List[Dict], control_rows: List[Dict],
                       adx_total_rows: List[Dict], top_rows: List[Dict],
                       stop_line: str, caveats: List[str]) -> str:
    lines = []
    lines.append("VKCO Strategy Tester V3 — итоговая сводка")
    lines.append("=" * 78)
    lines.append("Сгенерировано (Москва): %s" % meta["generated_msk"])
    lines.append("Торговый таймфрейм: 1m (5m/15m не используются)")
    lines.append("Дни (%d): %s" % (len(meta["dates"]), ", ".join(meta["dates"])))
    lines.append("Варианты входа: %s" % ", ".join(meta["entry_modes"]))
    lines.append("Первоначальный стоп: %s" % meta["selected_stop"])
    lines.append("Режимы ADX: %s" % ", ".join(meta["adx_modes"]))
    lines.append("Наборов фильтров: %d (%s)" % (len(meta["filter_sets"]), ", ".join(meta["filter_sets"])))
    lines.append("Безубыток: активация +%.2f%%, уровень вход+%.2f%%" % (
        meta["be_activation_pct"] * 100, meta["be_stop_level_pct"] * 100))
    lines.append("Трейлинг: активация +%.2f%%, шаг %.2f%%, отступ от максимума %.2f%%" % (
        meta["trail_activation_pct"] * 100, meta["trail_step_pct"] * 100, meta["trail_offset_pct"] * 100))
    lines.append("Контроль (старая механика vkco_engine.py): BE +%.2f%%/+%.2f%%, TS +%.2f%%/шаг %.2f%%/отступ %.2f%%" % (
        meta["old_be_activation_pct"] * 100, meta["old_be_stop_level_pct"] * 100,
        meta["old_trail_activation_pct"] * 100, meta["old_trail_step_pct"] * 100,
        meta["old_trail_offset_pct"] * 100))
    lines.append("Комиссия: покупка %.4f%%, продажа %.4f%%; проскальзывание: покупка %.4f%%, продажа %.4f%%" % (
        meta["commission_buy"] * 100, meta["commission_sell"] * 100,
        meta["slippage_buy"] * 100, meta["slippage_sell"] * 100))
    lines.append("")
    lines.append("ВЫБОР ПЕРВОНАЧАЛЬНОГО СТОПА")
    lines.append("-" * 78)
    lines.append(stop_line)
    lines.append("")
    if warnings:
        lines.append("ПРЕДУПРЕЖДЕНИЯ")
        lines.append("-" * 78)
        for w in warnings:
            lines.append("  " + w)
        lines.append("")
    lines.append("СВОДКА ПО НАБОРАМ ФИЛЬТРОВ (основной прогон, выбранный стоп, новые BE/TS)")
    lines.append("-" * 78)
    header = "%-16s %8s %9s %7s %7s %9s %12s %8s %8s %9s %6s" % (
        "набор", "сигналов", "отклонено", "входов", "закрыто", "незакрыто",
        "net PnL/акц", "winrate", "PF", "просадка", "серL")
    lines.append(header)
    for r in filter_agg:
        lines.append("%-16s %8d %9d %7d %7d %9d %12.4f %8s %8s %9.4f %6d" % (
            r["filter_set"], r["signals"], r["rejected"], r["entries"],
            r["closed"], r["unclosed"], r["net"], r["winrate"], r["pf"], r["dd"], r["streak"]))
    lines.append("")
    lines.append("СВОДКА ПО ВАРИАНТАМ ВХОДА (основной прогон, все наборы фильтров)")
    lines.append("-" * 78)
    header = "%-6s %8s %9s %7s %7s %12s %8s %8s %9s" % (
        "вход", "сигналов", "отклонено", "входов", "закрыто", "net PnL/акц",
        "winrate", "PF", "просадка")
    lines.append(header)
    for r in entry_agg:
        lines.append("%-6s %8d %9d %7d %7d %12.4f %8s %8s %9.4f" % (
            r["entry_mode"], r["signals"], r["rejected"], r["entries"],
            r["closed"], r["net"], r["winrate"], r["pf"], r["dd"]))
    lines.append("")
    lines.append("КОНТРОЛЬ: СТАРАЯ МЕХАНИКА СОПРОВОЖДЕНИЯ (BE 0.30%/0.14%, TS 0.40%/0.50%/0.40%)")
    lines.append("ПРОТИВ НОВОЙ (BE 0.50%/0.14%, TS 0.50%/шаг 1.00%/отступ 0.40%) — без фильтров")
    lines.append("-" * 78)
    header = "%-6s %10s %10s %8s %8s | %10s %10s %8s %8s" % (
        "вход", "net СТАР", "net НОВ", "SL стар", "SL нов",
        "BE+TS стар", "BE+TS нов", "DD стар", "DD нов")
    lines.append(header)
    for r in control_rows:
        lines.append("%-6s %10.4f %10.4f %8d %8d | %10d %10d %8.4f %8.4f" % (
            r["entry_mode"], r["net_old"], r["net_new"], r["sl_old"], r["sl_new"],
            r["be_ts_old"], r["be_ts_new"], r["dd_old"], r["dd_new"]))
    lines.append("")
    lines.append("СРАВНЕНИЕ РЕЖИМОВ ADX (агрегат по всем наборам с ADX и всем входам;")
    lines.append("net Фил — сумма по 5 наборам с ADX x 5 входам, net отсечённых — по точному совпадению)")
    lines.append("-" * 78)
    header = "%-8s %9s %9s %9s %9s %12s %12s %8s" % (
        "режим", "входовБаз", "входовФил", "отсечено", "добавлено",
        "net отсеч.", "net Фил", "отклADX")
    lines.append(header)
    for r in adx_total_rows:
        lines.append("%-8s %9d %9d %9d %9d %12.4f %12.4f %8d" % (
            r["adx_mode"], r["baseline_entries"], r["filtered_entries"],
            r["entries_blocked"], r["added_after_filter"], r["net_removed"],
            r["filtered_net_pnl"], r["rejected_by_adx"]))
    lines.append("")
    lines.append("ТОП-10 КОНФИГУРАЦИЙ ОСНОВНОГО ПРОГОНА ПО ЧИСТОМУ PnL (только с >= %d закрытыми сделками)" % meta["min_trades"])
    lines.append("-" * 78)
    header = "%-16s %-8s %-6s %-6s %7s %12s %8s %9s" % (
        "набор", "ADX", "вход", "стоп", "закрыто", "net PnL/акц", "winrate", "просадка")
    lines.append(header)
    for r in top_rows:
        lines.append("%-16s %-8s %-6s %-6s %7d %12.4f %8s %9.4f" % (
            r["filter_set"], r["adx_mode"], r["entry_mode"], r["stop_mode"],
            r["closed"], r["net"], r["winrate"], r["dd"]))
    lines.append("")
    lines.append("Пояснения:")
    lines.append("  * net PnL — в рублях на одну акцию, после комиссий и проскальзывания;")
    lines.append("  * PF — profit factor по чистым результатам закрытых сделок; пусто, если")
    lines.append("    убыточных сделок нет; серL — максимальная серия убыточных сделок подряд;")
    lines.append("  * отсечено/добавлено/net отсечённых — по точному совпадению (дата, время")
    lines.append("    сигнала, вход); положительный net отсечённых = фильтр убрал убыточные входы")
    lines.append("    базы; после отсечения входа последующие сделки могут отличаться (эффект пути);")
    lines.append("  * незакрытые сделки не включены в реализованный PnL.")
    if caveats:
        lines.append("")
        lines.append("ОГОВОРКИ И ОГРАНИЧЕНИЯ")
        lines.append("-" * 78)
        for c in caveats:
            lines.append("  * " + c)
    lines.append("")
    lines.append("Файлы: comparison.csv (все конфигурации), adx_comparison.csv (режимы ADX),")
    lines.append("stop_selection.txt (обоснование стопа), trades.csv, rejected_entries.csv,")
    lines.append("config_used.json (фактические параметры запуска).")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Основной прогон
# ---------------------------------------------------------------------------

def build_series(coordinator: CandleHistory, cfg: Dict, test_date: str,
                 warmup_dates: Sequence[str]) -> TFIndicatorSeries:
    """Ряд индикаторов для тестовой даты: свечи всех дней прогрева +
    тестового дня. Индикаторы EMA/RSI/ADX не сбрасываются между днями
    (VWAP сбрасывается отдельно, по сессиям)."""
    series = TFIndicatorSeries(TRADING_TF_MIN, cfg)
    for d in warmup_dates:
        coordinator.ensure_date(d)
        series.feed_candles(coordinator._candles_by_date.get(d, []))
    series.candles_before_test_day = series.candles_used
    coordinator.ensure_date(test_date)
    series.feed_candles(coordinator._candles_by_date.get(test_date, []))
    return series


def warmup_notes(series: TFIndicatorSeries, cfg: Dict, date_str: str,
                 warmup_dates: Sequence[str]) -> List[str]:
    """Предупреждения о готовности индикаторов фильтров на дату."""
    ema_cfg = cfg["filters"]["ema"]
    rsi_period = int(cfg["filters"]["rsi"]["period"])
    adx_period = int(cfg["filters"]["adx"]["period"])
    n_total = series.candles_used
    n_warm = series.candles_before_test_day
    notes = []
    if n_total < int(ema_cfg["warmup_min"]):
        notes.append(
            "[%s] EMA%d: доступно %d закрытых минутных свечей (до дня %d), требуется >= %d — "
            "входы будут отклоняться с EMA_NOT_READY" % (
                date_str, int(ema_cfg["slow"]), n_total, n_warm, int(ema_cfg["warmup_min"])))
    if n_total < 2 * adx_period + 1:
        notes.append(
            "[%s] ADX: доступно %d закрытых свечей, требуется >= %d — ADX_NOT_READY" % (
                date_str, n_total, 2 * adx_period + 1))
    if n_total < rsi_period + 1:
        notes.append(
            "[%s] RSI: доступно %d закрытых свечей, требуется >= %d — RSI_NOT_READY" % (
                date_str, n_total, rsi_period + 1))
    return notes


def run_all(args, cfg: Dict, root: Path) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else root / cfg["data_dir"]
    ticks_dir = data_dir / "ticks_tbank"
    if not ticks_dir.is_dir():
        print("ОШИБКА: каталог тиков не найден: %s" % ticks_dir)
        return 2

    dates = resolve_dates(cfg, data_dir)
    if getattr(args, "dates", None):
        dates = sorted(set(args.dates))
    missing = [d for d in dates if find_tick_file(data_dir, d) is None]
    if missing:
        print("ОШИБКА: нет тиковых файлов для дат: %s" % ", ".join(missing))
        return 2
    if not dates:
        print("ОШИБКА: нет торговых дней для прогона.")
        return 2

    entries = list(cfg["entry_modes"])
    adx_modes = list(cfg["adx_modes"])
    filter_sets = resolve_filter_sets(getattr(args, "filter_sets", None), cfg)
    for fs in filter_sets:
        enabled_filters_for_set(fs, cfg)  # валидация enabled-флагов
    selection_stops = list(cfg["selection_stop_modes"])

    out_dir = Path(args.output) if args.output else root / cfg["output"]
    out_dir.mkdir(parents=True, exist_ok=True)

    ctx_new = EngineContext(cfg, BE_TS_NEW, verbose_events=bool(args.verbose_events))
    ctx_old = EngineContext(cfg, BE_TS_OLD, verbose_events=bool(args.verbose_events))

    skip_selection = bool(args.skip_selection)
    only_selection = bool(args.only_selection)
    if only_selection:
        skip_selection = False

    coordinator = CandleHistory(data_dir, TRADING_TF_MIN)
    all_full_dates = validated_full_dates(data_dir)

    # Потоковые журналы сделок и отклонённых входов (память не накапливаем).
    trades_csv_path = out_dir / "trades.csv"
    rejects_csv_path = out_dir / "rejected_entries.csv"
    trades_f = trades_csv_path.open("w", newline="", encoding="utf-8-sig")
    rejects_f = rejects_csv_path.open("w", newline="", encoding="utf-8-sig")
    trades_w = csv.DictWriter(trades_f, fieldnames=TRADE_FIELDS, extrasaction="ignore")
    trades_w.writeheader()
    rejects_w = csv.DictWriter(rejects_f, fieldnames=REJECT_FIELDS, extrasaction="ignore")
    rejects_w.writeheader()

    def flush_rejects(res: DayResult) -> None:
        for row in res.rejects:
            rejects_w.writerow({k: fmt_csv(row.get(k)) for k in REJECT_FIELDS})
        counts: Dict[str, int] = {}
        for row in res.rejects:
            for code in (row.get("reasons") or "").split(";"):
                if code:
                    counts[code] = counts.get(code, 0) + 1
        res.reject_counts = counts
        res.rejected_count = len(res.rejects)
        res.rejects = []
        # Сделки пишем в общий журнал сразу: в памяти они остаются только для
        # метрик и сопоставлений с базой (их немного).
        for t in res.trades:
            trades_w.writerow({k: fmt_csv(t.get(k)) for k in TRADE_FIELDS})
        trades_f.flush()

    warnings: List[str] = []
    selection_results: Dict[Tuple[str, str], List[DayResult]] = {}
    main_results: Dict[Tuple[str, Optional[str], str], List[DayResult]] = {}
    control_results: Dict[str, List[DayResult]] = {}

    chosen_stop = args.select_stop or cfg.get("selected_stop") or None
    stop_selection_lines: List[str] = []
    prev_rows, prev_notes = previous_reports_stop_evidence(root)

    def run_config_on_day(key, ctx, entry, stop, fs, adx_mode, phase, stream, ev_idx,
                          series, vwap):
        replay = MatrixReplay(ctx, entry, stop, fs,
                              enabled_filters_for_set(fs, cfg) if fs != FILTER_SET_NONE else (),
                              adx_mode, phase, date, series, vwap)
        res = replay.run(stream, ev_idx)
        flush_rejects(res)
        return res

    vwap_cache: Dict[str, VwapDay] = {}

    def prepare_day(date: str) -> List[Tick]:
        """ОДНО чтение тикового файла: тики движка, свечи (кэшируются между
        фазами) и накопительный VWAP дня. Файл не изменяется."""
        path = find_tick_file(data_dir, date)
        rows_full = []
        n = 1
        with path.open("r", newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row.get("TRADE_SOURCE") != "EXCHANGE":
                    continue
                ts = datetime.fromisoformat(row["TRADE_TS"].replace("Z", "+00:00"))
                rows_full.append((ts, float(row["PRICE"]), int(row["QUANTITY"]),
                                  row.get("DIRECTION"), row.get("TRADE_SOURCE"), n))
                n += 1
        rows_full.sort(key=lambda x: x[0])  # стабильная сортировка, одинаковые ts сохраняются
        ticks = [Tick(ts, price, qty, dirn, src, num)
                 for ts, price, qty, dirn, src, num in rows_full]
        rows = [(ts, price, qty) for ts, price, qty, _d, _s, _n in rows_full]
        del rows_full
        if date not in coordinator._candles_by_date:
            coordinator._candles_by_date[date] = build_candles(rows, TRADING_TF_MIN)
        if date not in vwap_cache:
            vwap_cache[date] = VwapDay(rows)
        del rows
        return ticks

    # --- ФАЗА 1: базовый прогон для выбора стопа -------------------------
    if not skip_selection:
        print("ФАЗА 1. Базовый прогон для выбора стопа: 5 входов x 4 стопа, без фильтров, новые BE/TS")
        total_cfg = len(entries) * len(selection_stops)
        done = 0
        for date in dates:
            ticks = prepare_day(date)
            if not ticks:
                warnings.append("[%s] нет биржевых сделок — день пропущен" % date)
                del ticks
                continue
            rec = record_day_stream(ticks, cfg)
            ev_idx = event_indices(rec.stream)
            del ticks
            warmups = [d for d in all_full_dates if d < date]
            series = build_series(coordinator, cfg, date, warmups)
            warnings.extend(warmup_notes(series, cfg, date, warmups))
            print("  %s: уникальных тиков %d, баров %d, неоднозначных батчей %d, свечей %d" % (
                date, len(rec.stream), rec.bar_count, rec.ambiguous_batches, series.candles_used))
            for stop in selection_stops:
                for entry in entries:
                    res = run_config_on_day(None, ctx_new, entry, stop, FILTER_SET_NONE,
                                            None, "SELECTION", rec.stream, ev_idx, series,
                                            vwap_cache[date])
                    selection_results.setdefault((entry, stop), []).append(res)
                    done += 1
            del rec, ev_idx, series
        # Статистика по стопам и выбор.
        trades_by_stop: Dict[str, List[Dict]] = {s: [] for s in STOP_MODES}
        for (entry, stop), day_results in selection_results.items():
            trades_by_stop[stop].extend(t for dr in day_results for t in dr.trades)
        fresh_rows = stop_stats_from_trades(trades_by_stop)
        min_trades = int(cfg["selection_min_trades"])
        chosen_auto, lines = select_stop(fresh_rows, min_trades)
        if chosen_stop is None:
            chosen_stop = chosen_auto
            stop_source = "автоматический выбор по базовому прогону V3 (см. stop_selection.txt)"
        else:
            stop_source = "стоп задан явно (--select-stop / config.selected_stop) = %s" % chosen_stop
            lines.insert(0, "Пользователь/конфиг задал стоп явно: %s." % chosen_stop)
        stop_selection_lines = lines
        print("  Выбранный стоп: %s (%s)" % (chosen_stop, stop_source))
        if only_selection:
            write_stop_selection_report(out_dir, prev_rows, prev_notes, fresh_rows,
                                        selection_results, stop_selection_lines, chosen_stop,
                                        cfg, dates, min_trades, stop_source, written_by="only-selection")
            trades_f.close()
            rejects_f.close()
            print("Только выбор стопа (--only-selection): полная матрица не запускалась.")
            return 0
    else:
        if chosen_stop is None:
            chosen_stop = "BST"
            stop_source = "выбор пропущен (--skip-selection), стоп по умолчанию BST"
        else:
            stop_source = "выбор пропущен (--skip-selection), стоп задан явно: %s" % chosen_stop
        min_trades = int(cfg["selection_min_trades"])
        fresh_rows = []
        print("ФАЗА 1 пропущена (--skip-selection). Стоп: %s" % chosen_stop)

    # --- ФАЗА 2: основной прогон + контроль ------------------------------
    configs_main: List[Tuple[str, Optional[str], str]] = []
    for fs in filter_sets:
        modes = adx_modes if filter_set_contains_adx(fs) else [None]
        for adx_mode in modes:
            for entry in entries:
                configs_main.append((fs, adx_mode, entry))
    print("ФАЗА 2. Основной прогон: %d конфигураций (стоп %s, новые BE/TS) + %d контрольных (старые BE/TS)"
          % (len(configs_main), chosen_stop, len(entries)))

    for date in dates:
        ticks = prepare_day(date)
        if not ticks:
            del ticks
            continue
        rec = record_day_stream(ticks, cfg)
        ev_idx = event_indices(rec.stream)
        del ticks
        warmups = [d for d in all_full_dates if d < date]
        series = build_series(coordinator, cfg, date, warmups)
        print("  %s: поток %d тиков, свечей %d" % (date, len(rec.stream), series.candles_used))
        for fs, adx_mode, entry in configs_main:
            res = run_config_on_day(None, ctx_new, entry, chosen_stop, fs, adx_mode,
                                    "MAIN", rec.stream, ev_idx, series, vwap_cache[date])
            main_results.setdefault((fs, adx_mode, entry), []).append(res)
        for entry in entries:
            res = run_config_on_day(None, ctx_old, entry, chosen_stop, FILTER_SET_NONE,
                                    None, "CONTROL_OLD_BE_TS", rec.stream, ev_idx, series,
                                    vwap_cache[date])
            control_results.setdefault(entry, []).append(res)
        del rec, ev_idx, series

    trades_f.close()
    rejects_f.close()

    # --- Отчёты -----------------------------------------------------------
    print("Запись отчётов...")
    comparison_rows: List[Dict] = []

    baseline_results: Dict[Tuple[str, Optional[str], str], List[DayResult]] = {
        ("MAIN", FILTER_SET_NONE, None, e): main_results.get((FILTER_SET_NONE, None, e), [])
        for e in entries
    }

    # comparison: MAIN (все наборы) + CONTROL
    for fs, adx_mode, entry in configs_main:
        day_results = main_results.get((fs, adx_mode, entry), [])
        metrics = compute_metrics(day_results)
        closed = [t for dr in day_results for t in dr.trades if t.get("exit_price") is not None]
        if fs == FILTER_SET_NONE:
            base_metrics, base_closed = None, closed
        else:
            base_days = baseline_results.get(("MAIN", FILTER_SET_NONE, None, entry), [])
            base_metrics = compute_metrics(base_days)
            base_closed = [t for dr in base_days for t in dr.trades if t.get("exit_price") is not None]
        comparison_rows.append(build_comparison_row(
            "MAIN", BE_TS_NEW, fs, adx_mode, entry, chosen_stop, metrics,
            base_metrics, base_closed, closed))
    for entry in entries:
        day_results = control_results.get(entry, [])
        metrics = compute_metrics(day_results)
        comparison_rows.append(build_comparison_row(
            "CONTROL_OLD_BE_TS", BE_TS_OLD, FILTER_SET_NONE, None, entry, chosen_stop,
            metrics, None, [], []))

    adx_comp_rows: List[Dict] = []
    adx_filter_sets = [fs for fs in filter_sets if filter_set_contains_adx(fs)]
    if adx_filter_sets:
        adx_comp_rows = build_adx_comparison_rows(
            {("MAIN", fs, am, e): main_results.get((fs, am, e), [])
             for fs in filter_sets for am in (adx_modes if filter_set_contains_adx(fs) else [None]) for e in entries},
            cfg, entries, adx_modes, adx_filter_sets,
            {("MAIN", FILTER_SET_NONE, None, e): baseline_results[("MAIN", FILTER_SET_NONE, None, e)]
             for e in entries})

    write_csv_bom(out_dir / "comparison.csv", COMPARISON_FIELDS, comparison_rows)
    write_csv_bom(out_dir / "adx_comparison.csv", ADX_COMPARISON_FIELDS, adx_comp_rows)

    # Агрегаты для summary.
    filter_agg = []
    for fs in filter_sets:
        day_results = []
        modes = adx_modes if filter_set_contains_adx(fs) else [None]
        for am in modes:
            for e in entries:
                day_results.extend(main_results.get((fs, am, e), []))
        if not day_results:
            continue
        m = compute_metrics_sorted(day_results)
        filter_agg.append({
            "filter_set": fs, "signals": m["signals"], "rejected": m["rejected_signals"],
            "entries": m["entries_opened"], "closed": m["trades_closed"],
            "unclosed": m["trades_unclosed"], "net": m["net_pnl_per_share_total"],
            "winrate": ("%.1f%%" % (m["win_rate"] * 100)) if m["win_rate"] is not None else "-",
            "pf": ("%.2f" % m["profit_factor"]) if m["profit_factor"] is not None else "-",
            "dd": m["max_drawdown_per_share"], "streak": m["max_loss_streak"],
        })
    entry_agg = []
    for e in entries:
        day_results = []
        for fs in filter_sets:
            modes = adx_modes if filter_set_contains_adx(fs) else [None]
            for am in modes:
                day_results.extend(main_results.get((fs, am, e), []))
        m = compute_metrics_sorted(day_results)
        entry_agg.append({
            "entry_mode": e, "signals": m["signals"], "rejected": m["rejected_signals"],
            "entries": m["entries_opened"], "closed": m["trades_closed"],
            "net": m["net_pnl_per_share_total"],
            "winrate": ("%.1f%%" % (m["win_rate"] * 100)) if m["win_rate"] is not None else "-",
            "pf": ("%.2f" % m["profit_factor"]) if m["profit_factor"] is not None else "-",
            "dd": m["max_drawdown_per_share"],
        })
    control_rows = []
    for e in entries:
        mo = compute_metrics_sorted(control_results.get(e, []))
        mn = compute_metrics_sorted(main_results.get((FILTER_SET_NONE, None, e), []))
        control_rows.append({
            "entry_mode": e,
            "net_old": mo["net_pnl_per_share_total"], "net_new": mn["net_pnl_per_share_total"],
            "sl_old": mo["exits_initial_sl"], "sl_new": mn["exits_initial_sl"],
            "be_ts_old": mo["exits_breakeven"] + mo["exits_trailing"],
            "be_ts_new": mn["exits_breakeven"] + mn["exits_trailing"],
            "dd_old": mo["max_drawdown_per_share"], "dd_new": mn["max_drawdown_per_share"],
        })
    adx_total_rows = [r for r in adx_comp_rows if r["scope"] == "TOTAL"]
    top_rows = []
    cand = []
    for fs, adx_mode, entry in configs_main:
        m = compute_metrics(main_results.get((fs, adx_mode, entry), []))
        if m["trades_closed"] >= min_trades:
            cand.append((m["net_pnl_per_share_total"], fs, adx_mode, entry, m))
    cand.sort(key=lambda x: -x[0])
    for net, fs, adx_mode, entry, m in cand[:10]:
        top_rows.append({
            "filter_set": fs, "adx_mode": adx_mode or "-", "entry_mode": entry,
            "stop_mode": chosen_stop, "closed": m["trades_closed"], "net": net,
            "winrate": ("%.1f%%" % (m["win_rate"] * 100)) if m["win_rate"] is not None else "-",
            "dd": m["max_drawdown_per_share"],
        })

    caveats = [
        "Движок (БСТ/МСТ/MACD) прогревается 150 минутными свечами внутри каждого дня "
        "(существующее поведение vkco_engine.py): входы невозможны примерно до 09:30 МСК.",
        "Индикаторы фильтров (EMA/RSI/ADX) греются свечами предыдущих валидированных дней "
        "и не сбрасываются между днями; VWAP сбрасывается каждую сессию.",
        "Partial-дни (2026-10-30, 2026-11-06, 2026-11-13, 2026-11-20, 2026-12-18) и 2026-10-25 "
        "(нет биржевых сделок) исключены: неполная сессия искажает статистику стопов.",
        "Сделки после отсечения фильтром могут отличаться от базовых (эффект пути): "
        "освободившаяся позиция может взять следующий сигнал.",
        "Выводы об эффективности фильтров на 30 днях — ориентир, а не финальная статистика.",
    ]
    meta = {
        "generated_msk": datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
        "dates": dates,
        "entry_modes": entries,
        "adx_modes": adx_modes,
        "filter_sets": filter_sets,
        "selected_stop": chosen_stop,
        "min_trades": min_trades,
        "be_activation_pct": float(cfg["be_activation_pct"]),
        "be_stop_level_pct": float(cfg["be_stop_level_pct"]),
        "trail_activation_pct": float(cfg["trail_activation_pct"]),
        "trail_step_pct": float(cfg["trail_step_pct"]),
        "trail_offset_pct": float(cfg["trail_offset_pct"]),
        "old_be_activation_pct": float(cfg["old_be_activation_pct"]),
        "old_be_stop_level_pct": float(cfg["old_be_stop_level_pct"]),
        "old_trail_activation_pct": float(cfg["old_trail_activation_pct"]),
        "old_trail_step_pct": float(cfg["old_trail_step_pct"]),
        "old_trail_offset_pct": float(cfg["old_trail_offset_pct"]),
        "commission_buy": float(cfg["commission_buy"]),
        "commission_sell": float(cfg["commission_sell"]),
        "slippage_buy": float(cfg["slippage_buy"]),
        "slippage_sell": float(cfg["slippage_sell"]),
    }
    stop_line = "Первоначальный стоп: %s (%s)" % (chosen_stop, stop_source)
    summary_text = build_summary_text(meta, warnings, filter_agg, entry_agg,
                                      control_rows, adx_total_rows, top_rows,
                                      stop_line, caveats)
    write_text(out_dir / "summary.txt", summary_text)

    # config_used.json — фактические параметры запуска.
    used_cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
    used_cfg["resolved_dates"] = dates
    used_cfg["selected_stop_effective"] = chosen_stop
    used_cfg["stop_source"] = stop_source
    used_cfg["ema_mode"] = cfg["filters"]["ema"]["mode"]
    write_json(out_dir / "config_used.json", used_cfg)

    # stop_selection.txt.
    if fresh_rows or not skip_selection:
        write_stop_selection_report(out_dir, prev_rows, prev_notes, fresh_rows,
                                    selection_results, stop_selection_lines, chosen_stop,
                                    cfg, dates, min_trades, stop_source)
    else:
        write_stop_selection_report(out_dir, prev_rows, prev_notes, [], {},
                                    stop_selection_lines, chosen_stop, cfg, dates,
                                    min_trades, stop_source)

    print("")
    print(summary_text)
    print("")
    print("Отчёты: %s" % out_dir.resolve())
    return 0


# ---------------------------------------------------------------------------
# stop_selection.txt
# ---------------------------------------------------------------------------

def write_stop_selection_report(out_dir: Path, prev_rows: List[Dict], prev_notes: List[str],
                                fresh_rows: List[Dict], selection_results: Dict,
                                selection_lines: List[str], chosen: Optional[str],
                                cfg: Dict, dates: List[str], min_trades: int,
                                stop_source: str, written_by: str = "run") -> None:
    lines = []
    lines.append("ВЫБОР ПЕРВОНАЧАЛЬНОГО СТОПА — VKCO Strategy Tester V3")
    lines.append("=" * 78)
    lines.append("Сгенерировано (Москва): %s" % datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("Торговый таймфрейм: 1m. Дни: все валидированные торговые дни репозитория (%d шт.)." % len(dates))
    lines.append("Источник выбора: %s" % stop_source)
    lines.append("")
    lines.append("1. ЧТО ГОВОРЯТ ПРЕДЫДУЩИЕ ОТЧЁТЫ РЕПОЗИТОРИЯ (новые файлы не изменялись)")
    lines.append("-" * 78)
    if prev_notes:
        for n in prev_notes:
            lines.append("  * " + n)
    else:
        lines.append("  * Файлы предыдущих отчётов не найдены в репозитории.")
    lines.append("")
    header = "%-16s %10s %10s %8s %10s %10s %s" % (
        "стоп", "сделок", "входов", "SL вых.", "net PnL", "просадка", "источник")
    lines.append(header)
    for r in prev_rows:
        lines.append("%-16s %10d %10d %8d %10.4f %10.4f %s" % (
            r["stop_mode"], r["trades_closed"], r["entries_opened"], r["exits_initial_sl"],
            r["net_pnl"], r["max_drawdown"], "; ".join(r["source"]) if r["source"] else "-"))
    lines.append("")
    lines.append("  Вывод по прошлым данным: статистика закрытых сделок есть только у BST.")
    lines.append("  Все варианты семейства OPEN в V2 (5m/15m) не открыли ни одной позиции:")
    lines.append("  сигналы отменялись по UNKNOWN_SIGNAL_OPEN (открытие сигнальной свечи")
    lines.append("  неизвестно из-за неоднозначных батчей тиков) или по другим причинам до входа.")
    lines.append("  На минутном таймфрейме OPEN-стопы ранее не измерялись.")
    lines.append("")
    lines.append("2. СВЕЖЕЕ ИЗМЕРЕНИЕ V3: базовый прогон на 1m (без фильтров, новые BE/TS)")
    lines.append("-" * 78)
    if fresh_rows:
        header2 = "%-16s %10s %10s %8s %12s %10s %10s %8s" % (
            "стоп", "входов", "сделок", "SL вых.", "потери по SL", "все потери",
            "net PnL", "просадк.")
        lines.append(header2)
        for r in fresh_rows:
            lines.append("%-16s %10d %10d %8d %12.4f %10.4f %10.4f %8.4f" % (
                r["stop_mode"], r["entries_opened"], r["trades_closed"], r["exits_initial_sl"],
                r["initial_sl_loss_sum"], r["total_loss_sum"], r["net_pnl"], r["max_drawdown"]))
        lines.append("")
        if selection_results:
            lines.append("  Детализация по вариантам входа (закрытые сделки / net PnL):")
            for stop in STOP_MODES:
                parts = []
                for entry in ENTRY_MODES:
                    day_results = selection_results.get((entry, stop), [])
                    if not day_results:
                        continue
                    m = compute_metrics(day_results)
                    parts.append("%s: %d/%.4f" % (entry, m["trades_closed"], m["net_pnl_per_share_total"]))
                if parts:
                    lines.append("    %-16s %s" % (stop, "; ".join(parts)))
        lines.append("")
    else:
        lines.append("  Базовый прогон не выполнялся (--skip-selection); измерение недоступно.")
    lines.append("")
    lines.append("3. РЕШЕНИЕ")
    lines.append("-" * 78)
    for l in selection_lines:
        lines.append("  " + l)
    lines.append("")
    lines.append("4. ОГРАНИЧЕНИЯ И ЧЕСТНЫЕ ОГОВОРКИ")
    lines.append("-" * 78)
    lines.append("  * Стоп выбирается по историческим данным; это не гарантия будущего результата.")
    lines.append("  * Выбор не оптимизирует параметры стратегии: меняется ТОЛЬКО вариант")
    lines.append("    первоначального стопа; сигналы, входы A-E и сопровождение не трогаются.")
    lines.append("  * Не учитывать количество сделок нельзя: вариант с малой выборкой отмечается,")
    lines.append("    но приоритет отдаётся сопоставимым выборкам (порог %d закрытых сделок)." % min_trades)
    lines.append("  * Срабатывания SL — это выходы с exit_reason INITIAL_SL (первоначальный стоп),")
    lines.append("    до активации BE/TS.")
    write_text(out_dir / "stop_selection.txt", "\n".join(lines))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vkco_strategy_tester_v3.py",
        description="VKCO Strategy Tester V3 — исторический тестер на 1m: сигналы БСТ/МСТ/MACD, "
                    "входы A-E, выбор стопа, фильтры EMA/RSI/VWAP/ADX (4 режима ADX), новые BE/TS. "
                    "Только исторические данные и виртуальные сделки.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Примеры:\n"
               "  py -3.11 vkco_strategy_tester_v3.py\n"
               "  py -3.11 vkco_strategy_tester_v3.py --only-selection\n"
               "  py -3.11 vkco_strategy_tester_v3.py --skip-selection --select-stop BST\n"
               "  py -3.11 vkco_strategy_tester_v3.py --filter-sets NONE ADX RSI+ADX\n"
               "  py -3.11 vkco_strategy_tester_v3.py --list-dates\n")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH,
                        help="путь к JSON-конфигурации (по умолчанию vkco_tester_v3_config.json)")
    parser.add_argument("--dates", nargs="+", metavar="YYYY-MM-DD",
                        help="торговые дни (по умолчанию все валидированные)")
    parser.add_argument("--filter-sets", nargs="+", metavar="SET",
                        help="наборы фильтров: NONE, EMA, RSI, VWAP, ADX, EMA+RSI, ...")
    parser.add_argument("--adx-modes", nargs="+", choices=list(ADX_MODES),
                        help="режимы ADX для наборов с ADX (по умолчанию все четыре)")
    parser.add_argument("--entries", "--entry", dest="entry_modes", nargs="+",
                        choices=list(ENTRY_MODES), help="варианты входа (по умолчанию все пять)")
    parser.add_argument("--select-stop", choices=list(STOP_MODES),
                        help="явно задать первоначальный стоп (пропускает автовор выбора)")
    parser.add_argument("--skip-selection", action="store_true",
                        help="не выполнять базовый прогон выбора стопа")
    parser.add_argument("--only-selection", action="store_true",
                        help="выполнить только выбор стопа и выйти")
    parser.add_argument("--output", help="каталог отчётов (по умолчанию reports/vkco_tester_v3)")
    parser.add_argument("--data-dir", help="каталог данных (по умолчанию data)")
    parser.add_argument("--list-dates", action="store_true",
                        help="показать валидированные торговые дни и выйти")
    parser.add_argument("--verbose-events", action="store_true",
                        help="сохранять события конфигураций (увеличивает отчёты)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent
    try:
        if args.config and not Path(args.config).is_file():
            if Path(args.config).name == DEFAULT_CONFIG_PATH and args.config == DEFAULT_CONFIG_PATH:
                print("ВНИМАНИЕ: %s не найден, используются значения по умолчанию." % DEFAULT_CONFIG_PATH)
                cfg = load_config(None)
            else:
                raise ConfigError("Файл конфигурации не найден: %s" % args.config)
        else:
            cfg = load_config(args.config)
    except ConfigError as exc:
        print("ОШИБКА КОНФИГУРАЦИИ: %s" % exc)
        return 2

    if args.dates:
        cfg["dates"] = args.dates
    if getattr(args, "entry_modes", None):
        cfg["entry_modes"] = args.entry_modes
    if getattr(args, "adx_modes", None):
        cfg["adx_modes"] = args.adx_modes
    if args.output:
        cfg["output"] = args.output
    if args.select_stop:
        cfg["selected_stop"] = args.select_stop
    try:
        _validate_config(cfg)
    except ConfigError as exc:
        print("ОШИБКА КОНФИГУРАЦИИ: %s" % exc)
        return 2

    try:
        if args.list_dates:
            data_dir = Path(args.data_dir) if args.data_dir else root / cfg["data_dir"]
            for d in validated_full_dates(data_dir):
                print(d)
            return 0
        return run_all(args, cfg, root)
    except ConfigError as exc:
        print("ОШИБКА КОНФИГУРАЦИИ: %s" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())

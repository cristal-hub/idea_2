# -*- coding: utf-8 -*-
"""VKCO Strategy Tester V2 — исторический тестер матрицы входов/стопов с фильтрами.

Только исторические данные и виртуальные сделки. Никаких реальных заявок,
подключения к брокеру и торговли реальными деньгами. Только стандартная
библиотека Python 3.11 (без pandas/numpy/TA-Lib), запуск на Windows/PowerShell.

Что делает:
  * воспроизводит сигналы базовой стратегии из vkco_engine.py
    (БСТ=SuperTrend(10,3.0), МСТ=SuperTrend(20,4.0), MACD(12,26,9) на минутных
    свечах, собранных из тиков; правила армирования и сброса разрешений —
    без изменений);
  * исправляет ошибку старого тестера: вариант больше не отменяется из-за
    UNKNOWN_SIGNAL_OPEN, если выбранный начальный стоп не требует открытия
    сигнальной свечи (например, A+BST);
  * 5 вариантов входа (A,B,C,D,E) x 4 варианта начального стопа
    (BST, OPEN, OPEN_MINUS_002, OPEN_MINUS_005) = 20 комбинаций;
  * 4 независимые группы фильтров входа: EMA 50/200, RSI(14) Wilder, VWAP
    (накопительный за сессию по тикам), ADX(14) Wilder — на 5m/15m свечах;
  * 16 наборов фильтров (NONE, одиночные, пары, тройки, все) x 20 комбинаций
    x 2 таймфрейма = 640 конфигураций;
  * фильтры проверяются непосредственно перед фактическим входом, только по
    данным, уже доступным в этот момент (без заглядывания в будущее);
  * контроль прогрева индикаторов (EMA200 >= 200 закрытых свечей и т.д.);
  * безубыток и трейлинг-стоп — механика vkco_engine.py без изменений;
  * отчёты: comparison.csv/json, summary.txt, по каждой конфигурации
    summary.json, trades.csv, rejected_signals.csv (UTF-8 с BOM, Excel);
  * диагностический режим по конкретным дате/времени/таймфрейму.

Запуск (примеры — см. VKCO_TESTER_V2_README.md):
    py -3.11 vkco_strategy_tester_v2.py
    py -3.11 vkco_strategy_tester_v2.py --filter-sets baseline
    py -3.11 vkco_strategy_tester_v2.py --diagnose --date 2026-12-09 --time 12:50
Тесты:
    py -3.11 -m unittest test_vkco_strategy_tester_v2.py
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

TIMEFRAMES = {"5m": 5, "15m": 15}

# Причины отклонений (журнал отклонённых сигналов)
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
R_EMA_NOT_READY = "EMA_NOT_READY"
R_RSI_NOT_READY = "RSI_NOT_READY"
R_VWAP_NOT_READY = "VWAP_NOT_READY"
R_ADX_NOT_READY = "ADX_NOT_READY"
R_AMBIGUOUS_TICK = "AMBIGUOUS_TICK"
R_SECOND_SIGNAL = "SECOND_SIGNAL_SKIPPED"

EXIT_INITIAL_BST_SL = "INITIAL_BST_SL"
EXIT_INITIAL_SL = "INITIAL_SL"
EXIT_BREAKEVEN = "BREAKEVEN_STOP"
EXIT_TRAILING = "TRAILING_STOP"
EXIT_SESSION_END = "SESSION_END"
EXIT_SESSION_END_UNFILLED = "SESSION_END_UNFILLED"
EXIT_OPEN_AT_DATA_END = "OPEN_AT_DATA_END"

# Поля журнала сделок (раздел 15 ТЗ) — порядок фиксирован.
TRADE_FIELDS = [
    "date", "entry_mode", "stop_mode", "timeframe", "filter_set",
    "signal_time", "entry_time", "entry_price", "signal_open", "signal_low",
    "bst_line", "initial_stop", "initial_risk_pct",
    "ema50", "ema200", "rsi14", "vwap", "adx14", "plus_di", "minus_di",
    "exit_time", "exit_price", "exit_reason",
    "gross_pnl_per_share", "commission_buy", "commission_sell",
    "net_pnl_per_share", "be_active", "ts_active",
]

# Поля журнала отклонённых сигналов (раздел 16 ТЗ).
REJECT_FIELDS = [
    "date", "signal_time", "reject_time", "entry_mode", "stop_mode",
    "filter_set", "reasons", "price_at_eval",
    "signal_open", "signal_low", "bst_line", "entry_price_would_be",
    "initial_stop_would_be",
    "ema50", "ema200", "rsi14", "vwap", "adx14", "plus_di", "minus_di",
]

DEFAULT_CONFIG_PATH = "vkco_tester_config.json"

DEFAULT_CONFIG: Dict = {
    "dates": ["2026-10-27", "2026-12-09"],
    "timeframes": ["5m", "15m"],
    "entry_modes": list(ENTRY_MODES),
    "stop_modes": list(STOP_MODES),
    "filter_sets": ["NONE"],
    "filters": {
        "ema": {"fast": 50, "slow": 200, "mode": "price_above_ema200", "warmup_min": 200, "enabled": True},
        "rsi": {"period": 14, "min": 50.0, "max": 70.0, "enabled": True},
        "vwap": {"enabled": True},
        "adx": {"period": 14, "min": 25.0, "enabled": True},
    },
    "entry_e_max_dist_pct": 0.0010,
    "pullback_timeout_sec": 300,
    "warmup_bars": 150,
    "session_end": "22:59",
    "commission_buy": 0.0005,
    "commission_sell": 0.0005,
    "slippage_buy": 0.0002,
    "slippage_sell": 0.0002,
    "be_activation_pct": 0.0030,
    "be_stop_level_pct": 0.0014,
    "trail_activation_pct": 0.0040,
    "trail_step_pct": 0.0050,
    "trail_offset_pct": 0.0040,
    "engine_mode": "fast",
    "output": "reports/vkco_tester_v2",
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
    for date in cfg["dates"]:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise ConfigError("Некорректная дата в конфигурации: %r" % date)
    for tf in cfg["timeframes"]:
        if tf not in TIMEFRAMES:
            raise ConfigError("Таймфрейм должен быть 5m или 15m, получено: %r" % tf)
    for mode in cfg["entry_modes"]:
        if mode not in ENTRY_MODES:
            raise ConfigError("Неизвестный вариант входа: %r" % mode)
    for stop in cfg["stop_modes"]:
        if stop not in STOP_MODES:
            raise ConfigError("Неизвестный вариант стопа: %r" % stop)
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
    if not (0.0 <= float(adx["min"]) <= 100.0):
        raise ConfigError("filters.adx.min должен быть в диапазоне 0..100")
    hh, mm = str(cfg["session_end"]).split(":")
    cfg["_session_end_time"] = dtime(int(hh), int(mm))
    if int(cfg["warmup_bars"]) < 0:
        raise ConfigError("warmup_bars не может быть отрицательным")
    if cfg["engine_mode"] not in ("fast", "direct"):
        raise ConfigError("engine_mode должен быть fast или direct")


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


def filter_preset(name: str) -> List[str]:
    """Готовые наборы: baseline, singles, pairs, triples, full, all."""
    singles = list(FILTER_NAMES)
    pairs = ["%s+%s" % (a, b) for i, a in enumerate(singles) for b in singles[i + 1:]]
    triples = ["%s+%s+%s" % (singles[i], singles[j], singles[k])
               for i in range(4) for j in range(i + 1, 4) for k in range(j + 1, 4)]
    full = singles + pairs + triples + ["+".join(singles)]
    name = name.lower()
    if name == "baseline":
        return [FILTER_SET_NONE]
    if name == "singles":
        return [FILTER_SET_NONE] + singles
    if name == "pairs":
        return pairs
    if name == "triples":
        return triples
    if name in ("full", "all"):
        return [FILTER_SET_NONE] + full
    raise ConfigError("Неизвестный пресет наборов фильтров: %r" % name)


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

# ---------------------------------------------------------------------------
# Загрузка данных
# ---------------------------------------------------------------------------

def iter_exchange_rows(path: Path):
    """Потоковое чтение биржевых сделок из тикового CSV.

    Возвращает (ts_aware_utc, price, quantity) в порядке файла. Файл не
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


# ---------------------------------------------------------------------------
# Свечи 5m/15m из тиков
# ---------------------------------------------------------------------------

def build_candles(rows: Sequence[Tuple[datetime, float, int]], tf_min: int) -> List[Dict]:
    """Агрегирует сделки в свечи заданного таймфрейма (границы по Москве, UTC+3).

    Правила честности:
      * сделки с одинаковым timestamp образуют "батч"; порядок внутри батча
        не придумывается: open свечи известен, только если ПЕРВЫЙ батч батч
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
    всеми конфигурациями (раздел 21 ТЗ). Данные только читаются."""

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

    def dates_available(self) -> List[str]:
        return sorted(self._candles_by_date.keys())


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
    """RSI по Уайлдеру. Готов после period+1 закрытых свечей (14 закрытий -> 13 дельт + затравка...

    Строго: затравка = средние gain/loss за первые period дельт, т.е. готовность
    при count >= period+1 свечей."""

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
    ADX при count >= 2*period+1 ( period значений DX начиная со свечи period+2).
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
                self.atr = sum(self._trs) / self.period
                self.pdm_s = sum(self._pdms) / self.period
                self.ndm_s = sum(self._ndms) / self.period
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
    """Ряд снапшотов индикаторов по закрытым свечам одного таймфрейма.

    Строится один раз на (дата, таймфрейм) из свечей прогрева + тестового дня
    и переиспользуется всеми конфигурациями. Значение на момент времени T —
    последний снапшот с end <= T (end — момент закрытия свечи), т.е. будущие
    свечи принципиально не могут попасть в решение.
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
            self.ends.append(c["end"])
            self.snaps.append({
                "end": c["end"],
                "n": self.candles_used,
                "close": c["close"],
                "ema_fast": ema_f,
                "ema_slow": ema_s,
                "rsi": rsi_v,
                "adx": adx_v,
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

def evaluate_filters(active: Sequence[str], price: float, ts: datetime,
                     snap: Optional[Dict], vwap_day: Optional[VwapDay],
                     cfg: Dict) -> Tuple[Dict[str, Optional[float]], List[str]]:
    """Проверяет активные фильтры непосредственно перед входом.

    Возвращает (значения индикаторов для журнала, список причин отказа).
    Отказы ВСЕХ непрошедших фильтров собираются вместе (раздел 16 ТЗ).
    Значения, которых нет на этот момент, остаются None (в CSV — пусто).
    """
    vals: Dict[str, Optional[float]] = {
        "ema50": None, "ema200": None, "rsi14": None,
        "vwap": None, "adx14": None, "plus_di": None, "minus_di": None,
    }
    reasons: List[str] = []
    ema_cfg = cfg["filters"]["ema"]
    rsi_cfg = cfg["filters"]["rsi"]
    adx_cfg = cfg["filters"]["adx"]

    if "EMA" in active:
        warm_min = int(ema_cfg["warmup_min"])
        if snap is None or snap["n"] < warm_min or snap["ema_slow"] is None:
            reasons.append(R_EMA_NOT_READY)
        else:
            vals["ema200"] = snap["ema_slow"]
            # EMA50 рассчитывается и записывается, даже если режим использует
            # только EMA200 (раздел 7.1 ТЗ).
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
        if snap is None or snap["adx"] is None:
            reasons.append(R_ADX_NOT_READY)
        else:
            vals["adx14"] = snap["adx"]
            vals["plus_di"] = snap["pdi"]
            vals["minus_di"] = snap["ndi"]
            if snap["adx"] <= float(adx_cfg["min"]):
                reasons.append(R_ADX_TOO_LOW)

    return vals, reasons


def adx_zone(adx: Optional[float]) -> str:
    """Зоны силы тренда (раздел 7.4 ТЗ)."""
    if adx is None:
        return ""
    if adx < 20.0:
        return "WEAK"
    if adx <= 25.0:
        return "MIDDLE"
    return "STRONG"


# ---------------------------------------------------------------------------
# Состояние ожидания входа для вариантов A-E (раздел 5 ТЗ)
# ---------------------------------------------------------------------------

class WaitState:
    """Ожидающий сигнал одного варианта входа.

    A — вход на следующем уникальном тике после сигнала.
    B/C/D — отслеживание максимума, ожидание отката на порог, затем вход на
    первом тике, цена которого выше предыдущего тика; тайм-аут (по умолчанию
    5 минут) проверяется на каждом тике после сигнала.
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
    """Неизменяемые параметры прогона, общие для всех конфигураций."""

    __slots__ = (
        "cfg", "session_end", "warmup_bars", "e_dist", "timeout_sec",
        "commission_buy", "commission_sell", "slippage_buy", "slippage_sell",
        "be_activation_pct", "be_stop_level_pct",
        "trail_activation_pct", "trail_step_pct", "trail_offset_pct",
        "verbose_events",
    )

    def __init__(self, cfg: Dict, verbose_events: bool = False):
        self.cfg = cfg
        self.session_end = cfg["_session_end_time"]
        self.warmup_bars = int(cfg["warmup_bars"])
        self.e_dist = float(cfg["entry_e_max_dist_pct"])
        self.timeout_sec = float(cfg["pullback_timeout_sec"])
        self.commission_buy = float(cfg["commission_buy"])
        self.commission_sell = float(cfg["commission_sell"])
        self.slippage_buy = float(cfg["slippage_buy"])
        self.slippage_sell = float(cfg["slippage_sell"])
        self.be_activation_pct = float(cfg["be_activation_pct"])
        self.be_stop_level_pct = float(cfg["be_stop_level_pct"])
        self.trail_activation_pct = float(cfg["trail_activation_pct"])
        self.trail_step_pct = float(cfg["trail_step_pct"])
        self.trail_offset_pct = float(cfg["trail_offset_pct"])
        self.verbose_events = bool(verbose_events)


# ---------------------------------------------------------------------------
# Управление открытой позицией: SL / Breakeven / Trailing / конец сессии.
# Порт логики IntrabarEngine._manage_position_tick и _close_at_session_end
# из vkco_engine.py — параметры и порядок проверок не изменены.
# ---------------------------------------------------------------------------

class PositionGuard:
    def __init__(self, ctx: EngineContext):
        self.ctx = ctx

    def manage(self, position: Dict, ts: datetime, price: float) -> Optional[str]:
        """Проверки на уникальном тике. Возвращает причину выхода или None.

        Порядок как в базовом движке: сначала проверяется СТАРЫЙ стоп,
        только потом активируются BE/TS (новый стоп сработает на следующем
        уникальном тике)."""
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

REC_FIELDS = (
    "ts", "price", "mst_up", "mst_down", "macd_up", "macd_down",
    "bst_up", "bst_dir", "bst_line", "bar_open", "bar_low",
    "warmed", "before_session_end", "local_naive",
)


class RecorderEngine(IntrabarEngine):
    """Один прогон IntrabarEngine на торговый день.

    Записывает для каждого уникального тика «сырые» индикаторные события
    (mst_up/mst_down, macd_up/macd_down, bst_up, направление и линию БСТ,
    open/low текущей минуты, признаки прогрева и сессии). Эти события НЕ
    зависят от того, есть ли позиция: вычисляются только из индикаторов.
    Поток затем многократно используется быстрым матричным движком для всех
    640 конфигураций без повторного пересчёта SuperTrend/MACD (раздел 21 ТЗ).

    Важно:
      * собственные позиции базового движка на записанный поток не влияют;
      * линия и направление БСТ берутся из preview ТЕКУЩЕГО тика (ровно как
        в базовом движке при заполнении и в старом матричном тестере):
        после super preview пересчитывается на неизменном состоянии бара —
        SuperTrend.preview не имеет побочных эффектов (см. vkco_engine.py);
      * признак прогрева берётся ПОСЛЕ возможного коммита бара на этом тике —
        именно так его видит блок триггера базового движка.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.stream: List[Tuple] = []
        # Состояние на последнем обработанном тике — для диагностики (раздел 19).
        self.last_preview: Dict = {}

    def _one_price(self, ts: datetime, price: float) -> None:
        pre_mst = self.mst_event
        pre_bst = self.bst_event
        pre_macd = self.macd_event
        super()._one_price(ts, price)
        post_mst = self.mst_event          # = ms["direction"] этого тика (обновляется в конце _one_price)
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
            pre_mst != 1 and post_mst == 1,           # mst_up
            pre_mst == 1 and post_mst == -1,          # mst_down
            pre_macd is not None and pre_macd[0] <= pre_macd[1] and post_macd[0] > post_macd[1],   # macd_up
            pre_macd is not None and pre_macd[0] >= pre_macd[1] and post_macd[0] < post_macd[1],   # macd_down
            pre_bst != 1 and post_bst == 1,           # bst_up
            post_bst,                                  # bst_dir (preview этого тика)
            bst_line,
            bar_open, bar_low,
            warmed,                                    # warmed (как в базовом движке на этот тик)
            local_naive.time() < self.session_end,     # before_session_end
            local_naive,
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
        be_activation_pct=float(cfg["be_activation_pct"]),
        be_stop_level_pct=float(cfg["be_stop_level_pct"]),
        trail_activation_pct=float(cfg["trail_activation_pct"]),
        trail_step_pct=float(cfg["trail_step_pct"]),
        trail_offset_pct=float(cfg["trail_offset_pct"]),
    )
    eng.run(ticks)
    return eng


# ---------------------------------------------------------------------------
# Быстрый матричный движок (replay по записанному потоку)
# ---------------------------------------------------------------------------

class DayResult:
    """Результат прогона одной конфигурации на одном дне."""

    __slots__ = ("date", "trades", "rejects", "signals", "events", "open_at_end")

    def __init__(self, date: str):
        self.date = date
        self.trades: List[Dict] = []
        self.rejects: List[Dict] = []
        self.signals = 0
        self.events: List[Dict] = []
        self.open_at_end = 0


class MatrixReplay:
    """Матрица входов/стопов поверх записанного потока базового движка.

    Воспроизводит семантику MatrixEngine поверх IntrabarEngine:
      * разрешения (MST/MACD/BST), армирование сигнала и сбросы — как в
        IntrabarEngine (entry_mode='baseline');
      * собственный вход базового движка подавлен: позиции открывает только
        матрица, двойных входов нет;
      * управление позицией (SL/BE/TS/конец сессии) — логика базового движка.
    """

    def __init__(self, ctx: EngineContext, entry_mode: str, stop_mode: str,
                 filter_set: str, active_filters: Sequence[str], tf: str,
                 date_str: str, series: Optional[TFIndicatorSeries],
                 vwap_day: Optional[VwapDay]):
        self.ctx = ctx
        self.entry_mode = entry_mode
        self.stop_mode = stop_mode
        self.filter_set = filter_set
        self.active_filters = tuple(active_filters)
        self.tf = tf
        self.date = date_str
        self.series = series
        self.vwap_day = vwap_day
        self.guard = PositionGuard(ctx)

    # --- служебные -----------------------------------------------------

    def _reject_row(self, wait: Optional[WaitState], ts: datetime, price: float,
                    reasons: List[str], bst_line: Optional[float] = None,
                    entry_would: Optional[float] = None,
                    stop_would: Optional[float] = None) -> Dict:
        vals = diagnostic_values(self.series, self.vwap_day, price, ts)
        row = {
            "date": self.date,
            "signal_time": wait.ts.isoformat() if wait is not None else ts.isoformat(),
            "reject_time": ts.isoformat(),
            "entry_mode": self.entry_mode,
            "stop_mode": self.stop_mode,
            "filter_set": self.filter_set,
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

    def _event(self, ts: datetime, event: str, **kwargs) -> None:
        if not self.ctx.verbose_events:
            return
        rec = {"time": ts.isoformat(), "event": event}
        rec.update(kwargs)
        self.result.events.append(rec)

    # --- основной цикл -------------------------------------------------

    def run(self, stream: Sequence[Tuple]) -> DayResult:
        self.result = DayResult(self.date)
        ctx = self.ctx
        session_end = ctx.session_end
        timeout_sec = ctx.timeout_sec
        e_dist = ctx.e_dist
        slip_buy = ctx.slippage_buy
        comm_buy = ctx.commission_buy

        result = self.result
        trades = result.trades
        mst_ready = False
        macd_ready = False
        wait: Optional[WaitState] = None
        position: Optional[Dict] = None
        last_local: Optional[datetime] = None

        for rec in stream:
            (ts, price, mst_up, mst_down, macd_up, macd_down,
             bst_up, bst_dir, bst_line, bar_open, bar_low,
             warmed, bse, local_naive) = rec
            last_local = local_naive
            entered_this_tick = False

            # 1. Закрытие позиции по окончании сессии (как в базовом движке).
            if position is not None and local_naive.time() >= session_end:
                self.guard.close_session_end(position, ts, price)
                finalize_trade_row(position)
                self._event(ts, "EXIT_SESSION_END", price=position.get("exit_price"))
                position = None
                mst_ready = False
                macd_ready = False

            # 2. Разрешения: сброс по MST/MACD вниз, накопление по MST/MACD вверх.
            if position is None:
                if mst_down or macd_down:
                    mst_ready = False
                    macd_ready = False
                    if wait is not None:
                        result.rejects.append(self._reject_row(wait, ts, price, [R_PERMISSION_RESET], bst_line))
                        self._event(ts, "MATRIX_CANCEL", reason=R_PERMISSION_RESET)
                        wait = None
                elif warmed and bse:
                    if mst_up:
                        mst_ready = True
                    if macd_up:
                        macd_ready = True

            # 3. Армирование сигнала: БСТ вверх последним/одновременно при
            #    готовых МСТ и MACD (логика IntrabarEngine, entry_mode='baseline').
            if position is None and warmed and bse and bst_up and mst_ready and macd_ready:
                if wait is None:
                    result.signals += 1
                    if self.stop_mode != "BST" and bar_open is None:
                        # Стоп требует открытия сигнальной свечи, а оно неизвестно
                        # (минута началась с неоднозначного батча) — отмена варианта.
                        result.rejects.append(self._reject_row(None, ts, price, [R_UNKNOWN_SIGNAL_OPEN], bst_line))
                        self._event(ts, "MATRIX_CANCEL", reason=R_UNKNOWN_SIGNAL_OPEN)
                    else:
                        wait = WaitState(ts, price, bar_open, bar_low)
                        self._event(ts, "MATRIX_SIGNAL", open=bar_open, low=bar_low)
                else:
                    # Повторный сигнал при активном ожидании не используется повторно.
                    result.signals += 1
                    result.rejects.append(self._reject_row(wait, ts, price, [R_SECOND_SIGNAL], bst_line))
                    self._event(ts, "MATRIX_CANCEL", reason=R_SECOND_SIGNAL)

            # 4. Обработка ожидающего сигнала (тики строго после сигнального).
            if wait is not None and ts > wait.ts:
                if bst_dir != 1:
                    result.rejects.append(self._reject_row(wait, ts, price, [R_BST_DOWN], bst_line))
                    self._event(ts, "MATRIX_CANCEL", reason=R_BST_DOWN)
                    wait = None
                elif local_naive.time() >= session_end:
                    result.rejects.append(self._reject_row(wait, ts, price, [R_SESSION_END], bst_line))
                    self._event(ts, "MATRIX_CANCEL", reason=R_SESSION_END)
                    wait = None
                else:
                    decision, reason = wait.on_entry_tick(self.entry_mode, ts, price,
                                                          e_dist, timeout_sec)
                    if decision == "cancel":
                        result.rejects.append(self._reject_row(wait, ts, price, [reason], bst_line))
                        self._event(ts, "MATRIX_CANCEL", reason=reason)
                        wait = None
                    elif decision == "enter":
                        fill = price * (1.0 + slip_buy)
                        snap = self.series.snapshot_at(local_naive) if self.series is not None else None
                        vals, freasons = evaluate_filters(self.active_filters, price, ts,
                                                          snap, self.vwap_day, self.ctx.cfg)
                        if freasons:
                            row = self._reject_row(wait, ts, price, freasons, bst_line,
                                                   entry_would=fill)
                            stop_probe, stop_reason = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                            if stop_probe is not None:
                                row["initial_stop_would_be"] = round(stop_probe, 6)
                            result.rejects.append(row)
                            self._event(ts, "MATRIX_CANCEL", reason=";".join(freasons))
                            wait = None
                        else:
                            stop, stop_reason = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                            if stop is None:
                                result.rejects.append(self._reject_row(wait, ts, price,
                                                                       [stop_reason or R_INVALID_STOP_UNKNOWN], bst_line,
                                                                       entry_would=fill))
                                self._event(ts, "MATRIX_CANCEL", reason=stop_reason or R_INVALID_STOP_UNKNOWN)
                            elif stop >= fill:
                                result.rejects.append(self._reject_row(wait, ts, price, [R_INVALID_STOP], bst_line,
                                                                       entry_would=fill, stop_would=stop))
                                self._event(ts, "MATRIX_CANCEL", reason=R_INVALID_STOP)
                            else:
                                position = self._open_position(wait, ts, price, fill, stop,
                                                               bst_line, vals)
                                trades.append(position)
                                wait = None
                                entered_this_tick = True
                                self._event(ts, "ENTRY", price=fill, stop=stop)

            # 5. Управление открытой позицией (SL/BE/TS) — только на тиках
            #    после тика входа (как в базовом движке).
            if position is not None and not entered_this_tick:
                reason = self.guard.manage(position, ts, price)
                if reason is not None:
                    finalize_trade_row(position)
                    self._event(ts, "EXIT_" + reason, price=position.get("exit_price"))
                    position = None
                    mst_ready = False
                    macd_ready = False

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
            "date": self.date,
            "entry_mode": self.entry_mode,
            "stop_mode": self.stop_mode,
            "timeframe": self.tf,
            "filter_set": self.filter_set,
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
                      price: float, ts: datetime) -> Dict[str, Optional[float]]:
    """Значения всех индикаторов на момент времени — для журнала отклонений
    и диагностики. Неготовые значения остаются None."""
    vals: Dict[str, Optional[float]] = {
        "ema50": None, "ema200": None, "rsi14": None,
        "vwap": None, "adx14": None, "plus_di": None, "minus_di": None,
    }
    if series is not None:
        snap = series.snapshot_at(_msk_naive(ts))
        if snap is not None:
            vals["ema50"] = snap["ema_fast"]
            vals["ema200"] = snap["ema_slow"]
            vals["rsi14"] = snap["rsi"]
            vals["adx14"] = snap["adx"]
            vals["plus_di"] = snap["pdi"]
            vals["minus_di"] = snap["ndi"]
    if vwap_day is not None:
        vals["vwap"] = vwap_day.at(ts)
    return vals

# ---------------------------------------------------------------------------
# Общие помощники матрицы (используются и быстрым, и прямым движком)
# ---------------------------------------------------------------------------

def build_reject_row(date_str: str, entry_mode: str, stop_mode: str, filter_set: str,
                     wait: Optional[WaitState], ts: datetime, price: float,
                     reasons: List[str], series: Optional[TFIndicatorSeries],
                     vwap_day: Optional[VwapDay], bst_line: Optional[float] = None,
                     entry_would: Optional[float] = None,
                     stop_would: Optional[float] = None) -> Dict:
    """Строка журнала отклонённых сигналов (раздел 16 ТЗ)."""
    vals = diagnostic_values(series, vwap_day, price, ts)
    row = {
        "date": date_str,
        "signal_time": wait.ts.isoformat() if wait is not None else ts.isoformat(),
        "reject_time": ts.isoformat(),
        "entry_mode": entry_mode,
        "stop_mode": stop_mode,
        "filter_set": filter_set,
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


def build_position(ctx: EngineContext, entry_mode: str, stop_mode: str, filter_set: str,
                   tf: str, date_str: str, wait: WaitState, ts: datetime,
                   fill: float, stop: float, bst_line: Optional[float],
                   vals: Dict[str, Optional[float]]) -> Dict:
    """Позиция/строка журнала сделки на момент входа (раздел 15 ТЗ).

    Содержит и поля журнала, и рабочие поля, совместимые с
    IntrabarEngine (stop_price/stop_type/be_*/trail_*), чтобы базовый
    движок мог управлять позицией без изменений."""
    risk_pct = (fill - stop) / fill * 100.0 if fill else None
    return {
        "date": date_str,
        "entry_mode": entry_mode,
        "stop_mode": stop_mode,
        "timeframe": tf,
        "filter_set": filter_set,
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
        "plus_di": vals.get("plus_di"),
        "minus_di": vals.get("minus_di"),
        # рабочие поля для IntrabarEngine
        "initial_stop_bst": stop,
        "stop_price": stop,
        "stop_type": EXIT_INITIAL_BST_SL if stop_mode == "BST" else EXIT_INITIAL_SL,
        "entry_commission": fill * ctx.commission_buy,
        "be_active": False,
        "be_stop_price": None,
        "ts_active": False,
        "trail_peak_price": None,
        "trail_step_anchor": None,
        "trail_next_step_price": None,
    }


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


def bst_line_now(engine: IntrabarEngine) -> Optional[float]:
    """Линия БСТ на текущем тике — как её видит базовый движок и старый
    матричный тестер: preview на текущем (не обязательно закрытом) баре.
    preview не имеет побочных эффектов (см. vkco_engine.py)."""
    cur = engine.current
    if cur is None or cur.close is None:
        return None
    return engine.bst.preview(cur.high, cur.low, cur.close)["line"]


def bst_direction_now(engine: IntrabarEngine) -> Optional[int]:
    """Направление БСТ на текущем тике (preview, как в старом MatrixEngine)."""
    cur = engine.current
    if cur is None or cur.close is None:
        return None
    return engine.bst.preview(cur.high, cur.low, cur.close)["direction"]


# ---------------------------------------------------------------------------
# Эталонный матричный движок: подкласс IntrabarEngine (медленный).
# Используется для аудита (--engine direct) и в тестах эквивалентности.
# Исправляет ошибки старого MatrixEngine (Qwen_python_20261226_mgbnqam7g.py).
# ---------------------------------------------------------------------------

class MatrixEngineDirect(IntrabarEngine):
    """Матрица входов/стопов как подкласс IntrabarEngine.

    * базовый движок считает индикаторы, сигналы, защитные выходы и конец
      сессии — код vkco_engine.py используется без изменений;
    * собственный вход базового движка подавляется: позицию открывает
      только матрица (двойных входов нет);
    * UNKNOWN_SIGNAL_OPEN отменяет вариант только если выбранный стоп
      действительно требует открытия сигнальной свечи.
    """

    def __init__(self, ctx: EngineContext, entry_mode: str, stop_mode: str,
                 filter_set: str, active_filters: Sequence[str], tf: str,
                 date_str: str, series: Optional[TFIndicatorSeries],
                 vwap_day: Optional[VwapDay]):
        super().__init__(
            warmup_bars=ctx.warmup_bars,
            commission_rate=ctx.commission_sell,
            slippage_rate=ctx.slippage_sell,
            session_end=ctx.session_end,
            be_activation_pct=ctx.be_activation_pct,
            be_stop_level_pct=ctx.be_stop_level_pct,
            trail_activation_pct=ctx.trail_activation_pct,
            trail_step_pct=ctx.trail_step_pct,
            trail_offset_pct=ctx.trail_offset_pct,
            entry_mode="baseline",
        )
        self.ctx = ctx
        # ВАЖНО: атрибут базового движка self.entry_mode обязан оставаться
        # 'baseline' (он управляет триггером IntrabarEngine), поэтому вариант
        # входа матрицы хранится в отдельном атрибуте matrix_entry.
        self.matrix_entry = entry_mode
        self.stop_mode = stop_mode
        self.filter_set = filter_set
        self.active_filters = tuple(active_filters)
        self.tf = tf
        self.date = date_str
        self.series = series
        self.vwap_day = vwap_day
        self.wait: Optional[WaitState] = None
        self.signals = 0
        self.result = DayResult(date_str)
        self._result_ready = False

    # --- служебные -----------------------------------------------------

    def _cancel(self, ts: datetime, reason: str) -> None:
        self.events.append({"time": ts.isoformat(), "event": "MATRIX_CANCEL", "reason": reason})

    def _reject(self, wait: Optional[WaitState], ts: datetime, price: float,
                reasons: List[str], entry_would: Optional[float] = None,
                stop_would: Optional[float] = None) -> None:
        line = bst_line_now(self)
        self.result.rejects.append(build_reject_row(
            self.date, self.matrix_entry, self.stop_mode, self.filter_set,
            wait, ts, price, reasons, self.series, self.vwap_day,
            bst_line=line, entry_would=entry_would, stop_would=stop_would))
        self._cancel(ts, ";".join(reasons))

    # --- основной тик --------------------------------------------------

    def _one_price(self, ts: datetime, price: float) -> None:
        start = len(self.events)
        super()._one_price(ts, price)
        new = self.events[start:]
        # Собственный вход базового движка подавляется сразу после каждого тика.
        self.pending_entry = False
        self.pending_signal_time = None
        local = _msk_naive(ts)

        if self.position is not None:
            self.wait = None
            return

        if self.wait is not None:
            if any(e["event"] == "PERMISSION_RESET" for e in new):
                self.result.rejects.append(build_reject_row(
                    self.date, self.matrix_entry, self.stop_mode, self.filter_set,
                    self.wait, ts, price, [R_PERMISSION_RESET],
                    self.series, self.vwap_day, bst_line_now(self)))
                self._cancel(ts, R_PERMISSION_RESET)
                self.wait = None
            elif bst_direction_now(self) != 1:
                # Как в старом матричном тестере: направление БСТ из preview
                # текущего бара, а не из последнего коммита.
                self.result.rejects.append(build_reject_row(
                    self.date, self.matrix_entry, self.stop_mode, self.filter_set,
                    self.wait, ts, price, [R_BST_DOWN],
                    self.series, self.vwap_day, bst_line_now(self)))
                self._cancel(ts, R_BST_DOWN)
                self.wait = None
            elif local.time() >= self.ctx.session_end:
                self.result.rejects.append(build_reject_row(
                    self.date, self.matrix_entry, self.stop_mode, self.filter_set,
                    self.wait, ts, price, [R_SESSION_END],
                    self.series, self.vwap_day, bst_line_now(self)))
                self._cancel(ts, R_SESSION_END)
                self.wait = None

        armed = next((e for e in new if e["event"] == "ENTRY_ARMED"), None)
        if armed is not None and self.wait is None:
            self.signals += 1
            cur = self.current
            bar_open = cur.open if cur is not None else None
            bar_low = cur.low if cur is not None else None
            if self.stop_mode != "BST" and bar_open is None:
                # Стоп требует открытия сигнальной свечи, а оно неизвестно.
                self._reject(None, ts, price, [R_UNKNOWN_SIGNAL_OPEN])
                return
            self.wait = WaitState(ts, price, bar_open, bar_low)
            self.events.append({"time": ts.isoformat(), "event": "MATRIX_SIGNAL",
                                "open": bar_open, "low": bar_low})
            return

        w = self.wait
        if w is None or ts <= w.ts:
            return
        decision, reason = w.on_entry_tick(self.matrix_entry, ts, price,
                                           self.ctx.e_dist, self.ctx.timeout_sec)
        if decision == "cancel":
            self._reject(w, ts, price, [reason])
            self.wait = None
            return
        if decision == "enter":
            self._try_enter(ts, price)

    # --- вход ----------------------------------------------------------

    def _try_enter(self, ts: datetime, price: float) -> None:
        ctx = self.ctx
        fill = price * (1.0 + ctx.slippage_buy)
        snap = self.series.snapshot_at(_msk_naive(ts)) if self.series is not None else None
        vals, freasons = evaluate_filters(self.active_filters, price, ts, snap,
                                          self.vwap_day, self.cfg_filters)
        line = bst_line_now(self)
        if freasons:
            self._reject(self.wait, ts, price, freasons, entry_would=fill)
            self.wait = None
            return
        stop, stop_reason = stop_for_mode(self.stop_mode, self.wait.bar_open, line, fill)
        if stop is None:
            self._reject(self.wait, ts, price, [stop_reason or R_INVALID_STOP_UNKNOWN],
                         entry_would=fill)
            self.wait = None
            return
        if stop >= fill:
            self._reject(self.wait, ts, price, [R_INVALID_STOP], entry_would=fill,
                         stop_would=stop)
            self.wait = None
            return
        position = build_position(ctx, self.matrix_entry, self.stop_mode, self.filter_set,
                                  self.tf, self.date, self.wait, ts, fill, stop, line, vals)
        self.position = position
        self.trades.append(position.copy())
        self.wait = None
        self.events.append({"time": ts.isoformat(), "event": "ENTRY",
                            "price": fill, "stop": stop})

    # базовому движку нужен доступ к конфигу фильтров
    @property
    def cfg_filters(self) -> Dict:
        return self.ctx.cfg


def run_config_day_direct(ctx: EngineContext, entry_mode: str, stop_mode: str,
                          filter_set: str, active_filters: Sequence[str], tf: str,
                          date_str: str, series: Optional[TFIndicatorSeries],
                          vwap_day: Optional[VwapDay],
                          day_ticks: List[Tick]) -> DayResult:
    """Прогон одной конфигурации одного дня прямым движком (медленный путь)."""
    engine = MatrixEngineDirect(ctx, entry_mode, stop_mode, filter_set,
                                active_filters, tf, date_str, series, vwap_day)
    engine.run(day_ticks)
    result = engine.result
    result.signals = engine.signals
    # Незакрытая позиция в конце данных: базовый движок уже пометил
    # SESSION_END_UNFILLED при наличии тиков после cutoff; иначе позиция
    # остаётся открытой на конец данных.
    if engine.position is not None:
        engine.position["exit_reason"] = EXIT_OPEN_AT_DATA_END
        result.open_at_end = 1
    for trade in engine.trades:
        finalize_trade_row(trade)
    result.trades = list(engine.trades)
    result.events = list(engine.events)
    return result

# ---------------------------------------------------------------------------
# Финансовые метрики (раздел 17 ТЗ)
# ---------------------------------------------------------------------------

def _duration_minutes(trade: Dict) -> Optional[float]:
    try:
        et = datetime.fromisoformat(trade["entry_time"])
        xt = datetime.fromisoformat(trade["exit_time"])
        return (xt - et).total_seconds() / 60.0
    except (KeyError, TypeError, ValueError):
        return None


def compute_metrics(day_results: List["DayResult"]) -> Dict:
    """Считает все метрики раздела 17 ТЗ по закрытым сделкам.

    Незакрытые сделки не смешиваются с реализованным результатом.
    Profit Factor считается по ЧИСТЫМ результатам закрытых сделок;
    при отсутствии убыточных сделок возвращается None (без деления на ноль).
    Просадка — по последовательности закрытых сделок в хронологическом порядке.
    """
    trades = [t for dr in day_results for t in dr.trades]
    rejects = [r for dr in day_results for r in dr.rejects]
    signals = sum(dr.signals for dr in day_results)
    closed = [t for t in trades if t.get("exit_price") is not None]
    unclosed = [t for t in trades if t.get("exit_price") is None]

    nets = [t["net_pnl_per_share"] for t in closed]
    grosses = [t["gross_pnl_per_share"] for t in closed]
    wins = [n for n in nets if n > 0.0]
    losses = [n for n in nets if n < 0.0]
    zero = [n for n in nets if n == 0.0]

    equity = 0.0
    peak = 0.0
    drawdown = 0.0
    for n in nets:  # хронологический порядок: day_results и trades упорядочены
        equity += n
        if equity > peak:
            peak = equity
        if peak - equity > drawdown:
            drawdown = peak - equity

    risks = [t["initial_risk_pct"] for t in trades if t.get("initial_risk_pct") is not None]
    durations = [d for d in (_duration_minutes(t) for t in closed) if d is not None]

    exit_counts = {
        "exits_initial_sl": 0,
        "exits_breakeven": 0,
        "exits_trailing": 0,
        "exits_session_end": 0,
    }
    unclosed_unfilled = 0
    unclosed_open = 0
    for t in closed:
        reason = t.get("exit_reason")
        if reason in (EXIT_INITIAL_BST_SL, EXIT_INITIAL_SL):
            exit_counts["exits_initial_sl"] += 1
        elif reason == EXIT_BREAKEVEN:
            exit_counts["exits_breakeven"] += 1
        elif reason == EXIT_TRAILING:
            exit_counts["exits_trailing"] += 1
        elif reason == EXIT_SESSION_END:
            exit_counts["exits_session_end"] += 1
    for t in unclosed:
        if t.get("exit_reason") == EXIT_SESSION_END_UNFILLED:
            unclosed_unfilled += 1
        else:
            unclosed_open += 1

    rejected_by_reason: Dict[str, int] = {}
    for r in rejects:
        for code in (r.get("reasons") or "").split(";"):
            if code:
                rejected_by_reason[code] = rejected_by_reason.get(code, 0) + 1

    loss_sum = sum(losses)
    profit_factor = (sum(wins) / abs(loss_sum)) if losses else None

    return {
        "signals": signals,
        "entries_opened": len(trades),
        "rejected_signals": len(rejects),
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
        "mean_initial_risk_pct": round(mean(risks), 4) if risks else None,
        "median_initial_risk_pct": round(median(risks), 4) if risks else None,
        "avg_duration_min": round(mean(durations), 3) if durations else None,
        **exit_counts,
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
# Сравнение с исходной стратегией (раздел 18 ТЗ)
# ---------------------------------------------------------------------------

COMPARISON_FIELDS = [
    "timeframe", "filter_set", "entry_mode", "stop_mode",
    "signals", "rejected_signals", "entries_opened", "trades_closed", "trades_unclosed",
    "win_rate", "gross_pnl", "net_pnl", "net_pnl_per_trade_avg",
    "profit_factor", "max_drawdown", "mean_initial_risk_pct", "median_initial_risk_pct",
    "avg_duration_min",
    "exits_initial_sl", "exits_breakeven", "exits_trailing", "exits_session_end",
    "unclosed_total",
    "baseline_trades", "filtered_trades",
    "baseline_net_pnl", "filtered_net_pnl", "pnl_difference",
    "baseline_profit_factor", "filtered_profit_factor",
    "baseline_drawdown", "filtered_drawdown",
    "trades_removed", "baseline_wins_removed", "baseline_losses_removed",
    "baseline_trades_matched",
]


def build_comparison_row(tf: str, filter_set: str, entry: str, stop: str,
                         metrics: Dict, base_metrics: Optional[Dict],
                         base_closed: List[Dict], filtered_closed: List[Dict]) -> Dict:
    """Одна строка comparison.csv: конфигурация + её сравнение с базовой
    (той же парой вход/стоп без фильтров).

    Совпадение сделок с базой — по точному совпадению (дата, signal_time):
    изменение последовательности входов может менять последующие сделки,
    поэтому сделки с близким, но не идентичным сигналом не считаются
    одинаковыми (требование раздела 18 ТЗ)."""

    def pf(x):
        return None if x is None else round(x, 6)

    row = {
        "timeframe": tf,
        "filter_set": filter_set,
        "entry_mode": entry,
        "stop_mode": stop,
        "signals": metrics["signals"],
        "rejected_signals": metrics["rejected_signals"],
        "entries_opened": metrics["entries_opened"],
        "trades_closed": metrics["trades_closed"],
        "trades_unclosed": metrics["trades_unclosed"],
        "win_rate": pf(metrics["win_rate"]),
        "gross_pnl": metrics["gross_pnl_per_share_total"],
        "net_pnl": metrics["net_pnl_per_share_total"],
        "net_pnl_per_trade_avg": pf(metrics["net_pnl_per_trade_avg"]),
        "profit_factor": pf(metrics["profit_factor"]),
        "max_drawdown": metrics["max_drawdown_per_share"],
        "mean_initial_risk_pct": pf(metrics["mean_initial_risk_pct"]),
        "median_initial_risk_pct": pf(metrics["median_initial_risk_pct"]),
        "avg_duration_min": pf(metrics["avg_duration_min"]),
        "exits_initial_sl": metrics["exits_initial_sl"],
        "exits_breakeven": metrics["exits_breakeven"],
        "exits_trailing": metrics["exits_trailing"],
        "exits_session_end": metrics["exits_session_end"],
        "unclosed_total": metrics["trades_unclosed"],
    }
    if base_metrics is None or filter_set == FILTER_SET_NONE:
        row.update({
            "baseline_trades": metrics["trades_closed"],
            "filtered_trades": metrics["trades_closed"],
            "baseline_net_pnl": metrics["net_pnl_per_share_total"],
            "filtered_net_pnl": metrics["net_pnl_per_share_total"],
            "pnl_difference": 0.0,
            "baseline_profit_factor": pf(metrics["profit_factor"]),
            "filtered_profit_factor": pf(metrics["profit_factor"]),
            "baseline_drawdown": metrics["max_drawdown_per_share"],
            "filtered_drawdown": metrics["max_drawdown_per_share"],
            "trades_removed": 0,
            "baseline_wins_removed": 0,
            "baseline_losses_removed": 0,
            "baseline_trades_matched": metrics["trades_closed"] if filter_set == FILTER_SET_NONE else None,
        })
        return row

    base_map = {(t.get("date"), t.get("signal_time")): t for t in base_closed}
    filtered_map = {(t.get("date"), t.get("signal_time")): t for t in filtered_closed}
    removed = [t for key, t in base_map.items() if key not in filtered_map]
    wins_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) > 0.0)
    losses_removed = sum(1 for t in removed if (t.get("net_pnl_per_share") or 0.0) < 0.0)
    row.update({
        "baseline_trades": base_metrics["trades_closed"],
        "filtered_trades": metrics["trades_closed"],
        "baseline_net_pnl": base_metrics["net_pnl_per_share_total"],
        "filtered_net_pnl": metrics["net_pnl_per_share_total"],
        "pnl_difference": round(metrics["net_pnl_per_share_total"] - base_metrics["net_pnl_per_share_total"], 6),
        "baseline_profit_factor": pf(base_metrics["profit_factor"]),
        "filtered_profit_factor": pf(metrics["profit_factor"]),
        "baseline_drawdown": base_metrics["max_drawdown_per_share"],
        "filtered_drawdown": metrics["max_drawdown_per_share"],
        "trades_removed": base_metrics["trades_closed"] - metrics["trades_closed"],
        "baseline_wins_removed": wins_removed,
        "baseline_losses_removed": losses_removed,
        "baseline_trades_matched": base_metrics["trades_closed"] - len(removed),
    })
    return row


# ---------------------------------------------------------------------------
# Сводка summary.txt
# ---------------------------------------------------------------------------

def build_summary_text(meta: Dict, warnings: List[str], agg_rows: List[Dict],
                       baseline_rows: List[Dict]) -> str:
    lines = []
    lines.append("VKCO Strategy Tester V2 — итоговая сводка")
    lines.append("=" * 72)
    lines.append("Сгенерировано (Москва): %s" % meta["generated_msk"])
    lines.append("Дни: %s" % ", ".join(meta["dates"]))
    lines.append("Таймфреймы: %s" % ", ".join(meta["timeframes"]))
    lines.append("Наборов фильтров: %d (%s)" % (len(meta["filter_sets"]), ", ".join(meta["filter_sets"])))
    lines.append("Конфигураций: %d" % meta["config_count"])
    lines.append("Комиссия: покупка %.4f%%, продажа %.4f%%; проскальзывание: покупка %.4f%%, продажа %.4f%%" % (
        meta["commission_buy"] * 100, meta["commission_sell"] * 100,
        meta["slippage_buy"] * 100, meta["slippage_sell"] * 100))
    lines.append("Режим движка: %s" % meta["engine_mode"])
    lines.append("")
    if warnings:
        lines.append("ПРЕДУПРЕЖДЕНИЯ О ПРОГРЕВЕ ИНДИКАТОРОВ")
        lines.append("-" * 72)
        for w in warnings:
            lines.append("  " + w)
        lines.append("")
    lines.append("СВОДКА ПО НАБОРАМ ФИЛЬТРОВ (суммарно по всем комбинациям вход/стоп)")
    lines.append("-" * 72)
    header = "%-5s %-22s %8s %9s %7s %7s %9s %12s %8s %8s %9s" % (
        "TF", "набор", "сигналов", "отклонено", "входов", "закрыто", "незакрыто",
        "net PnL/акц", "winrate", "PF", "просадка")
    lines.append(header)
    for r in agg_rows:
        lines.append("%-5s %-22s %8d %9d %7d %7d %9d %12.4f %8s %8s %9.4f" % (
            r["tf"], r["filter_set"], r["signals"], r["rejected"], r["entries"],
            r["closed"], r["unclosed"], r["net"], r["winrate"], r["pf"], r["dd"]))
    lines.append("")
    lines.append("БАЗОВАЯ СТРАТЕГИЯ (без фильтров) ПО КАЖДОЙ КОМБИНАЦИИ ВХОД/СТОП")
    lines.append("-" * 72)
    header2 = "%-5s %-9s %8s %9s %7s %7s %12s %8s %8s %9s" % (
        "TF", "вход_стоп", "сигналов", "отклонено", "входов", "закрыто",
        "net PnL/акц", "winrate", "PF", "просадка")
    lines.append(header2)
    for r in baseline_rows:
        lines.append("%-5s %-9s %8d %9d %7d %7d %12.4f %8s %8s %9.4f" % (
            r["tf"], r["label"], r["signals"], r["rejected"], r["entries"],
            r["closed"], r["net"], r["winrate"], r["pf"], r["dd"]))
    lines.append("")
    lines.append("Пояснения:")
    lines.append("  * net PnL — в рублях на одну акцию, после комиссий и проскальзывания;")
    lines.append("  * PF (profit factor) — по чистым результатам закрытых сделок; пусто,")
    lines.append("    если убыточных сделок нет (деление на ноль исключено);")
    lines.append("  * просадка — по последовательности закрытых сделок без незакрытых;")
    lines.append("  * незакрытые сделки не включены в реализованный PnL.")
    lines.append("")
    lines.append("Подробные журналы: trades.csv и rejected_signals.csv в папке каждой конфигурации.")
    return "\n".join(lines)

# ---------------------------------------------------------------------------
# Подготовка данных: свечи нескольких таймфреймов из одного чтения файлов
# ---------------------------------------------------------------------------

class CandleCoordinator:
    """Читает каждый тиковый файл ОДИН раз и строит свечи сразу для всех
    запрошенных таймфреймов (раздел 21 ТЗ: не читать одни и те же CSV повторно)."""

    def __init__(self, data_dir: Path, tf_mins: Sequence[int]):
        self.data_dir = data_dir
        self.histories: Dict[int, CandleHistory] = {tf: CandleHistory(data_dir, tf) for tf in tf_mins}
        self._done: Dict[str, bool] = {}

    def ensure_date(self, date_str: str) -> bool:
        """Строит свечи даты для всех таймфреймов. Возвращает True, если файл был."""
        if date_str in self._done:
            return self._done[date_str]
        path = find_tick_file(self.data_dir, date_str)
        if path is None:
            for hist in self.histories.values():
                hist._candles_by_date[date_str] = []
            self._done[date_str] = False
            return False
        rows = list(iter_exchange_rows(path))
        rows.sort(key=lambda x: x[0])  # стабильная сортировка, одинаковые ts сохраняются
        for tf_min, hist in self.histories.items():
            hist._candles_by_date[date_str] = build_candles(rows, tf_min)
        del rows
        self._done[date_str] = True
        return True

    def history(self, tf_min: int) -> CandleHistory:
        return self.histories[tf_min]


def build_series(coordinator: CandleCoordinator, cfg: Dict, tf_min: int,
                 test_date: str, warmup_dates: Sequence[str]) -> TFIndicatorSeries:
    """Ряд индикаторов для (таймфрейм, тестовая дата): свечи всех дней до
    тестовой даты включительно. Индикаторы EMA/RSI/ADX НЕ сбрасываются
    между днями (VWAP сбрасывается отдельно, по сессиям)."""
    series = TFIndicatorSeries(tf_min, cfg)
    for d in warmup_dates:
        coordinator.ensure_date(d)
        series.feed_candles(coordinator.history(tf_min)._candles_by_date.get(d, []))
    series.candles_before_test_day = series.candles_used
    coordinator.ensure_date(test_date)
    series.feed_candles(coordinator.history(tf_min)._candles_by_date.get(test_date, []))
    return series


def warmup_report(series: TFIndicatorSeries, cfg: Dict, tf: str, date_str: str,
                  warmup_dates: Sequence[str]) -> Dict:
    """Отчёт о готовности индикаторов (раздел 9 ТЗ): сколько закрытых свечей
    доступно, сколько требуется, чего не хватает."""
    ema_cfg = cfg["filters"]["ema"]
    rsi_period = int(cfg["filters"]["rsi"]["period"])
    adx_period = int(cfg["filters"]["adx"]["period"])
    n_total = series.candles_used
    n_warm = series.candles_before_test_day
    need = {
        "ema_fast": int(ema_cfg["fast"]),
        "ema_slow_warmup_min": int(ema_cfg["warmup_min"]),
        "rsi": rsi_period + 1,
        "adx": 2 * adx_period + 1,
    }
    sufficient = {
        "ema_fast": n_total >= need["ema_fast"],
        "ema_warmup_min": n_total >= need["ema_slow_warmup_min"],
        "rsi": n_total >= need["rsi"],
        "adx": n_total >= need["adx"],
    }
    notes = []
    if not sufficient["ema_warmup_min"]:
        notes.append(
            "EMA%d: доступно %d закрытых свечей (до тестового дня %d), требуется >= %d — "
            "входы будут отклоняться с EMA_NOT_READY" % (
                int(ema_cfg["slow"]), n_total, n_warm, need["ema_slow_warmup_min"]))
    if not sufficient["adx"]:
        notes.append(
            "ADX: доступно %d закрытых свечей, требуется >= %d — входы будут отклоняться с ADX_NOT_READY"
            % (n_total, need["adx"]))
    if not sufficient["rsi"]:
        notes.append(
            "RSI: доступно %d закрытых свечей, требуется >= %d — входы будут отклоняться с RSI_NOT_READY"
            % (n_total, need["rsi"]))
    return {
        "timeframe": tf,
        "date": date_str,
        "warmup_dates_used": list(warmup_dates),
        "candles_total_used": n_total,
        "candles_before_test_day": n_warm,
        "candles_skipped_unknown_close": series.candles_skipped_unknown_close,
        "required_candles": need,
        "sufficient": sufficient,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Разрешение наборов фильтров
# ---------------------------------------------------------------------------

CANONICAL_FILTER_ORDER = filter_preset("full")


def resolve_filter_sets(specs: Optional[Sequence[str]], cfg: Dict) -> List[str]:
    """CLI/конфиг -> канонически упорядоченный список наборов без дублей."""
    if not specs:
        specs = cfg.get("filter_sets") or [FILTER_SET_NONE]
    resolved: List[str] = []
    for spec in specs:
        if spec.lower() in ("baseline", "singles", "pairs", "triples", "full", "all"):
            resolved.extend(filter_preset(spec.lower()))
        else:
            resolved.append(parse_filter_set(spec))
    seen = set()
    unique = []
    for fs in resolved:
        if fs not in seen:
            seen.add(fs)
            unique.append(fs)
    unique.sort(key=CANONICAL_FILTER_ORDER.index)
    return unique


# ---------------------------------------------------------------------------
# Основной прогон матрицы
# ---------------------------------------------------------------------------

def run_matrix(args, cfg: Dict, root: Path) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else root / cfg["data_dir"]
    ticks_dir = data_dir / "ticks_tbank"
    if not ticks_dir.is_dir():
        print("ОШИБКА: каталог тиков не найден: %s" % ticks_dir)
        return 2

    dates = sorted(set(cfg["dates"]))
    missing = [d for d in dates if find_tick_file(data_dir, d) is None]
    if missing:
        print("ОШИБКА: нет тиковых файлов для дат: %s" % ", ".join(missing))
        print("Доступные даты (--list-dates): %s" % ", ".join(available_tick_dates(data_dir)))
        return 2

    timeframes = list(cfg["timeframes"])
    filter_sets = resolve_filter_sets(getattr(args, "filter_sets", None), cfg)
    for fs in filter_sets:
        enabled_filters_for_set(fs, cfg)  # валидация enabled-флагов
    entry_modes = list(cfg["entry_modes"])
    stop_modes = list(cfg["stop_modes"])
    configs = [(tf, fs, e, s) for tf in timeframes for fs in filter_sets
               for e in entry_modes for s in stop_modes]

    ctx = EngineContext(cfg, verbose_events=bool(args.verbose_events))
    out_dir = Path(args.output) if args.output else root / cfg["output"]

    print("Загрузка тиков: %s" % ", ".join(dates))
    ticks_by_date: Dict[str, List[Tick]] = {}
    for d in dates:
        path = find_tick_file(data_dir, d)
        ticks = load_ticks([path])
        if not ticks:
            print("ОШИБКА: в файле %s нет биржевых сделок (TRADE_SOURCE=EXCHANGE)" % path)
            return 2
        ticks_by_date[d] = ticks
        print("  %s: %d биржевых сделок" % (d, len(ticks)))

    engine_mode = cfg["engine_mode"] if getattr(args, "engine", None) is None else args.engine

    streams: Dict[str, List[Tuple]] = {}
    if engine_mode == "fast":
        print("Запись потока базового движка (по одному прогону на день)...")
        for d in dates:
            recorder = record_day_stream(ticks_by_date[d], cfg)
            streams[d] = recorder.stream
            print("  %s: %d уникальных тиков, %d баров, неоднозначных батчей %d" % (
                d, len(recorder.stream), recorder.bar_count, recorder.ambiguous_batches))

    print("Построение свечей и индикаторов фильтров...")
    coordinator = CandleCoordinator(data_dir, [TIMEFRAMES[tf] for tf in timeframes])
    all_dates = available_tick_dates(data_dir)
    series_cache: Dict[Tuple[str, str], TFIndicatorSeries] = {}
    warmup_cache: Dict[Tuple[str, str], Dict] = {}
    for tf in timeframes:
        for d in dates:
            warmups = [x for x in all_dates if x <= d]
            series = build_series(coordinator, cfg, TIMEFRAMES[tf], d, warmups)
            series_cache[(tf, d)] = series
            warmup_cache[(tf, d)] = warmup_report(series, cfg, tf, d, warmups)
            w = warmup_cache[(tf, d)]
            print("  %s %s: свечей использовано %d (пропущено с неизвестным close: %d)" % (
                tf, d, w["candles_total_used"], w["candles_skipped_unknown_close"]))
            for note in w["notes"]:
                print("    ВНИМАНИЕ: " + note)

    vwap_days: Dict[str, VwapDay] = {
        d: VwapDay([(t.ts, t.price, t.quantity) for t in ticks_by_date[d]]) for d in dates
    }

    warnings: List[str] = []
    for (tf, d), w in sorted(warmup_cache.items()):
        warnings.extend("[%s / %s] %s" % (tf, d, note) for note in w["notes"])

    all_results: Dict[Tuple[str, str, str, str], List[DayResult]] = {}
    total = len(configs)
    print("Прогон %d конфигураций..." % total)
    done = 0
    for tf, fs, entry, stop in configs:
        active = enabled_filters_for_set(fs, cfg)
        day_results: List[DayResult] = []
        for d in dates:
            if engine_mode == "fast":
                res = MatrixReplay(ctx, entry, stop, fs, active, tf, d,
                                   series_cache[(tf, d)], vwap_days[d]).run(streams[d])
            else:
                res = run_config_day_direct(ctx, entry, stop, fs, active, tf, d,
                                            series_cache[(tf, d)], vwap_days[d],
                                            ticks_by_date[d])
            day_results.append(res)
        all_results[(tf, fs, entry, stop)] = day_results
        done += 1
        if done % 40 == 0 or done == total:
            print("  выполнено %d/%d" % (done, total))

    # Запись отчётов по конфигурациям.
    print("Запись отчётов...")
    for (tf, fs, entry, stop), day_results in all_results.items():
        folder = out_dir / tf / fs / ("%s_%s" % (entry, stop))
        metrics = compute_metrics(day_results)
        daily = []
        for dr in day_results:
            m = compute_metrics([dr])
            daily.append({"date": dr.date, **round_metrics(m)})
        trades_all = [t for dr in day_results for t in dr.trades]
        rejects_all = [r for dr in day_results for r in dr.rejects]
        warmup = [warmup_cache[(tf, d)] for d in dates]
        payload = {
            "config": {
                "timeframe": tf, "filter_set": fs, "entry_mode": entry, "stop_mode": stop,
                "dates": dates,
                "filters_enabled": list(enabled_filters_for_set(fs, cfg)),
                "ema_mode": cfg["filters"]["ema"]["mode"],
                "entry_e_max_dist_pct": cfg["entry_e_max_dist_pct"],
                "pullback_timeout_sec": cfg["pullback_timeout_sec"],
                "engine_mode": engine_mode,
                "warmup_bars": cfg["warmup_bars"],
                "session_end": cfg["session_end"],
            },
            "totals": round_metrics(metrics),
            "daily": [{"date": x["date"],
                       **{k: v for k, v in x.items() if k != "date"}} for x in daily],
            "warmup": warmup,
        }
        write_json(folder / "summary.json", payload)
        write_csv_bom(folder / "trades.csv", TRADE_FIELDS, trades_all)
        write_csv_bom(folder / "rejected_signals.csv", REJECT_FIELDS, rejects_all)
        if ctx.verbose_events:
            events_all = [{"date": dr.date, **ev} for dr in day_results for ev in dr.events]
            write_json(folder / "events.json", events_all)

    # Сравнение с базой и сводные файлы.
    comparison_rows = []
    for tf, fs, entry, stop in configs:
        day_results = all_results[(tf, fs, entry, stop)]
        metrics = compute_metrics(day_results)
        closed = [t for dr in day_results for t in dr.trades if t.get("exit_price") is not None]
        base_key = (tf, FILTER_SET_NONE, entry, stop)
        if fs == FILTER_SET_NONE:
            base_metrics, base_closed = None, closed
        else:
            base_days = all_results.get(base_key)
            if base_days is None:
                base_metrics, base_closed = None, []
            else:
                base_metrics = compute_metrics(base_days)
                base_closed = [t for dr in base_days for t in dr.trades if t.get("exit_price") is not None]
        comparison_rows.append(build_comparison_row(tf, fs, entry, stop, metrics,
                                                    base_metrics, base_closed, closed))
    write_csv_bom(out_dir / "comparison.csv", COMPARISON_FIELDS, comparison_rows)
    write_json(out_dir / "comparison.json", comparison_rows)

    # Агрегаты для сводки и консоли.
    agg_rows = []
    for tf in timeframes:
        for fs in filter_sets:
            day_results = []
            for entry in entry_modes:
                for stop in stop_modes:
                    day_results.extend(all_results[(tf, fs, entry, stop)])
            m = compute_metrics(day_results)
            agg_rows.append({
                "tf": tf, "filter_set": fs, "signals": m["signals"],
                "rejected": m["rejected_signals"], "entries": m["entries_opened"],
                "closed": m["trades_closed"], "unclosed": m["trades_unclosed"],
                "net": m["net_pnl_per_share_total"],
                "winrate": ("%.1f%%" % (m["win_rate"] * 100)) if m["win_rate"] is not None else "-",
                "pf": ("%.2f" % m["profit_factor"]) if m["profit_factor"] is not None else "-",
                "dd": m["max_drawdown_per_share"],
            })
    baseline_rows = []
    for tf in timeframes:
        for entry in entry_modes:
            for stop in stop_modes:
                m = compute_metrics(all_results[(tf, FILTER_SET_NONE, entry, stop)])
                baseline_rows.append({
                    "tf": tf, "label": "%s_%s" % (entry, stop), "signals": m["signals"],
                    "rejected": m["rejected_signals"], "entries": m["entries_opened"],
                    "closed": m["trades_closed"], "net": m["net_pnl_per_share_total"],
                    "winrate": ("%.1f%%" % (m["win_rate"] * 100)) if m["win_rate"] is not None else "-",
                    "pf": ("%.2f" % m["profit_factor"]) if m["profit_factor"] is not None else "-",
                    "dd": m["max_drawdown_per_share"],
                })

    meta = {
        "generated_msk": datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
        "dates": dates,
        "timeframes": timeframes,
        "filter_sets": filter_sets,
        "config_count": len(configs),
        "commission_buy": cfg["commission_buy"],
        "commission_sell": cfg["commission_sell"],
        "slippage_buy": cfg["slippage_buy"],
        "slippage_sell": cfg["slippage_sell"],
        "engine_mode": engine_mode,
    }
    summary_text = build_summary_text(meta, warnings, agg_rows, baseline_rows)
    (out_dir / "summary.txt").write_text(summary_text, encoding="utf-8")

    print("")
    print(summary_text)
    print("")
    print("Отчёты: %s" % out_dir.resolve())
    return 0


# ---------------------------------------------------------------------------
# Диагностика конкретного момента (раздел 19 ТЗ)
# ---------------------------------------------------------------------------

def run_diagnostics(args, cfg: Dict, root: Path) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else root / cfg["data_dir"]
    dates_avail = available_tick_dates(data_dir)
    if not args.date:
        print("Доступные даты тиковых данных:")
        for d in dates_avail:
            path = find_tick_file(data_dir, d)
            marker = " (partial)" if path and ".partial." in path.name else ""
            print("  %s%s" % (d, marker))
        print("Укажите дату явно: --date YYYY-MM-DD (дата не угадывается).")
        return 2
    if args.date not in dates_avail:
        print("ОШИБКА: нет тиковых данных за %s." % args.date)
        print("Доступные даты: %s" % ", ".join(dates_avail))
        return 2
    if not args.time:
        print("Укажите время диагностики: --time HH:MM[:SS] (московское время).")
        return 2
    try:
        parts = [int(x) for x in args.time.split(":")]
        t_diag = dtime(*parts) if len(parts) in (2, 3) else None
    except (ValueError, TypeError):
        t_diag = None
    if t_diag is None:
        print("ОШИБКА: некорректное время %r, ожидается HH:MM или HH:MM:SS" % args.time)
        return 2

    tfs = [args.timeframe] if args.timeframe else list(cfg["timeframes"])
    for tf in tfs:
        if tf not in TIMEFRAMES:
            print("ОШИБКА: таймфрейм должен быть 5m или 15m, получено %r" % tf)
            return 2

    date_str = args.date
    path = find_tick_file(data_dir, date_str)
    ticks_all = load_ticks([path])
    if not ticks_all:
        print("ОШИБКА: в файле %s нет биржевых сделок" % path)
        return 2

    diag_dt = datetime.combine(datetime.strptime(date_str, "%Y-%m-%d").date(), t_diag, tzinfo=MSK)
    ticks = [t for t in ticks_all if t.ts <= diag_dt]
    if not ticks:
        print("ОШИБКА: до %s МСК нет биржевых сделок за %s" % (t_diag.isoformat(), date_str))
        return 2

    # Последняя цена: последний однозначный батч тиков (порядок внутри
    # неоднозначных батчей не выдумывается).
    price = None
    prev_ts = None
    batch_prices: List[float] = []
    ambiguous_batches = 0
    last_batch_ambiguous = False
    for t in ticks + [None]:
        if t is None or t.ts != prev_ts:
            if prev_ts is not None:
                if len(set(batch_prices)) > 1:
                    ambiguous_batches += 1
                    last_batch_ambiguous = True
                else:
                    price = batch_prices[0]
                    last_batch_ambiguous = False
            if t is None:
                break
            prev_ts = t.ts
            batch_prices = [t.price]
        else:
            batch_prices.append(t.price)
    ts_last = prev_ts
    local_last = _msk_naive(ts_last)

    # Базовые индикаторы (БСТ/МСТ/MACD) на тиках строго до момента диагностики.
    # RecorderEngine даёт preview-состояние последнего тика (то, что движок
    # видел непосредственно в этот момент) и committed-состояние после конца.
    recorder = record_day_stream(ticks, cfg)
    eng = recorder
    lp = recorder.last_preview

    coordinator = CandleCoordinator(data_dir, [TIMEFRAMES[tf] for tf in tfs])
    all_dates = available_tick_dates(data_dir)
    warmups = [d for d in all_dates if d <= date_str]

    bst_dir = lp.get("bst_dir")
    mst_dir = lp.get("mst_dir")
    macd_line = lp.get("macd_line")
    macd_signal = lp.get("macd_signal")
    bars_committed = lp.get("bar_count", eng.bar_count)
    warmed = bool(lp.get("warmed"))

    out = {
        "date": date_str,
        "time_msk": t_diag.isoformat(),
        "price": price,
        "price_time_msk": local_last.isoformat(),
        "last_batch_ambiguous": last_batch_ambiguous,
        "ambiguous_batches_seen": ambiguous_batches,
        "engine": {
            "bars_committed": bars_committed,
            "warmup_bars": int(cfg["warmup_bars"]),
            "warmed": warmed,
            "bst_direction": bst_dir,
            "mst_direction": mst_dir,
            "bst_line": lp.get("bst_line"),
            "mst_line": lp.get("mst_line"),
            "macd_line": macd_line,
            "macd_signal": macd_signal,
        },
        "timeframes": {},
    }
    macd_hist = None if (macd_line is None or macd_signal is None) else macd_line - macd_signal
    out["engine"]["macd_hist"] = macd_hist

    def dir_name(d):
        return {1: "вверх", -1: "вниз", None: "не готов"}.get(d)

    def r6(x):
        return "" if x is None else ("%.4f" % x)

    print("")
    print("Диагностика VKCO — %s %s МСК" % (date_str, t_diag.isoformat()))
    print("Цена последнего однозначного тика: %s (время тика %s МСК)%s" % (
        r6(price), local_last.strftime("%H:%M:%S"),
        " [последний батч тиков неоднозначный]" if last_batch_ambiguous else ""))
    print("БСТ: %s, линия %s | МСТ: %s, линия %s" % (
        dir_name(bst_dir), r6(lp.get("bst_line")),
        dir_name(mst_dir), r6(lp.get("mst_line"))))
    if macd_line is None or macd_signal is None:
        print("MACD: не готов (прогрев MACD не завершён)")
    else:
        cross = "выше сигнала" if macd_line > macd_signal else ("ниже сигнала" if macd_line < macd_signal else "равен сигналу")
        print("MACD: line=%s signal=%s hist=%s (%s)" % (
            r6(macd_line), r6(macd_signal), r6(macd_hist), cross))
    print("Прогрев базового движка: %d из %d баров — %s" % (
        bars_committed, int(cfg["warmup_bars"]),
        "готов" if warmed else "НЕ готов"))

    ema_cfg = cfg["filters"]["ema"]
    rsi_cfg = cfg["filters"]["rsi"]
    adx_cfg = cfg["filters"]["adx"]
    vwap_day = VwapDay([(t.ts, t.price, t.quantity) for t in ticks])

    for tf in tfs:
        series = build_series(coordinator, cfg, TIMEFRAMES[tf], date_str, warmups)
        snap = series.snapshot_at(local_last)
        n = snap["n"] if snap else 0
        ema_ready = bool(snap and n >= int(ema_cfg["warmup_min"]) and snap["ema_slow"] is not None)
        rsi_ready = bool(snap and snap["rsi"] is not None)
        adx_ready = bool(snap and snap["adx"] is not None)
        vwap_v = vwap_day.at(ts_last)
        print("")
        print("Таймфрейм %s:" % tf)
        print("  закрытых свечей использовано: %d (пропущено с неизвестным close: %d)" % (
            n, series.candles_skipped_unknown_close))
        print("  последняя закрытая свеча: %s" % (
            snap["end"].strftime("%H:%M") if snap else "нет данных"))
        print("  EMA%d: %s | EMA%d: %s | готовность EMA: %s (нужно >= %d закрытых свечей)" % (
            int(ema_cfg["fast"]), r6(snap["ema_fast"]) if snap else "",
            int(ema_cfg["slow"]), r6(snap["ema_slow"]) if snap else "",
            "готов" if ema_ready else "НЕ готов",
            int(ema_cfg["warmup_min"])))
        print("  RSI%d: %s | готовность: %s" % (
            int(rsi_cfg["period"]), r6(snap["rsi"]) if snap else "",
            "готов" if rsi_ready else "НЕ готов (нужно >= %d свечей)" % (int(rsi_cfg["period"]) + 1)))
        print("  ADX%d: %s | +DI: %s | -DI: %s | зона: %s | готовность: %s" % (
            int(adx_cfg["period"]), r6(snap["adx"]) if snap else "",
            r6(snap["pdi"]) if snap else "", r6(snap["ndi"]) if snap else "",
            adx_zone(snap["adx"]) if snap else "",
            "готов" if adx_ready else "НЕ готов (нужно >= %d свечей)" % (2 * int(adx_cfg["period"]) + 1)))
        print("  VWAP (накопительный с начала сессии): %s | готовность: %s" % (
            r6(vwap_v), "готов" if vwap_v is not None else "НЕ готов (нет объёма)"))
        verdicts = {}
        for name in FILTER_NAMES:
            vals, freasons = evaluate_filters((name,), price, ts_last, snap, vwap_day, cfg)
            verdicts[name] = {"values": {k: v for k, v in vals.items()}, "reasons": freasons,
                              "allowed": not freasons}
            if freasons:
                print("  Фильтр %s: ЗАПРЕТ (%s)" % (name, ", ".join(freasons)))
            else:
                print("  Фильтр %s: РАЗРЕШЕНИЕ" % name)
        print("  Время в отчёте — московское (UTC+3); используются только свечи,")
        print("  закрывшиеся не позднее указанного времени, и сделки до него.")
        out["timeframes"][tf] = {
            "candles_used": n,
            "candles_skipped_unknown_close": series.candles_skipped_unknown_close,
            "last_closed_candle_msk": snap["end"].strftime("%H:%M") if snap else None,
            "ema50": snap["ema_fast"] if snap else None,
            "ema200": snap["ema_slow"] if snap else None,
            "rsi14": snap["rsi"] if snap else None,
            "adx14": snap["adx"] if snap else None,
            "plus_di": snap["pdi"] if snap else None,
            "minus_di": snap["ndi"] if snap else None,
            "vwap": vwap_v,
            "ema_ready": ema_ready,
            "rsi_ready": rsi_ready,
            "adx_ready": adx_ready,
            "vwap_ready": vwap_v is not None,
            "filter_verdicts": verdicts,
        }

    out_dir = Path(args.output) if args.output else root / cfg["output"]
    diag_dir = out_dir / "diagnostics"
    fname = "diag_%s_%s%s.json" % (date_str, t_diag.strftime("%H%M"),
                                   ("_" + args.timeframe) if args.timeframe else "")
    write_json(diag_dir / fname, out)
    print("")
    print("Сохранено: %s" % (diag_dir / fname).resolve())
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vkco_strategy_tester_v2.py",
        description="VKCO Strategy Tester V2 — исторический тестер матрицы входов/стопов "
                    "с фильтрами EMA/RSI/VWAP/ADX. Только исторические данные и виртуальные сделки.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Примеры:\n"
               "  py -3.11 vkco_strategy_tester_v2.py --filter-sets baseline\n"
               "  py -3.11 vkco_strategy_tester_v2.py --filter-sets singles --timeframes 5m\n"
               "  py -3.11 vkco_strategy_tester_v2.py --filter-sets full\n"
               "  py -3.11 vkco_strategy_tester_v2.py --diagnose --date 2026-12-09 --time 12:50\n"
               "  py -3.11 vkco_strategy_tester_v2.py --list-dates\n")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH,
                        help="путь к JSON-конфигурации (по умолчанию vkco_tester_config.json)")
    parser.add_argument("--dates", nargs="+", metavar="YYYY-MM-DD",
                        help="торговые дни (переопределяет конфиг)")
    parser.add_argument("--timeframes", nargs="+", choices=sorted(TIMEFRAMES),
                        help="5m и/или 15m (переопределяет конфиг)")
    parser.add_argument("--filter-sets", nargs="+", metavar="SET",
                        help="наборы фильтров: NONE, EMA, RSI, VWAP, ADX, EMA+RSI, ... "
                             "или пресет baseline/singles/pairs/triples/full/all")
    parser.add_argument("--entries", "--entry", dest="entry_modes", nargs="+",
                        choices=list(ENTRY_MODES), help="варианты входа (по умолчанию все пять)")
    parser.add_argument("--stops", "--stop", dest="stop_modes", nargs="+",
                        choices=list(STOP_MODES), help="варианты стопа (по умолчанию все четыре)")
    parser.add_argument("--output", help="каталог отчётов (по умолчанию reports/vkco_tester_v2)")
    parser.add_argument("--engine", choices=["fast", "direct"],
                        help="fast — replay по записанному потоку (быстро); "
                             "direct — подкласс IntrabarEngine (медленно, для аудита)")
    parser.add_argument("--verbose-events", action="store_true",
                        help="писать events.json по каждой конфигурации")
    parser.add_argument("--data-dir", help="каталог данных (по умолчанию data)")
    parser.add_argument("--list-dates", action="store_true",
                        help="показать доступные даты тиковых данных и выйти")
    parser.add_argument("--diagnose", action="store_true",
                        help="диагностика индикаторов в конкретный момент (раздел 19 ТЗ)")
    parser.add_argument("--date", help="дата диагностики YYYY-MM-DD")
    parser.add_argument("--time", help="время диагностики HH:MM[:SS], московское")
    parser.add_argument("--timeframe", choices=sorted(TIMEFRAMES),
                        help="таймфрейм диагностики (если не указан — оба)")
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
    if args.timeframes:
        cfg["timeframes"] = args.timeframes
    if getattr(args, "entry_modes", None):
        cfg["entry_modes"] = args.entry_modes
    if getattr(args, "stop_modes", None):
        cfg["stop_modes"] = args.stop_modes
    if args.output:
        cfg["output"] = args.output
    if args.engine:
        cfg["engine_mode"] = args.engine
    try:
        _validate_config(cfg)
    except ConfigError as exc:
        print("ОШИБКА КОНФИГУРАЦИИ: %s" % exc)
        return 2

    try:
        if args.list_dates:
            data_dir = Path(args.data_dir) if args.data_dir else root / cfg["data_dir"]
            for d in available_tick_dates(data_dir):
                print(d)
            return 0
        if args.diagnose:
            return run_diagnostics(args, cfg, root)
        return run_matrix(args, cfg, root)
    except ConfigError as exc:
        print("ОШИБКА КОНФИГУРАЦИИ: %s" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())

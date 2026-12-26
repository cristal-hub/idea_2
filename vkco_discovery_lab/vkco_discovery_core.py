# -*- coding: utf-8 -*-
"""VKCO Strategy Discovery Lab — исследовательское ядро.

Отдельное исследование внутридневных стратегий VKCO. Существующий тестер
vkco_strategy_tester_v3.py и движок vkco_engine.py НЕ изменяются и не
заменяются: из них только импортируются проверенные функции
(build_candles, iter_exchange_rows, SuperTrend, MACD и т.п.).

Только исторические данные и виртуальные сделки. Никаких реальных заявок,
подключений к брокеру и торговли реальными деньгами.

Модель исполнения (документируемые отличия от V3):
  * сигналы бывают двух видов:
      - «закрытая свеча»: условие проверяется на полностью закрытой минутной
        свече; исполнение — первый тик-батч следующей минуты;
      - «тик-пробой»: уровень известен до начала минуты; вход срабатывает
        на первом ОДНОЗНАЧНОМ батче (все сделки батча по одной цене) с ценой
        не ниже уровня — как в V3, решения не принимаются на батчах,
        где порядок сделок внутри одного timestamp неизвестен;
  * защитные проверки (SL/BE/TS) оцениваются на каждом батче консервативно:
      - стоп считается сработавшим, если хотя бы одна цена батча его коснула;
        цена исполнения — худшая для нас (min(стоп, минимум батча));
      - активация BE/TS требует, чтобы ВСЕ цены батча были благоприятными;
  * комиссии 0.05%/сторона и проскальзывание 0.02%/сторона — как в V3;
  * позиции только внутри дня; принудительное закрытие на 22:59 МСК;
  * индикаторы НЕ сбрасываются между днями (сквозной расчёт по минутным
    свечам всех дней подряд), кроме сессионного VWAP (сброс ежедневно).
    V3 прогревает БСТ/МСТ/MACD заново каждый день (150 минут) — это
    исследуется отдельно как причина поздних входов;
  * неоднозначные свечи (close неизвестен) не участвуют в расчёте
    индикаторов (как в V3 build_candles).

Запуск только через run_vkco_discovery_lab.py. Python 3.11, стандартная
библиотека (графики — опционально matplotlib, если установлен).
"""

from __future__ import annotations

import csv
import json
import math
import pickle
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, time as dtime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# Расположение скрипта — для импорта существующих модулей проекта.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# Существующие проверенные компоненты проекта — используются как есть.
from vkco_engine import SuperTrend, MACD, MSK                       # noqa: E402
from vkco_strategy_tester_v3 import (                               # noqa: E402
    build_candles, iter_exchange_rows, find_tick_file,
    validated_full_dates, _msk_naive,
)

# ---------------------------------------------------------------------------
# Константы сессии и издержек (идентичны V3)
# ---------------------------------------------------------------------------

SESSION_START = dtime(7, 0)      # рабочая сессия по ТЗ: 07:00 МСК
SESSION_END = dtime(22, 59)      # принудительное закрытие позиций (как V3)
COMMISSION_BUY = 0.0005          # 0.05% за покупку
COMMISSION_SELL = 0.0005         # 0.05% за продажу
SLIPPAGE_BUY = 0.0002            # 0.02% неблагоприятное проскальзывание
SLIPPAGE_SELL = 0.0002
ROUNDTRIP_COST_PCT = (COMMISSION_BUY + COMMISSION_SELL
                      + SLIPPAGE_BUY + SLIPPAGE_SELL)  # 0.14%

# Разделение истории (хронологическое, без перемешивания).
SPLIT_IS = "IS"        # исследование и подбор — 60%
SPLIT_CV = "CV"        # проверка — 20%
SPLIT_FINAL = "FINAL"  # финальный отложенный период — 20%

# Порог «сильного движения» для этапа A (в долях от цены).
MOVE_TAU = 0.010          # основной порог: 1.0% (~7x круговых расходов)
MOVE_TAU_SENS = (0.006, 0.010, 0.015)
MOVE_GIVEBACK = 0.005     # откат от максимума, завершающий движение

# Горизонт оценки «хорошего входа» для этапа B (в минутных барах).
FEATURE_HORIZON = 60
GOOD_ENTRY_MFE = 0.008    # +0.8% потенциальной прибыли
GOOD_ENTRY_MAE = -0.005   # не более -0.5% против


# ---------------------------------------------------------------------------
# Слой данных: тики -> батчи + минутные свечи, с кэшем на диск
# ---------------------------------------------------------------------------

class Batch:
    """Все сделки с одинаковым timestamp (порядок внутри неизвестен).

    unambiguous=True, если в батче одна уникальная цена — только такие
    батчи допускаются для решений (как в V3).
    """
    __slots__ = ("ts", "prices", "mn", "mx", "qty", "unambiguous", "price")

    def __init__(self, ts: datetime, prices: List[float], qty: int):
        self.ts = ts                       # naive MSK
        self.prices = prices
        self.mn = min(prices)
        self.mx = max(prices)
        self.qty = qty
        p0 = prices[0]
        self.unambiguous = all(p == p0 for p in prices)
        self.price = p0


class DayData:
    """Неизменяемые данные одного торгового дня: батчи и минутные свечи.

    bars[i] — свеча [start, start+1min); bar_batches[i] = (j0, j1) —
    полуинтервал индексов батчей, относящихся к свече i.
    """

    __slots__ = ("date", "batches", "bars", "bar_batches",
                 "tick_count", "n_ambiguous")

    def __init__(self, date: str, batches: List[Batch],
                 candles: List[dict]):
        self.date = date
        self.batches = batches
        self.tick_count = sum(len(b.prices) for b in batches)
        self.n_ambiguous = sum(1 for b in batches if not b.unambiguous)
        self.bars: List[dict] = []
        self.bar_batches: List[Tuple[int, int]] = []
        j = 0
        n_b = len(batches)
        for c in candles:
            start_min = c["start_min"]
            end_minute = datetime.strptime(c["date"], "%Y-%m-%d") + \
                timedelta(minutes=start_min + 1)
            j0 = j
            while j < n_b and batches[j].ts < end_minute:
                j += 1
            self.bars.append({
                "date": c["date"], "minute": end_minute - timedelta(minutes=1),
                "start_min": start_min, "end": end_minute,
                "open": c["open"], "high": c["high"], "low": c["low"],
                "close": c["close"], "volume": c["volume"],
                "open_known": c["open_known"], "close_known": c["close_known"],
                "n_ticks": c["n_ticks"],
                "n_ambiguous_batches": c["n_ambiguous_batches"],
            })
            self.bar_batches.append((j0, j))
        # Все батчи должны быть покрыты свечами.
        if j != n_b:
            raise ValueError("не все батчи покрыты свечами: %s" % date)


def load_day_rows(path: Path) -> List[Tuple[datetime, float, int]]:
    """Биржевые сделки дня, отсортированные по времени (стабильно)."""
    rows = list(iter_exchange_rows(path))
    rows.sort(key=lambda x: x[0])
    return rows


def build_day_data(date: str, path: Path) -> DayData:
    """Тики -> батчи (MSK) + минутные свечи (build_candles из V3)."""
    rows = load_day_rows(path)
    if not rows:
        raise ValueError("нет биржевых сделок за %s" % date)
    candles = build_candles(rows, 1)
    batches: List[Batch] = []
    i = 0
    n = len(rows)
    while i < n:
        ts = _msk_naive(rows[i][0])
        j = i + 1
        prices = [rows[i][1]]
        qty = rows[i][2]
        while j < n and rows[j][0] == rows[i][0]:
            prices.append(rows[j][1])
            qty += rows[j][2]
            j += 1
        batches.append(Batch(ts, prices, qty))
        i = j
    return DayData(date, batches, candles)


class DayCache:
    """Дисковый кэш разобранных дней (.discovery_cache/*.pkl).

    Повторный запуск не перечитывает и не пересортировывает CSV.
    Кэш инвалидируется по времени изменения исходного файла.
    """

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.hits = 0
        self.misses = 0

    def _path(self, date: str) -> Path:
        return self.cache_dir / ("day_%s.pkl" % date)

    def get(self, date: str, src_path: Path) -> DayData:
        cp = self._path(date)
        if cp.is_file():
            try:
                with cp.open("rb") as f:
                    payload = pickle.load(f)
                if payload.get("src_mtime") == src_path.stat().st_mtime:
                    self.hits += 1
                    return payload["day"]
            except Exception:
                pass
        self.misses += 1
        day = build_day_data(date, src_path)
        tmp = cp.with_suffix(".tmp")
        try:
            with tmp.open("wb") as f:
                pickle.dump({"src_mtime": src_path.stat().st_mtime,
                             "day": day}, f, protocol=4)
            tmp.replace(cp)
        except Exception:
            if tmp.exists():
                tmp.unlink()
        return day


def discover_days(data_dir: Path, want_days: int = 180) -> List[str]:
    """Все валидированные полные торговые дни в хронологическом порядке.

    Использует validated_full_dates() из V3 (список проверенных дней).
    Если дней больше want_days — берутся последние want_days (свежая история).
    """
    dates = validated_full_dates(data_dir)
    if len(dates) > want_days:
        dates = dates[-want_days:]
    return dates


def split_periods(dates: Sequence[str]) -> Dict[str, List[str]]:
    """Хронологическое разделение 60/20/20 (IS/CV/FINAL), без перемешивания."""
    n = len(dates)
    n_is = max(1, int(round(n * 0.6)))
    n_cv = max(1, int(round(n * 0.2)))
    if n < 3:
        return {SPLIT_IS: list(dates), SPLIT_CV: [], SPLIT_FINAL: []}
    n_cv = min(n_cv, n - n_is - 1)
    n_final = n - n_is - n_cv
    return {SPLIT_IS: list(dates[:n_is]),
            SPLIT_CV: list(dates[n_is:n_is + n_cv]),
            SPLIT_FINAL: list(dates[n_is + n_cv:])}


def data_coverage_rows(dates: Sequence[str], data_dir: Path,
                       cache: Optional[DayCache] = None) -> List[Dict]:
    """Отчёт о покрытии и качестве данных по каждому дню (§5.1 ТЗ)."""
    rows: List[Dict] = []
    for d in dates:
        path = find_tick_file(data_dir, d)
        row: Dict = {"date": d}
        if path is None:
            row.update({"status": "MISSING", "exclude_reason": "нет файла"})
            rows.append(row)
            continue
        try:
            day = cache.get(d, path) if cache else build_day_data(d, path)
        except Exception as exc:
            row.update({"status": "ERROR", "exclude_reason": str(exc)[:120]})
            rows.append(row)
            continue
        bars = day.bars
        minutes = [b["minute"] for b in bars]
        # Разрывы минут внутри сессии 07:00–23:00.
        gaps = []
        if len(minutes) > 1:
            prev = minutes[0]
            for m in minutes[1:]:
                if m - prev > timedelta(minutes=1):
                    gaps.append("%s..%s (%d мин)" % (
                        (prev + timedelta(minutes=1)).strftime("%H:%M"),
                        (m - timedelta(minutes=1)).strftime("%H:%M"),
                        int((m - prev).total_seconds() // 60) - 1))
                prev = m
        first = minutes[0] if minutes else None
        last = minutes[-1] if minutes else None
        # Свечи с неизвестным close/open (неоднозначные батчи).
        bad_close = sum(1 for b in bars if not b["close_known"])
        bad_open = sum(1 for b in bars if not b["open_known"])
        # Дубликаты батчей (полностью совпадающие ts+цены) — как в V3,
        # не отбрасываются, только считаются.
        dup = 0
        for k in range(1, len(day.batches)):
            a, b = day.batches[k - 1], day.batches[k]
            if a.ts == b.ts and a.prices == b.prices:
                dup += 1
        row.update({
            "status": "OK", "tick_file": path.name,
            "ticks": day.tick_count, "batches": len(day.batches),
            "ambiguous_batches": day.n_ambiguous,
            "duplicate_batches": dup,
            "candles": len(bars),
            "candles_unknown_close": bad_close,
            "candles_unknown_open": bad_open,
            "first_msk": first.strftime("%H:%M") if first else "",
            "last_msk": last.strftime("%H:%M") if last else "",
            "session_minutes": len(bars),
            "minute_gaps": "; ".join(gaps),
            "empty_minutes_in_0700_2300": max(
                0, (23 * 60 - 7 * 60 + 1) - len(bars)),
        })
        rows.append(row)
    return rows


def coverage_summary(dates: Sequence[str], rows: List[Dict]) -> Dict:
    ok_rows = [r for r in rows if r.get("status") == "OK"]
    total_ticks = sum(r.get("ticks", 0) for r in ok_rows)
    full_days = [r for r in ok_rows
                 if r.get("first_msk", "99:99") <= "07:05:00"
                 and r.get("last_msk", "00:00") >= "23:40:00"]
    return {
        "first_date": dates[0] if dates else "",
        "last_date": dates[-1] if dates else "",
        "n_days": len(dates),
        "n_ok_days": len(ok_rows),
        "n_full_days": len(full_days),
        "n_incomplete_days": len(ok_rows) - len(full_days),
        "n_error_days": len(rows) - len(ok_rows),
        "total_candles": sum(r.get("candles", 0) for r in ok_rows),
        "total_ticks": total_ticks,
        "total_minutes": sum(r.get("session_minutes", 0) for r in ok_rows),
    }


# ---------------------------------------------------------------------------
# Панель индикаторов: сквозной расчёт по закрытым минутным свечам
# ---------------------------------------------------------------------------

class IndicatorPanel:
    """Индикаторы на минутных свечах, состояние переносится между днями.

    Обновляется только на свечах с известным close (правило V3). Значения
    на свече i вычислены ТОЛЬКО по свечам <= i — заглядывания в будущее нет
    (проверяется тестом test_no_lookahead_panel).

    Колонки на каждую закрытую свечу:
      тренд:    st10_dir/line, st20_dir/line, ema9/20/50/200, ema20_slope3,
                dist_ema20_pct, dist_vwap_pct
      импульс:  macd/signal/hist, hist_prev, rsi14, rsi_roc3, roc5, roc5_prev,
                accel (roc5 - roc5_prev)
      волатильн.: atr14, atr_pct, range_exp (диапазон/средний диапазон),
                range20_pct (ширина диапазона 20 баров)
      объём:    vol_avg20, rel_vol, vwap (сессионный), vwap_slope3
      структура: hh12/hh20/hh30, ll3/ll20 (ТОЛЬКО по прошлым барам),
                clv (позиция закрытия в свече), body_ratio,
                up_shadow_ratio, lo_shadow_ratio
      режим:    adx14, plus_di, minus_di, st_flips_3h (частота переворотов
                ST10 за последние 180 минут)
    """

    def __init__(self):
        # Существующие проверенные индикаторы проекта.
        self.st10 = SuperTrend(10, 3.0)   # БСТ (триггер + стоп-линия)
        self.st20 = SuperTrend(20, 4.0)   # МСТ (разрешение)
        self.macd = MACD(12, 26, 9)
        # EMA — вручную (максимально простая, проверяемая формула).
        self._ema: Dict[int, Optional[float]] = {9: None, 20: None,
                                                 50: None, 200: None}
        self._ema_count: Dict[int, int] = {9: 0, 20: 0, 50: 0, 200: 0}
        # RSI/ADX Wilder — как в V3.
        from vkco_strategy_tester_v3 import RSIWilder, ADXWilder
        self._RSIWilder = RSIWilder
        self.rsi = RSIWilder(14)
        self.adx = ADXWilder(14)
        # ATR Wilder(14).
        self._atr_period = 14
        self._atr: Optional[float] = None
        self._tr_values: List[float] = []
        self._prev_close: Optional[float] = None
        # Скользящие окна.
        self._closes: List[float] = []       # все закрытые close
        self._highs: List[float] = []
        self._lows: List[float] = []
        self._ranges: List[float] = []
        self._vols: List[float] = []
        # Сессионный VWAP (сброс каждый день).
        self._vwap_pv = 0.0
        self._vwap_v = 0.0
        # Перевороты ST10 (для режима «боковик»).
        self._st10_flip_times: List[datetime] = []
        self._st10_dir_prev: Optional[int] = None
        self.n_bars = 0

    # -- служебное ---------------------------------------------------------

    def _ema_update(self, period: int, close: float) -> Optional[float]:
        # Готовность как в V3: значение отдаётся только после `period`
        # обновлений (до этого внутреннее состояние копится молча).
        prev = self._ema[period]
        a = 2.0 / (period + 1)
        val = close if prev is None else prev + a * (close - prev)
        self._ema[period] = val
        self._ema_count[period] = self._ema_count.get(period, 0) + 1
        if self._ema_count[period] < period:
            return None
        return val

    def new_day(self):
        """Сброс сессионных величин (VWAP). Междневный тренд сохраняется."""
        self._vwap_pv = 0.0
        self._vwap_v = 0.0
        if hasattr(self, "_vwap_hist"):
            del self._vwap_hist[:]
        if hasattr(self, "_ema20_hist"):
            del self._ema20_hist[:]

    # -- основной шаг ------------------------------------------------------

    def update(self, bar: dict) -> Optional[Dict]:
        """Обновить панель закрытой свечой. None, если close неизвестен."""
        if not bar["close_known"]:
            return None
        h, l, c, v = bar["high"], bar["low"], bar["close"], bar["volume"]
        minute: datetime = bar["minute"]
        self.n_bars += 1

        # SuperTrend / MACD — preview+commit по закрытой свече.
        ms10 = self.st10.preview(h, l, c)
        self.st10.commit(c, ms10)
        ms20 = self.st20.preview(h, l, c)
        self.st20.commit(c, ms20)
        mc = self.macd.preview(c)
        self.macd.commit({"close": c})
        macd_line = mc["macd"]
        macd_sig = mc["signal"]
        macd_hist = mc["hist"]

        # EMA.
        ema9 = self._ema_update(9, c)
        ema20 = self._ema_update(20, c)
        ema50 = self._ema_update(50, c)
        ema200 = self._ema_update(200, c)

        # RSI / ADX Wilder.
        rsi = self.rsi.update(c)
        adx_upd = self.adx.update(h, l, c)
        adx14, pdi, mdi = adx_upd[0], adx_upd[1], adx_upd[2]

        # ATR Wilder(14).
        tr = h - l if self._prev_close is None else max(
            h - l, abs(h - self._prev_close), abs(l - self._prev_close))
        if self._atr is None:
            self._tr_values.append(tr)
            if len(self._tr_values) >= self._atr_period:
                self._atr = sum(self._tr_values[-self._atr_period:]) \
                    / self._atr_period
        else:
            self._atr = (self._atr * (self._atr_period - 1) + tr) \
                / self._atr_period
        atr = self._atr

        # Окна.
        closes = self._closes
        closes.append(c)
        self._highs.append(h)
        self._lows.append(l)
        rng = h - l
        self._ranges.append(rng)
        self._vols.append(v)
        n = len(closes)

        # VWAP сессионный (типичная цена * объём).
        tp = (h + l + c) / 3.0
        if v > 0:
            self._vwap_pv += tp * v
            self._vwap_v += v
        vwap = self._vwap_pv / self._vwap_v if self._vwap_v > 0 else None

        prev_close = closes[-2] if n >= 2 else None
        close5 = closes[-6] if n >= 6 else None

        # hh/ll только по ПРОШЛЫМ барам (для условий пробоя).
        def _hh(k: int) -> Optional[float]:
            return max(self._highs[-k - 1:-1]) if n > k else None

        def _ll(k: int) -> Optional[float]:
            return min(self._lows[-k - 1:-1]) if n > k else None

        hh12, hh20, hh30 = _hh(12), _hh(20), _hh(30)
        ll3, ll20 = _ll(3), _ll(20)

        vol_avg = (sum(self._vols[-21:-1]) / 20.0) if n > 20 else None
        rel_vol = (v / vol_avg) if (vol_avg and vol_avg > 0) else None
        rng_avg = (sum(self._ranges[-21:-1]) / 20.0) if n > 20 else None
        range_exp = (rng / rng_avg) if (rng_avg and rng_avg > 0) else None

        # ROC / ускорение.
        roc5 = (c / close5 - 1.0) if close5 else None
        roc5_prev = getattr(self, "_roc5_prev", None)
        accel = (roc5 - roc5_prev) if (roc5 is not None
                                       and roc5_prev is not None) else None
        rsi_prev3 = self._rsi_hist[-3] if len(getattr(
            self, "_rsi_hist", [])) >= 3 else None
        rsi_roc3 = (rsi - rsi_prev3) if (rsi is not None
                                          and rsi_prev3 is not None) else None
        if rsi is not None:
            if not hasattr(self, "_rsi_hist"):
                self._rsi_hist: List[float] = []
            self._rsi_hist.append(rsi)
            if len(self._rsi_hist) > 5:
                del self._rsi_hist[0]
        self._roc5_prev = roc5

        # Форма свечи.
        bar_range = h - l
        if bar_range > 0:
            body = abs(c - bar["open"]) if bar["open_known"] else abs(
                c - (h + l) / 2.0)
            body_ratio = body / bar_range
            clv = (c - l) / bar_range
            up_shadow = (h - max(c, bar["open"] if bar["open_known"] else c))
            lo_shadow = (min(c, bar["open"] if bar["open_known"] else c) - l)
        else:
            body_ratio = clv = up_shadow = lo_shadow = None
            up_shadow_ratio = lo_shadow_ratio = None
        if bar_range > 0 and up_shadow is not None:
            up_shadow_ratio = up_shadow / bar_range
            lo_shadow_ratio = lo_shadow / bar_range
        else:
            up_shadow_ratio = lo_shadow_ratio = None

        # Перевороты ST10 за последние 3 часа (боковик).
        st10_dir = ms10["direction"]
        if self._st10_dir_prev is not None and st10_dir != \
                self._st10_dir_prev:
            self._st10_flip_times.append(minute)
        self._st10_dir_prev = st10_dir
        cutoff = minute - timedelta(hours=3)
        while self._st10_flip_times and self._st10_flip_times[0] < cutoff:
            self._st10_flip_times.pop(0)
        st_flips_3h = len(self._st10_flip_times)

        self._prev_close = c

        row = {
            "date": bar["date"], "minute": minute, "end": bar["end"],
            "open": bar["open"], "high": h, "low": l, "close": c, "volume": v,
            "st10_dir": st10_dir, "st10_line": ms10["line"],
            "st20_dir": ms20["direction"], "st20_line": ms20["line"],
            "macd": macd_line, "macd_signal": macd_sig, "macd_hist": macd_hist,
            "ema9": ema9, "ema20": ema20, "ema50": ema50, "ema200": ema200,
            "ema20_slope3": (ema20 - self._ema20_hist[-3]) if (
                ema20 is not None and hasattr(self, "_ema20_hist")
                and len(self._ema20_hist) >= 3) else None,
            "dist_ema20_pct": (c / ema20 - 1.0) if ema20 else None,
            "rsi14": rsi, "rsi_roc3": rsi_roc3,
            "roc5": roc5, "roc5_prev": roc5_prev, "accel": accel,
            "atr14": atr, "atr_pct": (atr / c) if atr else None,
            "range_exp": range_exp,
            "range20_pct": ((hh20 - ll20) / c) if (hh20 and ll20) else None,
            "vwap": vwap,
            "vwap_slope3": None,  # заполняется ниже
            "dist_vwap_pct": (c / vwap - 1.0) if vwap else None,
            "vol_avg20": vol_avg, "rel_vol": rel_vol,
            "hh12": hh12, "hh20": hh20, "hh30": hh30,
            "ll3": ll3, "ll20": ll20,
            "clv": clv, "body_ratio": body_ratio,
            "up_shadow_ratio": up_shadow_ratio,
            "lo_shadow_ratio": lo_shadow_ratio,
            "adx14": adx14, "plus_di": pdi, "minus_di": mdi,
            "st_flips_3h": st_flips_3h,
            "adx_prev1": getattr(self, "_adx_prev1", None),
        }
        # Наклон VWAP: разность с значением 3 бара назад.
        if vwap is not None and hasattr(self, "_vwap_hist") \
                and len(self._vwap_hist) >= 3:
            row["vwap_slope3"] = vwap - self._vwap_hist[-3]
        if vwap is not None:
            if not hasattr(self, "_vwap_hist"):
                self._vwap_hist: List[float] = []
            self._vwap_hist.append(vwap)
            if len(self._vwap_hist) > 5:
                del self._vwap_hist[0]
        # ADX prev для «растущего ADX».
        if adx14 is not None:
            self._adx_prev1 = adx14
        # История EMA20 для наклона.
        if not hasattr(self, "_ema20_hist"):
            self._ema20_hist: List[float] = []
        if ema20 is not None:
            self._ema20_hist.append(ema20)
            if len(self._ema20_hist) > 5:
                del self._ema20_hist[0]
        return row


# ---------------------------------------------------------------------------
# Дневной контекст: строки индикаторов + события (общие для всех стратегий)
# ---------------------------------------------------------------------------

class DayRows:
    """Строки индикаторов одного дня + производные события.

    rows[i] соответствует bars[i]; для свечей с неизвестным close строка
    отсутствует (None). Все события (флипы, пересечения) вычисляются по
    паре «предыдущая строка (возможно, вчерашняя) — текущая», поэтому
    edge-триггеры не теряются на границе дней.
    """

    __slots__ = ("date", "bars", "rows", "prev_row_carry", "n")

    def __init__(self, date: str, bars: List[dict], rows: List[Optional[dict]],
                 prev_row_carry: Optional[dict]):
        self.date = date
        self.bars = bars
        self.rows = rows
        self.prev_row_carry = prev_row_carry
        self.n = len(bars)


def build_day_rows(day: DayData, panel: IndicatorPanel,
                   carry: Optional[dict]) -> DayRows:
    """Прогнать панели день и дополнить строки событиями."""
    panel.new_day()
    rows: List[Optional[dict]] = []
    prev: Optional[dict] = carry
    for bar in day.bars:
        row = panel.update(bar)
        if row is not None:
            _annotate_events(row, prev)
            prev = row
        rows.append(row)
    # Скользящее среднее ATR% (20) — для фильтра расширения волатильности.
    hist: List[float] = []
    for r in rows:
        if r is not None and r.get("atr_pct") is not None:
            hist.append(r["atr_pct"])
            if len(hist) > 20:
                hist.pop(0)
        if r is not None:
            r["atr_pct_avg20"] = (sum(hist) / len(hist)) if hist else None
    return DayRows(day.date, day.bars, rows, carry)


def _annotate_events(row: dict, prev: Optional[dict]) -> None:
    """Edge-события: флипы и пересечения (сравнение с предыдущей строкой)."""
    st_dir = row["st10_dir"]
    hist = row["macd_hist"]
    e9, e20 = row["ema9"], row["ema20"]
    if prev is not None:
        pd_ = prev["st10_dir"]
        ph = prev["macd_hist"]
        pe9, pe20 = prev["ema9"], prev["ema20"]
        row["st10_flip_up"] = (pd_ == -1 and st_dir == 1)
        row["st10_flip_down"] = (pd_ == 1 and st_dir == -1)
        row["st20_flip_up"] = (prev["st20_dir"] == -1
                               and row["st20_dir"] == 1)
        row["macd_hist_cross_up"] = (ph is not None and ph <= 0
                                     and hist is not None and hist > 0)
        row["macd_hist_cross_down"] = (ph is not None and ph >= 0
                                       and hist is not None and hist < 0)
        row["ema9_cross_ema20_up"] = (pe9 is not None and pe20 is not None
                                      and e9 is not None and e20 is not None
                                      and pe9 <= pe20 and e9 > e20)
        # Касание EMA20 предыдущим баром (для модели отката).
        row["prev_bar_touched_ema20"] = (
            prev["low"] is not None and prev["ema20"] is not None
            and prev["low"] <= prev["ema20"])
        row["prev_st10_dir"] = pd_
        row["prev_macd_hist"] = ph
    else:
        row["st10_flip_up"] = row["st10_flip_down"] = False
        row["st20_flip_up"] = False
        row["macd_hist_cross_up"] = row["macd_hist_cross_down"] = False
        row["ema9_cross_ema20_up"] = False
        row["prev_bar_touched_ema20"] = False
        row["prev_st10_dir"] = None
        row["prev_macd_hist"] = None


# ---------------------------------------------------------------------------
# Этап A: детектор сильных внутридневных движений (исследовательские метки)
# ---------------------------------------------------------------------------

def detect_moves(day: DayData, tau: float = MOVE_TAU,
                 giveback: float = MOVE_GIVEBACK
                 ) -> List[Dict]:
    """Зигзагом найти восходящие движения размера >= tau за день.

    Допускает взгляд в будущее: это исследовательская разметка, НЕ торговый
    сигнал. Движение: от минимума lo до максимума hi, (hi-lo)/lo >= tau;
    завершается откатом >= giveback от hi или концом дня.
    Возвращаются только движения, целиком попавшие в 07:00–22:59 МСК.
    """
    bars = day.bars
    n = len(bars)
    moves: List[Dict] = []
    i = 0
    while i < n:
        bar = bars[i]
        t = bar["minute"].time()
        if t < SESSION_START or t > SESSION_END:
            i += 1
            continue
        lo = bar["low"]
        lo_idx = i
        hi = bar["high"]
        hi_idx = i
        j = i + 1
        confirmed = False
        while j < n:
            hj, lj = bars[j]["high"], bars[j]["low"]
            tj = bars[j]["minute"].time()
            if tj > SESSION_END:
                break
            if lj < lo:
                lo = lj
                lo_idx = j
                hi = lj
                hi_idx = j
            if hj > hi:
                hi = hj
                hi_idx = j
            if not confirmed and hi > 0 and (hi - lo) / lo >= tau:
                confirmed = True
            if confirmed and (hi - lj) / hi >= giveback:
                break
            j += 1
        if confirmed and hi > lo and (hi - lo) / lo >= tau:
            moves.append({
                "date": day.date,
                "start_idx": lo_idx, "end_idx": hi_idx,
                "start_time": bars[lo_idx]["minute"],
                "end_time": bars[hi_idx]["minute"],
                "low": lo, "high": hi,
                "size_rub": hi - lo,
                "size_pct": (hi - lo) / lo,
                "duration_min": int((bars[hi_idx]["minute"]
                                    - bars[lo_idx]["minute"]
                                    ).total_seconds() // 60),
                "incomplete": False,
            })
            i = hi_idx + 1
        else:
            i += 1
    return moves


def reference_trade(day: DayData, rows: List[Optional[dict]],
                    move: Dict) -> Optional[Dict]:
    """Реалистичный вход/выход внутри размеченного движения.

    Реалистичный вход — первый однозначный батч после начала движения с
    ценой >= low*(1+0.25%) (заметное ускорение). Реалистичный выход —
    консервативный трейлинг: откат 0.5% от достигнутого максимума либо
    стоп 1.2*ATR от входа. Идеальные вход/выход — low/high движения.
    """
    bars = day.bars
    entry_level = move["low"] * 1.0025
    start_idx = move["start_idx"]
    end_idx = min(move["end_idx"] + 1, len(bars) - 1)
    # АТР на момент начала движения (последняя известная строка).
    atr = None
    for k in range(start_idx, -1, -1):
        r = rows[k]
        if r is not None and r.get("atr14"):
            atr = r["atr14"]
            break
    entry_j = None
    entry_price = None
    for k in range(start_idx, end_idx + 1):
        j0, j1 = day.bar_batches[k]
        for j in range(j0, j1):
            b = day.batches[j]
            if b.unambiguous and b.price >= entry_level:
                entry_j = j
                entry_price = b.price
                break
        if entry_j is not None:
            break
    if entry_j is None:
        return None
    entry_time = day.batches[entry_j].ts
    stop = entry_price - (1.2 * atr if atr else entry_price * 0.008)
    peak = entry_price
    exit_j = None
    exit_price = None
    exit_reason = None
    for j in range(entry_j + 1, len(day.batches)):
        b = day.batches[j]
        t = b.ts.time()
        if t >= SESSION_END:
            exit_j, exit_price, exit_reason = j, b.mn, "SESSION_END"
            break
        if b.mn <= stop:
            exit_j, exit_price, exit_reason = j, min(stop, b.mn), "REF_STOP"
            break
        peak = max(peak, b.mx)
        if b.mn <= peak * (1.0 - MOVE_GIVEBACK):
            exit_j = j
            exit_price = min(peak * (1.0 - MOVE_GIVEBACK), b.mn)
            exit_reason = "REF_TRAIL"
            break
        # Движение исчерпано — дальше размеченного конца оценка не идёт.
        if b.ts > bars[end_idx]["end"]:
            exit_j, exit_price, exit_reason = j, b.mn, "MOVE_END"
            break
    if exit_j is None:
        return None
    exit_time = day.batches[exit_j].ts
    entry_fill = entry_price * (1 + SLIPPAGE_BUY)
    exit_fill = exit_price * (1 - SLIPPAGE_SELL)
    gross = exit_fill - entry_fill
    comm = entry_fill * COMMISSION_BUY + exit_fill * COMMISSION_SELL
    # MFE/MAE реалистичного входа внутри движения.
    mfe = peak
    mae = entry_price
    for j in range(entry_j, exit_j + 1):
        b = day.batches[j]
        mae = min(mae, b.mn)
    part_passed = (entry_price - move["low"]) / (move["high"] - move["low"]) \
        if move["high"] > move["low"] else None
    return {
        "date": move["date"], "move_start": move["start_time"],
        "move_end": move["end_time"], "entry_time": entry_time,
        "entry_price": entry_price, "exit_time": exit_time,
        "exit_price": exit_price, "exit_reason": exit_reason,
        "gross_rub": gross, "net_rub": gross - comm,
        "ideal_rub": move["high"] - move["low"],
        "part_passed_at_entry": part_passed,
        "mfe_rub": mfe - entry_price, "mae_rub": mae - entry_price,
        "hold_min": (exit_time - entry_time).total_seconds() / 60.0,
    }


def annotate_moves_with_context(day: DayData, rows: List[Optional[dict]],
                                moves: List[Dict]) -> None:
    """Состояние индикаторов перед началом и в конце движения."""
    def _row_before(idx: int) -> Optional[dict]:
        for k in range(idx - 1, -1, -1):
            if rows[k] is not None:
                return rows[k]
        return None

    def _row_at(idx: int) -> Optional[dict]:
        for k in range(idx, -1, -1):
            if rows[k] is not None:
                return rows[k]
        return None

    for m in moves:
        pre = _row_before(m["start_idx"]) or {}
        at_end = _row_at(m["end_idx"]) or {}
        m["pre_rsi14"] = pre.get("rsi14")
        m["pre_adx14"] = pre.get("adx14")
        m["pre_atr_pct"] = pre.get("atr_pct")
        m["pre_range20_pct"] = pre.get("range20_pct")
        m["pre_rel_vol"] = pre.get("rel_vol")
        m["pre_dist_vwap_pct"] = pre.get("dist_vwap_pct")
        m["pre_st10_dir"] = pre.get("st10_dir")
        m["pre_st20_dir"] = pre.get("st20_dir")
        m["pre_macd_hist"] = pre.get("macd_hist")
        m["pre_st_flips_3h"] = pre.get("st_flips_3h")
        m["end_rsi14"] = at_end.get("rsi14")
        m["end_adx14"] = at_end.get("adx14")
        # Объём и средний относительный объём во время движения.
        vols, rels = [], []
        for k in range(m["start_idx"], m["end_idx"] + 1):
            vols.append(day.bars[k]["volume"])
            r = rows[k]
            if r is not None and r.get("rel_vol") is not None:
                rels.append(r["rel_vol"])
        m["volume"] = sum(vols)
        m["avg_rel_vol"] = (sum(rels) / len(rels)) if rels else None


# ---------------------------------------------------------------------------
# Движок симуляции стратегий
# ---------------------------------------------------------------------------

@dataclass
class StrategySpec:
    """Спецификация стратегии для движка (все правила декларативные)."""
    name: str
    hypothesis: str = ""
    entry: dict = field(default_factory=dict)      # тип + параметры
    filters: dict = field(default_factory=dict)     # фильтры входа (этап D/E)
    sl: dict = field(default_factory=dict)         # первоначальный стоп
    be: dict = field(default_factory=dict)          # безубыток
    ts: dict = field(default_factory=dict)          # трейлинг
    impulse_exit: dict = field(default_factory=dict)  # выход по ослаблению
    tag: str = ""                                     # группа (C/D/E/G/H)

    def __post_init__(self):
        if not self.sl:
            self.sl = {"type": "atr", "mult": 1.2}
        if not self.be:
            self.be = {"enabled": True, "activation": 0.0050,
                       "stop_level": 0.0014}
        if not self.ts:
            self.ts = {"type": "pct", "activation": 0.0050,
                       "offset": 0.0040, "step": 0.0100}


# -- проверка фильтров входа (значения берутся со строки сигнального бара) --

def check_filters(filters: dict, row: dict) -> Optional[str]:
    """None = вход разрешён; иначе — причина блокировки."""
    f = filters
    if not f:
        return None
    if "rsi_min" in f and (row.get("rsi14") is None
                           or row["rsi14"] < f["rsi_min"]):
        return "RSI_MIN"
    if "rsi_band" in f:
        r = row.get("rsi14")
        if r is None or not (f["rsi_band"][0] < r <= f["rsi_band"][1]):
            return "RSI_BAND"
    if "adx_min" in f and (row.get("adx14") is None
                           or row["adx14"] <= f["adx_min"]):
        return "ADX_MIN"
    if "adx_rising" in f:
        a, ap = row.get("adx14"), row.get("adx_prev1")
        if a is None or ap is None or a < f["adx_rising"] or a <= ap:
            return "ADX_RISING"
    if "vwap_above" in f:
        c, v = row.get("close"), row.get("vwap")
        if c is None or v is None or c <= v:
            return "VWAP_ABOVE"
    if "ema200_above" in f:
        c, e = row.get("close"), row.get("ema200")
        if c is None or e is None or c <= e:
            return "EMA200_ABOVE"
    if "atr_expansion" in f and (row.get("atr_pct") is None
                                 or row.get("atr_pct_avg20") is None
                                 or row["atr_pct"] <=
                                 row["atr_pct_avg20"] * f["atr_expansion"]):
        return "ATR_EXPANSION"
    if "vol_min" in f and (row.get("rel_vol") is None
                           or row["rel_vol"] < f["vol_min"]):
        return "VOL_MIN"
    if "body_min" in f and (row.get("body_ratio") is None
                            or row["body_ratio"] < f["body_min"]):
        return "BODY_MIN"
    if "clv_min" in f and (row.get("clv") is None
                           or row["clv"] < f["clv_min"]):
        return "CLV_MIN"
    if "max_shadow" in f and (row.get("up_shadow_ratio") is None
                              or row["up_shadow_ratio"] > f["max_shadow"]):
        return "UP_SHADOW"
    if "range_min_pct" in f and (row.get("range20_pct") is None
                                 or row["range20_pct"] < f["range_min_pct"]):
        return "RANGE_NARROW"
    if "range_max_pct" in f and (row.get("range20_pct") is None
                                 or row["range20_pct"] > f["range_max_pct"]):
        return "RANGE_WIDE"
    if "st_flips_max" in f and (row.get("st_flips_3h") is None
                                or row["st_flips_3h"] > f["st_flips_max"]):
        return "ST_CHOP"
    if "min_exceed" in f:
        c, hh = row.get("close"), row.get("hh20")
        if c is None or hh is None or c < hh * (1 + f["min_exceed"]):
            return "MIN_EXCEED"
    return None


# -- условия входа по закрытой свече ----------------------------------------

def bar_close_signal(spec: StrategySpec, row: dict) -> bool:
    t = spec.entry["type"]
    if t == "st10_flip":
        return bool(row.get("st10_flip_up"))
    if t == "macd_hist":
        return bool(row.get("macd_hist_cross_up"))
    if t == "ema_cross":
        e = row.get("ema9"), row.get("ema20")
        return bool(row.get("ema9_cross_ema20_up")) and \
            row.get("ema20_slope3") is not None and row["ema20_slope3"] > 0
    if t == "momentum":
        roc = row.get("roc5")
        return (roc is not None and roc >= spec.entry.get("roc5_min", 0.0025)
                and row.get("clv") is not None
                and row["clv"] >= spec.entry.get("clv_min", 0.6)
                and row.get("close") is not None and row.get("vwap") is not None
                and row["close"] > row["vwap"])
    if t == "pullback_ema":
        return (row.get("ema20") is not None and row.get("ema50") is not None
                and row["ema20"] > row["ema50"]
                and row.get("close") is not None and row["close"] > row["ema50"]
                and bool(row.get("prev_bar_touched_ema20"))
                and row.get("clv") is not None
                and row["clv"] >= spec.entry.get("clv_min", 0.6))
    if t == "vwap_reclaim":
        prev = row.get("prev_row")  # не хранится; проверяется через close>vwap
        c, v = row.get("close"), row.get("vwap")
        rv = row.get("rel_vol")
        return (c is not None and v is not None and c > v
                and rv is not None and rv >= spec.entry.get("vol_min", 1.3))
    return False


def initial_stop(spec: StrategySpec, row: Optional[dict],
                 fill: float, atr: Optional[float]) -> Optional[float]:
    t = spec.sl.get("type", "atr")
    if t == "atr":
        if not atr:
            return None
        return fill - spec.sl.get("mult", 1.2) * atr
    if t == "bst_line":
        if row is None or row.get("st10_line") is None:
            return None
        return row["st10_line"]
    if t == "ll3":
        if row is None or row.get("ll3") is None:
            return None
        return row["ll3"]
    if t == "fixed":
        return fill * (1.0 - spec.sl.get("pct", 0.008))
    if t == "range_mid":
        if row is None or row.get("hh20") is None or row.get("ll20") is None:
            return None
        return (row["hh20"] + row["ll20"]) / 2.0
    return None


# -- импульсные выходы (по закрытой свече, пока позиция открыта) ------------

def impulse_exit_signal(spec: StrategySpec, row: dict,
                        state: Dict) -> Optional[str]:
    t = spec.impulse_exit.get("type", "none")
    if t == "none":
        return None
    k = spec.impulse_exit.get("bars", 2)
    if t == "macd_down":
        if row.get("macd_hist") is not None and row["macd_hist"] < 0:
            state["imp_cnt"] = state.get("imp_cnt", 0) + 1
            if state["imp_cnt"] >= 1:
                return "IMPULSE_MACD_DOWN"
        else:
            state["imp_cnt"] = 0
    elif t == "rsi_weak":
        r = row.get("rsi14")
        if r is not None:
            if r > 60:
                state["imp_hi"] = True
            if r < spec.impulse_exit.get("rsi_min", 55.0) \
                    and state.get("imp_hi"):
                return "IMPULSE_RSI_WEAK"
    elif t == "ema9_loss":
        c, e = row.get("close"), row.get("ema9")
        if c is not None and e is not None:
            if c < e:
                state["imp_cnt"] = state.get("imp_cnt", 0) + 1
                if state["imp_cnt"] >= k:
                    return "IMPULSE_EMA9_LOSS"
            else:
                state["imp_cnt"] = 0
    elif t == "vwap_loss":
        c, v = row.get("close"), row.get("vwap")
        if c is not None and v is not None:
            if c < v:
                state["imp_cnt"] = state.get("imp_cnt", 0) + 1
                if state["imp_cnt"] >= k:
                    return "IMPULSE_VWAP_LOSS"
            else:
                state["imp_cnt"] = 0
    elif t == "ll3_break":
        c, l3 = row.get("close"), row.get("ll3")
        if c is not None and l3 is not None and c < l3:
            return "IMPULSE_LL3_BREAK"
    return None


# -- симуляция одного дня ----------------------------------------------------

def simulate_day(spec: StrategySpec, day: DayData, dr: DayRows
                 ) -> Tuple[List[Dict], Dict]:
    """Прогон стратегии за один день. Возвращает (сделки, счётчики воронки).

    Правила исполнения — см. докстринг модуля. Одна позиция единовременно,
    только лонг, только внутри дня, никаких будущих данных.
    """
    bars = day.bars
    batches = day.batches
    n = len(bars)
    trades: List[Dict] = []
    counters: Dict = {"signals": 0, "blocked_position": 0,
                      "blocked_filter": {}, "invalid_stop": 0,
                      "blocked_session_end": 0, "blocked_warmup": 0,
                      "timeout_cancels": 0}
    position: Optional[Dict] = None
    prev_exit_bar = -1
    armed = True                    # пробойный «взвод»
    v3 = {"mst_ready": not spec.entry.get("require_mst", True),
          "macd_ready": not spec.entry.get("require_macd", True),
          "wait": None, "bars_today": 0}
    retest: Optional[Dict] = None
    entry_type = spec.entry.get("type", "")
    lookback = int(spec.entry.get("lookback", 20))

    def hh_prev(i: int, k: int) -> Optional[float]:
        """max(high) баров [i-k, i-1] — уровень известен ДО начала бара i."""
        if i < k:
            return None
        m = bars[i - k]["high"]
        for j in range(i - k + 1, i):
            h = bars[j]["high"]
            if h > m:
                m = h
        return m

    def bar_idx_of(ts: datetime) -> int:
        lo, hi = 0, len(bars) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if bars[mid]["minute"] <= ts:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def row_at_or_before(i: int) -> Optional[dict]:
        k = i
        while k >= 0:
            r = dr.rows[k]
            if r is not None:
                return r
            k -= 1
        return dr.prev_row_carry

    def open_position(sig_row: Optional[dict], sig_time: datetime,
                      b: Batch, j: int, note: str) -> bool:
        """Открыть позицию по батчу b (индекс j). False — стоп некорректен."""
        nonlocal position
        fill = (b.price if b.unambiguous else b.mx) * (1 + SLIPPAGE_BUY)
        atr = (sig_row or {}).get("atr14") if sig_row else None
        stop = initial_stop(spec, sig_row, fill, atr)
        if stop is None or stop >= fill * (1 - 0.0002):
            counters["invalid_stop"] += 1
            return False
        position = {
            "strategy": spec.name, "tag": spec.tag, "date": day.date,
            "signal_time": sig_time.isoformat(), "note": note,
            "entry_time": b.ts.isoformat(), "entry_price": fill,
            "entry_batch_price": b.price, "entry_batch_j": j,
            "initial_stop": stop, "risk_pct": (fill - stop) / fill,
            "stop": stop, "stop_type": "INITIAL_SL",
            "be_active": False, "ts_active": False,
            "trail_peak": b.mx, "next_step": None, "atr": atr,
            "entry_bar": bar_idx_of(b.ts),
            "mfe_price": b.mx, "mae_price": b.mn,
            "imp_state": {}, "entry_row_snapshot": _snapshot(sig_row),
        }
        return True

    def close_position(b: Batch, reason: str) -> None:
        nonlocal position, prev_exit_bar
        p = position
        raw = p.get("exit_batch_price")
        if raw is None:
            raw = b.price if b.unambiguous else b.mn
        fill = raw * (1 - SLIPPAGE_SELL)
        gross = fill - p["entry_price"]
        comm = p["entry_price"] * COMMISSION_BUY + fill * COMMISSION_SELL
        slip = (p["entry_price"] - p["entry_batch_price"]) + (raw - fill)
        trade = {
            "strategy": p["strategy"], "tag": p["tag"], "date": p["date"],
            "signal_time": p["signal_time"], "entry_time": p["entry_time"],
            "entry_price": p["entry_price"],
            "initial_stop": p["initial_stop"], "risk_pct": p["risk_pct"],
            "entry_batch_price": p["entry_batch_price"],
            "exit_time": b.ts.isoformat(), "exit_price": fill,
            "exit_batch_price": raw,
            "exit_reason": reason,
            "gross_rub": gross, "net_rub": gross - comm,
            "commission_rub": comm, "slippage_rub": slip,
            "net_pct": (gross - comm) / p["entry_price"],
            "be_active": p["be_active"], "ts_active": p["ts_active"],
            "mfe_rub": p["mfe_price"] - p["entry_price"],
            "mae_rub": p["mae_price"] - p["entry_price"],
            "giveback_rub": p["mfe_price"] - raw,
            "hold_min": (b.ts - datetime.fromisoformat(
                p["entry_time"])).total_seconds() / 60.0,
            "exit_stop_type": p["stop_type"], "note": p["note"],
        }
        trade.update(p["entry_row_snapshot"])
        trades.append(trade)
        prev_exit_bar = bar_idx_of(b.ts)
        position = None

    # ------------------------------------------------------------------ цикл
    for i in range(n):
        bar = bars[i]
        row = dr.rows[i]
        bt = bar["minute"].time()
        if bt > SESSION_END:
            break

        # Управление открытой позицией.
        if position is not None:
            _manage_position_day(spec, day, dr, i, position, close_position)
            if position is None:
                retest = None
                v3["wait"] = None
            continue

        if bt < SESSION_START:
            continue

        entered_here = False

        # --- пробой уровня по тику ---------------------------------------
        if entry_type == "breakout_tick":
            level = hh_prev(i, lookback)
            if level is not None:
                if not armed:
                    c = bar["close"] if bar["close_known"] else None
                    if c is not None and c < level:
                        armed = True
                elif bar["high"] >= level:
                    j0, j1 = day.bar_batches[i]
                    for j in range(j0, j1):
                        b = batches[j]
                        if b.unambiguous and b.price >= level:
                            counters["signals"] += 1
                            sig_row = row_at_or_before(i - 1)
                            reason = check_filters(spec.filters, sig_row or {})
                            if reason:
                                counters["blocked_filter"][reason] = \
                                    counters["blocked_filter"].get(reason, 0) + 1
                            else:
                                open_position(sig_row, bars[i]["end"], b, j,
                                               "breakout>%.2f" % level)
                            armed = False
                            break
            if position is not None:
                entered_here = True
                _manage_position_day(spec, day, dr, i, position,
                                     close_position)
            continue

        # --- пробой с подтверждением закрытием бара -----------------------
        if entry_type == "breakout_confirm":
            level = hh_prev(i, lookback)
            if level is not None and bar["close_known"] and i > prev_exit_bar:
                if bar["close"] > level:
                    counters["signals"] += 1
                    reason = check_filters(spec.filters, row or {})
                    if reason:
                        counters["blocked_filter"][reason] = \
                            counters["blocked_filter"].get(reason, 0) + 1
                    elif i + 1 < n:
                        k0, k1 = day.bar_batches[i + 1]
                        if k1 > k0 and batches[k0].ts.time() < SESSION_END:
                            open_position(row, bars[i]["end"], batches[k0], k0,
                                          "confirm>%.2f" % level)
            continue

        # --- пробой + ожидание ретеста уровня -----------------------------
        if entry_type == "breakout_retest":
            level = hh_prev(i, lookback)
            if level is None:
                continue
            if bar["close_known"] and i > prev_exit_bar:
                if retest is None and bar["close"] > level:
                    retest = {"level": level, "bar": i, "touched": False,
                              "timeout": spec.entry.get("timeout_bars", 10),
                              "max_dist": spec.entry.get("max_dist", 0.003)}
                elif retest is not None:
                    if bar["low"] <= retest["level"] * (1 + retest["max_dist"]):
                        retest["touched"] = True
                    if retest["touched"] and bar["close"] > retest["level"]:
                        counters["signals"] += 1
                        reason = check_filters(spec.filters, row or {})
                        if reason:
                            counters["blocked_filter"][reason] = \
                                counters["blocked_filter"].get(reason, 0) + 1
                        elif i + 1 < n:
                            k0, k1 = day.bar_batches[i + 1]
                            if k1 > k0 and batches[k0].ts.time() < SESSION_END:
                                open_position(row, bars[i]["end"], batches[k0],
                                               k0, "retest %.2f"
                                               % retest["level"])
                        retest = None
                    elif i - retest["bar"] > retest["timeout"]:
                        counters["timeout_cancels"] += 1
                        retest = None
            continue

        # --- порт базовой последовательности V3 (БСТ+МСТ+MACD) ------------
        if entry_type == "v3_sequence":
            if row is not None:
                v3["bars_today"] += 1
            if spec.entry.get("warmup", "daily") == "daily" \
                    and v3["bars_today"] <= int(spec.entry.get(
                        "warmup_bars", 150)):
                counters["blocked_warmup"] += 1
                continue
            if row is None:
                continue
            if row.get("st20_flip_down") or row.get("macd_hist_cross_down"):
                if spec.entry.get("require_mst", True):
                    v3["mst_ready"] = False
                if spec.entry.get("require_macd", True):
                    v3["macd_ready"] = False
                if v3["wait"] is not None:
                    counters["timeout_cancels"] += 1
                    v3["wait"] = None
            else:
                if row.get("st20_flip_up"):
                    v3["mst_ready"] = True
                if row.get("macd_hist_cross_up"):
                    v3["macd_ready"] = True
            if v3["wait"] is not None:
                wait = v3["wait"]
                if row.get("st10_dir") != 1:
                    counters["timeout_cancels"] += 1
                    v3["wait"] = None
                elif (bar["end"] - wait["ts"]).total_seconds() > \
                        spec.entry.get("timeout_sec", 300):
                    counters["timeout_cancels"] += 1
                    v3["wait"] = None
                else:
                    j0, j1 = day.bar_batches[i]
                    for j in range(j0, j1):
                        b = batches[j]
                        if not b.unambiguous:
                            continue
                        p_ = b.price
                        wait["peak"] = max(wait["peak"], p_)
                        if wait["pulled"] and p_ > wait["prev"]:
                            if open_position(row, wait["ts"], b, j,
                                             "v3D pullback"):
                                v3["wait"] = None
                                entered_here = True
                            break
                        if (wait["peak"] - p_) / wait["peak"] >= \
                                spec.entry.get("pullback", 0.0015):
                            wait["pulled"] = True
                        wait["prev"] = p_
                if entered_here:
                    _manage_position_day(spec, day, dr, i, position,
                                         close_position)
                continue
            if row.get("st10_flip_up") and v3["mst_ready"] and v3["macd_ready"]:
                counters["signals"] += 1
                reason = check_filters(spec.filters, row)
                if reason:
                    counters["blocked_filter"][reason] = \
                        counters["blocked_filter"].get(reason, 0) + 1
                elif spec.entry.get("entry_mode", "A") == "A":
                    if i + 1 < n:
                        k0, k1 = day.bar_batches[i + 1]
                        if k1 > k0 and batches[k0].ts.time() < SESSION_END:
                            open_position(row, bars[i]["end"], batches[k0],
                                          k0, "v3A")
                else:
                    v3["wait"] = {"ts": bars[i]["end"], "peak": row["close"],
                                  "prev": row["close"], "pulled": False}
            elif row.get("st10_flip_up"):
                if not v3["mst_ready"]:
                    counters["blocked_filter"]["NO_MST"] = \
                        counters["blocked_filter"].get("NO_MST", 0) + 1
                if not v3["macd_ready"]:
                    counters["blocked_filter"]["NO_MACD"] = \
                        counters["blocked_filter"].get("NO_MACD", 0) + 1
                # оба подтверждения отключены: флип БСТ — самостоятельный вход
                if not spec.entry.get("require_mst", True) \
                        and not spec.entry.get("require_macd", True):
                    counters["signals"] += 1
                    if i + 1 < n:
                        k0, k1 = day.bar_batches[i + 1]
                        if k1 > k0 and batches[k0].ts.time() < SESSION_END:
                            open_position(row, bars[i]["end"], batches[k0],
                                          k0, "bst only")
            continue

        # --- вход по закрытой свече (базовые модели этапа C) ---------------
        if row is None or i <= prev_exit_bar:
            continue
        if not bar_close_signal(spec, row):
            continue
        counters["signals"] += 1
        reason = check_filters(spec.filters, row)
        if reason:
            counters["blocked_filter"][reason] = \
                counters["blocked_filter"].get(reason, 0) + 1
            continue
        if i + 1 >= n:
            counters["blocked_session_end"] += 1
            continue
        k0, k1 = day.bar_batches[i + 1]
        if k1 <= k0 or batches[k0].ts.time() >= SESSION_END:
            counters["blocked_session_end"] += 1
            continue
        open_position(row, bars[i]["end"], batches[k0], k0, entry_type)

    # Страховка: позиция обязана быть закрыта не позже 22:59 МСК.
    if position is not None:
        close_j = None
        for jj in range(len(batches) - 1, -1, -1):
            if batches[jj].ts.time() <= SESSION_END:
                close_j = jj
                break
        if close_j is None:
            close_j = max(position.get("entry_batch_j", 0), 0)
        close_position(batches[close_j], "SESSION_END")
    return trades, counters


def _snapshot(row: Optional[dict]) -> Dict:
    """Значения индикаторов сигнального бара — для трейда и контрфактов."""
    if not row:
        return {}
    keys = ("rsi14", "adx14", "adx_prev1", "rel_vol", "atr_pct",
            "atr_pct_avg20", "body_ratio", "clv", "range20_pct", "vwap",
            "close", "ema200", "st_flips_3h", "up_shadow_ratio",
            "st10_line", "hh20", "ll3", "roc5", "macd_hist")
    return {k: row.get(k) for k in keys}


def _manage_position_day(spec: StrategySpec, day: DayData, dr: DayRows,
                         bar_i: int, pos: Dict,
                         close_position: Callable) -> None:
    """Управление позицией ровно в баре bar_i (вызывается на каждый бар).

    Консервативные правила на батчах (см. докстринг модуля): стоп считается
    сработавшим, если его коснула хотя бы одна цена батча (исполнение по
    худшей цене); активация BE/TS — только если все цены батча
    благоприятны. Стоп никогда не понижается. Главный цикл вызывает эту
    функцию по одному бару — состояние дней не «перепроходится» дважды.
    """
    bars = day.bars
    batches = day.batches
    n = len(bars)
    i = bar_i
    if i >= n:
        return None
    entry_j = pos.get("entry_batch_j", 0)
    entry_bar = pos["entry_bar"]
    be = spec.be if spec.be.get("enabled", True) else None
    ts_spec = spec.ts if spec.ts.get("type", "pct") != "none" else None
    entry = pos["entry_price"]
    be_trigger = entry * (1 + be["activation"]) if be else None
    ts_trigger = entry * (1 + ts_spec["activation"]) if ts_spec else None
    atr = pos.get("atr")
    ftype = ts_spec.get("follow") if ts_spec else None
    bar = bars[i]
    # Сопровождение по линии (БСТ/EMA20/локальный минимум) — значения
    # предыдущего ЗАКРЫТОГО бара (доступны до начала текущего).
    if ftype and i > entry_bar:
        prow = dr.rows[i - 1]
        if prow is not None:
            line = None
            if ftype == "st10" and prow.get("st10_dir") == 1:
                line = prow.get("st10_line")
            elif ftype == "ema20":
                line = prow.get("ema20")
            elif ftype == "ll3":
                line = prow.get("ll3")
            if line is not None and line > pos["stop"]:
                pos["stop"] = line
                pos["stop_type"] = "TRAILING_STOP"
    j0, j1 = day.bar_batches[i]
    j_from = max(j0, entry_j + 1) if i == entry_bar else j0
    # Может ли что-то произойти в этом баре?
    can_be = bar["low"] is not None and bar["low"] <= pos["stop"]
    can_act = ((be_trigger is not None and not pos["be_active"]
                and bar["high"] >= be_trigger)
               or (ts_trigger is not None and not pos["ts_active"]
                   and bar["high"] >= ts_trigger)
               or (ts_spec is not None and pos["ts_active"]
                   and (bar["high"] > pos["trail_peak"]
                        or (pos.get("next_step") is not None
                            and bar["high"] >= pos["next_step"]))))
    need_batches = can_be or can_act or i == entry_bar \
        or bar["minute"].time() >= SESSION_END
    if need_batches:
        for j in range(j_from, j1):
            b = batches[j]
            t = b.ts.time()
            if t >= SESSION_END:
                pos["exit_batch_price"] = (b.price if b.unambiguous
                                           else b.mn)
                close_position(b, "SESSION_END")
                return None
            if b.mn <= pos["stop"]:
                pos["exit_batch_price"] = min(pos["stop"], b.mn)
                close_position(b, pos["stop_type"])
                return None
            if be is not None and not pos["be_active"] \
                    and b.mn >= be_trigger:
                pos["be_active"] = True
                new_stop = entry * (1 + be["stop_level"])
                if new_stop > pos["stop"]:
                    pos["stop"] = new_stop
                    pos["stop_type"] = "BREAKEVEN_STOP"
            if ts_spec is not None:
                if not pos["ts_active"]:
                    if b.mn >= ts_trigger:
                        pos["ts_active"] = True
                        pos["trail_peak"] = max(pos["trail_peak"], b.mx)
                        new_stop = _trail_stop(ts_spec, pos, atr)
                        if new_stop is not None and new_stop > pos["stop"]:
                            pos["stop"] = new_stop
                            pos["stop_type"] = "TRAILING_STOP"
                        if ts_spec.get("step"):
                            pos["next_step"] = pos["trail_peak"] * \
                                (1 + ts_spec["step"])
                else:
                    pos["trail_peak"] = max(pos["trail_peak"], b.mx)
                    if ts_spec.get("step") is None:
                        new_stop = _trail_stop(ts_spec, pos, atr)
                        if new_stop is not None and new_stop > pos["stop"]:
                            pos["stop"] = new_stop
                            pos["stop_type"] = "TRAILING_STOP"
                    elif pos.get("next_step") is not None \
                            and b.mn >= pos["next_step"]:
                        new_stop = _trail_stop(ts_spec, pos, atr)
                        if new_stop is not None and new_stop > pos["stop"]:
                            pos["stop"] = new_stop
                            pos["stop_type"] = "TRAILING_STOP"
                        pos["next_step"] = pos["trail_peak"] * \
                            (1 + ts_spec["step"])
            pos["mfe_price"] = max(pos["mfe_price"], b.mx)
            pos["mae_price"] = min(pos["mae_price"], b.mn)
    else:
        pos["mfe_price"] = max(pos["mfe_price"], bar["high"])
        pos["mae_price"] = min(pos["mae_price"], bar["low"])
    # Импульсный выход по закрытию бара (если позиция ещё открыта).
    row = dr.rows[i]
    if row is not None:
        reason = impulse_exit_signal(spec, row, pos["imp_state"])
        if reason and i + 1 < n:
            k0, k1 = day.bar_batches[i + 1]
            if k1 > k0:
                b = batches[k0]
                if b.ts.time() <= SESSION_END:
                    pos["exit_batch_price"] = (b.price if b.unambiguous
                                               else b.mn)
                    close_position(b, reason)
                    return None
    return None


def _trail_stop(ts_spec: dict, pos: Dict, atr: Optional[float]) -> Optional[float]:
    """Новый трейлинг-уровень по типу TS (только вверх)."""
    t = ts_spec.get("type")
    if t == "pct":
        return pos["trail_peak"] * (1 - ts_spec.get("offset", 0.004))
    if t == "atr":
        if not atr:
            return None
        return pos["trail_peak"] - ts_spec.get("mult", 2.5) * atr
    return None


# ---------------------------------------------------------------------------
# Метрики (§19 ТЗ)
# ---------------------------------------------------------------------------

EXIT_REASON_GROUPS = ("INITIAL_SL", "BREAKEVEN_STOP", "TRAILING_STOP",
                      "SESSION_END", "IMPULSE")


def compute_metrics(trades: List[Dict], n_days: int) -> Dict:
    """Финансовая статистика списка сделок (на одну акцию, в рублях)."""
    m: Dict = {}
    m["trades"] = len(trades)
    m["n_days"] = n_days
    m["trades_per_day"] = (len(trades) / n_days) if n_days else 0.0
    days_with = {t["date"] for t in trades}
    m["days_no_trades"] = max(0, n_days - len(days_with))
    m["days_with_trades"] = len(days_with)
    if not trades:
        m.update({"wins": 0, "losses": 0, "win_rate": None,
                  "gross_profit": 0.0, "gross_loss": 0.0, "net": 0.0,
                  "profit_factor": None, "max_drawdown": 0.0,
                  "avg_win": None, "avg_loss": None, "avg_trade": None,
                  "expectancy": None, "best": None, "worst": None,
                  "avg_hold_min": None, "max_hold_min": None,
                  "total_commission": 0.0, "total_slippage": 0.0,
                  "net_pct": None, "gross_net": 0.0})
        return m
    nets = [t["net_rub"] for t in trades]
    grosses = [t["gross_rub"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gp = sum(wins)
    gl = -sum(losses)
    m["wins"] = len(wins)
    m["losses"] = len(losses)
    m["win_rate"] = len(wins) / len(nets)
    m["gross_profit"] = gp
    m["gross_loss"] = gl
    m["net"] = sum(nets)
    m["gross_net"] = sum(grosses)
    m["profit_factor"] = (gp / gl) if gl > 0 else None
    m["avg_win"] = (gp / len(wins)) if wins else None
    m["avg_loss"] = (-gl / len(losses)) if losses else None
    m["avg_trade"] = sum(nets) / len(nets)
    m["expectancy"] = m["avg_trade"]
    m["best"] = max(nets)
    m["worst"] = min(nets)
    m["avg_hold_min"] = sum(t.get("hold_min", 0.0) for t in trades) / len(trades)
    m["max_hold_min"] = max(t.get("hold_min", 0.0) for t in trades)
    m["total_commission"] = sum(t.get("commission_rub", 0.0) for t in trades)
    m["total_slippage"] = sum(t.get("slippage_rub", 0.0) for t in trades)
    avg_entry = sum(t["entry_price"] for t in trades) / len(trades)
    m["net_pct"] = m["net"] / avg_entry
    m["gross_pct"] = m["gross_net"] / avg_entry
    # Просадка по кумулятиву сделок.
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for x in nets:
        eq += x
        if eq > peak:
            peak = eq
        dd = max(dd, peak - eq)
    m["max_drawdown"] = dd
    m["max_drawdown_pct"] = dd / avg_entry
    # Причины выхода.
    for grp in EXIT_REASON_GROUPS:
        m["exits_" + grp.lower()] = sum(
            1 for t in trades if t["exit_reason"].startswith(grp))
    m["avg_mfe_rub"] = sum(t.get("mfe_rub", 0.0) for t in trades) / len(trades)
    m["avg_mae_rub"] = sum(t.get("mae_rub", 0.0) for t in trades) / len(trades)
    return m


def robustness_rows(trades: List[Dict], label: str) -> List[Dict]:
    """Чувствительность к лучшим сделкам: без топ-1/2/3/5/10."""
    nets = sorted((t["net_rub"] for t in trades), reverse=True)
    total = sum(nets)
    rows = []
    for k in (1, 2, 3, 5, 10):
        if len(nets) < k:
            break
        wo = total - sum(nets[:k])
        rows.append({
            "strategy": label, "removed_top": k,
            "net_total": round(total, 6), "net_wo_top": round(wo, 6),
            "top_share_pct": round(
                100.0 * sum(nets[:k]) / total, 2) if total > 0 else None,
        })
    return rows


# ---------------------------------------------------------------------------
# Прогон набора стратегий по дням (одна панель индикаторов на все)
# ---------------------------------------------------------------------------

class RunResult:
    """Результаты прогона: сделки и счётчики по стратегиям + метки этапа A."""

    def __init__(self):
        self.trades: Dict[str, List[Dict]] = {}
        self.counters: Dict[str, Dict] = {}
        self.moves_by_date: Dict[str, List[Dict]] = {}
        self.moves_sens: Dict[float, Dict[str, List[Dict]]] = {}
        self.day_stats: Dict[str, Dict] = {}
        self.day_rows: Dict[str, List[Optional[dict]]] = {}
        self.candidate_events: List[Dict] = []
        self.n_days = 0


def run_variants(specs: List[StrategySpec], dates: Sequence[str],
                 data_dir: Path, cache: DayCache,
                 collect_moves: bool = True,
                 collect_events: bool = False,
                 progress: Optional[Callable[[str], None]] = None
                 ) -> RunResult:
    """Один проход по дням: общая панель, все стратегии, метки этапа A.

    Индикаторы считаются сквозно (переносятся между днями), VWAP — по сессиям.
    """
    res = RunResult()
    res.n_days = len(dates)
    for s in specs:
        res.trades[s.name] = []
        res.counters[s.name] = {}
    panel = IndicatorPanel()
    carry: Optional[dict] = None
    for idx, d in enumerate(dates):
        if progress:
            progress("день %d/%d: %s" % (idx + 1, len(dates), d))
        path = find_tick_file(Path(data_dir), d)
        if path is None:
            continue
        day = cache.get(d, path)
        dr = build_day_rows(day, panel, carry)
        carry = next((r for r in reversed(dr.rows) if r is not None), carry)
        res.day_rows[d] = dr.rows
        if collect_moves:
            moves = detect_moves(day)
            annotate_moves_with_context(day, dr.rows, moves)
            res.moves_by_date[d] = moves
            for tau in MOVE_TAU_SENS:
                res.moves_sens.setdefault(tau, {})[d] = detect_moves(day, tau)
            # Эталонные сделки по движениям.
            for mv in moves:
                rt = reference_trade(day, dr.rows, mv)
                if rt:
                    mv["reference"] = rt
        if collect_events:
            res.candidate_events.extend(collect_candidate_events(day, dr))
        # Статистика дня (режим дня для разбивки «тренд/боковик»).
        highs = [b["high"] for b in day.bars]
        lows = [b["low"] for b in day.bars]
        closes = [b["close"] for b in day.bars
                  if b["close"] is not None]
        at = [r["atr_pct"] for r in dr.rows
              if r is not None and r.get("atr_pct")] or [None]
        atr_vals = [x for x in at if x]
        op = closes[0] if closes else None
        cl = closes[-1] if closes else None
        res.day_stats[d] = {
            "date": d, "open": op, "close": cl,
            "high": max(highs) if highs else None,
            "low": min(lows) if lows else None,
            "bars": len(day.bars),
            "atr_pct_avg": (sum(atr_vals) / len(atr_vals)) if atr_vals else None,
            "day_move_pct": ((cl - op) / op) if (op and cl) else None,
        }
        for s in specs:
            trades, counters = simulate_day(s, day, dr)
            res.trades[s.name].extend(trades)
            agg = res.counters[s.name]
            agg["signals"] = agg.get("signals", 0) + counters["signals"]
            agg["blocked_position"] = agg.get("blocked_position", 0) + \
                counters["blocked_position"]
            agg["invalid_stop"] = agg.get("invalid_stop", 0) + \
                counters["invalid_stop"]
            agg["blocked_session_end"] = agg.get("blocked_session_end", 0) \
                + counters["blocked_session_end"]
            agg["blocked_warmup"] = agg.get("blocked_warmup", 0) + \
                counters["blocked_warmup"]
            agg["timeout_cancels"] = agg.get("timeout_cancels", 0) + \
                counters["timeout_cancels"]
            bf = agg.setdefault("blocked_filter", {})
            for k, v in counters["blocked_filter"].items():
                bf[k] = bf.get(k, 0) + v
    return res


# ---------------------------------------------------------------------------
# Этап B: события-кандидаты и их признаки
# ---------------------------------------------------------------------------

CANDIDATE_TYPES = ("hh20_break", "st10_flip", "macd_hist_up", "ema_cross",
                   "volume_spike", "momentum", "vwap_reclaim_ev")

_FEATURES = ("rsi14", "adx14", "adx_prev1", "rel_vol", "atr_pct",
             "atr_pct_avg20", "range_exp", "range20_pct", "roc5", "accel",
             "clv", "body_ratio", "up_shadow_ratio", "dist_vwap_pct",
             "dist_ema20_pct", "macd_hist", "rsi_roc3", "ema20_slope3",
             "vwap_slope3", "st_flips_3h")


def collect_candidate_events(day: DayData, dr: DayRows) -> List[Dict]:
    """Все «похожие на вход» события дня с признаками и меткой результата.

    Метка good: в пределах FEATURE_HORIZON минут MFE >= GOOD_ENTRY_MFE и
    MAE >= GOOD_ENTRY_MAE от закрытия события (будущие данные — только
    для исследовательской разметки, не для торговли).
    """
    bars = day.bars
    n = len(bars)
    out: List[Dict] = []
    prev_row = dr.prev_row_carry
    for i, row in enumerate(dr.rows):
        if row is None:
            continue
        if bars[i]["minute"].time() < SESSION_START or \
                bars[i]["minute"].time() > SESSION_END:
            prev_row = row
            continue
        evs = []
        if row.get("hh20") and row["close"] > row["hh20"]:
            evs.append("hh20_break")
        if row.get("st10_flip_up"):
            evs.append("st10_flip")
        if row.get("macd_hist_cross_up"):
            evs.append("macd_hist_up")
        if row.get("ema9_cross_ema20_up"):
            evs.append("ema_cross")
        if row.get("rel_vol") is not None and row["rel_vol"] >= 1.5:
            evs.append("volume_spike")
        if row.get("roc5") is not None and row["roc5"] >= 0.0025:
            evs.append("momentum")
        if row.get("vwap") and row["close"] > row["vwap"] and prev_row \
                and prev_row.get("close") and prev_row["close"] <= \
                prev_row.get("vwap", 1e18):
            evs.append("vwap_reclaim_ev")
        if not evs:
            prev_row = row
            continue
        # Метка: будущее окно (только для разметки!).
        c = row["close"]
        mfe = 0.0
        mae = 0.0
        for k in range(i + 1, min(n, i + 1 + FEATURE_HORIZON)):
            if bars[k]["high"] > c:
                mfe = max(mfe, bars[k]["high"] / c - 1.0)
            if bars[k]["low"] < c:
                mae = min(mae, bars[k]["low"] / c - 1.0)
        good = (mfe >= GOOD_ENTRY_MFE and mae >= GOOD_ENTRY_MAE)
        for ev in evs:
            rec = {"date": day.date, "type": ev, "time": bars[i]["minute"],
                   "close": c, "mfe": mfe, "mae": mae, "good": good}
            for f in _FEATURES:
                rec["f_" + f] = row.get(f)
            out.append(rec)
        prev_row = row
    return out


def _rank_auc(xs_good: List[float], xs_bad: List[float]) -> Optional[float]:
    """AUC Манна–Уитни: вероятность, что случайное «хорошее» событие имеет
    большее значение признака, чем случайное «плохое»."""
    vals = [(x, 1) for x in xs_good] + [(x, 0) for x in xs_bad]
    vals.sort(key=lambda p: p[0])
    ranks: List[float] = []
    i = 0
    while i < len(vals):
        j = i
        while j + 1 < len(vals) and vals[j + 1][0] == vals[i][0]:
            j += 1
        r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks.append(r)
        i = j + 1
    sum_good = sum(r for r, (_, g) in zip(ranks, vals) if g)
    n1, n0 = len(xs_good), len(xs_bad)
    if n1 == 0 or n0 == 0:
        return None
    return (sum_good - n1 * (n1 + 1) / 2.0) / (n1 * n0)


def stage_b_rows(events: List[Dict]) -> List[Dict]:
    """entry_features.csv: разделительная сила признаков по типам событий."""
    rows: List[Dict] = []
    by_type: Dict[str, List[Dict]] = {}
    for e in events:
        by_type.setdefault(e["type"], []).append(e)
    for etype, evs in sorted(by_type.items()):
        n = len(evs)
        n_good = sum(1 for e in evs if e["good"])
        for f in _FEATURES:
            key = "f_" + f
            g = [e[key] for e in evs if e["good"] and e[key] is not None]
            b = [e[key] for e in evs if not e["good"] and e[key] is not None]
            if len(g) < 5 or len(b) < 5:
                continue
            auc = _rank_auc(g, b)
            mg = sum(g) / len(g)
            mb = sum(b) / len(b)
            # Захват: доля хороших среди верхнего терциля признака.
            vals = sorted((e[key], e["good"]) for e in evs
                          if e[key] is not None)
            if len(vals) >= 15:
                top = vals[-max(5, len(vals) // 3):]
                cap = sum(1 for _, gd in top if gd) / len(top)
                base = n_good / n
            else:
                cap = None
                base = None
            rows.append({
                "candidate_type": etype, "feature": f,
                "n_events": n, "n_good": n_good, "good_rate": round(
                    n_good / n, 4) if n else None,
                "auc": round(auc, 4) if auc is not None else None,
                "mean_good": round(mg, 6), "mean_bad": round(mb, 6),
                "separation_pct": round(abs(mg - mb) / max(
                    abs(mb), 1e-9) * 100, 2) if mb else None,
                "top_tercile_good_rate": round(cap, 4) if cap is not None
                else None,
                "base_good_rate": round(base, 4) if base is not None else None,
                "direction": ("higher_is_better" if auc is not None
                             and auc > 0.5 else
                             "lower_is_better" if auc is not None else None),
            })
    rows.sort(key=lambda r: (r["candidate_type"],
                             -(abs(r["auc"]) if r["auc"] is not None else 0)))
    return rows


# ---------------------------------------------------------------------------
# Этап A: отчёты по движениям и эталон
# ---------------------------------------------------------------------------

MOVE_CSV_FIELDS = [
    "date", "start_time", "end_time", "low", "high", "size_rub", "size_pct",
    "duration_min", "volume", "avg_rel_vol", "pre_rsi14", "pre_adx14",
    "pre_atr_pct", "pre_range20_pct", "pre_rel_vol", "pre_dist_vwap_pct",
    "pre_st10_dir", "pre_st20_dir", "pre_macd_hist", "pre_st_flips_3h",
    "end_rsi14", "end_adx14",
    "ref_entry_time", "ref_entry_price", "ref_exit_time", "ref_exit_price",
    "ref_exit_reason", "ref_net_rub", "ref_hold_min",
    "ref_part_passed_at_entry", "ref_mfe_rub", "ref_mae_rub",
]


def stage_a_move_rows(res: RunResult) -> List[Dict]:
    rows = []
    for d in sorted(res.moves_by_date):
        for m in res.moves_by_date[d]:
            rt = m.get("reference")
            row = {
                "date": d,
                "start_time": m["start_time"].strftime("%H:%M"),
                "end_time": m["end_time"].strftime("%H:%M"),
                "low": round(m["low"], 4), "high": round(m["high"], 4),
                "size_rub": round(m["size_rub"], 4),
                "size_pct": round(m["size_pct"], 6),
                "duration_min": m["duration_min"],
                "volume": m.get("volume"),
                "avg_rel_vol": m.get("avg_rel_vol"),
                "pre_rsi14": m.get("pre_rsi14"),
                "pre_adx14": m.get("pre_adx14"),
                "pre_atr_pct": m.get("pre_atr_pct"),
                "pre_range20_pct": m.get("pre_range20_pct"),
                "pre_rel_vol": m.get("pre_rel_vol"),
                "pre_dist_vwap_pct": m.get("pre_dist_vwap_pct"),
                "pre_st10_dir": m.get("pre_st10_dir"),
                "pre_st20_dir": m.get("pre_st20_dir"),
                "pre_macd_hist": m.get("pre_macd_hist"),
                "pre_st_flips_3h": m.get("pre_st_flips_3h"),
                "end_rsi14": m.get("end_rsi14"),
                "end_adx14": m.get("end_adx14"),
            }
            if rt:
                row.update({
                    "ref_entry_time": rt["entry_time"].strftime("%H:%M"),
                    "ref_entry_price": round(rt["entry_price"], 4),
                    "ref_exit_time": rt["exit_time"].strftime("%H:%M"),
                    "ref_exit_price": round(rt["exit_price"], 4),
                    "ref_exit_reason": rt["exit_reason"],
                    "ref_net_rub": round(rt["net_rub"], 4),
                    "ref_hold_min": round(rt["hold_min"], 1),
                    "ref_part_passed_at_entry": round(
                        rt["part_passed_at_entry"], 4)
                    if rt["part_passed_at_entry"] is not None else None,
                    "ref_mfe_rub": round(rt["mfe_rub"], 4),
                    "ref_mae_rub": round(rt["mae_rub"], 4),
                })
            rows.append(row)
    return rows


def stage_a_benchmark_rows(res: RunResult,
                           dates: Sequence[str]) -> List[Dict]:
    """Эталон: сколько движений в день и что механически достижимо."""
    rows = []
    for d in dates:
        moves = res.moves_by_date.get(d, [])
        refs = [m["reference"] for m in moves if m.get("reference")]
        rows.append({
            "date": d,
            "moves_ge_1pct": len(moves),
            "moves_ge_06pct": len(res.moves_sens.get(0.006, {}).get(d, [])),
            "moves_ge_15pct": len(res.moves_sens.get(0.015, {}).get(d, [])),
            "ideal_sum_rub": round(sum(m["size_rub"] for m in moves), 4),
            "realistic_sum_rub": round(sum(r["net_rub"] for r in refs), 4),
            "avg_move_pct": round(100 * sum(m["size_pct"] for m in moves)
                                  / len(moves), 3) if moves else None,
            "avg_duration_min": round(sum(m["duration_min"] for m in moves)
                                      / len(moves), 1) if moves else None,
            "avg_part_passed_at_ref_entry": round(
                sum(r["part_passed_at_entry"] for r in refs) / len(refs), 4)
            if refs else None,
            "avg_ref_capture_pct": round(100 * sum(
                r["net_rub"] / max(m["size_rub"], 1e-9)
                for m, r in zip(moves, refs) if r.get("net_rub") is not None
            ) / max(len(refs), 1), 2) if refs else None,
        })
    return rows


# ---------------------------------------------------------------------------
# Привязка сделок к движениям (этапы F и 14)
# ---------------------------------------------------------------------------

def _find_move_for_trade(trade: Dict,
                         moves: List[Dict]) -> Optional[Dict]:
    """Движение, к которому относится вход: содержит время входа или
    начинается в пределах 15 минут после него."""
    t = datetime.fromisoformat(trade["entry_time"])
    best = None
    for m in moves:
        st, en = m["start_time"], m["end_time"]
        if st <= t <= en + timedelta(minutes=1):
            best = m
            break
        if 0 <= (st - t).total_seconds() <= 15 * 60:
            if best is None or st < best["start_time"]:
                best = m
    return best


def annotate_trades_with_moves(res: RunResult) -> None:
    for name, trades in res.trades.items():
        for tr in trades:
            moves = res.moves_by_date.get(tr["date"], [])
            m = _find_move_for_trade(tr, moves)
            if not m:
                tr.update({"move_start": None, "move_size_pct": None,
                           "move_capture_pct": None,
                           "part_of_move_passed_pct": None,
                           "entry_delay_from_move_sec": None})
                continue
            t_ent = datetime.fromisoformat(tr["entry_time"])
            t_sig = datetime.fromisoformat(tr["signal_time"])
            size = m["high"] - m["low"]
            tr["move_start"] = m["start_time"].strftime("%H:%M")
            tr["move_size_pct"] = round(m["size_pct"], 5)
            tr["part_of_move_passed_pct"] = round(
                (tr["entry_price"] - m["low"]) / size, 4) if size > 0 else None
            tr["entry_delay_from_move_sec"] = int(
                (t_ent - m["start_time"]).total_seconds())
            tr["signal_delay_sec"] = int(
                (t_sig - m["start_time"]).total_seconds())
            if size > 0 and m.get("reference"):
                # доля движения, захваченная сделкой, относительно эталона
                tr["move_capture_pct"] = round(
                    tr["net_rub"] / max(size, 1e-9), 4)
            else:
                tr["move_capture_pct"] = None


# ---------------------------------------------------------------------------
# Контроль V3: вызов существующего тестера как «чёрного ящика»
# ---------------------------------------------------------------------------

V3_VARIANTS = (
    ("V3_D_noADX", "D", "NONE"),
    ("V3_C_ADX_A", "C", "ADX"),
    ("V3_D_ADX_A", "D", "ADX"),
)


def run_v3_controls(periods: Dict[str, List[str]], repo_root: Path,
                    out_root: Path, python_exe: str,
                    progress: Optional[Callable[[str], None]] = None
                    ) -> Dict[str, Dict]:
    """Прогнать существующий V3 по периодам. Возвращает:
    {период: {"comparison": [строки], "trades": [строки], "rejects": [строки]}}.
    V3 не изменяется; запускается как подпроцесс со своим конфигом.
    """
    import subprocess
    results: Dict[str, Dict] = {}
    for phase, dates in periods.items():
        if not dates:
            continue
        out_dir = out_root / ("v3_control_%s" % phase.lower())
        # Идемпотентность: готовые результаты не пересчитываются.
        if (out_dir / "comparison.csv").is_file() and \
                (out_dir / "trades.csv").is_file():
            if progress:
                progress("V3 контроль, период %s: уже рассчитан." % phase)
            results[phase] = {
                "comparison": _read_csv_rows(out_dir / "comparison.csv"),
                "trades": _read_csv_rows(out_dir / "trades.csv"),
                "rejects": _read_csv_rows(out_dir / "rejected_entries.csv"),
            }
            continue
        cmd = [python_exe, str(repo_root / "vkco_strategy_tester_v3.py"),
               "--skip-selection", "--select-stop", "BST",
               "--dates"] + list(dates) + [
               "--filter-sets", "NONE", "ADX", "--adx-modes", "ADX_A",
               "--entries", "C", "D", "--output", str(out_dir)]
        if progress:
            progress("V3 контроль, период %s (%d дней)..." % (phase,
                                                              len(dates)))
        proc = subprocess.run(cmd, cwd=str(repo_root),
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise RuntimeError("V3 упал (%s): %s" % (
                phase, proc.stdout[-2000:] + proc.stderr[-2000:]))
        comp = _read_csv_rows(out_dir / "comparison.csv")
        trades = _read_csv_rows(out_dir / "trades.csv")
        rejects = _read_csv_rows(out_dir / "rejected_entries.csv")
        results[phase] = {"comparison": comp, "trades": trades,
                          "rejects": rejects}
    return results


def _read_csv_rows(path: Path) -> List[Dict]:
    if not path.is_file():
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def v3_control_metrics(v3_res: Dict[str, Dict],
                      n_days_by_phase: Optional[Dict[str, int]] = None
                      ) -> List[Dict]:
    """Строки сравнения для контрольных вариантов V3 (из его trades.csv).

    Метрики считаются той же функцией compute_metrics, что и для моделей
    лаборатории: сравнение на равных. Фаза ALL — объединение периодов.
    """
    from vkco_engine import MSK as _MSK

    def conv(rows: List[Dict]) -> List[Dict]:
        out = []
        for t in rows:
            if t.get("phase") != "MAIN":
                continue
            try:
                entry = datetime.fromisoformat(t["entry_time"])
                exit_ = datetime.fromisoformat(t["exit_time"])
                hold = (exit_ - entry).total_seconds() / 60.0
            except Exception:
                hold = 0.0
            net = _f(t.get("net_pnl_per_share"))
            gross = _f(t.get("gross_pnl_per_share"))
            comm = (_f(t.get("commission_buy")) or 0.0) + \
                (_f(t.get("commission_sell")) or 0.0)
            out.append({
                "date": t.get("date"), "entry_price": _f(t.get(
                    "entry_price")) or 0.0,
                "net_rub": net if net is not None else 0.0,
                "gross_rub": gross if gross is not None else 0.0,
                "commission_rub": comm, "slippage_rub": 0.0,
                "hold_min": hold, "mfe_rub": 0.0, "mae_rub": 0.0,
                "exit_reason": t.get("exit_reason") or "",
                "be_active": t.get("be_active") == "True",
                "ts_active": t.get("ts_active") == "True",
            })
        return out

    rows: List[Dict] = []
    for ru, entry_mode, fset in V3_VARIANTS:
        per_phase: Dict[str, List[Dict]] = {}
        for phase, data in v3_res.items():
            sel = [t for t in data["trades"]
                   if t.get("entry_mode") == entry_mode
                   and t.get("filter_set") == fset
                   and t.get("phase") == "MAIN"]
            per_phase[phase] = conv(sel)
        if not per_phase:
            continue
        hyp = ("существующий V3: БСТ+МСТ+MACD, вход %s, фильтр %s"
               % (entry_mode, fset))
        all_trades: List[Dict] = []
        for ph in ("IS", "CV", "FINAL"):
            all_trades.extend(per_phase.get(ph, []))
        for ph, ts in list(per_phase.items()) + [("ALL", all_trades)]:
            nd = (n_days_by_phase or {}).get(ph, len(ts) and 1 or 1)
            nd = nd or 1
            m = compute_metrics(ts, nd)
            rows.append({
                "strategy": ru, "group": "V3_control", "phase": ph,
                "hypothesis": hyp,
                "trades": m["trades"],
                "trades_closed": m["trades"],
                "trades_per_day": m["trades_per_day"],
                "win_rate": m["win_rate"], "net_rub": m["net"],
                "net": m["net"], "net_pct": m.get("net_pct"),
                "profit_factor": m["profit_factor"],
                "max_drawdown": m["max_drawdown"],
                "avg_win": m["avg_win"], "avg_loss": m["avg_loss"],
                "signals": None,
                "exits_initial_sl": m["exits_initial_sl"],
                "exits_breakeven": m["exits_breakeven_stop"],
                "exits_trailing": m["exits_trailing_stop"],
                "exits_session_end": m["exits_session_end"],
                "avg_hold_min": m.get("avg_hold_min"),
                "days_no_trades": m.get("days_no_trades"),
                "max_drawdown_pct": m.get("max_drawdown_pct"),
                "avg_mfe_rub": None, "avg_mae_rub": None,
                "total_commission": m.get("total_commission"),
                "total_slippage": m.get("total_slippage"),
                "best": m.get("best"), "worst": m.get("worst"),
            })
    return rows


def _f(x) -> Optional[float]:
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Запись CSV (UTF-8 BOM, как в V3)
# ---------------------------------------------------------------------------

def write_csv(path: Path, rows: List[Dict],
              fields: Optional[Sequence[str]] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        if fields is None:
            fields = []
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            csv.DictWriter(f, fieldnames=list(fields)).writeheader()
        return
    if fields is None:
        seen: List[str] = []
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.append(k)
        fields = seen
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _fmt_val(r.get(k)) for k in fields})


def _fmt_val(v):
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, datetime):
        return v.isoformat()
    return v


# ---------------------------------------------------------------------------
# Каталог стратегий по этапам
# ---------------------------------------------------------------------------

# Базовый стоп для этапа C: 3.0*ATR(1m) ~ 0.3% — сопоставимо с
# расстоянием до линии БСТ в V3 и выше круговых расходов (0.14%),
# чтобы стоп не находился внутри рыночного шума.
BASE_RISK_SL = {"type": "atr", "mult": 3.0}
BASE_RISK_BE = {"enabled": True, "activation": 0.0050, "stop_level": 0.0014}
BASE_RISK_TS = {"type": "pct", "activation": 0.0050, "offset": 0.0040,
                "step": 0.0100}


def stage_c_specs() -> List[StrategySpec]:
    """Этап C: простые модели входа с единой базовой моделью риска."""
    def mk(name, hyp, entry, filters=None):
        return StrategySpec(name=name, hypothesis=hyp, tag="C",
                            entry=entry, filters=filters or {},
                            sl=dict(BASE_RISK_SL), be=dict(BASE_RISK_BE),
                            ts=dict(BASE_RISK_TS))
    return [
        mk("C1_range_breakout",
           "Пробой максимума предыдущих 20 минут; вход тиковым стоп-ордером "
           "на уровне", {"type": "breakout_tick", "lookback": 20}),
        mk("C2_early_momentum",
           "Ранний импульс: ROC(5) >= +0.25%, закрытие в верхней трети "
           "свечи, цена выше VWAP", {"type": "momentum"}),
        mk("C3_st10_flip",
           "Переключение быстрого SuperTrend(10,3) вверх на закрытии свечи",
           {"type": "st10_flip"}),
        mk("C4_ema_cross",
           "Пересечение EMA9 выше EMA20 при растущей EMA20",
           {"type": "ema_cross"}),
        mk("C5_macd_hist",
           "Гистограмма MACD пересекает ноль вверх",
           {"type": "macd_hist"}),
        mk("C6_breakout_volume",
           "Пробой 20-минутного максимума при повышенном объёме "
           "(rel_vol >= 1.5)", {"type": "breakout_tick", "lookback": 20},
           {"vol_min": 1.5}),
        mk("C7_vwap_reclaim",
           "Возврат цены выше VWAP с повышенной активностью",
           {"type": "vwap_reclaim", "vol_min": 1.3}),
        mk("C8_pullback_ema",
           "Откат к EMA20 в восходящем тренде и рост от неё",
           {"type": "pullback_ema"}),
    ]


def lab_v3_port_spec(entry_mode: str = "D",
                     filters: Optional[dict] = None,
                     require_mst: bool = True, require_macd: bool = True,
                     warmup: str = "daily",
                     name_suffix: str = "") -> StrategySpec:
    """Порт базовой последовательности V3 на закрытиях свечей.

    Приближение для анализа воронки и задержек (точный контроль — сам V3).
    Варианты require_mst/require_macd=False отвечают на вопрос ТЗ §12:
    можно ли отказаться от одного из подтверждений.
    """
    parts = ["LAB_V3_PORT", entry_mode]
    if not require_mst:
        parts.append("noMST")
    if not require_macd:
        parts.append("noMACD")
    if warmup == "global":
        parts.append("gwarm")
    name = "_".join(parts) + name_suffix
    hyp = ("Порт V3 (БСТ+МСТ+MACD, вход %s%s%s%s) на закрытиях свечей"
           % (entry_mode,
              ", без МСТ" if not require_mst else "",
              ", без MACD" if not require_macd else "",
              ", прогрев сквозной" if warmup == "global" else ""))
    return StrategySpec(
        name=name, tag="V3PORT", hypothesis=hyp,
        entry={"type": "v3_sequence", "entry_mode": entry_mode,
               "warmup": warmup, "warmup_bars": 150,
               "pullback": 0.0015, "timeout_sec": 300,
               "require_mst": require_mst, "require_macd": require_macd},
        filters=filters or {},
        sl={"type": "bst_line"}, be=dict(BASE_RISK_BE),
        ts=dict(BASE_RISK_TS))


def sequence_variant_specs() -> List[StrategySpec]:
    """Варианты последовательности V3: что мешает входу (§12, §18 ТЗ)."""
    return [
        lab_v3_port_spec("D"),
        lab_v3_port_spec("D", require_mst=False, name_suffix="_V"),
        lab_v3_port_spec("D", require_macd=False, name_suffix="_V"),
        lab_v3_port_spec("D", require_mst=False, require_macd=False,
                         name_suffix="_V"),
        lab_v3_port_spec("D", warmup="global", name_suffix="_V"),
        lab_v3_port_spec("A", name_suffix="_V"),
    ]


def stage_d_filter_specs(base: StrategySpec) -> List[StrategySpec]:
    """Этап D: база + по одному фильтру (последовательное подключение)."""
    fl = [
        ("RSI_min50", {"rsi_min": 50.0}),
        ("RSI_band", {"rsi_band": (50.0, 70.0)}),
        ("ADX_A25", {"adx_min": 25.0}),
        ("ADX_rising20", {"adx_rising": 20.0}),
        ("VWAP_above", {"vwap_above": 1}),
        ("EMA200_above", {"ema200_above": 1}),
        ("ATR_expansion", {"atr_expansion": 1.0}),
        ("Volume_min13", {"vol_min": 1.3}),
        ("Body_min50", {"body_min": 0.5}),
    ]
    out = []
    for name, f in fl:
        s = StrategySpec(
            name="%s+%s" % (base.name, name), tag="D",
            hypothesis=base.hypothesis + " + фильтр %s" % name,
            entry=dict(base.entry), filters=f,
            sl=dict(base.sl), be=dict(base.be), ts=dict(base.ts))
        out.append(s)
    return out


def stage_e_specs() -> List[StrategySpec]:
    """Этап E: защита от ложных пробоев на пробойной модели."""
    def mk(name, hyp, entry, filters=None):
        return StrategySpec(name=name, hypothesis=hyp, tag="E", entry=entry,
                            filters=filters or {}, sl=dict(BASE_RISK_SL),
                            be=dict(BASE_RISK_BE), ts=dict(BASE_RISK_TS))
    return [
        mk("E0_base_tick", "База: тиковый пробой 20-минутного максимума",
           {"type": "breakout_tick", "lookback": 20}),
        mk("E1_confirm_close", "Пробой с подтверждением: закрытие бара выше "
           "уровня", {"type": "breakout_confirm", "lookback": 20}),
        mk("E2_confirm_body", "Подтверждение + тело свечи >= 50% и закрытие "
           "в верхней части", {"type": "breakout_confirm", "lookback": 20},
           {"body_min": 0.5, "clv_min": 0.7}),
        mk("E3_confirm_volume", "Подтверждение + относительный объём >= 1.5",
           {"type": "breakout_confirm", "lookback": 20}, {"vol_min": 1.5}),
        mk("E4_confirm_exceed", "Подтверждение + превышение уровня минимум "
           "на 0.1%", {"type": "breakout_confirm", "lookback": 20},
           {"min_exceed": 0.001}),
        mk("E5_retest", "Пробой, затем откат к уровню и рост от него",
           {"type": "breakout_retest", "lookback": 20}),
        mk("E6_confirm_vwap", "Подтверждение + цена выше VWAP",
           {"type": "breakout_confirm", "lookback": 20}, {"vwap_above": 1}),
        mk("E7_confirm_chop", "Подтверждение + не более 2 переворотов БСТ "
           "за 3 часа", {"type": "breakout_confirm", "lookback": 20},
           {"st_flips_max": 2}),
        mk("E8_confirm_range", "Подтверждение + ширина диапазона >= 0.4% "
           "(пробой не из сжатия)", {"type": "breakout_confirm",
                                     "lookback": 20},
           {"range_min_pct": 0.004}),
    ]


def stage_g_specs(entry: dict) -> List[StrategySpec]:
    """Этап G: варианты защиты/выхода на одной и той же модели входа."""
    out = []
    def mk(name, hyp, sl=None, be=None, ts=None, imp=None):
        out.append(StrategySpec(
            name=name, tag="G", hypothesis=hyp, entry=dict(entry),
            sl=sl or dict(BASE_RISK_SL),
            be=be or dict(BASE_RISK_BE), ts=ts or dict(BASE_RISK_TS),
            impulse_exit=imp or {}))
    # Первоначальный стоп.
    mk("G_sl_atr12", "Стоп 1.2*ATR (база)")
    mk("G_sl_bst", "Стоп по линии БСТ", sl={"type": "bst_line"})
    mk("G_sl_ll3", "Стоп по минимуму 3 баров", sl={"type": "ll3"})
    mk("G_sl_fixed08", "Стоп -0.8%", sl={"type": "fixed", "pct": 0.008})
    mk("G_sl_range_mid", "Стоп по середине диапазона 20 баров",
       sl={"type": "range_mid"})
    # Безубыток.
    mk("G_be_off", "Без безубытка", be={"enabled": False})
    mk("G_be_08", "BE: активация +0.8%, уровень +0.14%",
       be={"enabled": True, "activation": 0.0080, "stop_level": 0.0014})
    mk("G_be_05_03", "BE: активация +0.5%, уровень +0.3%",
       be={"enabled": True, "activation": 0.0050, "stop_level": 0.0030})
    # Трейлинг.
    mk("G_ts_off", "Без трейлинга", ts={"type": "none"})
    mk("G_ts_pct_tight", "Трейлинг 0.3% без шага",
       ts={"type": "pct", "activation": 0.0050, "offset": 0.0030,
           "step": None})
    mk("G_ts_pct_06", "Трейлинг 0.6%, шаг 1%",
       ts={"type": "pct", "activation": 0.0050, "offset": 0.0060,
           "step": 0.0100})
    mk("G_ts_atr25", "Трейлинг 2.5*ATR без шага",
       ts={"type": "atr", "activation": 0.0050, "mult": 2.5, "step": None})
    mk("G_ts_follow_st10", "Сопровождение по линии БСТ",
       ts={"type": "pct", "activation": 0.0050, "offset": 0.0040,
           "step": 0.0100, "follow": "st10"})
    mk("G_ts_follow_ema20", "Сопровождение по EMA20",
       ts={"type": "pct", "activation": 0.0050, "offset": 0.0040,
           "step": 0.0100, "follow": "ema20"})
    mk("G_ts_follow_ll3", "Сопровождение по минимумам 3 баров",
       ts={"type": "pct", "activation": 0.0050, "offset": 0.0040,
           "step": 0.0100, "follow": "ll3"})
    # Выход по ослаблению импульса.
    mk("G_imp_macd", "Выход при гистограмме MACD < 0",
       imp={"type": "macd_down"})
    mk("G_imp_rsi", "Выход при RSI < 55 после RSI > 60",
       imp={"type": "rsi_weak", "rsi_min": 55.0})
    mk("G_imp_ema9", "Выход при закрытии ниже EMA9 два бара подряд",
       imp={"type": "ema9_loss", "bars": 2})
    mk("G_imp_vwap", "Выход при потере VWAP два бара подряд",
       imp={"type": "vwap_loss", "bars": 2})
    mk("G_imp_ll3", "Выход при пробое минимума 3 баров",
       imp={"type": "ll3_break"})
    # Комбинации.
    mk("G_comb_sl_be", "SL + только BE (без TS)",
       ts={"type": "none"})
    mk("G_comb_sl_ts", "SL + только TS (без BE)",
       be={"enabled": False})
    mk("G_comb_ts_macd", "SL + BE + TS + выход по MACD",
       imp={"type": "macd_down"})
    mk("G_comb_ts_vwap", "SL + BE + TS + выход при потере VWAP",
       imp={"type": "vwap_loss", "bars": 2})
    return out


def stage_h_specs(base: StrategySpec) -> List[StrategySpec]:
    """Этап H: ограниченный однофакторный подбор вокруг базы."""
    out = []
    def var(name, desc=None, **changes):
        entry = dict(base.entry)
        sl = dict(base.sl)
        be = dict(base.be)
        ts = dict(base.ts)
        filters = dict(base.filters)
        if "lookback" in changes:
            entry["lookback"] = changes["lookback"]
        if "vol_min" in changes:
            filters["vol_min"] = changes["vol_min"]
        if "ts_offset" in changes:
            ts["offset"] = changes["ts_offset"]
        if "be_act" in changes:
            be["activation"] = changes["be_act"]
        if "ts_act" in changes:
            ts["activation"] = changes["ts_act"]
        out.append(StrategySpec(
            name="%s_H_%s" % (base.name, name), tag="H",
            hypothesis=base.hypothesis + " [%s]" % (desc or name),
            entry=entry, filters=filters, sl=sl, be=be, ts=ts))
    var("lookback12", "lookback=12", lookback=12)
    var("lookback30", "lookback=30", lookback=30)
    var("vol_min13", "vol_min=1.3", vol_min=1.3)
    var("vol_min20", "vol_min=2.0", vol_min=2.0)
    var("ts_offset03", "ts_offset=0.3%", ts_offset=0.0030)
    var("ts_offset06", "ts_offset=0.6%", ts_offset=0.0060)
    var("be_act04", "be_act=0.4%", be_act=0.0040)
    var("be_act08", "be_act=0.8%", be_act=0.0080)
    var("ts_act04", "ts_act=0.4%", ts_act=0.0040)
    var("ts_act08", "ts_act=0.8%", ts_act=0.0080)
    return out


# ---------------------------------------------------------------------------
# Сводные строки по периодам
# ---------------------------------------------------------------------------

def period_of(date: str, periods: Dict[str, List[str]]) -> str:
    for ph in (SPLIT_IS, SPLIT_CV, SPLIT_FINAL):
        if date in periods.get(ph, []):
            return ph
    return "ALL"


def strategy_rows_for_csv(res: RunResult, specs: List[StrategySpec],
                          periods: Dict[str, List[str]]) -> List[Dict]:
    """Сводные строки (strategy, period, все метрики) для ранжирования."""
    rows = []
    for s in specs:
        trades = res.trades.get(s.name, [])
        by_ph: Dict[str, List[Dict]] = {ph: [] for ph in periods}
        by_ph["ALL"] = trades
        for t in trades:
            by_ph.setdefault(period_of(t["date"], periods), []).append(t)
        for ph, ts in by_ph.items():
            nd = len(periods.get(ph, [])) if ph != "ALL" else res.n_days
            m = compute_metrics(ts, nd)
            row = {"strategy": s.name, "group": s.tag, "phase": ph,
                   "hypothesis": s.hypothesis}
            for k, v in m.items():
                row[k] = v
            row["signals"] = res.counters.get(s.name, {}).get("signals", 0)
            rows.append(row)
    return rows


def counterfactual_filter_rows(base_trades: List[Dict],
                               filter_specs: List[StrategySpec],
                               res: RunResult,
                               periods: Dict[str, List[str]]) -> List[Dict]:
    """indicator_comparison.csv: блокировка входов фильтром по одному.

    Контрфакт: блокируются те сделки базы, у которых на входе фильтр не
    прошёл (значения зафиксированы в момент входа). Отдельно — полный
    последовательный прогон с фильтром.
    """
    rows = []
    for fs in filter_specs:
        blocked, passed = [], []
        for t in base_trades:
            snap = {k: v for k, v in t.items()
                    if k in ("rsi14", "adx14", "adx_prev1", "rel_vol",
                             "atr_pct", "atr_pct_avg20", "body_ratio",
                             "clv", "range20_pct", "vwap", "close",
                             "ema200", "st_flips_3h", "up_shadow_ratio",
                             "hh20")}
            if check_filters(fs.filters, snap) is None:
                passed.append(t)
            else:
                blocked.append(t)
        seq = res.trades.get(fs.name, [])
        for ph, label in ((SPLIT_IS, SPLIT_IS), ("ALL", "ALL")):
            nd = len(periods.get(ph, [])) if ph != "ALL" else res.n_days
            base_ph = [t for t in base_trades
                       if ph == "ALL" or period_of(t["date"], periods) == ph]
            blk = [t for t in blocked
                   if ph == "ALL" or period_of(t["date"], periods) == ph]
            seq_ph = [t for t in seq
                      if ph == "ALL" or period_of(t["date"], periods) == ph]
            base_m = compute_metrics(base_ph, nd)
            seq_m = compute_metrics(seq_ph, nd)
            prevented = -sum(t["net_rub"] for t in blk if t["net_rub"] <= 0)
            lost = sum(t["net_rub"] for t in blk if t["net_rub"] > 0)
            rows.append({
                "filter": fs.name.split("+", 1)[1], "phase": label,
                "base_trades": base_m["trades"],
                "blocked_trades": len(blk),
                "blocked_share_pct": round(100 * len(blk) / max(
                    len(base_ph), 1), 1),
                "blocked_losers": sum(1 for t in blk if t["net_rub"] <= 0),
                "blocked_winners": sum(1 for t in blk if t["net_rub"] > 0),
                "prevented_loss_rub": round(prevented, 4),
                "lost_profit_rub": round(lost, 4),
                "counterfactual_net_rub": round(base_m["net"] - sum(
                    t["net_rub"] for t in blk), 4),
                "sequential_trades": seq_m["trades"],
                "sequential_net_rub": round(seq_m["net"], 4),
                "sequential_pf": seq_m["profit_factor"],
                "sequential_dd": round(seq_m["max_drawdown"], 4),
                "sequential_wr": seq_m["win_rate"],
                "base_net_rub": round(base_m["net"], 4),
                "net_effect_sequential_rub": round(
                    seq_m["net"] - base_m["net"], 4),
            })
    return rows


# ---------------------------------------------------------------------------
# Этап E: строки сравнения защитных механизмов
# ---------------------------------------------------------------------------

def _match_trades(a: Dict, b_list: List[Dict]) -> Optional[Dict]:
    """Найти в b_list сделку того же дня с близким временем входа."""
    ta = datetime.fromisoformat(a["entry_time"])
    best = None
    for b in b_list:
        if b["date"] != a["date"]:
            continue
        tb = datetime.fromisoformat(b["entry_time"])
        dt = abs((tb - ta).total_seconds())
        if dt <= 180 and (best is None or dt < best[0]):
            best = (dt, b)
    return best[1] if best else None


def stage_e_rows(res: RunResult, specs: List[StrategySpec],
                 periods: Dict[str, List[str]]) -> List[Dict]:
    """false_breakout_analysis.csv: каждый механизм против базы E0.

    Ложный пробой — сделка базы с выходом по первоначальному стопу.
    Настоящее движение — сделка базы с чистым результатом >= +0.3% цены.
    """
    base_name = "E0_base_tick"
    base = res.trades.get(base_name, [])
    rows = []
    for s in specs:
        if s.name == base_name:
            continue
        trs = res.trades.get(s.name, [])
        for ph in (SPLIT_IS, "ALL"):
            base_ph = [t for t in base
                       if ph == "ALL" or period_of(t["date"], periods) == ph]
            trs_ph = [t for t in trs
                      if ph == "ALL" or period_of(t["date"], periods) == ph]
            if not base_ph and not trs_ph:
                continue
            kept = []
            filtered_fb = 0
            filtered_good = 0
            prevented = 0.0
            lost = 0.0
            delays = []
            for bt in base_ph:
                mt = _match_trades(bt, trs_ph)
                is_fb = bt["exit_reason"] == "INITIAL_SL"
                is_good = bt["net_pct"] >= 0.003
                if mt is None:
                    # сделка базы не прошла механизм
                    if is_fb:
                        filtered_fb += 1
                        prevented += -bt["net_rub"]
                    elif is_good:
                        filtered_good += 1
                        lost += bt["net_rub"]
                else:
                    kept.append(bt)
                    delays.append((datetime.fromisoformat(mt["entry_time"])
                                   - datetime.fromisoformat(
                                       bt["entry_time"])).total_seconds())
            nd = len(periods.get(ph, [])) if ph != "ALL" else res.n_days
            m = compute_metrics(trs_ph, nd)
            bm = compute_metrics(base_ph, nd)
            rows.append({
                "mechanism": s.name, "phase": ph,
                "hypothesis": s.hypothesis,
                "base_trades": bm["trades"], "variant_trades": m["trades"],
                "filtered_false_breakouts": filtered_fb,
                "filtered_true_moves": filtered_good,
                "prevented_loss_rub": round(prevented, 4),
                "lost_profit_rub": round(lost, 4),
                "avg_entry_delay_sec": round(sum(delays) / len(delays), 1)
                if delays else None,
                "variant_net_rub": round(m["net"], 4),
                "variant_pf": m["profit_factor"],
                "variant_dd": round(m["max_drawdown"], 4),
                "variant_wr": m["win_rate"],
                "base_net_rub": round(bm["net"], 4),
                "net_effect_rub": round(m["net"] - bm["net"], 4),
            })
    return rows


# ---------------------------------------------------------------------------
# Этап F: задержки входа и воронка сигналов
# ---------------------------------------------------------------------------

def stage_f_delay_rows(res: RunResult, specs: List[StrategySpec],
                       v3_trades: Optional[List[Dict]] = None
                       ) -> List[Dict]:
    """entry_delay_analysis.csv: по каждой сделке — задержка относительно
    начала движения и пройденная часть движения."""
    rows = []
    for s in specs:
        for t in res.trades.get(s.name, []):
            if not t.get("move_start"):
                continue
            rows.append({
                "strategy": s.name, "date": t["date"],
                "move_start": t["move_start"],
                "signal_time": t["signal_time"],
                "entry_time": t["entry_time"],
                "signal_delay_sec": t.get("signal_delay_sec"),
                "entry_delay_sec": t.get("entry_delay_from_move_sec"),
                "entry_delay_min": round(
                    (t.get("entry_delay_from_move_sec") or 0) / 60.0, 1),
                "part_of_move_passed_pct": t.get("part_of_move_passed_pct"),
                "move_size_pct": t.get("move_size_pct"),
                "move_capture_pct": t.get("move_capture_pct"),
                "net_rub": round(t["net_rub"], 4),
                "net_pct": round(t["net_pct"], 6),
            })
    if v3_trades:
        for t in v3_trades:
            d = t.get("date")
            mv = t.get("_move")
            if not mv:
                continue
            rows.append({
                "strategy": t.get("_label", "V3"), "date": d,
                "move_start": mv["start_time"].strftime("%H:%M"),
                "signal_time": t.get("signal_time"),
                "entry_time": t.get("entry_time"),
                "signal_delay_sec": t.get("_signal_delay"),
                "entry_delay_sec": t.get("_entry_delay"),
                "entry_delay_min": round((t.get("_entry_delay") or 0)
                                         / 60.0, 1),
                "part_of_move_passed_pct": t.get("_part_passed"),
                "move_size_pct": round(mv["size_pct"], 5),
                "move_capture_pct": t.get("_capture"),
                "net_rub": _f(t.get("net_pnl_per_share")),
                "net_pct": None,
            })
    return rows


def move_confirmation_lags(res: RunResult
                           ) -> Tuple[List[Dict], List[Dict]]:
    """Задержки БСТ/МСТ/MACD относительно начала движений.

    Для каждого движения (>=1%) — через сколько минут после его начала
    впервые выполнилось каждое условие, и какое из них пришло последним
    к моменту готовности всех трёх. Только исследовательская разметка.
    """
    lag_rows: List[Dict] = []
    last_rows: List[Dict] = []
    for d in sorted(res.day_rows):
        rows = res.day_rows[d]
        moves = res.moves_by_date.get(d, [])
        for m in moves:
            start_idx = m["start_idx"]
            end_time = m["end_time"]
            first = {"bst": None, "mst": None, "macd": None}
            t0 = m["start_time"]
            for k in range(start_idx, min(len(rows), start_idx + 240)):
                r = rows[k]
                if r is None:
                    continue
                if r["minute"] > end_time + timedelta(minutes=30):
                    break
                if first["bst"] is None and r.get("st10_dir") == 1:
                    first["bst"] = (r["minute"] - t0).total_seconds() / 60
                if first["mst"] is None and r.get("st20_dir") == 1:
                    first["mst"] = (r["minute"] - t0).total_seconds() / 60
                if first["macd"] is None and (r.get("macd_hist") or 0) > 0:
                    first["macd"] = (r["minute"] - t0).total_seconds() / 60
                if all(v is not None for v in first.values()):
                    break
            lag_rows.append({
                "date": d, "move_start": t0.strftime("%H:%M"),
                "move_pct": round(m["size_pct"], 5),
                "bst_lag_min": first["bst"],
                "mst_lag_min": first["mst"],
                "macd_lag_min": first["macd"],
                "any_lag_min": min(x for x in first.values()
                                  if x is not None) if any(
                    v is not None for v in first.values()) else None,
                "all_lag_min": max(first.values()) if all(
                    v is not None for v in first.values()) else None,
            })
            ready = {k: v for k, v in first.items() if v is not None}
            if ready:
                bottleneck = max(ready, key=ready.get)
                last_rows.append({
                    "date": d, "move_start": t0.strftime("%H:%M"),
                    "bottleneck": bottleneck,
                    "never_ready": sum(1 for v in first.values()
                                       if v is None),
                })
    return lag_rows, last_rows


def signal_funnel_rows(res: RunResult, v3_rejects: Dict[str, List[Dict]]
                       ) -> List[Dict]:
    """signal_funnel.csv: воронка от потенциальных движений до сделок."""
    rows = []
    counters = res.counters.get("LAB_V3_PORT_D", {})
    n_days = res.n_days
    moves_total = sum(len(v) for v in res.moves_by_date.values())
    bf = counters.get("blocked_filter", {})
    rows.append({
        "stage": "potential_moves_ge1pct", "count": moves_total,
        "per_day": round(moves_total / max(n_days, 1), 2),
        "note": "движения >= 1% (этап A)"})
    rows.append({"stage": "bst_flips_up_signals", "count":
                 counters.get("signals", 0) + bf.get("NO_MST", 0)
                 + bf.get("NO_MACD", 0),
                 "per_day": round((counters.get("signals", 0)
                                   + bf.get("NO_MST", 0)
                                   + bf.get("NO_MACD", 0))
                                  / max(n_days, 1), 2),
                 "note": "перевороты БСТ вверх"})
    for reason in ("NO_MST", "NO_MACD"):
        rows.append({"stage": "blocked_" + reason, "count": bf.get(reason, 0),
                     "per_day": round(bf.get(reason, 0) / max(n_days, 1), 2),
                     "note": "нет разрешения МСТ/MACD на перевороте БСТ"})
    rows.append({"stage": "blocked_warmup_bars", "count":
                 counters.get("blocked_warmup", 0),
                 "per_day": None,
                 "note": "бары, пропущенные из-за прогрева 150 минут в "
                         "начале каждого дня (порт V3)"})
    rows.append({"stage": "sequence_signals", "count":
                 counters.get("signals", 0),
                 "per_day": round(counters.get("signals", 0)
                                  / max(n_days, 1), 2),
                 "note": "полный сигнал БСТ+МСТ+MACD (порт лаборатории)"})
    rows.append({"stage": "pullback_timeout_cancelled", "count":
                 counters.get("timeout_cancels", 0),
                 "per_day": round(counters.get("timeout_cancels", 0)
                                  / max(n_days, 1), 2),
                 "note": "сигнал истёк по тайм-ауту отката/сбросу"})
    for reason, cnt in sorted(bf.items()):
        if reason in ("NO_MST", "NO_MACD"):
            continue
        rows.append({"stage": "blocked_" + reason, "count": cnt,
                     "per_day": round(cnt / max(n_days, 1), 2),
                     "note": "фильтр входа"})
    rows.append({"stage": "lab_port_trades", "count":
                 len(res.trades.get("LAB_V3_PORT_D", [])),
                 "per_day": round(len(res.trades.get("LAB_V3_PORT_D", []))
                                  / max(n_days, 1), 2),
                 "note": "сделки порта V3 (лабораторная модель)"})
    for phase, rej in v3_rejects.items():
        reasons: Dict[str, int] = {}
        for r in rej:
            for why in (r.get("reasons") or "").split(";"):
                why = why.strip()
                if why:
                    reasons[why] = reasons.get(why, 0) + 1
        for why, cnt in sorted(reasons.items(), key=lambda p: -p[1]):
            rows.append({"stage": "V3_%s_reject_%s" % (phase, why),
                         "count": cnt,
                         "per_day": round(cnt / max(
                             len({x.get('date') for x in rej}), 1), 2),
                         "note": "отклонения реального V3, период %s"
                                 % phase})
    return rows


def blocked_candidate_rows(base_trades: List[Dict],
                          blocked: List[Tuple[str, Dict]]) -> List[Dict]:
    """blocked_candidates.csv: виртуальное моделирование заблокированных
    входов (независимые гипотетические сделки, НЕ часть результата)."""
    rows = []
    for reason, t in blocked:
        rows.append({
            "reason": reason, "date": t["date"],
            "entry_time": t["entry_time"],
            "entry_price": t["entry_price"],
            "virtual_net_rub": round(t["net_rub"], 4),
            "virtual_exit_reason": t["exit_reason"],
            "would_be_winner": t["net_rub"] > 0,
        })
    return rows


# ---------------------------------------------------------------------------
# Этап G: сравнение выходов и анализ трейлинга
# ---------------------------------------------------------------------------

def stage_g_rows(res: RunResult, specs: List[StrategySpec],
                 periods: Dict[str, List[str]]) -> List[Dict]:
    """exit_comparison.csv: метрики + качество удержания прибыли."""
    rows = []
    for s in specs:
        trades = res.trades.get(s.name, [])
        for ph in (SPLIT_IS, "ALL"):
            ts = [t for t in trades
                  if ph == "ALL" or period_of(t["date"], periods) == ph]
            nd = len(periods.get(ph, [])) if ph != "ALL" else res.n_days
            m = compute_metrics(ts, nd)
            # Удержание: доля MFE, реализованная в среднем; преждевременные
            # выходы (после выхода цена выросла ещё минимум на 0.5%).
            util = None
            if ts:
                utils = [t["net_rub"] / t["mfe_rub"] for t in ts
                         if t.get("mfe_rub", 0) > 0.001]
                util = (sum(utils) / len(utils)) if utils else None
            rows.append({
                "exit_variant": s.name, "phase": ph,
                "hypothesis": s.hypothesis,
                "trades": m["trades"], "trades_per_day": m["trades_per_day"],
                "net_rub": round(m["net"], 4) if m["net"] else 0.0,
                "net_pct": round(m["net_pct"], 6) if m.get("net_pct")
                else None,
                "pf": m["profit_factor"], "wr": m["win_rate"],
                "dd_rub": round(m["max_drawdown"], 4),
                "avg_hold_min": round(m["avg_hold_min"], 1)
                if m["avg_hold_min"] is not None else None,
                "exits_sl": m["exits_initial_sl"],
                "exits_be": m["exits_breakeven_stop"],
                "exits_ts": m["exits_trailing_stop"],
                "exits_session": m["exits_session_end"],
                "exits_impulse": m["exits_impulse"],
                "avg_mfe_rub": round(m["avg_mfe_rub"], 4)
                if m.get("avg_mfe_rub") is not None else None,
                "mfe_utilization": round(util, 4) if util is not None
                else None,
            })
    return rows


def trailing_analysis_rows(res: RunResult, specs: List[StrategySpec],
                           day_cache: Optional[DayCache] = None,
                           data_dir: Optional[Path] = None
                           ) -> List[Dict]:
    """trailing_analysis.csv: по сделкам выбранных моделей — активация
    BE/TS, отданная прибыль, преждевременные выходы."""
    rows = []
    for s in specs:
        for t in res.trades.get(s.name, []):
            # Преждевременный выход: после выхода цена выросла ещё на 0.5%.
            premature = None
            if day_cache is not None and data_dir is not None:
                try:
                    day = day_cache.get(t["date"],
                                        find_tick_file(Path(data_dir),
                                                       t["date"]))
                    ex = datetime.fromisoformat(t["exit_time"])
                    future_max = None
                    for b in day.batches:
                        if b.ts <= ex:
                            continue
                        if (b.ts - ex).total_seconds() > 30 * 60:
                            break
                        future_max = b.mx if future_max is None \
                            else max(future_max, b.mx)
                    if future_max is not None:
                        premature = future_max >= t["exit_price"] * 1.005
                except Exception:
                    premature = None
            rows.append({
                "strategy": s.name, "date": t["date"],
                "entry_time": t["entry_time"],
                "exit_time": t["exit_time"], "exit_reason": t["exit_reason"],
                "net_rub": round(t["net_rub"], 4),
                "mfe_rub": round(t.get("mfe_rub", 0.0), 4),
                "mae_rub": round(t.get("mae_rub", 0.0), 4),
                "giveback_rub": round(t.get("giveback_rub", 0.0), 4),
                "be_active": t["be_active"], "ts_active": t["ts_active"],
                "hold_min": round(t.get("hold_min", 0.0), 1),
                "exit_after_move_continued": premature,
            })
    return rows


# ---------------------------------------------------------------------------
# Walk-forward проверка
# ---------------------------------------------------------------------------

#: заранее фиксированное правило выбора (никакой подгонки под тест)
SELECTION_MIN_TRADES = 20


def select_best_spec(specs: List[StrategySpec],
                     res: RunResult,
                     dates: Sequence[str],
                     min_trades: int = SELECTION_MIN_TRADES
                     ) -> Optional[str]:
    """Правило выбора: максимум net на периода-выборке при количестве
    сделок >= min_trades и Profit Factor > 1.0."""
    best_name = None
    best_net = None
    for s in specs:
        ts = [t for t in res.trades.get(s.name, []) if t["date"] in dates]
        m = compute_metrics(ts, len(dates))
        if m["trades"] < min_trades:
            continue
        if m["profit_factor"] is not None and m["profit_factor"] <= 1.0:
            continue
        if best_net is None or m["net"] > best_net:
            best_net = m["net"]
            best_name = s.name
    return best_name


def walk_forward_rows(candidates: List[StrategySpec], res: RunResult,
                      folds: Sequence[Tuple[str, List[str], List[str]]]
                      ) -> List[Dict]:
    """walk-forward: (номер, train_dates, test_dates).

    Правило выбора фиксировано (select_best_spec), финальный период
    (SPLIT_FINAL) в свёртки не входит. Дни не перемешиваются.
    """
    rows = []
    for fold_no, train_dates, test_dates in folds:
        if not train_dates or not test_dates:
            continue
        chosen = select_best_spec(candidates, res, train_dates,
                                   min_trades=10)
        row = {"fold": fold_no,
               "train_days": len(train_dates),
               "train_range": "%s..%s" % (train_dates[0], train_dates[-1]),
               "test_days": len(test_dates),
               "test_range": "%s..%s" % (test_dates[0], test_dates[-1]),
               "chosen_strategy": chosen or "-"}
        for label, dates_ in (("train", train_dates), ("test", test_dates)):
            if chosen:
                ts = [t for t in res.trades.get(chosen, [])
                      if t["date"] in dates_]
                m = compute_metrics(ts, len(dates_))
                row[label + "_trades"] = m["trades"]
                row[label + "_net_rub"] = round(m["net"], 4)
                row[label + "_pf"] = m["profit_factor"]
                row[label + "_wr"] = m["win_rate"]
                row[label + "_dd"] = round(m["max_drawdown"], 4)
            else:
                row[label + "_trades"] = 0
                row[label + "_net_rub"] = 0.0
                row[label + "_pf"] = None
                row[label + "_wr"] = None
                row[label + "_dd"] = 0.0
        rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# Визуализация (опционально: matplotlib, если установлен)
# ---------------------------------------------------------------------------

def _init_matplotlib():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.font_manager as fm
        fm.fontManager.addfont(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        import matplotlib.pyplot as plt
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
        return plt
    except Exception:
        return None


def chart_trade_example(day: DayData, dr: DayRows, trade: Dict,
                         out_path: Path, title: str = "") -> bool:
    """График дня с одной сделкой: свечи, EMA20, VWAP, линия БСТ,
    вход/выход, первоначальный SL и уровни BE/TS."""
    plt = _init_matplotlib()
    if plt is None:
        return False
    try:
        import matplotlib.dates as mdates
        bars = day.bars
        t0 = datetime.fromisoformat(trade["entry_time"]) - timedelta(
            minutes=90)
        t1 = datetime.fromisoformat(trade["exit_time"]) + timedelta(
            minutes=90)
        fig, ax = plt.subplots(figsize=(12, 5.5), constrained_layout=True)
        xs = [b["minute"] for b in bars]
        for b in bars:
            if b["minute"] < t0 or b["minute"] > t1:
                continue
            x = b["minute"]
            o, c = b["open"], b["close"]
            if o is None or c is None:
                o = c = b["close"] or (b["high"] + b["low"]) / 2
            up = c >= o
            color = "#2e7d32" if up else "#c62828"
            ax.vlines(x, b["low"], b["high"], color=color, lw=0.6)
            ax.bar(x, max(abs(c - o), 1e-9), bottom=min(o, c), width=0.0006,
                   color=color, alpha=0.9)
        # Индикаторы.
        tx = [r["minute"] for r in dr.rows if r is not None]
        for key, lbl, color in (("ema20", "EMA20", "#1565c0"),
                                ("vwap", "VWAP", "#6a1b9a"),
                                ("st10_line", "линия БСТ", "#ef6c00")):
            ys = [r[key] for r in dr.rows
                  if r is not None and r.get(key) is not None]
            if ys:
                ax.plot(tx[-len(ys):], ys, lw=1.0, color=color, label=lbl)
        # Сделка.
        et = datetime.fromisoformat(trade["entry_time"])
        xt = datetime.fromisoformat(trade["exit_time"])
        ax.axvline(et, color="#1b5e20", ls=":", lw=1.2)
        ax.axvline(xt, color="#b71c1c", ls=":", lw=1.2)
        ax.plot([et], [trade["entry_price"]], marker="^", ms=11,
                color="#1b5e20", ls="none", label="вход")
        ax.plot([xt], [trade["exit_price"]], marker="v", ms=11,
                color="#b71c1c", ls="none",
                label="выход (%s)" % trade["exit_reason"])
        ax.hlines(trade["initial_stop"], et, xt, colors="#b71c1c",
                  linestyles="--", lw=1.1, label="первоначальный SL")
        if trade.get("be_active"):
            ax.hlines(trade["entry_price"], et, xt, colors="#f9a825",
                      linestyles=":", lw=1.0, label="BE активирован")
        ax.set_title("%s  %s  вход %.2f -> выход %.2f, %.2f руб/акц" % (
            title, trade["date"], trade["entry_price"],
            trade["exit_price"], trade["net_rub"]), fontsize=10)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        ax.legend(loc="upper left", fontsize=8, ncols=3)
        ax.grid(alpha=0.25)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=110)
        plt.close(fig)
        return True
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return False


def chart_equity(trades_by_strategy: Dict[str, List[Dict]], out_path: Path,
                 title: str = "Кумулятивный результат, руб/акц") -> bool:
    plt = _init_matplotlib()
    if plt is None:
        return False
    try:
        fig, ax = plt.subplots(figsize=(10, 5), constrained_layout=True)
        for name, trades in trades_by_strategy.items():
            xs = [datetime.fromisoformat(t["entry_time"]) for t in trades]
            ys = []
            acc = 0.0
            for t in trades:
                acc += t["net_rub"]
                ys.append(acc)
            if xs:
                ax.plot(xs, ys, lw=1.4, marker="o", ms=3, label=name)
        ax.axhline(0, color="#666", lw=0.8)
        ax.set_title(title, fontsize=10)
        ax.legend(fontsize=8)
        ax.grid(alpha=0.25)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=110)
        plt.close(fig)
        return True
    except Exception:
        return False


def chart_monthly_net(monthly_rows: List[Dict], out_path: Path) -> bool:
    """Помесячный чистый результат нескольких стратегий."""
    plt = _init_matplotlib()
    if plt is None:
        return False
    try:
        strategies = sorted({r["strategy"] for r in monthly_rows})
        months = sorted({r["month"] for r in monthly_rows})
        if not months:
            return False
        width = 0.8 / max(len(strategies), 1)
        fig, ax = plt.subplots(figsize=(10, 5), constrained_layout=True)
        for k, st in enumerate(strategies):
            xs, ys = [], []
            for mth in months:
                v = next((r["net_rub"] for r in monthly_rows
                          if r["strategy"] == st and r["month"] == mth), 0.0)
                xs.append(months.index(mth) + k * width)
                ys.append(v)
            ax.bar(xs, ys, width=width * 0.9, label=st)
        ax.axhline(0, color="#666", lw=0.8)
        ax.set_xticks(range(len(months)))
        ax.set_xticklabels(months, fontsize=8)
        ax.set_title("Чистый результат по месяцам, руб/акц", fontsize=10)
        ax.legend(fontsize=8)
        ax.grid(alpha=0.25, axis="y")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=110)
        plt.close(fig)
        return True
    except Exception:
        return False


def chart_funnel(funnel_rows: List[Dict], out_path: Path) -> bool:
    plt = _init_matplotlib()
    if plt is None:
        return False
    try:
        rows = [r for r in funnel_rows
                if not r["stage"].startswith("V3_")][:8]
        if not rows:
            return False
        fig, ax = plt.subplots(figsize=(10, 5), constrained_layout=True)
        labels = [r["stage"] for r in rows][::-1]
        vals = [r["count"] for r in rows][::-1]
        ax.barh(labels, vals, color="#1565c0")
        for y, v in enumerate(vals):
            ax.text(v, y, " %d" % v, va="center", fontsize=8)
        ax.set_title("Воронка сигналов (порт V3, все дни)", fontsize=10)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=110)
        plt.close(fig)
        return True
    except Exception:
        return False

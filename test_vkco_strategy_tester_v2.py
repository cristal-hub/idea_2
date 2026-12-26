# -*- coding: utf-8 -*-
"""Автоматические тесты vkco_strategy_tester_v2 (раздел 22 ТЗ).

Только стандартная библиотека. Запуск:
    py -3.11 -m unittest test_vkco_strategy_tester_v2.py
или
    py -3.11 -m unittest test_vkco_strategy_tester_v2 -v

Тесты используют небольшие синтетические наборы с заранее известным
результатом; интеграционные тесты помечены skipUnless и требуют наличие
реальных тиковых данных в data/ticks_tbank (они входят в репозиторий).
"""

import json
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, time as dtime, timezone
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import vkco_strategy_tester_v2 as v2
from vkco_engine import Tick, IntrabarEngine, load_ticks

UTC = timezone.utc
ROOT = Path(_HERE)
TICK_1027 = ROOT / "data" / "ticks_tbank" / "VKCO_ticks_2026-10-27.csv"
TICK_1209 = ROOT / "data" / "ticks_tbank" / "VKCO_ticks_2026-12-09.csv"


# ---------------------------------------------------------------------------
# Помощники
# ---------------------------------------------------------------------------

def make_cfg(**overrides):
    cfg = v2.load_config(None)
    for key, value in overrides.items():
        if key == "filters":
            for fname, fvals in value.items():
                cfg["filters"][fname].update(fvals)
        else:
            cfg[key] = value
    v2._validate_config(cfg)
    return cfg


def rec(ts_str, price, *, bst_dir=1, bst_line=99.0, bar_open=100.0, bar_low=99.5,
        warmed=True, bse=True, mst_up=False, mst_down=False,
        macd_up=False, macd_down=False, bst_up=False):
    """Синтетический элемент записанного потока (как в RecorderEngine)."""
    ts = datetime.fromisoformat(ts_str).replace(tzinfo=UTC)
    local = ts.replace(tzinfo=None) + timedelta(hours=3)
    return (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up,
            bst_dir, bst_line, bar_open, bar_low, warmed, bse, local)


def armed_stream(signal_ts="2026-01-05T07:00:00", price=100.0,
                 bar_open=100.0, bar_low=99.5, bst_line=99.0,
                 after=None, signal_price=None):
    """Минимальный поток, приводящий к сигналу: MACD up -> MST up -> BST up."""
    base = signal_ts
    t0 = datetime.fromisoformat(base).replace(tzinfo=UTC)
    t1, t2, t3 = t0 + timedelta(seconds=1), t0 + timedelta(seconds=2), t0 + timedelta(seconds=3)
    stream = [
        rec(t0.isoformat(), signal_price if signal_price is not None else price,
            macd_up=True, bar_open=bar_open, bar_low=bar_low, bst_dir=1, bst_line=bst_line),
        rec(t1.isoformat(), price, mst_up=True, bar_open=bar_open, bar_low=bar_low,
            bst_dir=1, bst_line=bst_line),
        rec(t2.isoformat(), price, bst_up=True, bst_dir=1, bst_line=bst_line,
            bar_open=bar_open, bar_low=bar_low),
    ]
    if after:
        stream.extend(after(t3))
    return stream


def run_stream(stream, entry="A", stop="BST", cfg=None, series=None, vwap=None,
               filter_set="NONE", active=(), tf="5m", date="2026-01-05"):
    cfg = cfg or make_cfg()
    ctx = v2.EngineContext(cfg)
    return v2.MatrixReplay(ctx, entry, stop, filter_set, active, tf, date,
                           series, vwap).run(stream)


def candle(end_msk, close, high=None, low=None, close_known=True):
    return {
        "date": end_msk.strftime("%Y-%m-%d"),
        "start_min": 0,
        "end": end_msk,
        "open": close, "high": high if high is not None else close,
        "low": low if low is not None else close,
        "close": close, "volume": 100,
        "open_known": True, "close_known": close_known,
        "n_ticks": 1, "n_batches": 1, "n_ambiguous_batches": 0,
    }


def filter_cfg(**over):
    """Компактная конфигурация фильтров для быстрых синтетических проверок."""
    overrides = dict(over)
    user_filters = overrides.pop("filters", {})
    base = {
        "ema": {"fast": 2, "slow": 3, "mode": "price_above_ema200", "warmup_min": 3},
        "rsi": {"period": 3, "min": 50, "max": 70},
        "adx": {"period": 3, "min": 25},
    }
    for name, values in user_filters.items():
        base[name].update(values)
    return make_cfg(filters=base, **overrides)


# ---------------------------------------------------------------------------
# 1. Вариант A без известного открытия свечи (главный баг старого тестера)
# ---------------------------------------------------------------------------

class TestVariantAWithoutSignalOpen(unittest.TestCase):
    STREAM = armed_stream(bar_open=None, bst_line=99.0, after=lambda t3: [
        rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
    ])

    def test_a_bst_opens_without_signal_open(self):
        result = run_stream(self.STREAM, entry="A", stop="BST")
        self.assertEqual(result.signals, 1)
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(len(result.rejects), 0)
        trade = result.trades[0]
        self.assertEqual(trade["entry_mode"], "A")
        self.assertEqual(trade["stop_mode"], "BST")
        self.assertIsNone(trade["signal_open"])  # открытие неизвестно — пусто, не ноль
        self.assertAlmostEqual(trade["initial_stop"], 99.0)

    def test_open_stops_rejected_with_unknown_open(self):
        for stop in ("OPEN", "OPEN_MINUS_002", "OPEN_MINUS_005"):
            result = run_stream(self.STREAM, entry="A", stop=stop)
            self.assertEqual(result.signals, 1, stop)
            self.assertEqual(len(result.trades), 0, stop)
            self.assertEqual(len(result.rejects), 1, stop)
            self.assertEqual(result.rejects[0]["reasons"], v2.R_UNKNOWN_SIGNAL_OPEN, stop)

    def test_signal_open_recorded_when_known(self):
        stream = armed_stream(bar_open=100.0, bar_low=99.5, after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="OPEN")
        self.assertEqual(len(result.trades), 1)
        self.assertAlmostEqual(result.trades[0]["signal_open"], 100.0)


# ---------------------------------------------------------------------------
# 2. Стоп не ниже цены входа; неизвестный источник стопа
# ---------------------------------------------------------------------------

class TestInvalidStop(unittest.TestCase):
    def test_open_stop_not_below_entry_is_rejected(self):
        # Вход по 99.0 при открытии сигнальной свечи 100.0 -> стоп 100 >= fill.
        stream = armed_stream(bar_open=100.0, after=lambda t3: [
            rec(t3.isoformat(), 99.0, bst_dir=1, bst_line=98.0),
        ])
        result = run_stream(stream, entry="A", stop="OPEN")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_INVALID_STOP)
        self.assertAlmostEqual(result.rejects[0]["entry_price_would_be"], 99.0 * (1 + 0.0002))
        self.assertAlmostEqual(result.rejects[0]["initial_stop_would_be"], 100.0)

    def test_stop_equal_to_fill_is_rejected(self):
        # Стоп ровно равен цене входа (заполнение с проскальзыванием вверх).
        price = 100.0
        fill = price * 1.0002
        open_price = fill  # стоп = fill -> запрещено
        stream = armed_stream(bar_open=open_price, after=lambda t3: [
            rec(t3.isoformat(), price, bst_dir=1, bst_line=98.0),
        ])
        result = run_stream(stream, entry="A", stop="OPEN")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_INVALID_STOP)

    def test_bst_stop_unknown_source_is_rejected(self):
        # Линия БСТ недоступна на тике входа -> стоп не подставляется.
        stream = armed_stream(bst_line=None, after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=None),
        ])
        result = run_stream(stream, entry="A", stop="BST")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_INVALID_STOP_UNKNOWN)


# ---------------------------------------------------------------------------
# 3. Варианты B/C/D: откат, последующий рост, тайм-аут, сбросы
# ---------------------------------------------------------------------------

class TestPullbackModes(unittest.TestCase):
    def _pullback_stream(self, dip):
        """Сигнал по 100.0, рост до пика 100.5, откат до dip, затем рост.
        Откат от пика: (100.5 - dip) / 100.5."""
        def after(t3):
            return [
                rec(t3.isoformat(), 100.5, bst_dir=1, bst_line=99.0),                     # пик
                rec((t3 + timedelta(seconds=1)).isoformat(), dip, bst_dir=1, bst_line=99.0),   # дно отката
                rec((t3 + timedelta(seconds=2)).isoformat(), dip + 0.05, bst_dir=1, bst_line=99.0),  # рост -> вход
                rec((t3 + timedelta(seconds=3)).isoformat(), dip, bst_dir=1, bst_line=99.0),
            ]
        return armed_stream(signal_ts="2026-01-05T07:00:00", price=100.0, after=after)

    def test_b_enters_after_pullback_and_rise(self):
        # Откат 0.0995% >= 0.05% (B), но < 0.10% (C): входит только B.
        result = run_stream(self._pullback_stream(100.4), entry="B", stop="BST")
        self.assertEqual(len(result.trades), 1)
        trade = result.trades[0]
        self.assertAlmostEqual(trade["entry_price"], 100.45 * (1 + 0.0002), places=6)
        self.assertAlmostEqual(trade["signal_time"],
                               datetime(2026, 1, 5, 7, 0, 2, tzinfo=UTC).isoformat())

    def test_c_requires_deeper_pullback(self):
        # Откат 0.0995% недостаточен для C (0.10%) — входа нет.
        result = run_stream(self._pullback_stream(100.4), entry="C", stop="BST")
        self.assertEqual(len(result.trades), 0)

    def test_c_enters_on_0_15pct_pullback(self):
        # Откат 0.1492% >= 0.10% (C), но < 0.15% (D): входит C, не входит D.
        result_c = run_stream(self._pullback_stream(100.35), entry="C", stop="BST")
        self.assertEqual(len(result_c.trades), 1)
        self.assertAlmostEqual(result_c.trades[0]["entry_price"], 100.4 * (1 + 0.0002), places=6)
        result_d = run_stream(self._pullback_stream(100.35), entry="D", stop="BST")
        self.assertEqual(len(result_d.trades), 0)

    def test_d_enters_on_deepest_pullback(self):
        result = run_stream(self._pullback_stream(100.2), entry="D", stop="BST")
        self.assertEqual(len(result.trades), 1)
        self.assertAlmostEqual(result.trades[0]["entry_price"], 100.25 * (1 + 0.0002), places=6)

    def test_timeout_5min_cancels_waiting_bcd(self):
        def after(t3):
            # Единственный тик после сигнала приходит через 301 секунду.
            return [rec((t3 + timedelta(seconds=301)).isoformat(), 100.4,
                        bst_dir=1, bst_line=99.0)]
        for mode in ("B", "C", "D"):
            result = run_stream(armed_stream(after=after), entry=mode, stop="BST")
            self.assertEqual(len(result.trades), 0, mode)
            self.assertEqual(result.rejects[-1]["reasons"], v2.R_TIMEOUT_5MIN, mode)
        # Для A и E тайм-аута нет: A входит на первом же тике.
        result = run_stream(armed_stream(after=after), entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)

    def test_timeout_boundary_300s_still_allows_entry(self):
        def after(t3):
            return [rec((t3 + timedelta(seconds=299)).isoformat(), 100.4,
                        bst_dir=1, bst_line=99.0)]
        result = run_stream(armed_stream(after=after), entry="B", stop="BST")
        # Отката не было, вход не состоялся, но и тайм-аут не наступил.
        self.assertEqual(len(result.trades), 0)
        reasons = [r["reasons"] for r in result.rejects]
        self.assertNotIn(v2.R_TIMEOUT_5MIN, reasons)

    def test_permission_reset_cancels_waiting_entry(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 101.0, bst_dir=1, bst_line=99.0, mst_down=True),
                rec((t3 + timedelta(seconds=1)).isoformat(), 100.8, bst_dir=1, bst_line=99.0),
                rec((t3 + timedelta(seconds=2)).isoformat(), 100.2, bst_dir=1, bst_line=99.0),
                rec((t3 + timedelta(seconds=3)).isoformat(), 100.3, bst_dir=1, bst_line=99.0),
            ]
        result = run_stream(armed_stream(after=after), entry="B", stop="BST")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_PERMISSION_RESET)

    def test_bst_down_cancels_waiting_entry(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 101.0, bst_dir=1, bst_line=99.0),
                rec((t3 + timedelta(seconds=1)).isoformat(), 100.2, bst_dir=-1, bst_line=101.5),
                rec((t3 + timedelta(seconds=2)).isoformat(), 100.3, bst_dir=1, bst_line=99.0),
            ]
        result = run_stream(armed_stream(after=after), entry="B", stop="BST")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_BST_DOWN)

    def test_session_end_cancels_waiting_entry(self):
        def after(t3):
            # Тик после 22:59 МСК (19:59 UTC) при активном ожидании.
            return [rec("2026-01-05T19:59:30", 100.4, bst_dir=1, bst_line=99.0, bse=False)]
        stream = armed_stream(signal_ts="2026-01-05T07:00:00", after=after)
        result = run_stream(stream, entry="B", stop="BST")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[-1]["reasons"], v2.R_SESSION_END)

    def test_waiting_signal_not_carried_to_next_day(self):
        # Поток одного дня заканчивается — ожидание не переносится (per-day прогоны).
        result = run_stream(armed_stream(), entry="B", stop="BST")
        self.assertEqual(len(result.trades), 0)


# ---------------------------------------------------------------------------
# 4. Вариант E: вход около минимума сигнальной свечи
# ---------------------------------------------------------------------------

class TestEntryE(unittest.TestCase):
    def test_e_enters_within_threshold(self):
        # low сигнальной свечи 99.5, порог 0.10% -> максимум 99.5*1.001 = 99.5995.
        stream = armed_stream(bar_low=99.5, after=lambda t3: [
            rec(t3.isoformat(), 99.55, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="E", stop="BST")
        self.assertEqual(len(result.trades), 1)
        self.assertAlmostEqual(result.trades[0]["entry_price"], 99.55 * 1.0002, places=6)

    def test_e_cancelled_when_distance_exceeded(self):
        stream = armed_stream(bar_low=99.5, after=lambda t3: [
            rec(t3.isoformat(), 99.75, bst_dir=1, bst_line=99.0),  # > 99.5995
        ])
        result = run_stream(stream, entry="E", stop="BST")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[0]["reasons"], v2.R_DISTANCE_FROM_LOW)

    def test_e_threshold_is_configurable(self):
        cfg = make_cfg(entry_e_max_dist_pct=0.005)  # 0.5%
        stream = armed_stream(bar_low=99.5, after=lambda t3: [
            rec(t3.isoformat(), 99.75, bst_dir=1, bst_line=99.0),  # <= 99.5*1.005
        ])
        result = run_stream(stream, entry="E", stop="BST", cfg=cfg)
        self.assertEqual(len(result.trades), 1)


# ---------------------------------------------------------------------------
# 5. Двойные входы и повторное использование сигнала
# ---------------------------------------------------------------------------

class TestNoDoubleEntry(unittest.TestCase):
    def test_no_second_entry_while_position_open(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),               # вход A
                # Позиция открыта: новые армирования игнорируются.
                rec((t3 + timedelta(seconds=1)).isoformat(), 101.0, bst_dir=1,
                    bst_line=99.0, bst_up=True, mst_up=True, macd_up=True),
                rec((t3 + timedelta(seconds=2)).isoformat(), 102.0, bst_dir=1,
                    bst_line=99.0, bst_up=True),
            ]
        result = run_stream(armed_stream(after=after), entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(len(result.rejects), 0)

    def test_second_signal_while_waiting_is_skipped(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
                # Второе армирование при активном ожидании варианта B.
                rec((t3 + timedelta(seconds=1)).isoformat(), 100.5, bst_dir=1,
                    bst_line=99.0, bst_up=True, mst_up=True, macd_up=True),
            ]
        result = run_stream(armed_stream(after=after), entry="B", stop="BST")
        self.assertEqual(result.signals, 2)
        skipped = [r for r in result.rejects if r["reasons"] == v2.R_SECOND_SIGNAL]
        self.assertEqual(len(skipped), 1)

    def test_new_signal_after_exit_requires_full_rearm(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),    # вход
                rec((t3 + timedelta(seconds=1)).isoformat(), 99.0, bst_dir=1,
                    bst_line=99.0),                                      # выход по SL
                # BST up без свежих MST/MACD разрешений (они сброшены выходом).
                rec((t3 + timedelta(seconds=2)).isoformat(), 100.0, bst_dir=1,
                    bst_line=99.0, bst_up=True),
            ]
        result = run_stream(armed_stream(after=after), entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)  # только первая сделка
        self.assertEqual(result.trades[0]["exit_reason"], v2.EXIT_INITIAL_BST_SL)


# ---------------------------------------------------------------------------
# 6. SL / Breakeven / Trailing / конец сессии (механика базового движка)
# ---------------------------------------------------------------------------

class TestPositionGuard(unittest.TestCase):
    def _position(self):
        return {
            "entry_price": 100.0, "stop_price": 99.0,
            "stop_type": v2.EXIT_INITIAL_BST_SL,
            "entry_commission": 100.0 * 0.0005,
            "be_active": False, "be_stop_price": None,
            "ts_active": False, "trail_peak_price": None,
            "trail_step_anchor": None, "trail_next_step_price": None,
        }

    def setUp(self):
        self.guard = v2.PositionGuard(v2.EngineContext(make_cfg()))

    def test_initial_sl_exit(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        reason = self.guard.manage(pos, ts, 98.9)
        self.assertEqual(reason, v2.EXIT_INITIAL_BST_SL)
        self.assertAlmostEqual(pos["exit_price"], 98.9 * (1 - 0.0002))
        exit_fill = 98.9 * (1 - 0.0002)
        gross = exit_fill - 100.0
        self.assertAlmostEqual(pos["net_pnl_per_share"],
                               gross - pos["entry_commission"] - exit_fill * 0.0005)

    def test_be_activates_and_raises_stop(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        reason = self.guard.manage(pos, ts, 100.0 * 1.0030)  # +0.30%
        self.assertIsNone(reason)
        self.assertTrue(pos["be_active"])
        self.assertAlmostEqual(pos["stop_price"], 100.0 * 1.0014)
        self.assertEqual(pos["stop_type"], v2.EXIT_BREAKEVEN)

    def test_be_not_checked_on_activation_tick(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        self.guard.manage(pos, ts, 100.0 * 1.0030)  # BE активирован
        ts2 = ts + timedelta(seconds=1)
        reason = self.guard.manage(pos, ts2, 100.0 * 1.0013)  # ниже BE-стопа
        self.assertEqual(reason, v2.EXIT_BREAKEVEN)

    def test_trailing_activates_and_ratchets(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        self.guard.manage(pos, ts, 100.0 * 1.0040)
        self.assertTrue(pos["ts_active"])
        first_stop = pos["stop_price"]
        # Шаг +0.50% от якоря: 100.4 -> 100.4*1.005 = 100.902
        self.guard.manage(pos, ts + timedelta(seconds=1), 100.4 * 1.005)
        expected = 100.4 * 1.005 * (1 - 0.0040)
        self.assertAlmostEqual(pos["stop_price"], expected)
        self.assertGreaterEqual(pos["stop_price"], first_stop)
        self.assertEqual(pos["stop_type"], v2.EXIT_TRAILING)

    def test_trailing_never_lowers_stop(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        self.guard.manage(pos, ts, 100.40)
        self.guard.manage(pos, ts + timedelta(seconds=1), 100.40 * 1.005)
        raised = pos["stop_price"]
        self.guard.manage(pos, ts + timedelta(seconds=2), 100.45)
        self.assertAlmostEqual(pos["stop_price"], raised)

    def test_session_end_close_with_slippage_once(self):
        pos = self._position()
        ts = datetime(2026, 1, 5, 19, 59, 5, tzinfo=UTC)  # 22:59:05 МСК
        self.guard.close_session_end(pos, ts, 101.0)
        self.assertEqual(pos["exit_reason"], v2.EXIT_SESSION_END)
        self.assertAlmostEqual(pos["exit_price"], 101.0 * (1 - 0.0002))
        self.assertAlmostEqual(pos["commission_sell"], 101.0 * (1 - 0.0002) * 0.0005)

    def test_replay_closes_position_at_session_end_tick(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),  # вход
                rec("2026-01-05T19:59:02", 100.5, bst_dir=1, bst_line=99.0, bse=False),
            ]
        stream = armed_stream(signal_ts="2026-01-05T07:00:00", after=after)
        result = run_stream(stream, entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)
        self.assertEqual(result.trades[0]["exit_reason"], v2.EXIT_SESSION_END)
        self.assertAlmostEqual(result.trades[0]["exit_price"], 100.5 * (1 - 0.0002))


# ---------------------------------------------------------------------------
# 7. Фильтры на момент фактического входа
# ---------------------------------------------------------------------------

class TestFiltersAtEntry(unittest.TestCase):
    def _series(self, candles, cfg):
        series = v2.TFIndicatorSeries(5, cfg)
        series.feed_candles(candles)
        return series

    def test_not_ready_ema_blocks_entry(self):
        cfg = filter_cfg()
        # 2 закрытые свечи < warmup_min=3
        series = self._series([candle(mk(9, 55), 100.0), candle(mk(9, 56), 100.1)], cfg)
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg,
                            series=series, active=("EMA",), filter_set="EMA")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[-1]["reasons"], v2.R_EMA_NOT_READY)

    def test_ema_pass_and_fail(self):
        cfg = filter_cfg()
        # closes 100,100,100 -> EMA3 = 100; цена входа 100.0 > 100? нет — равно.
        # Возьмём closes 99,99,99: EMA3=99, вход 100 -> проходит.
        candles = [candle(mk(9, 55), 99.0), candle(mk(9, 56), 99.0), candle(mk(9, 57), 99.0)]
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg,
                            series=self._series(candles, cfg), active=("EMA",), filter_set="EMA")
        self.assertEqual(len(result.trades), 1)
        self.assertAlmostEqual(result.trades[0]["ema200"], 99.0)
        # Теперь EMA200 = 100.5 выше цены входа 100.0 -> EMA_FILTER_FAILED.
        candles2 = [candle(mk(9, 55), 100.5), candle(mk(9, 56), 100.5), candle(mk(9, 57), 100.5)]
        result2 = run_stream(stream, entry="A", stop="BST", cfg=cfg,
                             series=self._series(candles2, cfg), active=("EMA",), filter_set="EMA")
        self.assertEqual(len(result2.trades), 0)
        self.assertEqual(result2.rejects[-1]["reasons"], v2.R_EMA_FILTER_FAILED)

    def test_ema50_above_ema200_mode(self):
        cfg = filter_cfg(filters={"ema": {"mode": "ema50_above_ema200"}})
        # EMA2 выше EMA3 и цена выше EMA3 -> проход при цене 101.0.
        candles = [candle(mk(9, 55), 100.0), candle(mk(9, 56), 100.0),
                   candle(mk(9, 57), 101.0), candle(mk(9, 58), 101.0)]
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 101.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg,
                            series=self._series(candles, cfg), active=("EMA",), filter_set="EMA")
        self.assertEqual(len(result.trades), 1)
        # Инверсия: EMA2 ниже EMA3 -> отказ.
        candles2 = [candle(mk(9, 55), 101.0), candle(mk(9, 56), 101.0),
                    candle(mk(9, 57), 100.0), candle(mk(9, 58), 100.0)]
        result2 = run_stream(stream, entry="A", stop="BST", cfg=cfg,
                             series=self._series(candles2, cfg), active=("EMA",), filter_set="EMA")
        self.assertEqual(len(result2.trades), 0)
        self.assertEqual(result2.rejects[-1]["reasons"], v2.R_EMA_FILTER_FAILED)
        # EMA50 записывается в журнал, даже когда режим использует только EMA200.
        self.assertIsNotNone(result.trades[0]["ema50"])

    def test_rsi_windows(self):
        cfg = filter_cfg()
        # RSI(3): дельты +1,+1,-1,0,0 -> avg_gain=2/3, avg_loss=1/3 -> RSI=66.67 в окне (50;70].
        closes_up = [100.0, 101.0, 102.0, 101.0, 101.0, 101.0]
        series = self._series([candle(mk(9, 50 + i), c) for i, c in enumerate(closes_up)], cfg)
        snap = series.snapshot_at(mk(9, 59))
        rsi_value = snap["rsi"]
        self.assertAlmostEqual(rsi_value, 100.0 - 100.0 / (1.0 + 2.0), places=8)
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 101.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=("RSI",), filter_set="RSI")
        self.assertEqual(len(result.trades), 1)
        self.assertAlmostEqual(result.trades[0]["rsi14"], rsi_value, places=6)
        # RSI = 50 ровно -> RSI_TOO_LOW (условие строго >50).
        flat = [100.0, 100.0, 101.0, 100.0, 100.0]  # дельты 0,+1,-1,0 -> RSI=50
        series2 = self._series([candle(mk(9, 50 + i), c) for i, c in enumerate(flat)], cfg)
        snap2 = series2.snapshot_at(mk(9, 59))
        self.assertAlmostEqual(snap2["rsi"], 50.0, places=6)
        result2 = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series2,
                             active=("RSI",), filter_set="RSI")
        self.assertEqual(len(result2.trades), 0)
        self.assertEqual(result2.rejects[-1]["reasons"], v2.R_RSI_TOO_LOW)
        # RSI > 70 -> RSI_TOO_HIGH.
        rising = [100.0 + i for i in range(6)]
        series3 = self._series([candle(mk(9, 50 + i), c) for i, c in enumerate(rising)], cfg)
        result3 = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series3,
                             active=("RSI",), filter_set="RSI")
        self.assertEqual(len(result3.trades), 0)
        self.assertEqual(result3.rejects[-1]["reasons"], v2.R_RSI_TOO_HIGH)

    def test_rsi_not_ready_blocks(self):
        cfg = filter_cfg()
        series = self._series([candle(mk(9, 55), 100.0)], cfg)  # 1 свеча < period+1
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=("RSI",), filter_set="RSI")
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[-1]["reasons"], v2.R_RSI_NOT_READY)

    def test_vwap_volume_weighted_and_not_ready(self):
        cfg = filter_cfg()
        rows = [
            (datetime(2026, 1, 5, 4, 0, 0, tzinfo=UTC), 100.0, 1),
            (datetime(2026, 1, 5, 4, 0, 1, tzinfo=UTC), 104.0, 3),
        ]
        vwap = v2.VwapDay(rows)
        # VWAP = (100*1 + 104*3)/4 = 103.0
        self.assertAlmostEqual(vwap.at(rows[1][0]), 103.0)
        self.assertIsNone(vwap.at(datetime(2026, 1, 5, 3, 59, 0, tzinfo=UTC)))
        # Цена ниже VWAP -> отказ; выше -> проход.
        snap = None
        vals, reasons = v2.evaluate_filters(("VWAP",), 102.0, rows[1][0], snap, vwap, cfg)
        self.assertEqual(reasons, [v2.R_VWAP_FILTER_FAILED])
        vals, reasons = v2.evaluate_filters(("VWAP",), 104.0, rows[1][0], snap, vwap, cfg)
        self.assertEqual(reasons, [])
        empty = v2.VwapDay([])
        vals, reasons = v2.evaluate_filters(("VWAP",), 104.0, rows[1][0], snap, empty, cfg)
        self.assertEqual(reasons, [v2.R_VWAP_NOT_READY])

    def test_vwap_resets_by_session(self):
        day1 = [(datetime(2026, 1, 5, 4, 0, tzinfo=UTC), 100.0, 1)]
        day2 = [(datetime(2026, 1, 6, 4, 0, tzinfo=UTC), 50.0, 1)]
        v1 = v2.VwapDay(day1).at(day1[0][0])
        v2_ = v2.VwapDay(day2).at(day2[0][0])
        self.assertAlmostEqual(v1, 100.0)
        self.assertAlmostEqual(v2_, 50.0)  # новый день — новый VWAP

    def test_adx_pass_fail_not_ready(self):
        cfg = filter_cfg()  # adx period 3, min 25
        candles = trending_candles()
        series = self._series(candles, cfg)
        snap = series.snapshot_at(candles[-1]["end"])
        self.assertIsNotNone(snap["adx"])
        self.assertGreater(snap["adx"], 25.0)
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 105.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=("ADX",), filter_set="ADX")
        self.assertEqual(len(result.trades), 1)
        self.assertIsNotNone(result.trades[0]["adx14"])
        self.assertIsNotNone(result.trades[0]["plus_di"])
        self.assertIsNotNone(result.trades[0]["minus_di"])
        # Слабый тренд: highs/lows неизменны (нет направленных движений),
        # +DI и -DI равны нулю -> DX=0 -> ADX -> 0 < 25.
        flat_candles = [candle(mk(9, 50 + i), 100.5, high=101.0, low=99.0)
                        for i in range(8)]
        series2 = self._series(flat_candles, cfg)
        snap2 = series2.snapshot_at(flat_candles[-1]["end"])
        self.assertLess(snap2["adx"], 25.0)
        result2 = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series2,
                             active=("ADX",), filter_set="ADX")
        self.assertEqual(len(result2.trades), 0)
        self.assertEqual(result2.rejects[-1]["reasons"], v2.R_ADX_TOO_LOW)
        series3 = self._series(candles[:5], cfg)  # < 2*period
        result3 = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series3,
                             active=("ADX",), filter_set="ADX")
        self.assertEqual(len(result3.trades), 0)
        self.assertEqual(result3.rejects[-1]["reasons"], v2.R_ADX_NOT_READY)

    def test_all_failed_reasons_collected_together(self):
        cfg = filter_cfg()
        # EMA не готова (2 свечи < 3) и RSI не готова -> обе причины сразу.
        series = self._series([candle(mk(9, 55), 100.0), candle(mk(9, 56), 100.0)], cfg)
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=("EMA", "RSI"), filter_set="EMA+RSI")
        self.assertEqual(len(result.trades), 0)
        reasons = set(result.rejects[-1]["reasons"].split(";"))
        self.assertEqual(reasons, {v2.R_EMA_NOT_READY, v2.R_RSI_NOT_READY})

    def test_disabled_filters_do_not_affect_baseline(self):
        # Активный набор пуст -> фильтры не оцениваются даже при неготовых индикаторах.
        cfg = filter_cfg()
        series = self._series([candle(mk(9, 55), 100.0)], cfg)
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=(), filter_set="NONE")
        self.assertEqual(len(result.trades), 1)

    def test_filter_checked_at_actual_entry_not_signal(self):
        # Сигнал в 07:00, вход (вариант B) в 07:10 — снапшот берётся на 07:10.
        cfg = filter_cfg()
        candles_before_signal = [candle(mk(6, 55), 99.0), candle(mk(6, 56), 99.0),
                                 candle(mk(6, 57), 99.0)]
        # Свеча, закрывающаяся МЕЖДУ сигналом и входом: делает EMA200 = 200.
        late_candle = candle(mk(6, 59), 200.0)
        series = self._series(candles_before_signal + [late_candle], cfg)
        def after(t3):
            return [
                rec((t3 + timedelta(seconds=1)).isoformat(), 101.0, bst_dir=1, bst_line=99.0),
                rec((t3 + timedelta(seconds=2)).isoformat(), 100.2, bst_dir=1, bst_line=99.0),
                rec((t3 + timedelta(seconds=3)).isoformat(), 100.3, bst_dir=1, bst_line=99.0),
            ]
        stream = armed_stream("2026-01-05T04:00:00", price=100.0, after=after)
        result = run_stream(stream, entry="B", stop="BST", cfg=cfg, series=series,
                            active=("EMA",), filter_set="EMA")
        # На момент входа (04:00:04 UTC = 07:00:04 МСК) последняя закрытая свеча
        # заканчивается в 06:59 МСК и содержит close=200 -> EMA200=200 > цены.
        self.assertEqual(len(result.trades), 0)
        self.assertEqual(result.rejects[-1]["reasons"], v2.R_EMA_FILTER_FAILED)


def mk(hour, minute):
    """Наивное московское время 2026-01-05."""
    return datetime(2026, 1, 5, hour, minute)


def trending_candles():
    """Свечи с восходящим трендом для ADX(3) > 25 (известный результат)."""
    base = 100.0
    out = []
    for i in range(8):
        low = base + i
        high = low + 1.0
        close = low + 0.5
        out.append({
            "date": "2026-01-05", "start_min": 0,
            "end": datetime(2026, 1, 5, 9, 50 + i),
            "open": low, "high": high, "low": low, "close": close,
            "volume": 100, "open_known": True, "close_known": True,
            "n_ticks": 1, "n_batches": 1, "n_ambiguous_batches": 0,
        })
    return out


# ---------------------------------------------------------------------------
# 8. Корректность индикаторов (синтетика с известным результатом)
# ---------------------------------------------------------------------------

class TestIndicatorMath(unittest.TestCase):
    def test_ema_with_sma_seed(self):
        ema = v2.EMAIndicator(5)
        values = []
        for c in [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]:
            values.append(ema.update(c))
        self.assertIsNone(values[0])
        self.assertIsNone(values[3])
        self.assertAlmostEqual(values[4], 3.0)  # SMA(1..5)
        self.assertAlmostEqual(values[5], 3.0 + (2.0 / 6.0) * (6.0 - 3.0))
        self.assertAlmostEqual(values[6], values[5] + (2.0 / 6.0) * (7.0 - values[5]))

    def test_rsi_wilder_known_values(self):
        rsi = v2.RSIWilder(14)
        closes = [100.0]
        # 14 дельт: 7 вверх и 7 вниз по 1 -> RSI = 50 на 15-й свече.
        for i in range(7):
            closes.append(closes[-1] + 1.0)
            closes.append(closes[-1] - 1.0)
        values = []
        for c in closes:
            values.append(rsi.update(c))
        self.assertIsNone(values[0])
        self.assertIsNone(values[13])
        self.assertAlmostEqual(values[14], 50.0)
        # Дельта +1: avg_gain=(0.5*13+1)/14, avg_loss=0.5*13/14 -> RSI 53.5714...
        v = rsi.update(101.0)
        expected_gain = (0.5 * 13 + 1.0) / 14.0
        expected_loss = (0.5 * 13) / 14.0
        expected_rsi = 100.0 - 100.0 / (1.0 + expected_gain / expected_loss)
        self.assertAlmostEqual(v, expected_rsi, places=8)

    def test_rsi_extremes(self):
        rsi = v2.RSIWilder(3)
        for c in [100.0, 101.0, 102.0, 103.0, 104.0]:
            value = rsi.update(c)
        self.assertAlmostEqual(value, 100.0)
        rsi2 = v2.RSIWilder(3)
        value = None
        for c in [100.0, 99.0, 98.0, 97.0, 96.0]:
            value = rsi2.update(c)
        self.assertAlmostEqual(value, 0.0)

    def test_adx_wilder_hand_computed(self):
        # Ручной расчёт для period=3.
        # Свечи (high, low, close):
        #  1: 10, 9, 9.5    (установка prev)
        #  2: 11, 10, 10.5  +DM=1 -DM=0 TR=1.5
        #  3: 12, 11, 11.5  +DM=1 -DM=0 TR=1.5
        #  4: 11, 10, 10.5  +DM=0 -DM=1 TR=1.5  <- затравка DI: atr=1.5, pdm=2/3, ndm=1/3
        #  5: 12, 11, 11.5  +DM=1 -DM=0 TR=1.5  <- 1-е значение DX
        #  6: 13, 12, 12.5  +DM=1 -DM=0 TR=1.5  <- 2-е значение DX
        #  7: 14, 13, 13.5  +DM=1 -DM=0 TR=1.5  <- 3-е значение DX -> ADX готов (2*period+1)
        adx = v2.ADXWilder(3)
        series = [(10, 9, 9.5), (11, 10, 10.5), (12, 11, 11.5), (11, 10, 10.5),
                  (12, 11, 11.5), (13, 12, 12.5), (14, 13, 13.5)]
        results = []
        for h, l, c in series:
            results.append(adx.update(h, l, c))
        # До свечи 4 DI не готов.
        for i in range(3):
            self.assertIsNone(results[i][1])
        # Свеча 4 (затравка DI): +DI = 100*(2/3)/1.5, -DI = 100*(1/3)/1.5, ADX ещё нет.
        a, pdi, ndi = results[3]
        self.assertIsNone(a)
        self.assertAlmostEqual(pdi, 100.0 * (2.0 / 3.0) / 1.5, places=8)
        self.assertAlmostEqual(ndi, 100.0 * (1.0 / 3.0) / 1.5, places=8)
        # Явная рекурсия Уайлдера для ожидаемых значений.
        atr, pdm, ndm = 1.5, 2.0 / 3.0, 1.0 / 3.0
        dxs = []
        expected_di = []
        for _ in range(3):  # свечи 5, 6, 7
            atr = atr - atr / 3.0 + 1.5
            pdm = pdm - pdm / 3.0 + 1.0
            ndm = ndm - ndm / 3.0 + 0.0
            pdi_v = 100.0 * pdm / atr
            ndi_v = 100.0 * ndm / atr
            dxs.append(100.0 * abs(pdi_v - ndi_v) / (pdi_v + ndi_v))
            expected_di.append((pdi_v, ndi_v))
        a5, pdi5, ndi5 = results[4]
        self.assertIsNone(a5)
        self.assertAlmostEqual(pdi5, expected_di[0][0], places=8)
        self.assertAlmostEqual(ndi5, expected_di[0][1], places=8)
        a6, pdi6, ndi6 = results[5]
        self.assertIsNone(a6)  # только 2 значения DX
        a7, pdi7, ndi7 = results[6]
        self.assertIsNotNone(a7)
        self.assertAlmostEqual(a7, sum(dxs) / 3.0, places=8)
        self.assertGreater(a7, 25.0)
        self.assertAlmostEqual(pdi7, expected_di[2][0], places=8)

    def test_adx_never_negative_and_zone_labels(self):
        self.assertEqual(v2.adx_zone(None), "")
        self.assertEqual(v2.adx_zone(10.0), "WEAK")
        self.assertEqual(v2.adx_zone(20.0), "MIDDLE")
        self.assertEqual(v2.adx_zone(25.0), "MIDDLE")
        self.assertEqual(v2.adx_zone(25.1), "STRONG")

    def test_candle_builder_boundaries_and_ambiguity(self):
        rows = [
            (datetime(2026, 1, 5, 7, 0, 0, tzinfo=UTC), 100.0, 10),   # 10:00 МСК -> 5m 10:00
            (datetime(2026, 1, 5, 7, 2, 0, tzinfo=UTC), 101.0, 10),   # 10:02 -> тот же батч? нет
            (datetime(2026, 1, 5, 7, 2, 0, tzinfo=UTC), 102.0, 10),   # тот же ts: неоднозначный батч
            (datetime(2026, 1, 5, 7, 4, 0, tzinfo=UTC), 99.0, 10),    # 10:04 -> тот же 5m-бакет
            (datetime(2026, 1, 5, 7, 5, 0, tzinfo=UTC), 100.5, 10),   # 10:05 -> новый 5m-бакет
        ]
        candles = v2.build_candles(rows, 5)
        self.assertEqual(len(candles), 2)
        first = candles[0]
        self.assertEqual(first["end"], datetime(2026, 1, 5, 10, 5))
        self.assertAlmostEqual(first["open"], 100.0)
        self.assertAlmostEqual(first["close"], 99.0)   # последний батч однозначный
        self.assertTrue(first["close_known"])
        self.assertAlmostEqual(first["high"], 102.0)
        self.assertAlmostEqual(first["low"], 99.0)
        self.assertEqual(first["n_ambiguous_batches"], 1)
        second = candles[1]
        self.assertEqual(second["end"], datetime(2026, 1, 5, 10, 10))
        self.assertAlmostEqual(second["close"], 100.5)

    def test_candle_unknown_close_when_last_batch_ambiguous(self):
        rows = [
            (datetime(2026, 1, 5, 7, 0, 0, tzinfo=UTC), 100.0, 10),
            (datetime(2026, 1, 5, 7, 4, 0, tzinfo=UTC), 101.0, 10),
            (datetime(2026, 1, 5, 7, 4, 0, tzinfo=UTC), 102.0, 10),  # последний батч неоднозначный
        ]
        candles = v2.build_candles(rows, 5)
        self.assertFalse(candles[0]["close_known"])
        self.assertTrue(candles[0]["open_known"])

    def test_candle_unknown_open_when_first_batch_ambiguous(self):
        rows = [
            (datetime(2026, 1, 5, 7, 0, 0, tzinfo=UTC), 100.0, 10),
            (datetime(2026, 1, 5, 7, 0, 0, tzinfo=UTC), 101.0, 10),
            (datetime(2026, 1, 5, 7, 1, 0, tzinfo=UTC), 100.5, 10),
        ]
        candles = v2.build_candles(rows, 5)
        self.assertFalse(candles[0]["open_known"])
        self.assertIsNone(candles[0]["open"])
        self.assertTrue(candles[0]["close_known"])
        self.assertAlmostEqual(candles[0]["close"], 100.5)

    def test_15m_bucket_boundaries(self):
        rows = [
            (datetime(2026, 1, 5, 7, 0, tzinfo=UTC), 100.0, 1),   # 10:00
            (datetime(2026, 1, 5, 7, 14, tzinfo=UTC), 101.0, 1),  # 10:14
            (datetime(2026, 1, 5, 7, 15, tzinfo=UTC), 102.0, 1),  # 10:15 -> новый бакет
        ]
        candles = v2.build_candles(rows, 15)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[0]["end"], datetime(2026, 1, 5, 10, 15))
        self.assertEqual(candles[1]["end"], datetime(2026, 1, 5, 10, 30))

    def test_msk_midnight_bucketing(self):
        # 21:00 UTC = 00:00 МСК следующего дня.
        rows = [(datetime(2026, 1, 5, 21, 0, tzinfo=UTC), 100.0, 1)]
        candles = v2.build_candles(rows, 5)
        self.assertEqual(candles[0]["date"], "2026-01-06")
        self.assertEqual(candles[0]["end"], datetime(2026, 1, 6, 0, 5))

    def test_series_skips_unknown_close_and_no_future_usage(self):
        cfg = filter_cfg()
        series = v2.TFIndicatorSeries(5, cfg)
        good1 = candle(datetime(2026, 1, 5, 10, 5), 100.0)
        bad = candle(datetime(2026, 1, 5, 10, 10), 999.0, close_known=False)
        good2 = candle(datetime(2026, 1, 5, 10, 15), 101.0)
        series.feed_candles([good1, bad, good2])
        self.assertEqual(series.candles_used, 2)
        self.assertEqual(series.candles_skipped_unknown_close, 1)
        # На 10:07 видна только первая свеча: будущие не используются.
        snap = series.snapshot_at(datetime(2026, 1, 5, 10, 7))
        self.assertEqual(snap["n"], 1)
        self.assertAlmostEqual(snap["close"], 100.0)
        snap2 = series.snapshot_at(datetime(2026, 1, 5, 10, 16))
        self.assertEqual(snap2["n"], 2)
        self.assertAlmostEqual(snap2["close"], 101.0)
        self.assertIsNone(series.snapshot_at(datetime(2026, 1, 5, 10, 0)))


# ---------------------------------------------------------------------------
# 9. Комиссии и проскальзывание — один раз
# ---------------------------------------------------------------------------

class TestCommissionAndSlippage(unittest.TestCase):
    def test_entry_exit_costs_applied_once(self):
        stream = armed_stream(after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),   # вход по 100.0
            rec((t3 + timedelta(seconds=1)).isoformat(), 101.0, bst_dir=1, bst_line=99.0),  # выход по SL? нет
            rec((t3 + timedelta(seconds=2)).isoformat(), 98.0, bst_dir=1, bst_line=99.0),   # выход по SL
        ])
        result = run_stream(stream, entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)
        trade = result.trades[0]
        entry_price = 100.0 * (1 + 0.0002)
        exit_price = 98.0 * (1 - 0.0002)
        self.assertAlmostEqual(trade["entry_price"], entry_price)
        self.assertAlmostEqual(trade["commission_buy"], entry_price * 0.0005)
        self.assertAlmostEqual(trade["exit_price"], exit_price)
        self.assertAlmostEqual(trade["commission_sell"], exit_price * 0.0005)
        gross = exit_price - entry_price
        self.assertAlmostEqual(trade["gross_pnl_per_share"], gross)
        self.assertAlmostEqual(trade["net_pnl_per_share"],
                               gross - entry_price * 0.0005 - exit_price * 0.0005)


# ---------------------------------------------------------------------------
# 10. Незакрытые позиции в отчёте
# ---------------------------------------------------------------------------

class TestOpenPositions(unittest.TestCase):
    def test_position_open_at_data_end_is_reported(self):
        def after(t3):
            return [
                rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),   # вход
                rec((t3 + timedelta(seconds=1)).isoformat(), 100.1, bst_dir=1, bst_line=99.0),
            ]
        stream = armed_stream(signal_ts="2026-01-05T07:00:00", after=after)
        result = run_stream(stream, entry="A", stop="BST")
        self.assertEqual(len(result.trades), 1)
        trade = result.trades[0]
        self.assertEqual(trade["exit_reason"], v2.EXIT_OPEN_AT_DATA_END)
        self.assertIsNone(trade["exit_price"])
        self.assertIsNone(trade["exit_time"])
        self.assertIsNone(trade["net_pnl_per_share"])
        metrics = v2.compute_metrics([result])
        self.assertEqual(metrics["trades_closed"], 0)
        self.assertEqual(metrics["trades_unclosed"], 1)
        self.assertEqual(metrics["net_pnl_per_share_total"], 0.0)
        self.assertEqual(metrics["entries_opened"], 1)

    def test_csv_open_position_fields_empty_not_zero(self):
        def after(t3):
            return [rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0)]
        stream = armed_stream(signal_ts="2026-01-05T07:00:00", after=after)
        result = run_stream(stream, entry="A", stop="BST")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trades.csv"
            v2.write_csv_bom(path, v2.TRADE_FIELDS, result.trades)
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM
            import csv as _csv
            with path.open(encoding="utf-8-sig") as f:
                rows = list(_csv.DictReader(f))
            self.assertEqual(rows[0]["exit_price"], "")
            self.assertEqual(rows[0]["exit_reason"], v2.EXIT_OPEN_AT_DATA_END)
            self.assertEqual(rows[0]["net_pnl_per_share"], "")


# ---------------------------------------------------------------------------
# 11. Метрики и отчёты
# ---------------------------------------------------------------------------

class TestMetrics(unittest.TestCase):
    def _result_with(self, nets):
        result = v2.DayResult("2026-01-05")
        for i, n in enumerate(nets):
            entry = 100.0
            exit_price = entry + n
            result.trades.append({
                "date": "2026-01-05", "signal_time": "2026-01-05T10:00:0%d+00:00" % i,
                "entry_time": "2026-01-05T10:00:0%d+00:00" % i,
                "exit_time": "2026-01-05T11:00:0%d+00:00" % i,
                "entry_price": entry, "exit_price": exit_price,
                "exit_reason": v2.EXIT_INITIAL_SL if n < 0 else v2.EXIT_TRAILING,
                "gross_pnl_per_share": n, "net_pnl_per_share": n,
                "commission_buy": 0.05, "commission_sell": 0.05,
                "initial_risk_pct": 1.0, "be_active": False, "ts_active": True,
            })
        return result

    def test_profit_factor_and_drawdown(self):
        m = v2.compute_metrics([self._result_with([2.0, -1.0, 2.0, -3.0])])
        self.assertAlmostEqual(m["net_pnl_per_share_total"], 0.0)
        self.assertAlmostEqual(m["profit_factor"], 4.0 / 4.0)
        self.assertEqual(m["win_rate"], 0.5)
        self.assertAlmostEqual(m["max_drawdown_per_share"], 3.0)  # пик +3, затем до 0 -> -3
        self.assertEqual(m["exits_initial_sl"], 2)
        self.assertEqual(m["exits_trailing"], 2)

    def test_no_losing_trades_profit_factor_is_none(self):
        m = v2.compute_metrics([self._result_with([1.0, 2.0])])
        self.assertIsNone(m["profit_factor"])
        self.assertIsNotNone(m["profit_factor_note"])
        self.assertEqual(m["max_drawdown_per_share"], 0.0)

    def test_no_trades_no_division(self):
        m = v2.compute_metrics([v2.DayResult("2026-01-05")])
        self.assertIsNone(m["win_rate"])
        self.assertIsNone(m["profit_factor"])
        self.assertEqual(m["signals"], 0)
        self.assertEqual(m["net_pnl_per_share_total"], 0.0)

    def test_unclosed_not_mixed_with_realized(self):
        result = self._result_with([2.0])
        result.trades.append({"date": "2026-01-05", "entry_time": "x", "exit_time": None,
                              "exit_price": None, "exit_reason": v2.EXIT_OPEN_AT_DATA_END,
                              "net_pnl_per_share": None, "gross_pnl_per_share": None,
                              "initial_risk_pct": 1.0})
        m = v2.compute_metrics([result])
        self.assertAlmostEqual(m["net_pnl_per_share_total"], 2.0)
        self.assertEqual(m["trades_unclosed"], 1)


class TestComparison(unittest.TestCase):
    def test_comparison_row_counts_removed_wins_losses(self):
        base = [
            {"date": "2026-01-05", "signal_time": "t1", "net_pnl_per_share": 2.0},
            {"date": "2026-01-05", "signal_time": "t2", "net_pnl_per_share": -1.0},
            {"date": "2026-01-05", "signal_time": "t3", "net_pnl_per_share": 0.5},
        ]
        filtered = [
            {"date": "2026-01-05", "signal_time": "t2", "net_pnl_per_share": -1.0},
        ]
        base_metrics = {"trades_closed": 3, "net_pnl_per_share_total": 1.5,
                        "profit_factor": None, "max_drawdown_per_share": 0.0}
        filt_metrics = {"signals": 1, "rejected_signals": 2, "trades_closed": 1,
                        "net_pnl_per_share_total": -1.0, "win_rate": 0.0,
                        "profit_factor": None, "max_drawdown_per_share": 0.0,
                        "entries_opened": 1, "trades_unclosed": 0,
                        "gross_pnl_per_share_total": -1.0,
                        "net_pnl_per_trade_avg": -1.0,
                        "mean_initial_risk_pct": None, "median_initial_risk_pct": None,
                        "avg_duration_min": None,
                        "exits_initial_sl": 1, "exits_breakeven": 0,
                        "exits_trailing": 0, "exits_session_end": 0}
        row = v2.build_comparison_row("5m", "EMA", "A", "BST", filt_metrics,
                                      base_metrics, base, filtered)
        self.assertEqual(row["trades_removed"], 2)
        self.assertEqual(row["baseline_wins_removed"], 2)
        self.assertEqual(row["baseline_losses_removed"], 0)
        self.assertEqual(row["baseline_trades_matched"], 1)
        self.assertAlmostEqual(row["pnl_difference"], -2.5)

    def test_full_preset_contains_16_sets_and_320_configs(self):
        sets = v2.filter_preset("full")
        self.assertEqual(len(sets), 16)
        self.assertIn("NONE", sets)
        self.assertIn("EMA+RSI+VWAP+ADX", sets)
        configs = [(tf, fs, e, s) for tf in ("5m", "15m") for fs in sets
                   for e in v2.ENTRY_MODES for s in v2.STOP_MODES]
        self.assertEqual(len(configs), 640)
        per_tf = [c for c in configs if c[0] == "5m"]
        self.assertEqual(len(per_tf), 320)

    def test_resolve_filter_sets_canonical_order(self):
        cfg = make_cfg()
        sets = v2.resolve_filter_sets(["EMA", "baseline", "EMA+RSI", "singles"], cfg)
        self.assertEqual(sets[0], "NONE")
        self.assertEqual(len(sets), 6)
        self.assertEqual(len(set(sets)), len(sets))
        # Канонический порядок: NONE, одиночные, затем пары.
        self.assertEqual(sets[1:5], ["EMA", "RSI", "VWAP", "ADX"])


# ---------------------------------------------------------------------------
# 12. Неоднозначные тики не создают исполнений (базовый движок)
# ---------------------------------------------------------------------------

class TestAmbiguousTicks(unittest.TestCase):
    def test_ambiguous_batch_does_not_fill_or_stop(self):
        # Позиция со стопом 99: батч с двумя ценами 98 и 101 не должен
        # ни исполнить стоп, ни активировать BE/TS.
        e = IntrabarEngine(warmup_bars=0)
        e.position = {"signal_time": "x", "entry_time": "2026-01-05T07:00:00+00:00",
                      "entry_price": 100.0, "initial_stop_bst": 99.0, "stop_price": 99.0,
                      "entry_commission": 0.05, "stop_type": "INITIAL_BST_SL",
                      "be_active": False, "be_stop_price": None, "ts_active": False,
                      "trail_peak_price": None, "trail_step_anchor": None,
                      "trail_next_step_price": None}
        e.trades = [e.position.copy()]
        t0 = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
        rows = [Tick(t0, 98.0, 5, "SELL", "EXCHANGE", 1),
                Tick(t0, 101.0, 5, "BUY", "EXCHANGE", 2)]
        e.run(rows)
        self.assertEqual(e.ambiguous_batches, 1)
        self.assertIsNone(e.trades[0].get("exit_reason"))
        self.assertFalse(e.position["be_active"])

    def test_stream_has_no_entries_for_ambiguous_batches(self):
        # Неоднозначные батчи физически не попадают в записанный поток.
        if not TICK_1027.is_file():
            self.skipTest("нет реальных данных")
        cfg = make_cfg()
        ticks = load_ticks([TICK_1027])
        eng = v2.record_day_stream(ticks, cfg)
        seen_ts = [row[0] for row in eng.stream]
        self.assertEqual(len(seen_ts), len(set(seen_ts)))
        self.assertEqual(len(eng.stream) + eng.ambiguous_batches, len({t.ts for t in ticks}))


# ---------------------------------------------------------------------------
# 13. Прогрев и отсутствие заглядывания в будущее
# ---------------------------------------------------------------------------

class TestWarmup(unittest.TestCase):
    def test_warmup_report_flags_insufficient_history(self):
        cfg = filter_cfg()
        series = v2.TFIndicatorSeries(5, cfg)
        for i in range(3):
            series.feed_candles([candle(datetime(2026, 1, 5, 9, 50 + i), 100.0)])
        series.candles_before_test_day = series.candles_used
        report = v2.warmup_report(series, cfg, "5m", "2026-01-05", ["2026-01-05"])
        # Для EMA slow=3, warmup_min=3 достаточно; для дефолтной конфигурации нет.
        self.assertTrue(report["sufficient"]["ema_warmup_min"])
        cfg_default = make_cfg()
        series2 = v2.TFIndicatorSeries(5, cfg_default)
        series2.feed_candles([candle(datetime(2026, 1, 5, 9, 50 + i), 100.0) for i in range(10)])
        series2.candles_before_test_day = series2.candles_used
        report2 = v2.warmup_report(series2, cfg_default, "5m", "2026-01-05", ["2026-01-05"])
        self.assertFalse(report2["sufficient"]["ema_warmup_min"])
        self.assertTrue(any("EMA_NOT_READY" in n for n in report2["notes"]))

    def test_warmup_candles_do_not_create_trades(self):
        # Свечи прогрева подаются только в индикаторы; сделки создаёт только
        # матричный движок на потоке тестового дня.
        cfg = filter_cfg()
        series = v2.TFIndicatorSeries(5, cfg)
        series.feed_candles([candle(datetime(2025, 12, 1, 10, 5), 100.0)])
        stream = armed_stream("2026-01-05T07:00:00", after=lambda t3: [
            rec(t3.isoformat(), 100.0, bst_dir=1, bst_line=99.0),
        ])
        result = run_stream(stream, entry="A", stop="BST", cfg=cfg, series=series,
                            active=("EMA",), filter_set="EMA")
        # EMA200 = 100 не ниже цены 100.0 -> отказ фильтра, но важно: прогрев
        # не создал сделок сам по себе.
        self.assertEqual(len(result.trades), 0)


# ---------------------------------------------------------------------------
# 14. Интеграция на реальных данных: эквивалентность fast/direct, детерминизм
# ---------------------------------------------------------------------------

@unittest.skipUnless(TICK_1027.is_file(), "нет файла тиков 2026-10-27 в репозитории")
class TestRealDataIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = make_cfg(dates=["2026-10-27"], timeframes=["5m"])
        cls.ctx = v2.EngineContext(cls.cfg)
        cls.ticks = load_ticks([TICK_1027])
        cls.recorder = v2.record_day_stream(cls.ticks, cls.cfg)
        cls.vwap = v2.VwapDay([(t.ts, t.price, t.quantity) for t in cls.ticks])

    def _run_fast(self, entry, stop):
        return v2.MatrixReplay(self.ctx, entry, stop, "NONE", (), "5m",
                               "2026-10-27", None, self.vwap).run(self.recorder.stream)

    def _run_direct(self, entry, stop):
        return v2.run_config_day_direct(self.ctx, entry, stop, "NONE", (), "5m",
                                        "2026-10-27", None, self.vwap, self.ticks)

    def test_fast_direct_equivalence_on_real_data(self):
        for entry in ("A", "B", "C", "D", "E"):
            for stop in ("BST", "OPEN", "OPEN_MINUS_002", "OPEN_MINUS_005"):
                fast = self._run_fast(entry, stop)
                direct = self._run_direct(entry, stop)
                key = lambda t: (t["signal_time"], t["entry_time"], t["exit_time"],
                                 round(t["entry_price"], 6), round(t.get("exit_price") or 0, 6),
                                 t.get("exit_reason"))
                self.assertEqual([key(t) for t in fast.trades],
                                 [key(t) for t in direct.trades],
                                 "%s_%s: сделки fast и direct различаются" % (entry, stop))
                self.assertEqual([r["reasons"] for r in fast.rejects],
                                 [r["reasons"] for r in direct.rejects],
                                 "%s_%s: причины отклонений различаются" % (entry, stop))
                self.assertEqual(fast.signals, direct.signals)

    def test_baseline_produces_closed_trades(self):
        # Регрессия главного бага: исходная стратегия должна давать сделки.
        result = self._run_fast("A", "BST")
        closed = [t for t in result.trades if t.get("exit_price") is not None]
        self.assertGreater(len(closed), 0)
        trade = closed[0]
        for field in ("date", "entry_mode", "stop_mode", "timeframe", "filter_set",
                      "signal_time", "entry_time", "entry_price", "bst_line",
                      "initial_stop", "initial_risk_pct", "exit_time", "exit_price",
                      "exit_reason", "gross_pnl_per_share", "commission_buy",
                      "commission_sell", "net_pnl_per_share", "be_active", "ts_active"):
            self.assertIn(field, trade)

    def test_deterministic_reruns(self):
        import json as _json
        first = self._run_fast("A", "BST")
        second = self._run_fast("A", "BST")
        dump = lambda r: _json.dumps(
            [{"signal_time": t["signal_time"], "entry_time": t["entry_time"],
              "entry_price": t["entry_price"], "exit_time": t.get("exit_time"),
              "exit_price": t.get("exit_price"), "exit_reason": t.get("exit_reason"),
              "net": t.get("net_pnl_per_share")} for t in r.trades], sort_keys=True)
        self.assertEqual(dump(first), dump(second))
        self.assertEqual([r["reasons"] for r in first.rejects],
                         [r["reasons"] for r in second.rejects])

    def test_ambiguous_and_unique_tick_accounting(self):
        unique_ts = {t.ts for t in self.ticks}
        self.assertEqual(len(self.recorder.stream) + self.recorder.ambiguous_batches, len(unique_ts))


# ---------------------------------------------------------------------------
# 15. Полный конвейер через main(): файлы отчётов
# ---------------------------------------------------------------------------

@unittest.skipUnless(TICK_1027.is_file(), "нет файла тиков 2026-10-27 в репозитории")
class TestFullPipeline(unittest.TestCase):
    def test_main_writes_reports_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            out1 = Path(tmp) / "run1"
            out2 = Path(tmp) / "run2"
            args = ["--dates", "2026-10-27", "--timeframes", "5m",
                    "--filter-sets", "baseline", "--entries", "A", "--stops", "BST"]
            code1 = v2.main(args + ["--output", str(out1)])
            self.assertEqual(code1, 0)
            code2 = v2.main(args + ["--output", str(out2)])
            self.assertEqual(code2, 0)
            folder1 = out1 / "5m" / "NONE" / "A_BST"
            folder2 = out2 / "5m" / "NONE" / "A_BST"
            for name in ("summary.json", "trades.csv", "rejected_signals.csv"):
                self.assertTrue((folder1 / name).is_file(), name)
            self.assertTrue((out1 / "comparison.csv").is_file())
            self.assertTrue((out1 / "comparison.json").is_file())
            self.assertTrue((out1 / "summary.txt").is_file())
            self.assertEqual((out1 / "comparison.csv").read_bytes(),
                             (out2 / "comparison.csv").read_bytes(),
                             "повторный запуск дал другой comparison.csv")
            raw = (folder1 / "trades.csv").read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            import csv as _csv
            with (out1 / "comparison.csv").open(encoding="utf-8-sig") as f:
                rows = list(_csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["filter_set"], "NONE")
            self.assertEqual(rows[0]["entry_mode"], "A")
            self.assertEqual(rows[0]["stop_mode"], "BST")

    def test_baseline_and_singles_stage_limited_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            code = v2.main(["--dates", "2026-10-27", "--timeframes", "5m",
                            "--filter-sets", "baseline",
                            "--output", str(out)])
            self.assertEqual(code, 0)
            variants = list((out / "5m" / "NONE").iterdir())
            self.assertEqual(len(variants), 20)


# ---------------------------------------------------------------------------
# 16. Конфигурация и CLI-парсинг
# ---------------------------------------------------------------------------

class TestConfig(unittest.TestCase):
    def test_unknown_filter_rejected(self):
        with self.assertRaises(v2.ConfigError):
            v2.parse_filter_set("EMA+XYZ")

    def test_duplicate_filter_rejected(self):
        with self.assertRaises(v2.ConfigError):
            v2.parse_filter_set("EMA+EMA")

    def test_disabled_filter_in_set_raises(self):
        cfg = make_cfg(filters={"vwap": {"enabled": False}})
        with self.assertRaises(v2.ConfigError):
            v2.enabled_filters_for_set("VWAP", cfg)
        # NONE работает всегда.
        self.assertEqual(v2.enabled_filters_for_set("NONE", cfg), ())

    def test_invalid_ema_mode_rejected(self):
        with self.assertRaises(v2.ConfigError):
            make_cfg(filters={"ema": {"mode": "cross_up"}})

    def test_warmup_min_cannot_be_below_slow(self):
        with self.assertRaises(v2.ConfigError):
            make_cfg(filters={"ema": {"slow": 200, "warmup_min": 100}})

    def test_config_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            path.write_text(json.dumps({"dates": ["2026-12-09"],
                                        "timeframes": ["5m"],
                                        "filter_sets": ["EMA+RSI"]}), encoding="utf-8")
            cfg = v2.load_config(str(path))
            self.assertEqual(cfg["dates"], ["2026-12-09"])
            self.assertEqual(cfg["filter_sets"], ["EMA+RSI"])
            self.assertEqual(cfg["filters"]["rsi"]["period"], 14)  # дефолт сохранён

    def test_list_dates_mode(self):
        if not TICK_1027.is_file():
            self.skipTest("нет реальных данных")
        code = v2.main(["--list-dates"])
        self.assertEqual(code, 0)

    def test_diagnose_requires_explicit_date(self):
        # Дата не указывается — тестер не угадывает её и завершается с подсказкой.
        if not TICK_1027.is_file():
            self.skipTest("нет реальных данных")
        code = v2.main(["--diagnose", "--time", "12:50"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Автоматические тесты vkco_strategy_tester_v3.

Только стандартная библиотека. Запуск:
    py -3.11 -m unittest test_vkco_strategy_tester_v3.py
или
    py -3.11 -m unittest test_vkco_strategy_tester_v3 -v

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

import vkco_strategy_tester_v3 as v3
from vkco_engine import Tick, load_ticks

UTC = timezone.utc
ROOT = Path(_HERE)
TICK_1027 = ROOT / "data" / "ticks_tbank" / "VKCO_ticks_2026-10-27.csv"
TICK_1209 = ROOT / "data" / "ticks_tbank" / "VKCO_ticks_2026-12-09.csv"


# ---------------------------------------------------------------------------
# Помощники
# ---------------------------------------------------------------------------

def make_cfg(**overrides):
    cfg = v3.load_config(None)
    for key, value in overrides.items():
        if key == "filters":
            for fname, fvals in value.items():
                cfg["filters"][fname].update(fvals)
        else:
            cfg[key] = value
    v3._validate_config(cfg)
    return cfg


def rec(ts_str, price, *, bst_dir=1, bst_line=99.0, bar_open=100.0, bar_low=99.5,
        warmed=True, bse=True, mst_up=False, mst_down=False,
        macd_up=False, macd_down=False, bst_up=False):
    """Синтетический элемент записанного потока (как в RecorderEngine)."""
    ts = datetime.fromisoformat(ts_str).replace(tzinfo=UTC)
    local = ts.replace(tzinfo=None) + timedelta(hours=3)
    return (ts, price, mst_up, mst_down, macd_up, macd_down, bst_up,
            bst_dir, bst_line, bar_open, bar_low, warmed, bse, local)


def run_replay(stream, entry="A", stop="BST", filter_set="NONE", adx_mode=None,
               cfg=None, be_ts="NEW", phase="TEST"):
    cfg = cfg or make_cfg()
    ctx = v3.EngineContext(cfg, be_ts)
    replay = v3.MatrixReplay(ctx, entry, stop, filter_set,
                             v3.enabled_filters_for_set(filter_set, cfg)
                             if filter_set != "NONE" else (),
                             adx_mode, phase, "2026-10-27", None, None)
    ev_idx = v3.event_indices(stream)
    return replay.run(stream, ev_idx)


def snap(**kw):
    """Снапшот индикаторов для evaluate_filters."""
    base = {
        "end": datetime(2026, 10, 27, 12, 0),
        "n": 500, "close": 100.0,
        "ema_fast": None, "ema_slow": None, "rsi": None,
        "adx": None, "adx_prev1": None, "adx_prev2": None,
        "pdi": None, "ndi": None,
    }
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

class TestConfig(unittest.TestCase):
    def test_defaults_are_v3(self):
        cfg = make_cfg()
        self.assertEqual(cfg["timeframes"], ["1m"])
        self.assertAlmostEqual(cfg["be_activation_pct"], 0.005)
        self.assertAlmostEqual(cfg["be_stop_level_pct"], 0.0014)
        self.assertAlmostEqual(cfg["trail_activation_pct"], 0.005)
        # Шаг трейлинга — ровно ОДИН процент, не 0.10%.
        self.assertAlmostEqual(cfg["trail_step_pct"], 0.0100)
        self.assertAlmostEqual(cfg["trail_offset_pct"], 0.0040)

    def test_timeframes_other_than_1m_rejected(self):
        with self.assertRaises(v3.ConfigError):
            make_cfg(timeframes=["5m"])

    def test_unknown_filter_rejected(self):
        with self.assertRaises(v3.ConfigError):
            make_cfg(filter_sets=["NONE", "EMA+ICHIMOKU"])

    def test_unknown_adx_mode_rejected(self):
        with self.assertRaises(v3.ConfigError):
            make_cfg(adx_modes=["ADX_E"])

    def test_filter_sets_order_and_parse(self):
        sets = v3.resolve_filter_sets(["RSI+ADX", "NONE", "RSI+ADX"], make_cfg())
        self.assertEqual(sets, ["NONE", "RSI+ADX"])
        full = v3.resolve_filter_sets(None, make_cfg())
        self.assertEqual(full, list(v3.FILTER_SET_ORDER))

    def test_contains_adx(self):
        self.assertTrue(v3.filter_set_contains_adx("ADX"))
        self.assertTrue(v3.filter_set_contains_adx("RSI+VWAP+ADX"))
        self.assertFalse(v3.filter_set_contains_adx("EMA+RSI"))
        self.assertFalse(v3.filter_set_contains_adx("NONE"))

    def test_old_be_ts_context_params(self):
        cfg = make_cfg()
        new = v3.EngineContext(cfg, v3.BE_TS_NEW)
        old = v3.EngineContext(cfg, v3.BE_TS_OLD)
        self.assertAlmostEqual(new.be_activation_pct, 0.005)
        self.assertAlmostEqual(new.trail_step_pct, 0.010)
        # Старые параметры — дефолты vkco_engine.py.
        self.assertAlmostEqual(old.be_activation_pct, 0.003)
        self.assertAlmostEqual(old.be_stop_level_pct, 0.0014)
        self.assertAlmostEqual(old.trail_activation_pct, 0.004)
        self.assertAlmostEqual(old.trail_step_pct, 0.005)
        self.assertAlmostEqual(old.trail_offset_pct, 0.004)


# ---------------------------------------------------------------------------
# Первоначальный стоп
# ---------------------------------------------------------------------------

class TestStopModes(unittest.TestCase):
    def test_bst_uses_bst_line(self):
        stop, reason = v3.stop_for_mode("BST", 100.0, 99.7, 100.0)
        self.assertEqual(stop, 99.7)
        self.assertIsNone(reason)

    def test_bst_unknown_line(self):
        stop, reason = v3.stop_for_mode("BST", None, None, 100.0)
        self.assertIsNone(stop)
        self.assertEqual(reason, v3.R_INVALID_STOP_UNKNOWN)

    def test_open_stops_use_signal_open(self):
        self.assertEqual(v3.stop_for_mode("OPEN", 100.0, None, 100.0)[0], 100.0)
        self.assertAlmostEqual(v3.stop_for_mode("OPEN_MINUS_002", 100.0, None, 100.0)[0], 99.98)
        self.assertAlmostEqual(v3.stop_for_mode("OPEN_MINUS_005", 100.0, None, 100.0)[0], 99.95)

    def test_open_unknown_signal_open(self):
        stop, reason = v3.stop_for_mode("OPEN", None, 99.7, 100.0)
        self.assertIsNone(stop)
        self.assertEqual(reason, v3.R_UNKNOWN_SIGNAL_OPEN)


# ---------------------------------------------------------------------------
# Ожидание входа A-E
# ---------------------------------------------------------------------------

class TestWaitState(unittest.TestCase):
    def test_a_enters_on_next_tick(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        decision, reason = w.on_entry_tick("A", datetime(2026, 10, 27, 12, 0, 1), 101.0, 0.001, 300)
        self.assertEqual(decision, "enter")

    def test_b_enters_after_pullback_and_rise(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        t0 = datetime(2026, 10, 27, 12, 0)
        d, _ = w.on_entry_tick("B", t0 + timedelta(seconds=10), 100.4, 0.001, 300)
        self.assertEqual(d, "wait")  # максимум 100.4, отката ещё нет
        d, _ = w.on_entry_tick("B", t0 + timedelta(seconds=20), 100.3, 0.001, 300)
        self.assertEqual(d, "wait")  # откат 0.0996% >= 0.05% — порог достигнут
        d, _ = w.on_entry_tick("B", t0 + timedelta(seconds=30), 100.31, 0.001, 300)
        self.assertEqual(d, "enter")  # выше предыдущего тика

    def test_c_requires_deeper_pullback(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        t0 = datetime(2026, 10, 27, 12, 0)
        w.on_entry_tick("C", t0 + timedelta(seconds=10), 100.4, 0.001, 300)
        d, _ = w.on_entry_tick("C", t0 + timedelta(seconds=20), 100.3, 0.001, 300)
        self.assertEqual(d, "wait")  # 0.1% < порог 0.15%... на границе ниже
        w2 = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        w2.on_entry_tick("D", t0 + timedelta(seconds=10), 100.4, 0.001, 300)
        d, _ = w2.on_entry_tick("D", t0 + timedelta(seconds=20), 100.3, 0.001, 300)
        self.assertEqual(d, "wait")  # 0.0996% < 0.15%
        d, _ = w2.on_entry_tick("D", t0 + timedelta(seconds=30), 100.1, 0.001, 300)
        self.assertEqual(d, "wait")  # откат 0.299% достигнут, но тик ниже предыдущего
        d, _ = w2.on_entry_tick("D", t0 + timedelta(seconds=40), 100.11, 0.001, 300)
        self.assertEqual(d, "enter")

    def test_timeout_5min_cancels(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        d, reason = w.on_entry_tick("B", datetime(2026, 10, 27, 12, 5, 1), 100.0, 0.001, 300)
        self.assertEqual(d, "cancel")
        self.assertEqual(reason, v3.R_TIMEOUT_5MIN)

    def test_timeout_boundary_300s_still_allows(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 99.5)
        d, _ = w.on_entry_tick("A", datetime(2026, 10, 27, 12, 5), 100.0, 0.001, 300)
        self.assertEqual(d, "enter")

    def test_e_distance_from_low(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 100.0)
        d, reason = w.on_entry_tick("E", datetime(2026, 10, 27, 12, 0, 1), 100.11, 0.001, 300)
        self.assertEqual(d, "cancel")
        self.assertEqual(reason, v3.R_DISTANCE_FROM_LOW)
        d, _ = w.on_entry_tick("E", datetime(2026, 10, 27, 12, 0, 1), 100.10, 0.001, 300)
        self.assertEqual(d, "enter")

    def test_e_threshold_configurable(self):
        w = v3.WaitState(datetime(2026, 10, 27, 12, 0), 100.0, 100.0, 100.0)
        d, _ = w.on_entry_tick("E", datetime(2026, 10, 27, 12, 0, 1), 100.12, 0.002, 300)
        self.assertEqual(d, "enter")


# ---------------------------------------------------------------------------
# Входы и отмены в матричном replay
# ---------------------------------------------------------------------------

class TestMatrixEntry(unittest.TestCase):
    def test_a_bst_opens_without_signal_open(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bar_open=None, bst_up=True,
                mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.5),
        ]
        res = run_replay(stream, entry="A", stop="BST")
        self.assertEqual(len(res.trades), 1)
        self.assertAlmostEqual(res.trades[0]["entry_price"], 100.5 * 1.0002)
        self.assertAlmostEqual(res.trades[0]["initial_stop"], 99.0)

    def test_open_stops_rejected_with_unknown_open(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bar_open=None, bst_up=True,
                mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.5),
        ]
        res = run_replay(stream, entry="A", stop="OPEN")
        self.assertEqual(len(res.trades), 0)
        reasons = [r["reasons"] for r in res.rejects]
        self.assertIn(v3.R_UNKNOWN_SIGNAL_OPEN, ";".join(reasons))

    def test_open_stop_not_below_entry_rejected(self):
        # Сигнальная свеча: open 101.0; вход на тике 100.5 -> стоп 101.0 >= fill.
        stream = [
            rec("2026-10-27T09:00:00", 101.0, bar_open=101.0, bst_up=True,
                mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.5),
        ]
        res = run_replay(stream, entry="A", stop="OPEN")
        self.assertEqual(len(res.trades), 0)
        self.assertTrue(any(r["reasons"] == v3.R_INVALID_STOP for r in res.rejects))

    def test_stop_equal_to_fill_rejected(self):
        # fill = 100.0*1.0002 = 100.02; stop OPEN = 100.0 < fill -> вход. Для
        # INVALID_STOP нужен стоп выше fill: open 100.5 при тике 100.0.
        stream = [
            rec("2026-10-27T09:00:00", 100.5, bar_open=100.5, bst_up=True,
                mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.0),
        ]
        res = run_replay(stream, entry="A", stop="OPEN")
        self.assertEqual(len(res.trades), 0)
        self.assertTrue(any(r["reasons"] == v3.R_INVALID_STOP for r in res.rejects))

    def test_second_signal_while_waiting_skipped(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:30", 100.2, bst_up=True),
        ]
        res = run_replay(stream, entry="C", stop="BST")
        self.assertEqual(res.signals, 2)
        self.assertTrue(any(r["reasons"] == v3.R_SECOND_SIGNAL for r in res.rejects))
        self.assertEqual(len(res.trades), 0)

    def test_permission_reset_cancels_waiting(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:20", 99.9, mst_down=True, bst_dir=-1),
        ]
        res = run_replay(stream, entry="B", stop="BST")
        self.assertEqual(len(res.trades), 0)
        self.assertTrue(any(r["reasons"] == v3.R_PERMISSION_RESET for r in res.rejects))

    def test_bst_down_cancels_waiting(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:20", 99.9, bst_dir=-1),
        ]
        res = run_replay(stream, entry="B", stop="BST")
        self.assertEqual(len(res.trades), 0)
        self.assertTrue(any(r["reasons"] == v3.R_BST_DOWN for r in res.rejects))

    def test_no_entry_when_not_warmed(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, mst_up=True,
                macd_up=True, warmed=False),
            rec("2026-10-27T09:00:10", 100.5, warmed=False),
        ]
        res = run_replay(stream, entry="A", stop="BST")
        self.assertEqual(len(res.trades), 0)

    def test_initial_sl_exit(self):
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, mst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.5),
            rec("2026-10-27T09:00:20", 98.0),
        ]
        res = run_replay(stream, entry="A", stop="BST")
        self.assertEqual(len(res.trades), 1)
        t = res.trades[0]
        self.assertEqual(t["exit_reason"], v3.EXIT_INITIAL_BST_SL)
        self.assertAlmostEqual(t["exit_price"], 98.0 * (1 - 0.0002))
        self.assertLess(t["net_pnl_per_share"], 0)

    def test_replay_with_full_scan_matches_jump(self):
        """Replay со сквозным сканированием (без перескоков) обязан давать
        те же сделки, что и оптимизированный вариант с перескоками."""
        stream = [
            rec("2026-10-27T09:00:00", 100.0, bst_up=True, macd_up=True),
            rec("2026-10-27T09:00:10", 100.5),
            rec("2026-10-27T09:00:20", 100.2, bst_dir=-1),   # BST вниз — отмена ожидания B
            rec("2026-10-27T09:10:00", 99.0, mst_up=True, bst_dir=-1),
            rec("2026-10-27T09:20:00", 98.0, bst_up=True, macd_up=True, bst_dir=1, bst_line=97.0),
            rec("2026-10-27T09:20:10", 98.5),
            rec("2026-10-27T09:20:20", 96.0),
        ]
        cfg = make_cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        r1 = v3.MatrixReplay(ctx, "A", "BST", "NONE", (), None, "TEST", "2026-10-27", None, None)
        res1 = r1.run(stream, v3.event_indices(stream))
        r2 = v3.MatrixReplay(ctx, "A", "BST", "NONE", (), None, "TEST", "2026-10-27", None, None)
        res2 = r2.run(stream, list(range(len(stream))))  # без перескоков
        self.assertEqual(len(res1.trades), len(res2.trades))
        for t1, t2 in zip(res1.trades, res2.trades):
            self.assertEqual(t1["entry_time"], t2["entry_time"])
            self.assertEqual(t1["exit_reason"], t2["exit_reason"])
            self.assertAlmostEqual(t1["net_pnl_per_share"], t2["net_pnl_per_share"])


# ---------------------------------------------------------------------------
# Безубыток и трейлинг: новые параметры
# ---------------------------------------------------------------------------

class TestPositionGuardNewParams(unittest.TestCase):
    def _cfg(self):
        return make_cfg()

    def test_be_activates_at_0_5pct(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 0), 100.5)
        self.assertIsNone(reason)
        self.assertTrue(pos["be_active"])
        self.assertAlmostEqual(pos["be_stop_price"], 100.14)
        # На том же тике TS тоже активируется (+0.50%): его стоп 100.5*0.996
        # ниже BE-уровня, поэтому итоговый стоп = max = 100.14 (BREAKEVEN).
        self.assertTrue(pos["ts_active"])
        self.assertAlmostEqual(pos["stop_price"], 100.14)
        self.assertEqual(pos["stop_type"], v3.EXIT_BREAKEVEN)

    def test_be_not_triggered_below_activation(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False}
        guard.manage(pos, datetime(2026, 10, 27, 12, 0), 100.49)
        self.assertFalse(pos["be_active"])
        self.assertFalse(pos["ts_active"])

    def test_be_not_checked_on_activation_tick(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 99.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        # Активация на 100.5: новый стоп 100.14 НЕ проверяется на этом же тике.
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 0), 100.5)
        self.assertIsNone(reason)
        self.assertTrue(pos["be_active"])
        self.assertAlmostEqual(pos["stop_price"], 100.14)

    def test_ts_activates_at_0_5pct_with_offset_0_4(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 0), 101.0)
        self.assertIsNone(reason)
        self.assertTrue(pos["ts_active"])
        self.assertAlmostEqual(pos["trail_peak_price"], 101.0)
        # Стоп = максимум*(1-0.40%) = 100.596; выше BE-уровня 100.14.
        self.assertAlmostEqual(pos["stop_price"], 101.0 * 0.996)
        # Следующий шаг: 101.0 * (1 + 1.00%) = 102.01.
        self.assertAlmostEqual(pos["trail_next_step_price"], 102.01, places=6)

    def test_ts_step_is_exactly_1_percent(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        guard.manage(pos, datetime(2026, 10, 27, 12, 0), 101.0)
        # Ниже следующего шага (102.01) стоп не двигается.
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 1), 102.0)
        self.assertIsNone(reason)
        self.assertAlmostEqual(pos["stop_price"], 101.0 * 0.996)
        # Достигнут 102.01 -> стоп переносится на новый максимум с отступом 0.40%.
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 2), 102.01)
        self.assertIsNone(reason)
        self.assertAlmostEqual(pos["stop_price"], 102.01 * 0.996, places=6)
        self.assertAlmostEqual(pos["trail_next_step_price"], 102.01 * 1.01, places=6)

    def test_ts_never_lowers_stop(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        guard.manage(pos, datetime(2026, 10, 27, 12, 0), 102.0)
        highest = pos["stop_price"]
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 1), 101.0)
        self.assertGreaterEqual(pos["stop_price"], highest)

    def test_be_and_ts_keep_max_protection(self):
        """BE не ухудшает уровень TS и наоборот: stop_price = max(все уровни)."""
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 0), 101.5)
        self.assertIsNone(reason)
        # BE-стоп 100.14, TS-стоп 101.5*0.996 = 101.094 -> итоговый = TS (максимум).
        self.assertTrue(pos["be_active"])
        self.assertTrue(pos["ts_active"])
        self.assertAlmostEqual(pos["stop_price"], max(100.14, 101.5 * 0.996), places=6)
        self.assertAlmostEqual(pos["stop_price"], 101.5 * 0.996, places=6)

    def test_be_level_holds_when_ts_would_be_lower(self):
        """Если TS-стоп ниже BE-уровня, защита не понижается (максимум)."""
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 99.5, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        guard.manage(pos, datetime(2026, 10, 27, 12, 0), 100.5)
        # TS-стоп: 100.5*0.996 = 100.098 < BE 100.14 -> остаётся BE.
        self.assertAlmostEqual(pos["stop_price"], 100.14, places=6)
        self.assertEqual(pos["stop_type"], v3.EXIT_BREAKEVEN)

    def test_trailing_exit_and_slippage(self):
        cfg = self._cfg()
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        guard = v3.PositionGuard(ctx)
        pos = {"entry_price": 100.0, "stop_price": 97.0, "stop_type": v3.EXIT_INITIAL_BST_SL,
               "entry_commission": 0.05, "be_active": False, "ts_active": False,
               "trail_peak_price": None, "trail_step_anchor": None, "trail_next_step_price": None}
        guard.manage(pos, datetime(2026, 10, 27, 12, 0), 101.0)
        reason = guard.manage(pos, datetime(2026, 10, 27, 12, 1), 100.5)
        self.assertEqual(reason, v3.EXIT_TRAILING)  # 100.5 <= стоп 100.596
        self.assertAlmostEqual(pos["exit_price"], 100.5 * (1 - 0.0002))


# ---------------------------------------------------------------------------
# Режимы ADX
# ---------------------------------------------------------------------------

class TestAdxModes(unittest.TestCase):
    def _cfg(self):
        return make_cfg()

    def _verdict(self, mode, adx, prev1=None, prev2=None):
        return v3.adx_mode_verdict(mode, snap(adx=adx, adx_prev1=prev1, adx_prev2=prev2), self._cfg())

    def test_adx_a_strict_threshold(self):
        self.assertEqual(self._verdict("ADX_A", 24.0), [v3.R_ADX_TOO_LOW])
        self.assertEqual(self._verdict("ADX_A", 25.0), [v3.R_ADX_TOO_LOW])  # строго > 25
        self.assertEqual(self._verdict("ADX_A", 25.1), [])

    def test_adx_b_rising(self):
        # 21 -> 22 -> 23: разрешение (текущий 23 выше 22).
        self.assertEqual(self._verdict("ADX_B", 23.0, 22.0, 21.0), [])
        # 27 -> 27 -> 27: разрешения нет (равенство не рост).
        self.assertEqual(self._verdict("ADX_B", 27.0, 27.0, 27.0), [v3.R_ADX_NOT_RISING])
        # 29 -> 27 -> 25: разрешения нет (падение).
        self.assertEqual(self._verdict("ADX_B", 25.0, 27.0, 29.0), [v3.R_ADX_NOT_RISING])
        # Ниже 20 — слишком слабый.
        self.assertEqual(self._verdict("ADX_B", 19.0, 18.0, 17.0), [v3.R_ADX_TOO_LOW])

    def test_adx_c_sustained_rise(self):
        # 20 -> 21 -> 23: разрешение (два последовательных роста).
        self.assertEqual(self._verdict("ADX_C", 23.0, 21.0, 20.0), [])
        # 22 -> 24 -> 23: разрешения нет.
        self.assertEqual(self._verdict("ADX_C", 23.0, 24.0, 22.0), [v3.R_ADX_NOT_SUSTAINED])
        # Рост один интервал — недостаточно.
        self.assertEqual(self._verdict("ADX_C", 23.0, 22.0, 24.0), [v3.R_ADX_NOT_SUSTAINED])

    def test_adx_d_soft_rising(self):
        # Растёт выше 20 — разрешение.
        self.assertEqual(self._verdict("ADX_D", 21.0, 20.0, 19.0), [])
        # 26 -> 26 (не снижается, >= 25) — разрешение по второй ветке.
        self.assertEqual(self._verdict("ADX_D", 26.0, 26.0, 25.0), [])
        # 27 -> 26 (>= 25, не снижается) — разрешение.
        self.assertEqual(self._verdict("ADX_D", 27.0, 26.0, 25.0), [])
        # 29 -> 27 -> 25: 25 >= 25, но снижается — разрешения нет.
        self.assertEqual(self._verdict("ADX_D", 25.0, 27.0, 29.0), [v3.R_ADX_NOT_SOFT])
        # 24 -> 25 (ниже 25 и не растёт) — разрешения нет.
        self.assertEqual(self._verdict("ADX_D", 24.0, 25.0, 26.0), [v3.R_ADX_NOT_SOFT])

    def test_adx_not_ready(self):
        self.assertEqual(self._verdict("ADX_A", None), [v3.R_ADX_NOT_READY])
        self.assertEqual(self._verdict("ADX_B", None), [v3.R_ADX_NOT_READY])

    def test_adx_direction_note_in_report(self):
        # ADX фильтрует только СИЛУ тренда; направление остаётся за БСТ/МСТ/MACD.
        cfg = self._cfg()
        vals, reasons = v3.evaluate_filters(("ADX",), 100.0, datetime(2026, 10, 27, 12, 0),
                                            snap(adx=30.0, adx_prev1=28.0, adx_prev2=27.0,
                                                 pdi=25.0, ndi=10.0),
                                            None, cfg, "ADX_B")
        self.assertEqual(reasons, [])
        self.assertAlmostEqual(vals["adx14"], 30.0)
        self.assertAlmostEqual(vals["adx_prev1"], 28.0)


# ---------------------------------------------------------------------------
# Фильтры EMA/RSI/VWAP
# ---------------------------------------------------------------------------

class TestOtherFilters(unittest.TestCase):
    def _cfg(self):
        return make_cfg()

    def test_ema_pass_fail_not_ready(self):
        cfg = self._cfg()
        cfg["filters"]["ema"]["mode"] = "price_above_ema200"
        ts = datetime(2026, 10, 27, 12, 0)
        vals, reasons = v3.evaluate_filters(("EMA",), 101.0, ts, snap(ema_slow=100.0, ema_fast=99.0, n=200), None, cfg)
        self.assertEqual(reasons, [])
        vals, reasons = v3.evaluate_filters(("EMA",), 99.0, ts, snap(ema_slow=100.0, ema_fast=99.5, n=200), None, cfg)
        self.assertIn(v3.R_EMA_FILTER_FAILED, reasons)
        vals, reasons = v3.evaluate_filters(("EMA",), 101.0, ts, snap(ema_slow=100.0, n=199), None, cfg)
        self.assertIn(v3.R_EMA_NOT_READY, reasons)

    def test_ema50_above_ema200_mode(self):
        cfg = self._cfg()
        cfg["filters"]["ema"]["mode"] = "ema50_above_ema200"
        ts = datetime(2026, 10, 27, 12, 0)
        vals, reasons = v3.evaluate_filters(("EMA",), 101.0, ts,
                                            snap(ema_slow=100.0, ema_fast=100.5, n=200), None, cfg)
        self.assertEqual(reasons, [])
        vals, reasons = v3.evaluate_filters(("EMA",), 101.0, ts,
                                            snap(ema_slow=100.0, ema_fast=99.5, n=200), None, cfg)
        self.assertIn(v3.R_EMA_FILTER_FAILED, reasons)

    def test_rsi_windows(self):
        cfg = self._cfg()
        ts = datetime(2026, 10, 27, 12, 0)
        vals, reasons = v3.evaluate_filters(("RSI",), 100.0, ts, snap(rsi=55.0), None, cfg)
        self.assertEqual(reasons, [])
        vals, reasons = v3.evaluate_filters(("RSI",), 100.0, ts, snap(rsi=50.0), None, cfg)
        self.assertIn(v3.R_RSI_TOO_LOW, reasons)   # <= 50 запрещено
        vals, reasons = v3.evaluate_filters(("RSI",), 100.0, ts, snap(rsi=70.0), None, cfg)
        self.assertEqual(reasons, [])              # 70 допустимо (<=70)
        vals, reasons = v3.evaluate_filters(("RSI",), 100.0, ts, snap(rsi=70.1), None, cfg)
        self.assertIn(v3.R_RSI_TOO_HIGH, reasons)
        vals, reasons = v3.evaluate_filters(("RSI",), 100.0, ts, snap(rsi=None), None, cfg)
        self.assertIn(v3.R_RSI_NOT_READY, reasons)

    def test_vwap_tick_weighted(self):
        rows = [
            (datetime(2026, 10, 27, 7, 0, 0, tzinfo=UTC), 100.0, 10),
            (datetime(2026, 10, 27, 7, 0, 5, tzinfo=UTC), 101.0, 30),
            (datetime(2026, 10, 27, 7, 0, 9, tzinfo=UTC), 102.0, 10),
        ]
        vwap = v3.VwapDay(rows)
        expected = (100 * 10 + 101 * 30 + 102 * 10) / 50
        self.assertAlmostEqual(vwap.at(rows[-1][0]), expected)
        self.assertEqual(vwap.at(datetime(2026, 10, 27, 6, 0, tzinfo=UTC)), None)

    def test_all_failed_reasons_collected(self):
        cfg = self._cfg()
        ts = datetime(2026, 10, 27, 12, 0)
        vals, reasons = v3.evaluate_filters(("EMA", "RSI", "VWAP", "ADX"), 90.0, ts,
                                            snap(ema_slow=100.0, ema_fast=100.0, rsi=45.0,
                                                 adx=10.0, n=200, adx_prev1=12.0),
                                            None, cfg, "ADX_A")
        self.assertIn(v3.R_EMA_FILTER_FAILED, reasons)
        self.assertIn(v3.R_RSI_TOO_LOW, reasons)
        self.assertIn(v3.R_VWAP_NOT_READY, reasons)
        self.assertIn(v3.R_ADX_TOO_LOW, reasons)


# ---------------------------------------------------------------------------
# Без заглядывания в будущее
# ---------------------------------------------------------------------------

class TestNoFutureData(unittest.TestCase):
    def _candle(self, end_hour, close):
        return {"date": "2026-10-27", "start_min": end_hour * 60 - 1, "end": datetime(2026, 10, 27, end_hour, 0),
                "open": close, "high": close, "low": close, "close": close,
                "volume": 10, "open_known": True, "close_known": True,
                "n_ticks": 1, "n_batches": 1, "n_ambiguous_batches": 0}

    def test_snapshot_uses_only_closed_candles(self):
        cfg = make_cfg()
        series = v3.TFIndicatorSeries(1, cfg)
        series.feed_candles([self._candle(11, 100.0), self._candle(12, 101.0), self._candle(13, 102.0)])
        # В 12:30 доступна только свеча, закрывшаяся в 12:00.
        s = series.snapshot_at(datetime(2026, 10, 27, 12, 30))
        self.assertEqual(s["end"], datetime(2026, 10, 27, 12, 0))
        self.assertAlmostEqual(s["close"], 101.0)
        # Свеча, закрывшаяся ровно в T, доступна в T (end <= T).
        s = series.snapshot_at(datetime(2026, 10, 27, 12, 0))
        self.assertAlmostEqual(s["close"], 101.0)
        # В 11:59 доступна только свеча, закрывшаяся в 11:00.
        s = series.snapshot_at(datetime(2026, 10, 27, 11, 59))
        self.assertAlmostEqual(s["close"], 100.0)
        # До первой закрытой свечи снапшота нет.
        self.assertIsNone(series.snapshot_at(datetime(2026, 10, 27, 10, 0)))

    def test_adx_history_in_snapshots(self):
        cfg = make_cfg()
        series = v3.TFIndicatorSeries(1, cfg)
        candles = []
        for i in range(40):
            h = 8 + i // 60
            m = 10 + i
            candles.append({"date": "2026-10-27", "start_min": 0,
                            "end": datetime(2026, 10, 27, h, m % 60),
                            "open": 100 + i * 0.1, "high": 100.5 + i * 0.1, "low": 99.5 + i * 0.1,
                            "close": 100 + i * 0.1, "volume": 10,
                            "open_known": True, "close_known": True,
                            "n_ticks": 1, "n_batches": 1, "n_ambiguous_batches": 0})
        series.feed_candles(candles)
        last = series.snapshot_at(datetime(2026, 10, 27, 23, 0))
        prev = series.snapshot_at(datetime(2026, 10, 27, 22, 59))
        self.assertIsNotNone(last["adx"])
        # adx_prev1 снапшота — это ADX предыдущей закрытой свечи.
        self.assertAlmostEqual(last["adx_prev1"], prev["adx"])
        self.assertIsNotNone(last["adx_prev2"])


# ---------------------------------------------------------------------------
# Метрики
# ---------------------------------------------------------------------------

class TestMetrics(unittest.TestCase):
    def _day(self, nets_and_reasons):
        dr = v3.DayResult("2026-10-27")
        for i, (net, reason) in enumerate(nets_and_reasons):
            dr.trades.append({
                "date": "2026-10-27", "signal_time": "2026-10-27T09:%02d:00" % i,
                "entry_time": "2026-10-27T09:%02d:30" % i,
                "exit_time": "2026-10-27T10:%02d:30" % i,
                "entry_price": 100.0, "exit_price": 100.0 + net,
                "exit_reason": reason, "gross_pnl_per_share": net + 0.1,
                "net_pnl_per_share": net, "initial_risk_pct": 2.0,
                "be_active": False, "ts_active": False,
            })
        return dr

    def test_max_loss_streak(self):
        m = v3.compute_metrics([self._day([
            (1.0, v3.EXIT_TRAILING), (-0.5, v3.EXIT_INITIAL_SL), (-0.4, v3.EXIT_INITIAL_SL),
            (0.6, v3.EXIT_SESSION_END), (-0.2, v3.EXIT_INITIAL_SL),
        ])])
        self.assertEqual(m["max_loss_streak"], 2)
        self.assertEqual(m["exits_initial_sl"], 3)
        self.assertEqual(m["exits_trailing"], 1)
        self.assertEqual(m["exits_session_end"], 1)

    def test_profit_factor_and_drawdown(self):
        m = v3.compute_metrics([self._day([
            (2.0, v3.EXIT_TRAILING), (-1.0, v3.EXIT_INITIAL_SL),
        ])])
        self.assertAlmostEqual(m["profit_factor"], 2.0)
        self.assertAlmostEqual(m["max_drawdown_per_share"], 1.0)
        self.assertEqual(m["profitable_trades"], 1)
        self.assertEqual(m["losing_trades"], 1)

    def test_metrics_sorted_chronology(self):
        dr1 = self._day([(1.0, v3.EXIT_TRAILING)])
        dr2 = v3.DayResult("2026-10-28")
        dr2.trades.append({
            "date": "2026-10-28", "signal_time": "2026-10-28T09:00:00",
            "entry_time": "2026-10-28T09:00:30", "exit_time": "2026-10-28T10:00:30",
            "entry_price": 100.0, "exit_price": 98.0, "exit_reason": v3.EXIT_INITIAL_SL,
            "gross_pnl_per_share": -2.0, "net_pnl_per_share": -2.0,
            "initial_risk_pct": 2.0, "be_active": False, "ts_active": False,
        })
        m = v3.compute_metrics_sorted([dr1, dr2])
        self.assertEqual(m["max_loss_streak"], 1)
        self.assertAlmostEqual(m["max_drawdown_per_share"], 2.0)

    def test_reject_counts_from_counters(self):
        dr = v3.DayResult("2026-10-27")
        dr.reject_counts = {v3.R_ADX_TOO_LOW: 3, v3.R_RSI_TOO_HIGH: 2}
        dr.rejects = []
        m = v3.compute_metrics([dr])
        self.assertEqual(m["rejected_by_reason"][v3.R_ADX_TOO_LOW], 3)


# ---------------------------------------------------------------------------
# Выбор стопа
# ---------------------------------------------------------------------------

class TestStopSelection(unittest.TestCase):
    def _row(self, stop, trades, sl, sl_loss, net, dd):
        return {"stop_mode": stop, "entries_opened": trades, "trades_closed": trades,
                "exits_initial_sl": sl, "initial_sl_loss_sum": sl_loss,
                "total_loss_sum": sl_loss, "net_pnl": net, "max_drawdown": dd,
                "win_rate": None, "profit_factor": None, "max_loss_streak": 0}

    def test_prefers_fewer_sl_hits_then_less_loss(self):
        rows = [
            self._row("BST", 30, 5, -2.0, 3.0, 2.5),
            self._row("OPEN", 40, 3, -1.0, 2.0, 2.0),
            self._row("OPEN_MINUS_002", 20, 3, -1.5, 1.0, 1.5),
        ]
        chosen, lines = v3.select_stop(rows, min_trades=10)
        self.assertEqual(chosen, "OPEN")  # меньше срабатываний SL (3), затем меньше потерь (-1.0)

    def test_negative_net_not_eligible(self):
        rows = [
            self._row("BST", 30, 5, -2.0, -3.0, 2.5),
            self._row("OPEN", 40, 8, -4.0, -1.0, 3.0),
        ]
        chosen, lines = v3.select_stop(rows, min_trades=10)
        self.assertEqual(chosen, "BST")  # оба убыточны -> резервное правило: меньше срабатываний SL (5 < 8)
        self.assertTrue(any("ВНИМАНИЕ" in l for l in lines))

    def test_small_sample_excluded(self):
        rows = [
            self._row("BST", 30, 5, -2.0, 3.0, 2.5),
            self._row("OPEN", 5, 0, 0.0, 9.0, 0.5),  # мало сделок
        ]
        chosen, lines = v3.select_stop(rows, min_trades=10)
        self.assertEqual(chosen, "BST")


# ---------------------------------------------------------------------------
# Запись CSV (UTF-8 с BOM)
# ---------------------------------------------------------------------------

class TestCsvWriter(unittest.TestCase):
    def test_bom_and_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.csv"
            v3.write_csv_bom(path, ["a", "b"], [{"a": 1.5, "b": None}, {"a": "x", "b": True}])
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            text = raw.decode("utf-8-sig")
            lines = text.strip().splitlines()
            self.assertEqual(lines[0], "a,b")
            self.assertEqual(lines[1], "1.5,")
            self.assertEqual(lines[2], "x,yes")

    def test_fmt_csv_float(self):
        self.assertEqual(v3.fmt_csv(0.001), "0.001")
        self.assertEqual(v3.fmt_csv(2.0), "2")
        self.assertEqual(v3.fmt_csv(None), "")
        self.assertEqual(v3.fmt_csv(False), "no")


# ---------------------------------------------------------------------------
# Интеграция на реальных данных (требует тики в репозитории)
# ---------------------------------------------------------------------------

@unittest.skipUnless(TICK_1027.is_file(), "нет тиков 2026-10-27")
class TestIntegrationRealData(unittest.TestCase):
    def test_day_stream_and_replay_consistency(self):
        cfg = make_cfg()
        ticks = load_ticks([TICK_1027])
        self.assertGreater(len(ticks), 1000)
        recorder = v3.record_day_stream(ticks, cfg)
        stream = recorder.stream
        self.assertGreater(len(stream), 1000)
        ev = v3.event_indices(stream)
        self.assertGreater(len(ev), 0)
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        res = v3.MatrixReplay(ctx, "A", "BST", "NONE", (), None, "TEST", "2026-10-27",
                              None, None).run(stream, ev)
        # Все сделки открыты после сигналов и закрыты с известной причиной.
        for t in res.trades:
            self.assertGreater(t["entry_price"], 0)
            if t.get("exit_price") is not None:
                self.assertIn(t["exit_reason"], {
                    v3.EXIT_INITIAL_BST_SL, v3.EXIT_BREAKEVEN, v3.EXIT_TRAILING,
                    v3.EXIT_SESSION_END})
        m = v3.compute_metrics([res])
        self.assertAlmostEqual(
            m["net_pnl_per_share_total"],
            round(sum(t["net_pnl_per_share"] for t in res.trades if t.get("exit_price") is not None), 6),
            places=5)

    def test_full_scan_equals_jump_on_real_day(self):
        cfg = make_cfg()
        ticks = load_ticks([TICK_1027])
        recorder = v3.record_day_stream(ticks, cfg)
        stream = recorder.stream
        ctx = v3.EngineContext(cfg, v3.BE_TS_NEW)
        res_jump = v3.MatrixReplay(ctx, "B", "BST", "NONE", (), None, "TEST", "2026-10-27",
                                   None, None).run(stream, v3.event_indices(stream))
        res_full = v3.MatrixReplay(ctx, "B", "BST", "NONE", (), None, "TEST", "2026-10-27",
                                   None, None).run(stream, list(range(len(stream))))
        self.assertEqual(len(res_jump.trades), len(res_full.trades))
        for t1, t2 in zip(res_jump.trades, res_full.trades):
            self.assertEqual(t1["entry_time"], t2["entry_time"])
            self.assertEqual(t1["exit_reason"], t2["exit_reason"])
            self.assertAlmostEqual(t1["net_pnl_per_share"], t2["net_pnl_per_share"], places=9)

    def test_filters_snapshot_on_1m_candles(self):
        cfg = make_cfg()
        data_dir = ROOT / "data"
        dates = v3.validated_full_dates(data_dir)
        self.assertGreaterEqual(len(dates), 20)
        warmups = [d for d in dates if d < "2026-10-27"]
        series = v3.build_series(v3.CandleHistory(data_dir, 1), cfg, "2026-10-27", warmups)
        self.assertGreater(series.candles_used, 0)
        # Свеча 09:00 закрывается в 09:01 — в 09:00:30 она ещё НЕ доступна.
        s_before = series.snapshot_at(datetime(2026, 10, 27, 9, 0, 30))
        if s_before is not None:
            self.assertLess(s_before["end"], datetime(2026, 10, 27, 9, 0, 30))



class TestWilderRegression(unittest.TestCase):
    def test_adx_wilder_sum_seed(self):
        # Period 2: seed TR=4, +DM=2, -DM=0. Next DX=0,
        # then DX=50; first ADX=(0+50)/2=25.
        adx = v3.ADXWilder(2)
        results = [adx.update(*bar) for bar in [
            (10, 8, 9), (11, 9, 10), (12, 10, 11),
            (11, 9, 10), (10, 8, 9),
        ]]
        self.assertIsNone(results[2][0])
        self.assertAlmostEqual(results[3][1], 25.0)
        self.assertAlmostEqual(results[3][2], 25.0)
        self.assertAlmostEqual(results[4][0], 25.0)
        self.assertAlmostEqual(results[4][1], 12.5)
        self.assertAlmostEqual(results[4][2], 37.5)

    def test_sorted_loss_streak_resets_on_win_and_zero(self):
        dr = TestMetrics()._day([
            (-1.0, v3.EXIT_INITIAL_SL), (1.0, v3.EXIT_TRAILING),
            (-1.0, v3.EXIT_INITIAL_SL), (0.0, v3.EXIT_SESSION_END),
            (-1.0, v3.EXIT_INITIAL_SL), (-1.0, v3.EXIT_INITIAL_SL),
        ])
        self.assertEqual(v3.compute_metrics_sorted([dr])["max_loss_streak"], 2)


class TestRejectedSignalCount(unittest.TestCase):
    def test_streamed_rejects_count_rows_not_reasons(self):
        dr = v3.DayResult("2026-01-01")
        dr.signals = 2
        dr.rejects = [{"reasons": "EMA;RSI"}, {"reasons": "EMA"}]
        before = v3.compute_metrics([dr])
        self.assertEqual(before["rejected_signals"], 2)
        dr.rejected_count = len(dr.rejects)
        dr.reject_counts = {"EMA": 2, "RSI": 1}
        dr.rejects = []
        after = v3.compute_metrics([dr])
        self.assertEqual(after["rejected_signals"], 2)
        self.assertEqual(after["rejected_ema"], before["rejected_ema"])
        self.assertEqual(after["rejected_rsi"], before["rejected_rsi"])

    def test_mixed_streamed_and_in_memory(self):
        a = v3.DayResult("a")
        a.rejects = [{"reasons": "EMA;RSI"}]
        b = v3.DayResult("b")
        b.rejected_count = 2
        b.reject_counts = {"EMA": 2, "RSI": 2}
        self.assertEqual(v3.compute_metrics([a, b])["rejected_signals"], 3)


if __name__ == "__main__":
    unittest.main()

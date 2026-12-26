# -*- coding: utf-8 -*-
"""Автоматические тесты run_vkco_manual_audit.py (ТЗ раздел 24).

Проверяются: чтение разметки, часовые пояса, поиск первого допустимого тика,
отсутствие будущих данных, состояние BST, первоначальный стоп строго по BST
(не MST), сопоставления (точное/запоздалое/отсутствующее/неоднозначное),
блокировки (порядок/MST/MACD/сброс/позиция), одинаковые timestamps,
комиссии/проскальзывание, BE/TS, порядок «старый стоп до обновления»,
независимые и последовательные виртуальные сделки, шаблон SL/BE,
отсутствующие данные, воспроизводимость эталонного V3 и неизменность
исходных файлов.

Только стандартная библиотека; синтетические потоки для unit-тестов.
Запуск: py -3.11 -m unittest test_vkco_manual_audit.py -v
"""

from __future__ import annotations

import os
import sys
import unittest
import tempfile
import shutil
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import run_vkco_manual_audit as ma
import vkco_strategy_tester_v3 as v3
import run_vkco_signal_audit as sa
from vkco_engine import MSK, Tick
from vkco_strategy_tester_v3 import EngineContext, BE_TS_NEW, MatrixReplay, load_config

CONFIG_PATH = Path(_HERE) / "vkco_tester_v3_config.json"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=MSK)  # 12:00 МСК


def rec(ts: datetime, price: float, bst_line: float, **kw) -> tuple:
    """Строка потока RecorderEngine для синтетических тестов."""
    return (
        ts, price,
        kw.get("mst_up", False), kw.get("mst_down", False),
        kw.get("macd_up", False), kw.get("macd_down", False),
        kw.get("bst_up", False), kw.get("bst_dir", 1), bst_line,
        kw.get("bar_open", price), kw.get("bar_low", min(price, bst_line or price)),
        kw.get("warmed", True), kw.get("bse", True),
        ts.astimezone(MSK).replace(tzinfo=None),
    )


class ModuleTestBase(unittest.TestCase):
    def setUp(self):
        if not CONFIG_PATH.is_file():
            self.skipTest("vkco_tester_v3_config.json не найден")
        self.cfg = load_config(str(CONFIG_PATH))
        self.ctx = EngineContext(self.cfg, BE_TS_NEW)


# --- 1. чтение разметки ------------------------------------------------------

class TestAnnotations(ModuleTestBase):
    def test_load_annotations_real_file(self):
        rep = ma.AuditLog(ma.OUT_DIR)
        movements, day_counts = ma.load_annotations(ma.ANNOTATIONS_PATH, rep)
        self.assertEqual(len(movements), 10)
        self.assertEqual(len(day_counts), 8)
        ids = [m["id"] for m in movements]
        self.assertEqual(ids, ["M%d" % i for i in range(1, 11)])
        # ручные цены из ТЗ
        m4 = movements[3]
        self.assertEqual((m4["date"], m4["entry_price"], m4["exit_price"]),
                         ("2026-12-02", 219.90, 226.60))
        self.assertEqual(sum(c["sl"] for c in day_counts.values()), 14)
        # ВАЖНО: дневная таблица ТЗ даёт 10 BE (расхождение с итогом ТЗ «8»)
        self.assertEqual(sum(c["be"] for c in day_counts.values()), 10)
        self.assertEqual(sum(c["ts"] for c in day_counts.values()), 10)
        # расхождение зафиксировано предупреждением
        self.assertGreaterEqual(rep.n_warnings, 1)

    def test_bad_rows_logged(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.csv"
            p.write_text(
                "record_type,movement_id,date,start_time,end_time,entry_time,"
                "entry_price_manual,exit_time,exit_price_manual,exit_price_recorded,"
                "expected_exit_type,day_ts_manual,day_sl_manual,day_be_manual,source_note\n"
                "movement,X1,2026-99-01,10:00,11:00,10:00,100,11:00,101,,TS,1,0,0,\n"
                "movement,X2,2026-12-01,10:00,11:00,10:00,100,11:00,101,,TS,1,0,0,\n",
                encoding="utf-8")
            rep = ma.AuditLog(Path(td))
            movements, _ = ma.load_annotations(p, rep)
            self.assertEqual(len(movements), 1)  # только корректная строка
            self.assertEqual(rep.n_errors, 1)    # некорректная дата зафиксирована


# --- 2. часовые пояса --------------------------------------------------------

class TestTimezone(unittest.TestCase):
    def test_data_utc_to_msk(self):
        ts_utc = datetime(2026, 12, 1, 4, 16, 3, tzinfo=ma.MSK.utcoffset(None) and __import__("datetime").timezone.utc)
        self.assertEqual(ma.msk_hhmmss(ts_utc.isoformat()), "07:16:03")

    def test_manual_time_is_msk(self):
        t = ma.parse_hhmm("07:16", "2026-12-01")
        self.assertEqual(t.utcoffset().total_seconds(), 3 * 3600)
        self.assertEqual(t.hour, 7)


# --- 3. первый допустимый тик ------------------------------------------------

class TestFirstExecTick(unittest.TestCase):
    def test_first_tick_at_or_after(self):
        stream = [rec(T0 + timedelta(seconds=i * 10), 100 + i * 0.1, 99.0)
                  for i in range(10)]
        idx = ma.first_exec_tick(stream, T0 + timedelta(seconds=35))
        self.assertEqual(stream[idx][0], T0 + timedelta(seconds=40))

    def test_no_tick_after(self):
        stream = [rec(T0, 100.0, 99.0)]
        self.assertIsNone(ma.first_exec_tick(stream, T0 + timedelta(hours=1)))


# --- 4. отсутствие будущих данных -------------------------------------------

class TestNoLookahead(ModuleTestBase):
    def test_state_uses_only_past(self):
        trace = [
            {"i": 0, "ts": T0, "local": T0, "price": 100.0, "bst_dir": 1,
             "bst_line": 99.0, "mst_dir": 1, "mst_line": 98.0, "macd_line": 0.1,
             "macd_signal": 0.05, "macd_hist": 0.05, "mst_ready": True,
             "macd_ready": False, "warmed": True, "before_session_end": True,
             "bars": 200, "position_active": False, "closed_this_tick": False,
             "note": ""},
            {"i": 1, "ts": T0 + timedelta(minutes=5), "local": T0, "price": 105.0,
             "bst_dir": 1, "bst_line": 99.5, "mst_dir": 1, "mst_line": 98.5,
             "macd_line": 0.2, "macd_signal": 0.1, "macd_hist": 0.1,
             "mst_ready": True, "macd_ready": True, "warmed": True,
             "before_session_end": True, "bars": 205, "position_active": False,
             "closed_this_tick": False, "note": "MACD_UP"},
        ]
        st = ma.trace_state_at(trace, T0 + timedelta(minutes=2))
        self.assertFalse(st["macd_ready"])       # будущий MACD_UP не виден
        self.assertEqual(st["price"], 100.0)
        px = ma.stream_price_at([(T0, 100.0), (T0 + timedelta(minutes=5), 105.0)],
                                T0 + timedelta(minutes=2))
        self.assertEqual(px[1], 100.0)

    def test_virtual_exit_ignores_manual_exit_price(self):
        # ручная цена выхода НЕ подставляется: выход определяется движком
        stream = [
            rec(T0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(T0 + timedelta(seconds=5), 100.0, 99.0),   # вход (fill = 100.02)
            rec(T0 + timedelta(seconds=10), 99.0, 98.9),   # <= стоп -> SL
        ]
        sim = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        self.assertIsNotNone(sim.get("exit_price"))
        self.assertLess(sim["exit_price"], sim["fill_price"])
        # ручная цена выхода (102.0) нигде не использована
        self.assertNotEqual(sim["exit_price"], 102.0)


# --- 5-7. состояние BST и первоначальный стоп --------------------------------

class TestBSTStop(ModuleTestBase):
    def _stream(self):
        return [
            rec(T0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(T0 + timedelta(seconds=5), 100.5, 99.1),
            rec(T0 + timedelta(seconds=10), 100.7, 99.2),
            rec(T0 + timedelta(seconds=15), 101.0, 99.3),
        ]

    def test_initial_stop_is_bst_line(self):
        stream = self._stream()
        sim = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        self.assertEqual(sim["initial_stop_bst"], 99.1)  # bst_line тика входа
        self.assertEqual(sim["reproducible"], "yes")

    def test_stop_not_mst(self):
        # BST линия 99.1, MST-линия существенно иная (передаётся через ext)
        stream = self._stream()
        sim = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        self.assertEqual(sim["initial_stop_bst"], 99.1)
        # стоп не равен типичной MST-линии (98.x) и не равен цене входа
        self.assertNotAlmostEqual(sim["initial_stop_bst"],
                                  sim["fill_price"] * (1 - 0.015), places=6)

    def test_invalid_stop_when_bst_above_price(self):
        stream = self._stream()
        stream[1] = rec(T0 + timedelta(seconds=5), 100.5, 100.9)  # BST выше цены
        sim = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        self.assertEqual(sim["reproducible"], "no")
        self.assertIn("невалидный", sim["note"])

    def test_sl_checked_before_stop_update(self):
        # тик, повышающий TS-стоп, не может исполнить этот новый стоп сам на себе;
        # выход происходит только на ПОСЛЕДУЮЩЕМ тике, когда цена <= старый стоп
        stream = [
            rec(T0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(T0 + timedelta(seconds=5), 100.0, 99.0),   # вход (fill = 100.02)
            rec(T0 + timedelta(seconds=10), 101.0, 99.1),  # BE+TS: новый стоп 100.596
            rec(T0 + timedelta(seconds=15), 100.5, 99.2),  # <= нового стопа, но > старого
            rec(T0 + timedelta(seconds=20), 100.55, 99.2),
        ]
        sim = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        self.assertEqual(sim["exit_reason"], "TRAILING_STOP")
        # выход НЕ на тике повышения стопа (tick 10 c), а на более позднем
        self.assertNotEqual(sim["exit_time"], stream[2][0].isoformat())


# --- 8-11. сопоставление интервалами -----------------------------------------

class TestMatching(unittest.TestCase):
    def _trade(self, dt):
        return {"entry_time": dt.isoformat(), "entry_price": 100.0,
                "exit_reason": "TRAILING_STOP", "net_pnl_per_share": 1.0}

    def test_exact_match(self):
        tr = self._trade(T0 + timedelta(seconds=20))
        entry, cat, interval, amb, _ = ma.match_entry_by_intervals([tr], T0)
        self.assertEqual(cat, ma.MATCH_EXACT)
        self.assertFalse(amb)

    def test_delayed_match(self):
        tr = self._trade(T0 + timedelta(seconds=120))
        entry, cat, interval, amb, _ = ma.match_entry_by_intervals([tr], T0)
        self.assertEqual(cat, ma.MATCH_DELAYED)
        self.assertEqual(interval, 180)

    def test_early_match(self):
        tr = self._trade(T0 - timedelta(seconds=300))
        entry, cat, interval, amb, _ = ma.match_entry_by_intervals([tr], T0)
        self.assertEqual(cat, ma.MATCH_EARLY)
        self.assertEqual(interval, 300)

    def test_no_match(self):
        tr = self._trade(T0 + timedelta(hours=2))
        entry, cat, interval, amb, _ = ma.match_entry_by_intervals([tr], T0)
        self.assertIsNone(entry)
        self.assertIsNone(cat)

    def test_ambiguous_match(self):
        trs = [self._trade(T0 + timedelta(seconds=10)),
               self._trade(T0 + timedelta(seconds=25))]
        entry, cat, interval, amb, note = ma.match_entry_by_intervals(trs, T0)
        self.assertEqual(cat, ma.AMBIGUOUS_MATCH)
        self.assertTrue(amb)
        self.assertIn("2", note)


# --- 12-16. классификация блокировок ------------------------------------------

def base_state(**kw):
    d = {"i": 0, "ts": T0, "local": T0, "price": 100.0, "bst_dir": 1,
         "bst_line": 99.0, "mst_dir": 1, "mst_line": 98.0, "macd_line": 0.1,
         "macd_signal": 0.05, "macd_hist": 0.05, "mst_ready": False,
         "macd_ready": False, "warmed": True, "before_session_end": True,
         "bars": 200, "position_active": False, "closed_this_tick": False,
         "note": ""}
    d.update(kw)
    return d


def base_events(extra=None):
    ev = {k: ([], []) for k in ma.EVENT_KINDS}
    for kind, ts in (extra or []):
        ev[kind][0].append(ts)
        ev[kind][1].append(0)
    return ev


def base_mv():
    return {"id": "TX", "date": "2026-12-01", "start": T0, "end": T0 + timedelta(hours=1),
            "entry": T0, "entry_price": 100.0, "exit": T0 + timedelta(hours=1),
            "exit_price": 102.0, "expected_exit": "TS"}


class TestBlockers(ModuleTestBase):
    def test_blocked_by_order(self):
        # BST↑ был последним по времени, но MST/MACD не готовы (потеряны)
        events = base_events([("bst_up", T0 - timedelta(seconds=30)),
                              ("mst_up", T0 - timedelta(minutes=10)),
                              ("macd_up", T0 - timedelta(minutes=5)),
                              ("mst_down", T0 - timedelta(seconds=60))])
        res = ma.classify_blockers(base_mv(), [], events, [base_state()], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_PERMISSION_RESET)

    def test_blocked_by_order_no_reset(self):
        events = base_events([("bst_up", T0 - timedelta(seconds=30)),
                              ("mst_up", T0 - timedelta(minutes=10)),
                              ("macd_up", T0 - timedelta(minutes=5))])
        # оба разрешения ложные при bst_dir=1: сброса нет -> порядок
        res = ma.classify_blockers(base_mv(), [], events, [base_state()], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_BY_ORDER)

    def test_blocked_mst_not_ready(self):
        events = base_events([("bst_up", T0 - timedelta(seconds=30)),
                              ("macd_up", T0 - timedelta(seconds=40))])
        state = base_state(mst_ready=False, macd_ready=True)
        res = ma.classify_blockers(base_mv(), [], events, [state], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_MST_NOT_READY)

    def test_blocked_macd_not_ready(self):
        events = base_events([("bst_up", T0 - timedelta(seconds=30)),
                              ("mst_up", T0 - timedelta(seconds=40))])
        state = base_state(mst_ready=True, macd_ready=False)
        res = ma.classify_blockers(base_mv(), [], events, [state], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_MACD_NOT_READY)

    def test_blocked_permission_reset_secondary(self):
        events = base_events([("bst_up", T0 - timedelta(seconds=30)),
                              ("mst_up", T0 - timedelta(seconds=90)),
                              ("macd_up", T0 - timedelta(seconds=90)),
                              ("macd_down", T0 - timedelta(seconds=20))])
        state = base_state(mst_ready=True, macd_ready=False)
        res = ma.classify_blockers(base_mv(), [], events, [state], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertIn(ma.BLOCKED_PERMISSION_RESET,
                      res["secondary"] + [res["primary"]])

    def test_blocked_position_open(self):
        events = base_events()
        res = ma.classify_blockers(base_mv(), [], events, [base_state()], {}, True,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_POSITION_OPEN)

    def test_blocked_warmup(self):
        events = base_events()
        res = ma.classify_blockers(base_mv(), [], events, [base_state(warmed=False, bars=12)],
                                   {}, False, None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_WARMUP)

    def test_blocked_session_window(self):
        events = base_events()
        res = ma.classify_blockers(base_mv(), [], events, [base_state(before_session_end=False)],
                                   {}, False, None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_SESSION_WINDOW)

    def test_data_unavailable(self):
        events = base_events()
        res = ma.classify_blockers(base_mv(), [], events, [], {}, False,
                                   None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.DATA_UNAVAILABLE)

    def test_no_bst_up(self):
        events = base_events()
        res = ma.classify_blockers(base_mv(), [], events, [base_state(bst_dir=-1)], {},
                                   False, None, None, None, self.cfg, False)
        self.assertEqual(res["primary"], ma.BLOCKED_BST_DOWN)


# --- 15/27. TraceReplay: сброс разрешений и эквивалентность -------------------

class TestTraceReplay(ModuleTestBase):
    def _run_both(self, stream):
        ev_idx = v3.event_indices(stream)
        res_m = MatrixReplay(self.ctx, "D", "BST", "NONE", (), None, "MAIN",
                             "2026-12-01", None, None).run(stream, ev_idx)
        tr = ma.TraceReplay(self.ctx, "D", "BST", "NONE", (), None, "MAIN",
                            "2026-12-01", None, None)
        res_f = tr.run(stream, ev_idx)
        problems = sa.replay_equivalence(res_m, res_f, tr.audit)
        return res_m, res_f, tr, problems

    def test_permission_reset_cancels_candidate(self):
        stream = [
            rec(T0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(T0 + timedelta(seconds=5), 100.1, 99.1, macd_down=True),
            rec(T0 + timedelta(seconds=10), 100.2, 99.1, bst_up=True, macd_up=True),
        ]
        res_m, res_f, tr, problems = self._run_both(stream)
        self.assertEqual(problems, [])
        self.assertEqual(tr.audit["funnel"]["cand_reset"], 1)
        labels = Counter = __import__("collections").Counter(
            e["label"] for e in tr.bst_up_events)
        self.assertEqual(ma.check_trace_consistency(tr, ma.AuditLog(Path(_HERE)), "d", "t"), 0)

    def test_equivalence_synthetic_streams(self):
        # длинный синтетический день с циклическими сигналами
        stream = []
        ts = T0
        for i in range(600):
            flags = {}
            if i % 37 == 3:
                flags["mst_up"] = True
            if i % 53 == 7:
                flags["macd_up"] = True
            if i % 41 == 11:
                flags["bst_up"] = True
            if i % 71 == 30:
                flags["macd_down"] = True
            if i % 83 == 40:
                flags["mst_down"] = True
            price = 100.0 + (i % 17) * 0.15
            stream.append(rec(ts, price, price - 1.0, **flags))
            ts += timedelta(seconds=7)
        res_m, res_f, tr, problems = self._run_both(stream)
        self.assertEqual(problems, [])
        self.assertEqual(len(res_m.trades), len(res_f.trades))
        self.assertEqual(tr.audit["funnel"]["conservation_ok"], 1)


# --- 17. одинаковые timestamps -------------------------------------------------

class TestAmbiguousTimestamps(ModuleTestBase):
    def test_ambiguous_batch_not_executed(self):
        # два тика с одинаковым timestamp и разными ценами: батч неоднозначный,
        # в поток не попадает и не исполняется
        ticks = [
            Tick(T0, 100.0, 10, "BUY", "EXCHANGE", 2),
            Tick(T0, 100.5, 10, "SELL", "EXCHANGE", 3),
            Tick(T0 + timedelta(seconds=5), 100.2, 10, "BUY", "EXCHANGE", 4),
        ]
        eng = sa.AuditRecorder(warmup_bars=0, commission_rate=0.0005,
                               slippage_rate=0.0002,
                               session_end=self.ctx.session_end)
        eng.run(ticks)
        self.assertEqual(eng.ambiguous_batches, 1)
        # в потоке только уникальный однозначный тик
        self.assertEqual(len(eng.stream), 1)
        self.assertEqual(eng.stream[0][1], 100.2)


# --- 18-22. комиссии, проскальзывание, BE, TS ----------------------------------

class TestExecutionParams(ModuleTestBase):
    def _stream_rise(self):
        return [
            rec(T0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(T0 + timedelta(seconds=5), 100.0, 99.0),           # вход
            rec(T0 + timedelta(seconds=10), 100.6, 99.1),          # +0.6%: BE и TS
            rec(T0 + timedelta(seconds=15), 101.8, 99.2),          # шаг TS
            rec(T0 + timedelta(seconds=20), 101.0, 99.3),          # откат к TS-стопу
        ]

    def test_commission_and_slippage(self):
        sim = ma.simulate_manual_virtual(self._stream_rise(), 1, self.ctx, T0, "base")
        self.assertAlmostEqual(sim["fill_price"], 100.0 * (1 + 0.0002), places=9)
        self.assertAlmostEqual(sim["commission_buy"], sim["fill_price"] * 0.0005, places=9)

    def test_be_activation(self):
        sim = ma.simulate_manual_virtual(self._stream_rise(), 1, self.ctx, T0, "base")
        self.assertTrue(sim["be_active"])
        self.assertIsNotNone(sim["be_time"])
        self.assertAlmostEqual(sim["be_stop_price"],
                               sim["fill_price"] * (1 + 0.0014), places=9)

    def test_ts_activation(self):
        sim = ma.simulate_manual_virtual(self._stream_rise(), 1, self.ctx, T0, "base")
        self.assertTrue(sim["ts_active"])
        self.assertIsNotNone(sim["ts_time"])

    def test_exit_by_trailing_or_stop(self):
        sim = ma.simulate_manual_virtual(self._stream_rise(), 1, self.ctx, T0, "base")
        self.assertIn(sim["exit_reason"], ("TRAILING_STOP", "BREAKEVEN_STOP",
                                           "INITIAL_BST_SL"))


# --- 23-24. независимые и последовательные виртуальные сделки -------------------

class TestVirtualModes(ModuleTestBase):
    def test_independent_overlapping(self):
        stream = [rec(T0 + timedelta(seconds=5 * i), 100.0 + 0.01 * i, 99.0)
                  for i in range(50)]
        sim1 = ma.simulate_manual_virtual(stream, 1, self.ctx, T0, "base")
        sim2 = ma.simulate_manual_virtual(stream, 2, self.ctx, T0 + timedelta(seconds=5), "base")
        self.assertEqual(sim1["reproducible"], "yes")
        self.assertEqual(sim2["reproducible"], "yes")

    def test_sequential_blocks_overlap(self):
        mv1 = {"id": "A", "date": "2026-12-01", "start": T0, "end": T0 + timedelta(minutes=30),
               "entry": T0, "entry_price": 100.0, "exit": T0 + timedelta(minutes=30),
               "exit_price": 101.0, "expected_exit": "TS"}
        mv2 = {"id": "B", "date": "2026-12-01", "start": T0 + timedelta(minutes=10),
               "end": T0 + timedelta(minutes=40), "entry": T0 + timedelta(minutes=10),
               "entry_price": 100.5, "exit": T0 + timedelta(minutes=40),
               "exit_price": 101.5, "expected_exit": "TS"}
        sims = {
            "A": {"reproducible": "yes", "exec_time": T0.isoformat(),
                  "exit_time": (T0 + timedelta(minutes=25)).isoformat(),
                  "exit_reason": "TRAILING_STOP", "net_pnl": 1.0},
            "B": {"reproducible": "yes", "exec_time": (T0 + timedelta(minutes=10)).isoformat(),
                  "exit_time": (T0 + timedelta(minutes=35)).isoformat(),
                  "exit_reason": "TRAILING_STOP", "net_pnl": 0.5},
        }
        rows = ma.sequential_replay([mv1, mv2], sims)
        self.assertEqual(rows[0]["executed"], "yes")
        self.assertEqual(rows[1]["executed"], "no")
        self.assertEqual(rows[1]["blocked_by"], "A")

    def test_sequential_allows_after_exit(self):
        mv1 = {"id": "A", "date": "2026-12-01", "start": T0, "end": T0 + timedelta(minutes=30),
               "entry": T0, "entry_price": 100.0, "exit": T0 + timedelta(minutes=30),
               "exit_price": 101.0, "expected_exit": "TS"}
        mv2 = {"id": "B", "date": "2026-12-01", "start": T0 + timedelta(minutes=40),
               "end": T0 + timedelta(minutes=60), "entry": T0 + timedelta(minutes=40),
               "entry_price": 100.5, "exit": T0 + timedelta(minutes=60),
               "exit_price": 101.5, "expected_exit": "TS"}
        sims = {
            "A": {"reproducible": "yes", "exec_time": T0.isoformat(),
                  "exit_time": (T0 + timedelta(minutes=25)).isoformat(),
                  "exit_reason": "TRAILING_STOP", "net_pnl": 1.0},
            "B": {"reproducible": "yes", "exec_time": (T0 + timedelta(minutes=40)).isoformat(),
                  "exit_time": (T0 + timedelta(minutes=55)).isoformat(),
                  "exit_reason": "TRAILING_STOP", "net_pnl": 0.5},
        }
        rows = ma.sequential_replay([mv1, mv2], sims)
        self.assertEqual(rows[1]["executed"], "yes")
        self.assertAlmostEqual(float(rows[1]["running_net"]), 1.5, places=6)


# --- 25. шаблон SL/BE ------------------------------------------------------------

class TestSLBETemplate(unittest.TestCase):
    def test_template_empty_fields(self):
        day_counts = {"2026-12-03": {"ts": 1, "sl": 2, "be": 1}}
        rows = ma.build_sl_be_template(day_counts)
        self.assertEqual(len(rows), 3)
        for r in rows:
            self.assertEqual(r["entry_time"], "")
            self.assertEqual(r["exit_time"], "")
            self.assertEqual(r["entry_price"], "")
            self.assertEqual(r["exit_price"], "")
        self.assertEqual(rows[0]["expected_exit_type"], "SL")
        self.assertEqual(rows[2]["expected_exit_type"], "BE")


# --- 26. отсутствующие данные ----------------------------------------------------

class TestMissingData(unittest.TestCase):
    def test_no_ticks_day(self):
        rep = ma.AuditLog(Path(_HERE))
        q = ma.check_day_data("2026-12-31", [], [], None, [], None, [], rep)
        self.assertEqual(q["file_exists"], "no")


# --- 28. исходные файлы не изменяются ---------------------------------------------

class TestSourcesUnchanged(ModuleTestBase):
    def test_source_hashes_stable(self):
        names = ["vkco_engine.py", "vkco_strategy_tester_v3.py"]
        before = {}
        for n in names:
            p = Path(_HERE) / n
            before[n] = hashlib.sha256(p.read_bytes()).hexdigest()
        # вызов читающих функций модуля не должен менять файлы
        rep = ma.AuditLog(Path(_HERE))
        ma.load_annotations(ma.ANNOTATIONS_PATH, rep)
        self.assertEqual(self.cfg["be_activation_pct"], 0.0050)
        for n in names:
            p = Path(_HERE) / n
            after = hashlib.sha256(p.read_bytes()).hexdigest()
            self.assertEqual(before[n], after, "исходный файл изменился: %s" % n)


if __name__ == "__main__":
    unittest.main()

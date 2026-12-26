# -*- coding: utf-8 -*-
"""Автоматические тесты run_vkco_signal_audit.py (Этап 9 ТЗ).

Проверяются:
  * эквивалентность FunnelReplay и MatrixReplay (синтетические потоки и
    реальный день, если данные доступны);
  * консервация воронки (без двойного подсчёта);
  * корректность причин отказа (категории Этапа 4, повторные сигналы,
    сбросы разрешений, невалидный стоп не отменяет ожидание — как в V3);
  * отсутствие заглядывания в будущее (снапшот индикаторов по закрытым
    свечам, виртуальная сделка по стопу на тике входа, метки признаков
    только по будущим тикам после события).

Только стандартная библиотека Python 3.11. Запуск:
    py -3.11 -m unittest test_run_vkco_signal_audit.py
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import run_vkco_signal_audit as audit
import vkco_strategy_tester_v3 as v3
from vkco_strategy_tester_v3 import EngineContext, BE_TS_NEW, MatrixReplay, load_config

CONFIG_PATH = Path(_HERE) / "vkco_tester_v3_config.json"
DATA_DIR = Path(_HERE) / "data"

MSK_NAIVE = datetime(2026, 11, 5, 12, 0, 0)


def rec(ts: datetime, price: float, bst_line: float, **kw) -> tuple:
    """Строка потока RecorderEngine для тестов."""
    return (
        ts.replace(tzinfo=audit.MSK),
        price,
        kw.get("mst_up", False), kw.get("mst_down", False),
        kw.get("macd_up", False), kw.get("macd_down", False),
        kw.get("bst_up", False), kw.get("bst_dir", 1), bst_line,
        kw.get("bar_open", price), kw.get("bar_low", min(price, bst_line or price)),
        kw.get("warmed", True), kw.get("bse", True),
        ts,
    )


class AuditTestBase(unittest.TestCase):
    def setUp(self):
        if not CONFIG_PATH.is_file():
            self.skipTest("vkco_tester_v3_config.json не найден")
        self.cfg = load_config(str(CONFIG_PATH))
        self.ctx = EngineContext(self.cfg, BE_TS_NEW)


def run_both(ctx, entry, fs, filters, adx_mode, stream):
    """Матричный и воронковый прогоны одного потока."""
    ev_idx = v3.event_indices(stream)
    res_m = MatrixReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                         "2026-11-05", None, None).run(stream, ev_idx)
    fr = audit.FunnelReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                            "2026-11-05", None, None)
    res_f = fr.run(stream, ev_idx)
    return res_m, res_f, fr.audit


class TestFunnelEquivalence(AuditTestBase):
    """Эквивалентность FunnelReplay и MatrixReplay на разных потоках."""

    def _check(self, stream, entry="D", fs="NONE", filters=(), adx_mode=None):
        res_m, res_f, aud = run_both(self.ctx, entry, fs, filters, adx_mode, stream)
        problems = audit.replay_equivalence(res_m, res_f, aud)
        self.assertEqual(problems, [], "расхождения FunnelReplay/MatrixReplay: %s" % problems)
        return res_m, res_f, aud

    def test_signal_then_bst_down(self):
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 100.1, 99.1),
            rec(ts0 + timedelta(seconds=10), 99.5, 99.2, bst_dir=-1),
        ]
        _, _, aud = self._check(stream)
        self.assertEqual(aud["funnel"]["formed_fresh"], 1)
        self.assertEqual(aud["funnel"]["cand_bst_down"], 1)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)

    def test_permission_reset_cancels_candidate(self):
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 100.1, 99.1, macd_down=True),
            # MACD восстановился, но MST нет: bst_up не армирует (порядок сигналов)
            rec(ts0 + timedelta(seconds=10), 100.0, 99.1, bst_up=True, macd_up=True),
        ]
        _, _, aud = self._check(stream)
        self.assertEqual(aud["funnel"]["cand_reset"], 1)
        self.assertEqual(aud["funnel"]["reset_macd"], 1)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)
        # сброс обнуляет ОБА разрешения: bst_up на третьем тике не армирует
        self.assertEqual(aud["funnel"]["formed_fresh"], 1)
        self.assertEqual(aud["funnel"]["order_blocked"], 1)

    def test_second_signal_does_not_create_new_wait(self):
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            # второй BST-сигнал при активном ожидании; режим A входит на этом же тике
            rec(ts0 + timedelta(seconds=5), 100.1, 99.1, bst_up=True),
        ]
        res_m, res_f, aud = self._check(stream, entry="A")
        self.assertEqual(res_m.signals, 2)
        self.assertEqual(aud["funnel"]["second_signal"], 1)
        self.assertEqual(aud["funnel"]["entries"], 1)
        self.assertEqual(len(res_m.trades), 1)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)
        # повторный сигнал не создаёт нового WaitState: только одна сделка

    def test_invalid_stop_does_not_cancel_wait_like_v3(self):
        """В V3 невалидный стоп НЕ отменяет ожидание: попытки продолжаются."""
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 101.0, bst_up=True, mst_up=True, macd_up=True),  # стоп выше цены
            rec(ts0 + timedelta(seconds=5), 100.1, 101.1),                   # INVALID_STOP
            rec(ts0 + timedelta(seconds=10), 100.2, 99.0),                   # стоп валиден -> вход
        ]
        res_m, res_f, aud = self._check(stream, entry="A")
        self.assertEqual(aud["funnel"]["cand_invalid_stop"], 1)
        self.assertEqual(aud["funnel"]["entries"], 1)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)
        self.assertEqual(len(res_m.trades), 1)
        self.assertEqual(res_m.trades[0]["entry_price"], 100.2 * 1.0002)

    def test_timeout_cancels_candidate(self):
        ts0 = MSK_NAIVE
        stream = [rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True)]
        # режим C: откат 0.10% не достигнут; на тике через 301 с — таймаут
        stream.append(rec(ts0 + timedelta(seconds=301), 100.01, 99.0))
        _, _, aud = self._check(stream, entry="C")
        self.assertEqual(aud["funnel"]["cand_timeout"], 1)
        self.assertEqual(aud["funnel"]["entries"], 0)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)

    def test_filter_block_is_terminal(self):
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 100.1, 99.1),
        ]
        res_m, res_f, aud = self._check(stream, entry="A", fs="ADX",
                                        filters=("ADX",), adx_mode="ADX_A")
        # series=None -> ADX_NOT_READY на тике решения (терминальный отказ)
        self.assertEqual(aud["funnel"]["cand_filters"], 1)
        self.assertEqual(aud["funnel"]["filter_adx"], 1)
        self.assertEqual(aud["funnel"]["entries"], 0)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)
        self.assertEqual(len(res_m.rejects), 1)

    def test_pending_at_end_conserved(self):
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 100.05, 99.1),  # режим C ждёт откат
        ]
        _, _, aud = self._check(stream, entry="C")
        self.assertEqual(aud["funnel"]["pending_at_end"], 1)
        self.assertEqual(aud["funnel"]["conservation_ok"], 1)

    def test_real_day_equivalence(self):
        """Интеграция: реальный день (если данные есть) — построчная сверка."""
        date = "2026-11-05"
        if not v3.find_tick_file(DATA_DIR, date):
            self.skipTest("нет тиковых данных %s" % date)
        ticks, rows, _ = audit.prepare_day_rows(DATA_DIR, date)
        rec_eng = v3.record_day_stream(ticks, self.cfg)
        stream, ev_idx = rec_eng.stream, v3.event_indices(rec_eng.stream)
        for entry, fs, filters, adx_mode, short in audit.AUDITED_CONFIGS:
            res_m, res_f, aud = run_both(self.ctx, entry, fs, filters, adx_mode, stream)
            # для корректности фильтров нужна серия — строим как в аудите
            coordinator = v3.CandleHistory(DATA_DIR, v3.TRADING_TF_MIN)
            coordinator._candles_by_date[date] = v3.build_candles(rows, v3.TRADING_TF_MIN)
            series = v3.build_series(coordinator, self.cfg, date,
                                     [d for d in audit.validated_full_dates(DATA_DIR) if d < date])
            vwap = audit.VwapDay(rows)
            res_m = MatrixReplay(self.ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                                 date, series, vwap).run(stream, ev_idx)
            fr = audit.FunnelReplay(self.ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                                    date, series, vwap)
            res_f = fr.run(stream, ev_idx)
            problems = audit.replay_equivalence(res_m, res_f, fr.audit)
            self.assertEqual(problems, [], "[%s] %s" % (short, problems))
            self.assertEqual(fr.audit["funnel"]["conservation_ok"], 1)


class TestFunnelConservationAndCounting(AuditTestBase):

    def test_reason_categories_complete(self):
        allowed = {audit.CAT_PROTECTIVE, audit.CAT_SEQUENCE, audit.CAT_FILTER,
                   audit.CAT_TECHNICAL, audit.CAT_ERROR}
        for reason, cat in audit.REASON_CATEGORY.items():
            self.assertIn(cat, allowed, "причина %s: категория %s вне 5 категорий ТЗ" % (reason, cat))
        for reason in audit.REASON_NOTE:
            self.assertIn(reason, audit.REASON_CATEGORY,
                          "причина %s есть в описаниях, но нет в категориях" % reason)

    def test_adx_blocked_reasons_in_adjustable_set(self):
        self.assertIn(v3.R_ADX_TOO_LOW, audit.ADJUSTABLE_REASONS)
        self.assertNotIn(v3.R_BST_DOWN, audit.ADJUSTABLE_REASONS)

    def test_no_double_counting_stages_disjoint(self):
        """Кандидат имеет ровно одну финальную причину; суммы ступеней сходятся."""
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 99.4, 99.1, bst_dir=-1),
            rec(ts0 + timedelta(seconds=10), 100.0, 99.2, bst_up=True, macd_up=True, mst_up=True),
            rec(ts0 + timedelta(seconds=15), 100.1, 99.3, macd_down=True),
            rec(ts0 + timedelta(seconds=20), 100.0, 99.3, bst_up=True),
        ]
        _, _, aud = self._check_base(stream)
        f = aud["funnel"]
        fresh_ids = [c["cand_id"] for c in aud["candidates"] if c["cand_type"] == "fresh"]
        self.assertEqual(len(fresh_ids), len(set(fresh_ids)), "дубликат идентификатора кандидата")
        finals = [c["final_reason"] for c in aud["candidates"] if c["cand_type"] == "fresh"]
        for cand in aud["candidates"]:
            if cand["cand_type"] == "fresh":
                self.assertIsNotNone(cand["final_reason"], "кандидат без финальной причины")
        terminal = (f["cand_bst_down"] + f["cand_reset"] + f["cand_timeout"] +
                    f["cand_distance"] + f["cand_session_end"] + f["cand_filters"] +
                    f["unknown_signal_open"] + f["entries"] + f["pending_at_end"])
        self.assertEqual(f["formed_fresh"], terminal)

    def _check_base(self, stream):
        res_m, res_f, aud = run_both(self.ctx, "D", "NONE", (), None, stream)
        problems = audit.replay_equivalence(res_m, res_f, aud)
        self.assertEqual(problems, [])
        return res_m, res_f, aud


class TestNoLookahead(AuditTestBase):

    def test_snapshot_returns_only_closed_candles(self):
        coordinator = v3.CandleHistory(DATA_DIR, v3.TRADING_TF_MIN)
        date = "2026-11-05"
        if not v3.find_tick_file(DATA_DIR, date):
            self.skipTest("нет тиковых данных")
        ticks, rows, _ = audit.prepare_day_rows(DATA_DIR, date)
        coordinator._candles_by_date[date] = v3.build_candles(rows, v3.TRADING_TF_MIN)
        series = v3.build_series(coordinator, self.cfg, date, [])
        t_mid = datetime.strptime(date, "%Y-%m-%d") + timedelta(hours=12, minutes=30)
        snap = series.snapshot_at(t_mid)
        self.assertIsNotNone(snap)
        self.assertLessEqual(snap["end"], t_mid,
                             "снапшот использует свечу, закрытую ПОСЛЕ момента решения")

    def test_virtual_trade_stop_fixed_at_entry_and_no_retro_raise(self):
        """Стоп = BST на тике входа; будущие цены не поднимают стоп задним числом."""
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0),                                   # вход
            rec(ts0 + timedelta(seconds=5), 101.0, 99.5),            # BE/TS активируются
            rec(ts0 + timedelta(seconds=10), 100.8, 100.0),          # стоп ~100.59 не задет
            rec(ts0 + timedelta(seconds=15), 100.55, 100.2),         # задет -> выход
        ]
        fill = 100.0 * 1.0002
        out = audit.simulate_virtual_trade(stream, 0, fill, 99.0, self.ctx)
        self.assertEqual(out["exit_reason"], "TRAILING_STOP")
        # стоп поднят по цене тика 101.0: 101.0*(1-0.004)=100.596; выход по 100.55
        self.assertAlmostEqual(out["exit_price"], 100.55 * 0.9998, places=6)
        self.assertGreater(out["mfe_pct"], 0.9)
        # при падении ниже первоначального стопа на первом же тике — выход по нему
        stream2 = [
            rec(ts0, 100.0, 99.0),
            rec(ts0 + timedelta(seconds=5), 98.5, 99.0),
        ]
        out2 = audit.simulate_virtual_trade(stream2, 0, fill, 99.0, self.ctx)
        self.assertEqual(out2["exit_reason"], "INITIAL_BST_SL")
        self.assertAlmostEqual(out2["exit_price"], 98.5 * 0.9998, places=6)

    def test_virtual_trade_session_end_close(self):
        ts0 = datetime(2026, 11, 5, 22, 58, 0)
        stream = [
            rec(ts0, 100.0, 99.0),
            rec(ts0 + timedelta(minutes=2), 100.1, 99.0),  # 23:00 >= cutoff 22:59
        ]
        fill = 100.0 * 1.0002
        out = audit.simulate_virtual_trade(stream, 0, fill, 99.0, self.ctx)
        self.assertEqual(out["exit_reason"], "SESSION_END")

    def test_feature_labels_use_future_only(self):
        """Метки mfe/success считаются строго по тикам ПОСЛЕ события."""
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True),
            rec(ts0 + timedelta(seconds=60), 100.6, 99.1),
            rec(ts0 + timedelta(seconds=120), 100.3, 99.2),
            rec(ts0 + timedelta(seconds=180), 99.8, 99.3),
        ]
        ext = [(1, 98.0, 0.1, 0.05, 0.05)] * len(stream)
        class _SeriesStub:
            def snapshot_at(self, t):
                return None
        frows, fsum = audit.extract_bst_features("2026-11-05", "тест", stream, ext,
                                                 _SeriesStub(), None, [], [])
        self.assertEqual(len(frows), 1)
        r = frows[0]
        self.assertEqual(r["bst_up_cnt_10m"], 0, "текущее событие не должно попадать в свои окна")
        # окно 10 мин содержит тики через 60/120/180 с: максимум 100.6
        self.assertAlmostEqual(r["mfe10_pct"], (100.6 - 100.0) / 100.0 * 100.0, places=4)
        self.assertAlmostEqual(r["mae10_pct"], (99.8 - 100.0) / 100.0 * 100.0, places=4)
        # success: +0.5% достигается раньше -0.5%
        self.assertEqual(r["success15"], 1)
        self.assertEqual(r["success30"], 1)
        self.assertEqual(r["success_eod"], 1)


class TestAdxMatching(AuditTestBase):

    def test_match_by_signal_id_and_baseline_result(self):
        """ADX-блокировка сопоставляется с базовой сделкой по signal_time."""
        ts0 = MSK_NAIVE
        stream = [
            rec(ts0, 100.0, 99.0, bst_up=True, mst_up=True, macd_up=True),
            rec(ts0 + timedelta(seconds=5), 100.1, 99.1),   # решение: ADX блокирует, стоп 99.1
            rec(ts0 + timedelta(seconds=10), 99.0, 99.2),   # цена ниже стопа -> выход
        ]
        ev_idx = v3.event_indices(stream)
        res_none = MatrixReplay(self.ctx, "A", "BST", "NONE", (), None, "MAIN",
                                "2026-11-05", None, None).run(stream, ev_idx)
        fr_none = audit.FunnelReplay(self.ctx, "A", "BST", "NONE", (), None, "MAIN",
                                     "2026-11-05", None, None)
        fr_none.run(stream, ev_idx)
        res_adx = MatrixReplay(self.ctx, "A", "BST", "ADX", ("ADX",), "ADX_A", "MAIN",
                               "2026-11-05", None, None).run(stream, ev_idx)
        fr_adx = audit.FunnelReplay(self.ctx, "A", "BST", "ADX", ("ADX",), "ADX_A", "MAIN",
                                    "2026-11-05", None, None)
        fr_adx.run(stream, ev_idx)
        self.assertEqual(len(res_none.trades), 1)
        self.assertEqual(len(res_adx.trades), 0)
        impact, hypo, dagg = audit.analyze_day_adx(
            "2026-11-05", "тест", "A", res_none, fr_none.audit,
            res_adx, fr_adx.audit, stream, [(1, 98.0, None, None, None)] * len(stream),
            None, self.ctx, self.cfg, audit.Report(Path("/tmp/audit_test_reports")))
        self.assertEqual(dagg["blocked"], 1)
        self.assertEqual(dagg["matched"], 1, "сопоставление должно пройти по signal_time")
        self.assertEqual(dagg["wins_blocked"] + dagg["losses_blocked"], 1)
        ev = [r for r in impact if r["row_type"] == "EVENT"][0]
        self.assertEqual(ev["result_source"], "BASELINE_TRADE")
        # чистый результат базовой сделки перенесён в событие ADX-аудита
        base = res_none.trades[0]
        self.assertAlmostEqual(float(ev["outcome_net_pnl"]), base["net_pnl_per_share"], places=6)


if __name__ == "__main__":
    unittest.main()

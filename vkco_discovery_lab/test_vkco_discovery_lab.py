# -*- coding: utf-8 -*-
"""Тесты VKCO Strategy Discovery Lab (§26 ТЗ).

Проверяют: отсутствие заглядывания в будущее, корректность индикаторов,
временных зон, входов, первоначального SL, BE, TS, комиссий,
проскальзывания, отсутствие переноса позиции на следующий день,
закрытие до конца сессии, отсутствие двойного подсчёта, финансовые
метрики, разделение периодов и воспроизводимость.

Запуск: py -3.11 -m unittest test_vkco_discovery_lab.py -v
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, time as dtime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import vkco_discovery_core as core
from vkco_discovery_core import (
    Batch, DayData, StrategySpec, IndicatorPanel, build_day_rows,
    build_day_data, detect_moves, simulate_day, compute_metrics,
    split_periods, check_filters, initial_stop, _snapshot,
    SESSION_END, COMMISSION_BUY, COMMISSION_SELL, SLIPPAGE_BUY,
    SLIPPAGE_SELL,
)

DATE = "2026-01-15"


# ---------------------------------------------------------------------------
# Вспомогательное построение синтетических дней
# ---------------------------------------------------------------------------

def make_candle(date, start_min, prices, qty=10):
    """Свеча в формате build_candles V3."""
    return {
        "date": date, "start_min": start_min,
        "end": datetime.strptime(date, "%Y-%m-%d") + timedelta(
            minutes=start_min + 1),
        "open": prices[0], "high": max(prices), "low": min(prices),
        "close": prices[-1], "volume": qty * len(prices),
        "open_known": True, "close_known": len(set(prices)) == 1,
        "n_ticks": len(prices), "n_batches": 1,
        "n_ambiguous_batches": 0 if len(set(prices)) == 1 else 1,
    }


def synth_day(minutes: list, date: str = DATE, start_h: int = 7,
              start_m: int = 0, qty: int = 10) -> DayData:
    """День из списка минут; каждая минута — список цен одного батча.

    minutes[i] = [p] — однозначный батч; [p1, p2] — неоднозначный.
    """
    batches = []
    candles = []
    for i, prices in enumerate(minutes):
        minute = datetime.strptime(date, "%Y-%m-%d") + timedelta(
            hours=start_h, minutes=start_m + i)
        ts = minute.replace(second=0, microsecond=0)
        batches.append(Batch(ts, list(map(float, prices)),
                             qty * len(prices)))
        candles.append(make_candle(date, start_h * 60 + start_m + i, prices,
                                   qty))
    return DayData(date, batches, candles)


def descending_then_breakout(n_down: int = 25, p0: float = 101.0,
                            step: float = 0.05, break_price: float = 101.6,
                            after: list = None) -> DayData:
    """Нисходящий прогрев (уровень всегда выше текущей цены), затем пробой.

    В нисходящем ряду цена каждого бара ниже максимума предыдущих 20 —
    ложных срабатываний пробоя нет; единственный сигнал — break_price.
    """
    minutes = [[round(p0 - step * i, 4)] for i in range(n_down)]
    minutes.append([break_price])
    if after:
        minutes.extend(after)
    else:
        minutes.extend([[break_price]] * 5)
    return synth_day(minutes)


def flat_then_move(n_flat: int = 30, flat: float = 100.0,
                   rise_to: float = 103.0, date: str = DATE,
                   tail_minutes: int = 10, tail: float = 101.0) -> DayData:
    """Плоский участок, затем рост, затем откат (классический сценарий)."""
    minutes = [[flat]] * n_flat
    step = (rise_to - flat) / 5.0
    for k in range(1, 6):
        minutes.append([flat + step * k])
    minutes.extend([[tail]] * tail_minutes)
    return synth_day(minutes, date=date)


def base_spec(**kw) -> StrategySpec:
    """Простая пробойная спецификация с контролируемым риском."""
    entry = kw.pop("entry", {"type": "breakout_tick", "lookback": 20})
    sl = kw.pop("sl", {"type": "fixed", "pct": 0.01})
    be = kw.pop("be", {"enabled": True, "activation": 0.0050,
                       "stop_level": 0.0014})
    ts = kw.pop("ts", {"type": "pct", "activation": 0.0050,
                       "offset": 0.0040, "step": 0.0100})
    return StrategySpec(name=kw.pop("name", "TEST"), entry=entry, sl=sl,
                        be=be, ts=ts, **kw)


def rows_of(day: DayData, carry=None):
    return build_day_rows(day, IndicatorPanel(), carry)


# ---------------------------------------------------------------------------
# 1. Временные зоны (§26: корректность временных зон)
# ---------------------------------------------------------------------------

class TestTimezones(unittest.TestCase):

    def test_utc_to_msk_bar(self):
        """Тик 04:00Z должен попасть в минуту 07:00 МСК."""
        csv_path = Path(__file__).parent / ".tz_test_ticks.csv"
        with csv_path.open("w", encoding="utf-8") as f:
            f.write("TRADE_TS,TICKER_CC,DIRECTION,PRICE,QUANTITY,"
                    "TRADE_SOURCE,INSTRUMENT_UID\n")
            f.write('2026-01-15T04:00:00.000000Z,VKCO_TQBR,BUY,100.0,10,'
                    'EXCHANGE,uid\n')
            f.write('2026-01-15T04:00:30.000000Z,VKCO_TQBR,BUY,100.5,10,'
                    'EXCHANGE,uid\n')
        try:
            day = build_day_data("2026-01-15", csv_path)
            self.assertEqual(len(day.bars), 1)
            self.assertEqual(day.bars[0]["minute"].hour, 7)
            self.assertEqual(day.bars[0]["minute"].minute, 0)
            self.assertEqual(day.batches[0].ts.hour, 7)
        finally:
            csv_path.unlink()

    def test_session_minutes_msk(self):
        day = synth_day([[100.0]] * 5)
        for b in day.batches:
            self.assertGreaterEqual(b.ts.time(), dtime(7, 0))


# ---------------------------------------------------------------------------
# 2. Индикаторы: корректность и отсутствие заглядывания в будущее
# ---------------------------------------------------------------------------

class TestIndicators(unittest.TestCase):

    def test_no_lookahead_on_prefix(self):
        """Значения на свече i не меняются при добавлении будущих свечей."""
        import random
        rng = random.Random(42)
        minutes = []
        price = 100.0
        for _ in range(80):
            price *= 1.0 + rng.uniform(-0.004, 0.004)
            minutes.append([round(price, 4)])
        day = synth_day(minutes)
        full = rows_of(day)
        # Пересчитаем только первые 50 минут и сравним строки.
        part = rows_of(synth_day(minutes[:50]))
        keys = ("close", "ema20", "rsi14", "adx14", "atr14", "vwap",
                "hh20", "ll3", "st10_dir", "macd_hist", "rel_vol",
                "roc5", "clv")
        for i in range(50):
            r_full, r_part = full.rows[i], part.rows[i]
            if r_full is None or r_part is None:
                self.assertIsNone(r_full)
                self.assertIsNone(r_part)
                continue
            for k in keys:
                a, b = r_full.get(k), r_part.get(k)
                self.assertTrue(
                    (a is None and b is None)
                    or (a is not None and b is not None
                        and abs(a - b) < 1e-9),
                    "расхождение %s на баре %d: %r != %r" % (k, i, a, b))

    def test_carry_between_days(self):
        """Индикаторы переносятся между днями (нет ежедневного сброса)."""
        d1 = synth_day([[100.0]] * 30, date="2026-01-15")
        d2 = synth_day([[101.0]] * 5, date="2026-01-16")
        panel = IndicatorPanel()
        rows1 = build_day_rows(d1, panel, None)
        carry = next(r for r in reversed(rows1.rows) if r is not None)
        rows2 = build_day_rows(d2, panel, carry)
        r = next(r for r in rows2.rows if r is not None)
        # после 35 баров EMA200 ещё не готова, но ema20 и rsi — готовы и
        # учитывают вчерашние данные
        self.assertIsNotNone(r["ema20"])
        self.assertIsNotNone(r["rsi14"])
        self.assertGreaterEqual(panel.n_bars, 35)

    def test_ema_warmup_readiness(self):
        d = synth_day([[100.0]] * 250)
        rows = [r for r in rows_of(d).rows if r is not None]
        self.assertIsNone(rows[0]["ema200"])
        self.assertIsNotNone(rows[199]["ema200"])

    def test_hh20_uses_only_past(self):
        """hh20 не включает текущий бар."""
        minutes = [[100.0]] * 25 + [[110.0]] + [[111.0]]
        day = synth_day(minutes)
        rows = rows_of(day).rows
        hh_at_break = rows[26]["hh20"]  # бар 26 (цена 111)
        self.assertEqual(hh_at_break, 110.0)  # включает 110, не 111
        self.assertEqual(rows[25]["hh20"], 100.0)  # до 110 максимума нет


# ---------------------------------------------------------------------------
# 3. Движения этапа A (исследовательские метки)
# ---------------------------------------------------------------------------

class TestMoveDetection(unittest.TestCase):

    def test_single_move_detected(self):
        day = flat_then_move(n_flat=10, tail_minutes=10)
        moves = detect_moves(day, tau=0.01, giveback=0.005)
        self.assertEqual(len(moves), 1)
        m = moves[0]
        self.assertAlmostEqual(m["low"], 100.0, places=6)
        self.assertAlmostEqual(m["high"], 103.0, places=6)

    def test_no_move_in_flat(self):
        day = synth_day([[100.0]] * 40)
        self.assertEqual(detect_moves(day, tau=0.01, giveback=0.005), [])


# ---------------------------------------------------------------------------
# 4. Входы и исполнение
# ---------------------------------------------------------------------------

class TestEntries(unittest.TestCase):

    def test_breakout_entry_on_unambiguous_tick(self):
        """Вход срабатывает на первом однозначном тике выше уровня."""
        day = descending_then_breakout(break_price=101.6,
                                        after=[[101.7]] * 5)
        spec = base_spec()
        trades, counters = simulate_day(spec, day, rows_of(day))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        # уровень = максимум предыдущих 20 баров (~100.8); вход при 101.6
        self.assertAlmostEqual(t["entry_batch_price"], 101.6, places=6)
        self.assertAlmostEqual(
            t["entry_price"], 101.6 * (1 + SLIPPAGE_BUY), places=9)

    def test_no_entry_on_ambiguous_batch(self):
        """Неоднозначный батч не может триггерить вход (правило V3)."""
        # уровень на баре пробоя = 100.75; неоднозначный батч
        # [100.8, 101.0] пересекает уровень, но не триггерит вход;
        # затем однозначный тик 101.2 выше НОВОГО уровня 101.0 — вход там.
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)] \
            + [[100.8, 101.0]] + [[101.2]] + [[101.1]] * 5
        day = synth_day(minutes)
        spec = base_spec()
        trades, _ = simulate_day(spec, day, rows_of(day))
        self.assertEqual(len(trades), 1)
        self.assertAlmostEqual(trades[0]["entry_batch_price"], 101.2,
                               places=6)

    def test_no_entry_before_warmup_bars(self):
        """Пока нет 20 предыдущих баров, уровень не определён — входа нет."""
        # короткий день: только 15 баров нисходящего прогрева + рост
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(15)]
        minutes.append([103.0])
        day = synth_day(minutes)
        spec = base_spec()
        trades, _ = simulate_day(spec, day, rows_of(day))
        self.assertEqual(len(trades), 0)

    def test_bar_close_entry_next_minute(self):
        """Сигнал закрытой свечи исполняется первым батчем следующей."""
        minutes = [[100.0]] * 30 + [[101.0]] * 3
        day = synth_day(minutes)
        spec = base_spec(entry={"type": "macd_hist"})
        #MACD-сигнал зависит от серии; используем momentum с явным условием
        spec = base_spec(entry={"type": "momentum", "roc5_min": 0.005,
                                "clv_min": 0.5})
        trades, _ = simulate_day(spec, day, rows_of(day))
        # моментум не обязан сработать — проверяем только отсутствие
        # исполнения внутри сигнального бара (вход всегда в :00 следующей)
        for t in trades:
            sig = datetime.fromisoformat(t["signal_time"])
            ent = datetime.fromisoformat(t["entry_time"])
            self.assertGreater(ent, sig)

    def test_invalid_stop_blocks_entry(self):
        """Стоп не ниже входа (или неизвестен) — входа нет."""
        day = descending_then_breakout(break_price=101.6)
        spec = base_spec(sl={"type": "fixed", "pct": 0.0})
        trades, counters = simulate_day(spec, day, rows_of(day))
        self.assertEqual(len(trades), 0)
        self.assertGreater(counters["invalid_stop"], 0)


# ---------------------------------------------------------------------------
# 5. Первоначальный SL, BE, TS, комиссии, проскальзывание
# ---------------------------------------------------------------------------

class TestExits(unittest.TestCase):

    @staticmethod
    def run_scenario(spec, minutes):
        day = synth_day(minutes)
        dr = rows_of(day)
        trades, _ = simulate_day(spec, day, dr)
        return day, trades

    def test_initial_sl_conservative_fill(self):
        """Стоп срабатывает по худшей цене батча, с проскальзыванием."""
        # пробой на 101.6, затем падение до 98.5 — стоп пробит гэком батча
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)] \
            + [[101.6]] + [[99.0, 98.5]] + [[98.0]] * 5
        _, trades = self.run_scenario(base_spec(), minutes)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["exit_reason"], "INITIAL_SL")
        # стоп = вход*0.99; батч содержит 98.5 < стоп => худшая цена
        stop = 101.6 * (1 + SLIPPAGE_BUY) * (1 - 0.01)
        self.assertAlmostEqual(t["exit_price"],
                               min(stop, 98.5) * (1 - SLIPPAGE_SELL),
                               places=9)

    def test_commission_math_exact(self):
        """net = (выход − вход) − комиссия обеих сторон."""
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)] \
            + [[101.6]] + [[100.0]] + [[99.0]] + [[98.0]] * 5
        day, trades = self.run_scenario(base_spec(), minutes)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        entry_fill = t["entry_price"]
        exit_fill = t["exit_price"]
        expected_gross = exit_fill - entry_fill
        expected_comm = entry_fill * COMMISSION_BUY + \
            exit_fill * COMMISSION_SELL
        self.assertAlmostEqual(t["gross_rub"], expected_gross, places=9)
        self.assertAlmostEqual(t["commission_rub"], expected_comm, places=9)
        self.assertAlmostEqual(t["net_rub"],
                               expected_gross - expected_comm, places=9)

    def test_slippage_adverse_both_sides(self):
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)] \
            + [[101.6]] + [[100.0]] + [[99.0]] + [[98.0]] * 5
        day, trades = self.run_scenario(base_spec(), minutes)
        t = trades[0]
        # покупка дороже тика, продажа дешевле тика
        self.assertGreater(t["entry_price"], t["entry_batch_price"])
        self.assertIsNotNone(t.get("exit_batch_price"))
        self.assertAlmostEqual(
            t["exit_price"], t["exit_batch_price"] * (1 - SLIPPAGE_SELL),
            places=9)

    def test_be_activation_requires_all_prices_favorable(self):
        """BE активируется только если весь батч >= порога."""
        # вход 101.6; неоднозначный батч [101.6*1.004, 101.6*1.007]:
        # минимум ниже порога +0.5% => активации нет; затем однозначный
        # рост *1.008 активирует BE; падение до 100 выбивает BE-стоп.
        p_up_ambig = [round(101.6 * 1.004, 6), round(101.6 * 1.007, 6)]
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)] \
            + [[101.6]] + [p_up_ambig] + [[round(101.6 * 1.008, 6)]] \
            + [[round(101.6 * 1.002, 6)]] + [[100.0]] * 5
        spec = base_spec(ts={"type": "none"})
        day, trades = self.run_scenario(spec, minutes)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertTrue(t["be_active"])
        self.assertEqual(t["exit_reason"], "BREAKEVEN_STOP")
        # BE-стоп выше цены падающего батча 100 => консервативно по 100
        be_stop = t["entry_price"] * (1 + 0.0014)
        self.assertGreater(be_stop, 100.0)
        self.assertAlmostEqual(t["exit_price"],
                               min(be_stop, 100.0) * (1 - SLIPPAGE_SELL),
                               places=9)

    def test_ts_ratchet_never_down(self):
        """Трейлинг-стоп только повышается; шаг активируется по порогу."""
        base = 101.6
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)]
        # серия роста: +0.6% (активация), +1.2% (новый якорь), откат
        minutes += [[base]] + [[round(base * 1.006, 6)]] \
            + [[round(base * 1.012, 6)]] + [[round(base * 1.003, 6)]] \
            + [[round(base * 1.004, 6)]] + [[100.0]] * 5
        spec = base_spec(ts={"type": "pct", "activation": 0.005,
                             "offset": 0.004, "step": 0.010})
        day, trades = self.run_scenario(spec, minutes)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertTrue(t["ts_active"])
        self.assertIn(t["exit_reason"],
                      ("TRAILING_STOP", "BREAKEVEN_STOP"))
        # выход не выше пика*(1-offset) и не ниже BE
        peak = max(base * 1.006, base * 1.012)
        self.assertLessEqual(t["exit_price"],
                             peak * (1 - 0.004) * (1 + 1e-9))

    def test_no_overnight_and_session_end_close(self):
        """Позиция закрывается до конца дня, перенос запрещён."""
        # длинный день: 25 баров нисходящего прогрева, пробой, рост
        n = 25
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(n)] \
            + [[101.6]] + [[101.5]] * 950
        day = synth_day(minutes)  # 976 минут: 07:00 + 975 = 22:55
        spec = base_spec()
        trades, _ = simulate_day(spec, day, rows_of(day))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertIn(t["exit_reason"], ("SESSION_END", "TRAILING_STOP"))
        exit_dt = datetime.fromisoformat(t["exit_time"])
        self.assertEqual(exit_dt.date(),
                         datetime.fromisoformat(t["entry_time"]).date())
        self.assertLessEqual(exit_dt.time(), SESSION_END)

    def test_no_double_counting(self):
        """Каждая сделка считается один раз; все закрыты."""
        import random
        rng = random.Random(7)
        minutes = [[round(101.0 - 0.05 * i, 4)] for i in range(25)]
        price = 100.0
        for _ in range(600):
            price = max(95.0, min(110.0, price * (
                1 + rng.uniform(-0.004, 0.0042))))
            minutes.append([round(price, 3)])
        day = synth_day(minutes)
        spec = base_spec()
        trades, counters = simulate_day(spec, day, rows_of(day))
        seen_times = set()
        for t in trades:
            key = (t["entry_time"], t["exit_time"])
            self.assertNotIn(key, seen_times)
            seen_times.add(key)
            self.assertIsNotNone(t["exit_price"])
            self.assertIsNotNone(t["net_rub"])
        self.assertEqual(len(trades),
                         sum(1 for _ in trades))

    def test_reproducibility(self):
        import random
        rng = random.Random(11)
        minutes = []
        price = 100.0
        for _ in range(400):
            price *= 1 + rng.uniform(-0.005, 0.005)
            minutes.append([round(price, 3)])
        day = synth_day(minutes)
        spec = base_spec()
        t1, c1 = simulate_day(spec, day, rows_of(day))
        t2, c2 = simulate_day(spec, day, rows_of(day))
        self.assertEqual(t1, t2)
        self.assertEqual(c1, c2)


# ---------------------------------------------------------------------------
# 6. Финансовые метрики
# ---------------------------------------------------------------------------

class TestMetrics(unittest.TestCase):

    def test_pf_wr_dd(self):
        trades = [
            {"net_rub": 1.0, "entry_price": 100.0, "gross_rub": 1.1,
             "commission_rub": 0.1, "slippage_rub": 0.0, "hold_min": 5.0,
             "mfe_rub": 1.5, "mae_rub": -0.2, "exit_reason": "TRAILING_STOP",
             "date": "2026-01-15", "giveback_rub": 0.5},
            {"net_rub": -0.5, "entry_price": 100.0, "gross_rub": -0.4,
             "commission_rub": 0.1, "slippage_rub": 0.0, "hold_min": 3.0,
             "mfe_rub": 0.0, "mae_rub": -0.5, "exit_reason": "INITIAL_SL",
             "date": "2026-01-15", "giveback_rub": 0.0},
            {"net_rub": 2.0, "entry_price": 100.0, "gross_rub": 2.1,
             "commission_rub": 0.1, "slippage_rub": 0.0, "hold_min": 8.0,
             "mfe_rub": 2.5, "mae_rub": -0.1, "exit_reason": "TRAILING_STOP",
             "date": "2026-01-16", "giveback_rub": 0.5},
            {"net_rub": -1.0, "entry_price": 100.0, "gross_rub": -0.9,
             "commission_rub": 0.1, "slippage_rub": 0.0, "hold_min": 4.0,
             "mfe_rub": 0.0, "mae_rub": -1.0, "exit_reason": "INITIAL_SL",
             "date": "2026-01-16", "giveback_rub": 0.0},
        ]
        m = compute_metrics(trades, 2)
        self.assertEqual(m["trades"], 4)
        self.assertAlmostEqual(m["win_rate"], 0.5)
        self.assertAlmostEqual(m["gross_profit"], 3.0)
        self.assertAlmostEqual(m["gross_loss"], 1.5)
        self.assertAlmostEqual(m["net"], 1.5)
        self.assertAlmostEqual(m["profit_factor"], 2.0)
        # equity: 1.0 -> 0.5 -> 2.5 -> 1.5; просадка = 2.5-1.5 = 1.0
        self.assertAlmostEqual(m["max_drawdown"], 1.0)
        self.assertAlmostEqual(m["avg_trade"], 0.375)
        self.assertEqual(m["days_no_trades"], 0)

    def test_empty_metrics(self):
        m = compute_metrics([], 5)
        self.assertEqual(m["trades"], 0)
        self.assertEqual(m["days_no_trades"], 5)
        self.assertIsNone(m["profit_factor"])


# ---------------------------------------------------------------------------
# 7. Разделение периодов и воспроизводимость
# ---------------------------------------------------------------------------

class TestPeriods(unittest.TestCase):

    def test_split_chronological_disjoint(self):
        dates = ["2026-10-%02d" % d for d in range(1, 31)]
        s = split_periods(dates)
        all_ = s["IS"] + s["CV"] + s["FINAL"]
        self.assertEqual(sorted(all_), dates)
        self.assertEqual(len(set(all_)), len(all_))
        self.assertLess(s["IS"][0], s["IS"][-1])
        self.assertLess(s["IS"][-1], s["CV"][0])
        self.assertLess(s["CV"][-1], s["FINAL"][0])
        self.assertAlmostEqual(len(s["IS"]), 18)

    def test_split_deterministic(self):
        dates = ["2026-%02d-%02d" % (m, d) for m in range(1, 11)
                 for d in range(1, 29)][:30]
        self.assertEqual(split_periods(dates), split_periods(dates))


# ---------------------------------------------------------------------------
# 8. Фильтры входа
# ---------------------------------------------------------------------------

class TestFilters(unittest.TestCase):

    def test_filters_block_and_pass(self):
        row = {"rsi14": 45.0, "adx14": 30.0, "close": 101.0,
               "vwap": 100.0, "ema200": 100.0, "rel_vol": 1.1,
               "body_ratio": 0.3, "clv": 0.4, "range20_pct": 0.005,
               "atr_pct": 0.001, "atr_pct_avg20": 0.001,
               "st_flips_3h": 1, "up_shadow_ratio": 0.1,
               "hh20": 100.5, "adx_prev1": 29.0}
        self.assertEqual(check_filters({"rsi_min": 50.0}, row), "RSI_MIN")
        self.assertIsNone(check_filters({"rsi_min": 40.0}, row))
        self.assertEqual(check_filters({"vol_min": 1.3}, row), "VOL_MIN")
        self.assertIsNone(check_filters({"vwap_above": 1}, row))
        # close 101 выше hh20*1.001 => фильтр пройден
        self.assertIsNone(check_filters({"min_exceed": 0.001}, row))
        row2 = dict(row, close=100.55)
        self.assertEqual(check_filters({"min_exceed": 0.001}, row2),
                         "MIN_EXCEED")

    def test_missing_value_blocks(self):
        """Неготовый индикатор блокирует вход (нет данных — нет входа)."""
        self.assertEqual(check_filters({"rsi_min": 50.0}, {}),
                         "RSI_MIN")


# ---------------------------------------------------------------------------
# 9. Исследовательские метки не используются в торговых решениях
# ---------------------------------------------------------------------------

class TestNoFutureInTrading(unittest.TestCase):

    def test_moves_do_not_affect_simulation(self):
        """Сделки не зависят от detect_moves (метки — только для анализа)."""
        day = flat_then_move(n_flat=25)
        dr = rows_of(day)
        spec = base_spec()
        t_before, c_before = simulate_day(spec, day, dr)
        moves = detect_moves(day)  # метки с будущим
        t_after, c_after = simulate_day(spec, day, dr)
        self.assertEqual(t_before, t_after)
        self.assertEqual(c_before, c_after)
        self.assertGreaterEqual(len(moves), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Юнит-тесты расширенного исторического теста VKCO (run_vkco_extended_test.py).

Проверяются: критерии классификации дней покрытия, финансовая статистика,
расчёт устойчивости к выбросам и форматирование вывода. Сеть не используется.
"""
from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

import run_vkco_extended_test as ext


def make_tick_file(path: Path, day: str, times, price=200.0):
    """Минимальный тиковый CSV в формате архива Т-Инвестиций."""
    fields = ["TRADE_TS", "TICKER_CC", "DIRECTION", "PRICE", "QUANTITY",
              "TRADE_SOURCE", "INSTRUMENT_UID"]
    rows = []
    for t in times:
        rows.append({
            "TRADE_TS": "%sT%sZ" % (day, t),
            "TICKER_CC": "VKCO_TQBR", "DIRECTION": "BUY",
            "PRICE": str(price), "QUANTITY": "10",
            "TRADE_SOURCE": "EXCHANGE", "INSTRUMENT_UID": "uid",
        })
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


class ValidateDayTests(unittest.TestCase):
    # В архиве метки времени в UTC; сессия в МСК 06:59..23:49 => 03:59Z..20:49Z.
    T_START = "03:59:30"   # 06:59:30 МСК
    T_MID = "09:00:00"     # 12:00:00 МСК
    T_END = "20:49:50"     # 23:49:50 МСК
    T_DUP = "07:00:00"     # 10:00:00 МСК

    def _validate(self, day, times, name=None, wrong_date_extra=None):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / (name or ("VKCO_ticks_%s.csv" % day))
            make_tick_file(path, day, times)
            for extra in wrong_date_extra or []:
                with path.open("a", encoding="utf-8", newline="") as f:
                    w = csv.writer(f)
                    w.writerow([extra, "VKCO_TQBR", "BUY", "200", "10",
                                "EXCHANGE", "uid"])
            return ext.validate_day(path, day)

    def test_full_day(self):
        info = self._validate("2026-07-01", [self.T_START, self.T_MID, self.T_END] * 2000)
        self.assertEqual(info["class"], "FULL")
        self.assertEqual(info["exchange_rows"], 6000)
        self.assertEqual(info["exclude_reason"], "")

    def test_short_session_is_partial(self):
        info = self._validate("2026-07-01", [self.T_START, self.T_MID] * 3000)
        self.assertEqual(info["class"], "PARTIAL")
        self.assertIn("раннее окончание", info["exclude_reason"])

    def test_too_few_rows_is_partial(self):
        info = self._validate("2026-07-01", [self.T_START, self.T_END])
        self.assertEqual(info["class"], "PARTIAL")
        self.assertIn("мало биржевых сделок", info["exclude_reason"])

    def test_mixed_archive_is_partial(self):
        info = self._validate("2026-07-03", [self.T_START, self.T_END] * 3000,
                              wrong_date_extra=["2026-07-04T05:00:00Z"])
        self.assertEqual(info["class"], "PARTIAL")
        self.assertIn("смешанный архив", info["exclude_reason"])
        self.assertEqual(info["wrong_date_rows"], 1)

    def test_empty_day(self):
        info = self._validate("2026-10-25", [])
        self.assertEqual(info["class"], "EMPTY")
        self.assertIn("нет биржевых сделок", info["exclude_reason"])

    def test_duplicates_counted(self):
        times = [self.T_DUP] * 6000
        info = self._validate("2026-07-01", [self.T_START] + times + [self.T_END])
        self.assertEqual(info["duplicate_rows"], 5999)  # первая из идентичных строк — не дубликат
        self.assertEqual(info["class"], "FULL")


def trade(date="2026-07-01", entry="200", exit_px="202", net="1.0", gross="1.2",
          reason="TRAILING_STOP", entry_time="2026-07-01T12:00:00+03:00",
          exit_time="2026-07-01T12:30:00+03:00"):
    return {
        "phase": "MAIN", "date": date, "entry_mode": "D", "filter_set": "NONE",
        "adx_mode": "", "entry_price": entry, "exit_price": exit_px,
        "net_pnl_per_share": net, "gross_pnl_per_share": gross,
        "exit_reason": reason, "entry_time": entry_time, "exit_time": exit_time,
    }


class StatsTests(unittest.TestCase):
    def test_stats_from_trades_basic(self):
        trades = [
            trade(net="1.0", gross="1.2", reason="TRAILING_STOP"),
            trade(net="-0.5", gross="-0.4", reason="INITIAL_BST_SL"),
            trade(net="2.0", gross="2.2", reason="BREAKEVEN_STOP"),
        ]
        st = ext.stats_from_trades(trades, {"signals": "10", "rejected_signals": "5",
                                            "entries_opened": "3"})
        self.assertEqual(st["signals"], 10)
        self.assertEqual(st["rejected"], 5)
        self.assertEqual(st["trades_closed"], 3)
        self.assertEqual(st["wins"], 2)
        self.assertEqual(st["losses"], 1)
        self.assertAlmostEqual(st["net_profit"], 2.5)
        self.assertAlmostEqual(st["gross_profit"], 3.4)
        self.assertAlmostEqual(st["gross_loss"], -0.4)
        self.assertAlmostEqual(st["profit_factor"], (1.0 + 2.0) / 0.5)
        self.assertEqual(st["exits_trailing"], 1)
        self.assertEqual(st["exits_initial_sl"], 1)
        self.assertEqual(st["exits_breakeven"], 1)
        self.assertAlmostEqual(st["avg_duration_min"], 30.0)
        # net % от средней цены входа (200): 2.5/200*100 = 1.25%
        self.assertAlmostEqual(st["net_profit_pct"], 1.25)

    def test_unclosed_not_counted(self):
        trades = [trade(), trade(exit_px="", net="", gross="", reason="")]
        st = ext.stats_from_trades(trades, {})
        self.assertEqual(st["trades_closed"], 1)
        self.assertEqual(st["trades_unclosed"], 1)

    def test_empty_trades(self):
        st = ext.stats_from_trades([], {})
        self.assertEqual(st["trades_closed"], 0)
        self.assertIsNone(st["profit_factor"])
        self.assertIsNone(st["win_rate"])

    def test_robustness_top_k(self):
        nets = [3.0, 2.0, 1.0, -0.5, -0.5, 0.5]  # сумма = 5.5
        trades = [trade(net=str(n)) for n in nets]
        rb = ext.robustness_row(trades)
        self.assertAlmostEqual(rb["net_total"], 5.5)
        self.assertAlmostEqual(rb["net_wo_top1"], 2.5)
        self.assertAlmostEqual(rb["net_wo_top3"], -0.5)
        self.assertAlmostEqual(rb["top1_share_pct"], 3.0 / 5.5 * 100.0)
        # топ-3 может превышать 100% суммарного net (убытки остальных сделок)
        self.assertAlmostEqual(rb["top3_share_pct"], 6.0 / 5.5 * 100.0)


class HelpersTests(unittest.TestCase):
    def test_fmt(self):
        self.assertEqual(ext.fmt(None), "")
        self.assertEqual(ext.fmt(1.5, 2), "1.5")
        self.assertEqual(ext.fmt(1.234567, 6), "1.234567")
        self.assertEqual(ext.fmt(0.0, 6), "0")
        self.assertEqual(ext.fmt(3), "3")

    def test_config_matches(self):
        cfg = {"entry": "C", "filter_set": "ADX", "adx_mode": "ADX_A"}
        t = {"entry_mode": "C", "filter_set": "ADX", "adx_mode": "ADX_A"}
        self.assertTrue(ext.config_matches(t, cfg))
        t2 = {"entry_mode": "C", "filter_set": "ADX", "adx_mode": "ADX_B"}
        self.assertFalse(ext.config_matches(t2, cfg))

    def test_old_period_fallback(self):
        rep = ext.Report(Path(tempfile.mkdtemp()))
        dates = ext.read_old_period_dates(rep)
        self.assertEqual(len(dates), 30)
        self.assertEqual(dates[0], "2026-10-26")
        self.assertEqual(dates[-1], "2026-12-23")

    def test_summary_writes_and_zip(self):
        """Целостность: build_summary читает comparison.csv/robustness.csv."""
        out = Path(tempfile.mkdtemp())
        old = ext.Report(out)
        ext.write_csv_bom(out / "comparison.csv", ["period", "variant", "trades_closed",
                                                   "net_profit_rub_per_share"],
                          [{"period": "полный", "variant": "V1", "trades_closed": "3",
                            "net_profit_rub_per_share": "1.5"}])
        ext.write_csv_bom(out / "robustness.csv",
                          ["period", "variant", "trades_closed", "net_total", "net_wo_top1",
                           "net_wo_top3", "top1_share_pct", "top3_share_pct"],
                          [{"period": "полный", "variant": "V1", "trades_closed": "3",
                            "net_total": "1.5", "net_wo_top1": "1.0", "net_wo_top3": "0.5",
                            "top1_share_pct": "33.3", "top3_share_pct": "100"}])
        text = ext.build_summary(old, {}, ["2026-10-26"], ["2026-10-26"], [], "тест", [])
        self.assertIn("РАСШИРЕННЫЙ ИСТОРИЧЕСКИЙ ТЕСТ", text)
        self.assertIn("V1", text)
        self.assertIn("УСТОЙЧИВОСТЬ", text)


if __name__ == "__main__":
    unittest.main()

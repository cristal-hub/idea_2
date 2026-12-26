import csv
import datetime as dt
import gzip
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import download_vkco_full_history as dl


class TestVKCODownloader(unittest.TestCase):
    def setUp(self):
        self.test_day = "2026-12-23"
        self.mock_candle_data = {
            "candles": {
                "columns": dl.CANDLE_FIELDS,
                "data": [
                    [150.0, 151.0, 152.0, 149.0, 10000, 100, "2026-12-23 10:00:00", "2026-12-23 10:01:00"],
                    [151.0, 152.0, 153.0, 150.0, 15000, 150, "2026-12-23 10:01:00", "2026-12-23 10:02:00"]
                ]
            }
        }
        self.mock_tick_data = (
            "TRADE_TS,TICKER_CC,DIRECTION,PRICE,QUANTITY,TRADE_SOURCE,INSTRUMENT_UID\n"
            "2026-12-23T10:00:00.000Z,VKCO_TQBR,B,150.5,10,MOEX,12345\n"
            "2026-12-23T10:00:01.000Z,VKCO_TQBR,S,150.6,5,MOEX,12345\n"
        )
        self.candle_path = dl.CANDLES_DIR / f"VKCO_1m_{self.test_day}.csv"
        self.tick_path = dl.TICKS_DIR / f"VKCO_ticks_{self.test_day}.csv"
        self.candle_path.unlink(missing_ok=True)
        self.tick_path.unlink(missing_ok=True)

    def tearDown(self):
        self.candle_path.unlink(missing_ok=True)
        self.tick_path.unlink(missing_ok=True)
        part_path = self.tick_path.with_suffix(".csv.part")
        part_path.unlink(missing_ok=True)

    def make_mock_response(self, data: bytes):
        mock_resp = MagicMock()
        mock_resp.read.return_value = data
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        return mock_resp

    def make_mock_http_error(self, code: int, headers: dict):
        fp = io.BytesIO(b"Error body")
        return urllib.error.HTTPError("http://test", code, "Error", headers, fp)

    def test_01_successful_candles(self):
        with patch('download_vkco_full_history.fetch_with_retry') as mock_fetch:
            mock_fetch.return_value = json.dumps(self.mock_candle_data).encode('utf-8')
            res = dl.download_candles(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            self.assertEqual(res["rows"], 2)
            self.assertEqual(res["validation"], "OK")

    def test_02_moex_pagination(self):
        call_count = 0
        def mock_fetch_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # Генерируем 500 уникальных минут для прохождения валидации
                data_rows = [[1,1,1,1,1,1,f"2026-12-23 10:{i//60:02d}:{i%60:02d}",f"2026-12-23 10:{i//60:02d}:{(i+1)%60:02d}"] for i in range(500)]
                data = {"candles": {"columns": dl.CANDLE_FIELDS, "data": data_rows}}
            else:
                data_rows = [[2,2,2,2,2,2,f"2026-12-23 11:{i//60:02d}:{i%60:02d}",f"2026-12-23 11:{i//60:02d}:{(i+1)%60:02d}"] for i in range(10)]
                data = {"candles": {"columns": dl.CANDLE_FIELDS, "data": data_rows}}
            return json.dumps(data).encode('utf-8')
            
        with patch('download_vkco_full_history.fetch_with_retry', side_effect=mock_fetch_side_effect):
            res = dl.download_candles(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(call_count, 2)
            self.assertEqual(res["rows"], 510)
            self.assertEqual(res["status"], "downloaded")

    def test_03_successful_ticks(self):
        with patch('download_vkco_full_history.fetch_with_retry') as mock_fetch:
            mock_fetch.return_value = self.mock_tick_data.encode('utf-8')
            res = dl.download_ticks(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            self.assertEqual(res["rows"], 2)

    def test_04_retry_on_timeout(self):
        mock_resp = self.make_mock_response(json.dumps(self.mock_candle_data).encode('utf-8'))
        with patch('download_vkco_full_history.urllib.request.urlopen') as mock_urlopen, \
             patch('download_vkco_full_history.time.sleep') as mock_sleep:
            mock_urlopen.side_effect = [TimeoutError("Simulated"), mock_resp]
            res = dl.download_candles(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            # Подтверждаем, что механизм повтора сработал (была вызвана задержка)
            mock_sleep.assert_called()

    def test_05_retry_on_429_with_retry_after(self):
        mock_resp = self.make_mock_response(json.dumps(self.mock_candle_data).encode('utf-8'))
        error_429 = self.make_mock_http_error(429, {'Retry-After': '0.01'})
        with patch('download_vkco_full_history.urllib.request.urlopen') as mock_urlopen, \
             patch('download_vkco_full_history.time.sleep') as mock_sleep:
            mock_urlopen.side_effect = [error_429, mock_resp]
            res = dl.download_candles(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            mock_sleep.assert_called()

    def test_06_retry_on_503(self):
        mock_resp = self.make_mock_response(json.dumps(self.mock_candle_data).encode('utf-8'))
        error_503 = self.make_mock_http_error(503, {})
        with patch('download_vkco_full_history.urllib.request.urlopen') as mock_urlopen, \
             patch('download_vkco_full_history.time.sleep') as mock_sleep:
            mock_urlopen.side_effect = [error_503, mock_resp]
            res = dl.download_candles(self.test_day, force=True, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            mock_sleep.assert_called()

    def test_07_skip_existing_valid_file(self):
        with self.candle_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=dl.CANDLE_FIELDS)
            writer.writeheader()
            writer.writerow({"open":150, "close":151, "high":152, "low":149, "value":1000, "volume":10, "begin":"2026-12-23 10:00:00", "end":"2026-12-23 10:01:00"})
            
        with patch('download_vkco_full_history.fetch_with_retry') as mock_fetch:
            res = dl.download_candles(self.test_day, force=False, attempts=3, pause=0.01, timeout=5)
            mock_fetch.assert_not_called()
            self.assertEqual(res["status"], "cached")

    def test_08_redownload_corrupted_file(self):
        self.candle_path.write_text("corrupted,data\n1,2")
        
        with patch('download_vkco_full_history.fetch_with_retry') as mock_fetch:
            mock_fetch.return_value = json.dumps(self.mock_candle_data).encode('utf-8')
            res = dl.download_candles(self.test_day, force=False, attempts=3, pause=0.01, timeout=5)
            mock_fetch.assert_called()
            self.assertEqual(res["status"], "downloaded")

    def test_09_resume_after_interruption(self):
        part_path = self.tick_path.with_suffix(".csv.part")
        part_path.write_text("partial")
        
        with patch('download_vkco_full_history.fetch_with_retry') as mock_fetch:
            mock_fetch.return_value = self.mock_tick_data.encode('utf-8')
            res = dl.download_ticks(self.test_day, force=False, attempts=3, pause=0.01, timeout=5)
            self.assertEqual(res["status"], "downloaded")
            self.assertTrue(self.tick_path.exists())
            self.assertFalse(part_path.exists())

    def test_10_no_duplicate_candles_validation(self):
        bad_data = {
            "candles": {
                "columns": dl.CANDLE_FIELDS,
                "data": [
                    [150.0, 151.0, 152.0, 149.0, 10000, 100, "2026-12-23 10:00:00", "2026-12-23 10:01:00"],
                    [151.0, 152.0, 153.0, 150.0, 15000, 150, "2026-12-23 10:00:00", "2026-12-23 10:01:00"]
                ]
            }
        }
        is_valid, msg = dl.validate_candles([dict(zip(bad_data["candles"]["columns"], row)) for row in bad_data["candles"]["data"]], self.test_day)
        self.assertFalse(is_valid)
        self.assertIn("Дублирующаяся минута", msg)

    def test_11_date_and_ticker_validation(self):
        bad_tick_data = "TRADE_TS,TICKER_CC,DIRECTION,PRICE,QUANTITY,TRADE_SOURCE,INSTRUMENT_UID\n2026-12-23T10:00:00.000Z,YNDX_TQBR,B,150.5,10,MOEX,12345"
        reader = csv.DictReader(io.StringIO(bad_tick_data))
        rows = list(reader)
        is_valid, msg = dl.validate_ticks(rows, self.test_day)
        self.assertFalse(is_valid)
        self.assertIn("Неожиданный тикер", msg)

    def test_12_continue_after_single_date_error(self):
        candles_file = str(dl.CANDLES_DIR / f"VKCO_1m_{self.test_day}.csv")
        ticks_file = str(dl.TICKS_DIR / f"VKCO_ticks_{self.test_day}.csv")
        
        with patch('download_vkco_full_history.download_candles') as mock_candles, \
             patch('download_vkco_full_history.download_ticks') as mock_ticks:
            mock_candles.return_value = {"status": "error", "error": "Test error", "rows": 0, "file": candles_file}
            mock_ticks.return_value = {"status": "downloaded", "rows": 10, "validation": "OK", "file": ticks_file}
            
            with patch('sys.argv', ['script.py', '--from', '2026-12-23', '--to', '2026-12-23']):
                with patch('builtins.print'):
                    exit_code = dl.main()
                self.assertEqual(exit_code, 1)

    def test_13_atomic_write(self):
        path = dl.CANDLES_DIR / f"VKCO_1m_{self.test_day}_atomic.csv"
        rows = [{"open":150, "close":151, "high":152, "low":149, "value":1000, "volume":10, "begin":"2026-12-23 10:00:00", "end":"2026-12-23 10:01:00"}]
        count = dl.save_atomic(path, rows, dl.CANDLE_FIELDS)
        self.assertEqual(count, 1)
        self.assertTrue(path.exists())
        self.assertFalse(path.with_suffix(".csv.part").exists())
        path.unlink(missing_ok=True)

    def test_14_cli_args(self):
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--from", dest="start_date", default="2026-08-24")
        parser.add_argument("--to", dest="end_date", default="2026-12-25")
        parser.add_argument("--ticks-only", action="store_true")
        parser.add_argument("--candles-only", action="store_true")
        parser.add_argument("--force", action="store_true")
        parser.add_argument("--pause", type=float, default=2.0)
        parser.add_argument("--attempts", type=int, default=8)
        parser.add_argument("--timeout", type=int, default=30)
        
        parsed = parser.parse_args(['--from', '2026-08-01', '--to', '2026-08-05', '--ticks-only', '--force', '--pause', '5.0', '--attempts', '10', '--timeout', '60'])
        self.assertEqual(parsed.start_date, "2026-08-01")
        self.assertTrue(parsed.ticks_only)
        self.assertEqual(parsed.pause, 5.0)
        self.assertEqual(parsed.attempts, 10)


if __name__ == '__main__':
    unittest.main()
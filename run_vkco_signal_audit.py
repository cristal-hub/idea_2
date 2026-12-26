# -*- coding: utf-8 -*-
"""run_vkco_signal_audit.py — полный аудит сигналов и блокировок стратегии VKCO V3.

Отвечает на два вопроса:
  1) Почему фильтр ADX_A ухудшил результаты на новом историческом периоде;
  2) Почему стратегия совершает настолько мало сделок относительно числа
     визуально привлекательных входов (наблюдение пользователя ~3 в день).

Скрипт НЕ меняет торговую логику, НЕ подбирает параметры и НЕ добавляет
фильтры. Он использует существующий тестер vkco_strategy_tester_v3.py и
движок vkco_engine.py как есть:

  * RecorderEngine/record_day_stream — запись «сырого» тикового потока дня;
  * MatrixReplay — эталонный матричный прогон 4 конфигураций
    (C/NONE, D/NONE, C/ADX_A, D/ADX_A), результаты сверяются с отчётом
    расширенного теста reports/vkco_extended_test/run_full/comparison.csv;
  * FunnelReplay — инструментированная копия того же цикла MatrixReplay.run
    с подсчётом воронки сигналов (13 ступеней ТЗ), журналом кандидатов
    (уникальный id, цепочка событий, финальная причина) и инвариантами
    корректности. Эквивалентность FunnelReplay и MatrixReplay проверяется
    на каждом дне и в автотестах test_run_vkco_signal_audit.py;
  * виртуальные сделки заблокированных кандидатов — модель исполнения V3
    (проскальзывание, комиссии, BE/TS, начальный СТРОГО по линии BST в
    момент виртуального входа, не по MST), независимо от реального
    последовательного бэктеста;
  * признаки всех переключений BST вверх — только данные, доступные на
    момент решения; будущие движения сохраняются отдельными
    исследовательскими метками и при решениях не используются.

Запуск (Windows/PowerShell, Python 3.11):
    py -3.11 run_vkco_signal_audit.py
    py -3.11 run_vkco_signal_audit.py --limit-days 5
Тесты:
    py -3.11 -m unittest test_run_vkco_signal_audit.py

Отчёты: reports/vkco_signal_audit/ — adx_impact.csv, signal_funnel.csv,
daily_funnel.csv, blocked_candidates.csv, hypothetical_trades.csv,
bst_breakout_features.csv, rejection_reasons.csv, comparison.csv,
summary_ru.txt, errors.log + архив vkco_signal_audit.zip.

Только исторические данные и виртуальные сделки. Никаких реальных заявок,
подключений к брокеру и публикации токенов.
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import argparse
import bisect
import csv
import json
import math
import time
import zipfile
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Dict, List, Optional, Sequence, Tuple

import vkco_strategy_tester_v3 as v3
from vkco_engine import MSK, Tick
from vkco_strategy_tester_v3 import (
    BE_TS_NEW,
    TRADING_TF_MIN,
    EngineContext,
    MatrixReplay,
    PositionGuard,
    RecorderEngine,
    VwapDay,
    CandleHistory,
    WaitState,
    DayResult,
    evaluate_filters,
    build_candles,
    build_series,
    event_indices,
    find_tick_file,
    finalize_trade_row,
    load_config,
    record_day_stream,
    stop_for_mode,
    validated_full_dates,
    _msk_naive,
    R_PERMISSION_RESET,
    R_BST_DOWN,
    R_TIMEOUT_5MIN,
    R_DISTANCE_FROM_LOW,
    R_SESSION_END,
    R_ADX_TOO_LOW,
    R_ADX_NOT_READY,
    R_EMA_FILTER_FAILED,
    R_RSI_TOO_LOW,
    R_RSI_TOO_HIGH,
    R_VWAP_FILTER_FAILED,
    R_EMA_NOT_READY,
    R_RSI_NOT_READY,
    R_VWAP_NOT_READY,
    R_ADX_NOT_READY,
    R_SECOND_SIGNAL,
    R_INVALID_STOP,
    R_INVALID_STOP_UNKNOWN,
    R_UNKNOWN_SIGNAL_OPEN,
    EXIT_INITIAL_BST_SL,
    EXIT_INITIAL_SL,
    EXIT_BREAKEVEN,
    EXIT_TRAILING,
    EXIT_SESSION_END,
    EXIT_SESSION_END_UNFILLED,
    EXIT_OPEN_AT_DATA_END,
)

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "reports" / "vkco_signal_audit"
CONFIG_PATH = ROOT / "vkco_tester_v3_config.json"
REF_COMPARISON = ROOT / "reports" / "vkco_extended_test" / "run_full" / "comparison.csv"
REF_COVERAGE = ROOT / "reports" / "vkco_extended_test" / "data_coverage.csv"

AUDITED_CONFIGS = [
    # (entry_mode, filter_set, active_filters, adx_mode, короткое имя)
    ("C", "NONE", (), None, "C/NONE"),
    ("D", "NONE", (), None, "D/NONE"),
    ("C", "ADX", ("ADX",), "ADX_A", "C/ADX_A"),
    ("D", "ADX", ("ADX",), "ADX_A", "D/ADX_A"),
]

# Периоды ТЗ (границы проверяются по исходным отчётам, см. load_registries).
OLD_PERIOD_FALLBACK = [
    "2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-11-02",
    "2026-11-05", "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12",
    "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-23", "2026-11-24",
    "2026-11-25", "2026-11-26", "2026-11-30", "2026-12-01", "2026-12-03",
    "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-15",
    "2026-12-16", "2026-12-17", "2026-12-21", "2026-12-22", "2026-12-23",
]

# ---------------------------------------------------------------------------
# Категории причин отказа (Этап 4 ТЗ)
# ---------------------------------------------------------------------------

CAT_PROTECTIVE = "ЗАЩИТНЫЕ_ОБЯЗАТЕЛЬНЫЕ"
CAT_SEQUENCE = "ПОСЛЕДОВАТЕЛЬНОСТЬ_СИГНАЛОВ"
CAT_FILTER = "ДОПОЛНИТЕЛЬНЫЕ_ФИЛЬТРЫ"
CAT_TECHNICAL = "ТЕХНИЧЕСКИЕ_ОГРАНИЧЕНИЯ"
CAT_ERROR = "ВОЗМОЖНЫЕ_ОШИБКИ_РЕАЛИЗАЦИИ"

REASON_CATEGORY: Dict[str, str] = {
    R_BST_DOWN: CAT_PROTECTIVE,
    R_PERMISSION_RESET: CAT_PROTECTIVE,
    R_SESSION_END: CAT_PROTECTIVE,
    R_INVALID_STOP: CAT_PROTECTIVE,
    "OPEN_POSITION_BLOCK": CAT_PROTECTIVE,
    R_SECOND_SIGNAL: CAT_SEQUENCE,
    "ORDER_BLOCKED": CAT_SEQUENCE,
    R_ADX_TOO_LOW: CAT_FILTER,
    R_ADX_NOT_READY: CAT_FILTER,
    R_EMA_FILTER_FAILED: CAT_FILTER,
    R_EMA_NOT_READY: CAT_FILTER,
    R_RSI_TOO_LOW: CAT_FILTER,
    R_RSI_TOO_HIGH: CAT_FILTER,
    R_RSI_NOT_READY: CAT_FILTER,
    R_VWAP_FILTER_FAILED: CAT_FILTER,
    R_VWAP_NOT_READY: CAT_FILTER,
    R_TIMEOUT_5MIN: CAT_TECHNICAL,
    R_DISTANCE_FROM_LOW: CAT_TECHNICAL,
    R_UNKNOWN_SIGNAL_OPEN: CAT_TECHNICAL,
    R_INVALID_STOP_UNKNOWN: CAT_TECHNICAL,
    "PENDING_AT_END": CAT_TECHNICAL,
    "OUTSIDE_WINDOW_BST_UP": CAT_TECHNICAL,
    "OPEN_AT_DATA_END": CAT_TECHNICAL,
    "INV_VIOLATION": CAT_ERROR,
}

REASON_NOTE: Dict[str, str] = {
    R_BST_DOWN: "Направление BST перестало быть вверх, пока кандидат ожидал входа. Корректная защитная отмена по правилу V3.",
    R_PERMISSION_RESET: "MST и/или MACD переключились вниз; по архитектуре V3 оба разрешения сбрасываются одновременно. Проверено инвариантом: сброс происходит только на тике с mst_down/macd_down.",
    R_SESSION_END: "Кандидат не успел войти до конца сессии. Защита от ночных позиций.",
    R_INVALID_STOP: "Линия BST в момент входа не ниже цены входа (стоп >= fill). Обязательная защита от некорректного риска.",
    "OPEN_POSITION_BLOCK": "BST переключился вверх, но позиция была открыта (правило одной позиции). Кандидат не формируется.",
    R_SECOND_SIGNAL: "Повторный BST-сигнал при активном ожидании; V3 не использует сигнал повторно.",
    "ORDER_BLOCKED": "BST вверх пришёл раньше готовности MST/MACD (порядок BST-последним не выполнен). Разрешения сохраняются до сброса.",
    R_ADX_TOO_LOW: "ADX(14) на последней закрытой свече <= 25 (ADX_A). Дополнительный фильтр, не защитное ограничение.",
    R_ADX_NOT_READY: "ADX ещё не рассчитан на момент решения.",
    R_TIMEOUT_5MIN: "Откат требуемой глубины не произошёл за 300 с (правило модели входа C/D).",
    R_DISTANCE_FROM_LOW: "Цена ушла от минимума сигнальной свечи дальше порога (модель входа E; в аудируемых конфигурациях не используется).",
    R_UNKNOWN_SIGNAL_OPEN: "Открытие сигнальной свечи неизвестно (минута началась с неоднозначного батча); требуется только для стопов от open.",
    R_INVALID_STOP_UNKNOWN: "Линия BST недоступна на тике входа — стоп не подставляется искусственно.",
    "PENDING_AT_END": "Кандидат оставался в ожидании до конца данных дня (не является отказом правил).",
    "OUTSIDE_WINDOW_BST_UP": "BST вверх вне торгового окна (прогрев/после конца сессии).",
    "OPEN_AT_DATA_END": "Позиция осталась открытой на конце данных (до конца сессии тик не наступил).",
}

ADJUSTABLE_REASONS = {R_ADX_TOO_LOW, R_ADX_NOT_READY}  # кандидаты для виртуальной проверки


class Report:
    """Лог выполнения: консоль + errors.log."""

    def __init__(self, out_dir: Path):
        self.lines: List[str] = []
        self.errors: List[str] = []
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)

    def log(self, msg: str = "") -> None:
        print(msg, flush=True)
        self.lines.append(msg)

    def error(self, msg: str) -> None:
        print("ОШИБКА: " + msg, flush=True)
        self.errors.append(msg)
        self.lines.append("ОШИБКА: " + msg)

    def save(self) -> None:
        with (self.out_dir / "errors.log").open("w", encoding="utf-8") as f:
            for line in self.lines:
                f.write(line + "\n")
            if self.errors:
                f.write("ИТОГО ошибок: %d\n" % len(self.errors))
            else:
                f.write("ИТОГО ошибок: 0\n")


# ---------------------------------------------------------------------------
# Расширенный рекордер: параллельная запись признаков на каждом тике.
# Не изменяет поведение базового движка: только добавляет параллельный список.
# ---------------------------------------------------------------------------

class AuditRecorder(RecorderEngine):
    """RecorderEngine + параллельный список ext (индексы совпадают со stream).

    ext[i] = (mst_dir, mst_line, macd_line, macd_signal, macd_hist) на том же
    тике — по preview ТЕКУЩЕГО бара, ровно как это видел базовый движок.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.ext: List[Tuple] = []

    def _one_price(self, ts: datetime, price: float) -> None:
        super()._one_price(ts, price)
        cur = self.current
        mst_dir = self.mst.direction
        mst_line = None
        macd_line = macd_sig = macd_hist = None
        if cur is not None and cur.close is not None:
            mst_line = self.mst.preview(cur.high, cur.low, cur.close)["line"]
            mc = self.macd.preview(cur.close)
            macd_line, macd_sig, macd_hist = mc["macd"], mc["signal"], mc["hist"]
        self.ext.append((mst_dir, mst_line, macd_line, macd_sig, macd_hist))


# ---------------------------------------------------------------------------
# FunnelReplay: инструментированная копия MatrixReplay.run.
# Семантика цикла идентична родителю; добавлены: воронка, кандидаты,
# инварианты. Эквивалентность проверяется тестом на каждом дне.
# ---------------------------------------------------------------------------

class FunnelReplay(MatrixReplay):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.audit: Dict = {}

    # --- служебные -----------------------------------------------------

    def _new_audit(self) -> Dict:
        return {
            "funnel": {
                "formed_fresh": 0, "second_signal": 0,
                "order_blocked": 0, "outside_window_bst_up": 0,
                "open_position_blocks": 0,
                "cand_bst_down": 0, "cand_reset": 0,
                "reset_mst": 0, "reset_macd": 0, "reset_both": 0,
                "cand_timeout": 0, "cand_distance": 0,
                "cand_session_end": 0, "cand_filters": 0,
                "filter_adx": 0, "filter_ema": 0, "filter_rsi": 0, "filter_vwap": 0,
                "cand_invalid_stop": 0, "unknown_signal_open": 0,
                "entries": 0, "pending_at_end": 0,
                "entry_open_at_data_end": 0, "entry_unfilled": 0,
            },
            "candidates": [],
            "invariants": [],
        }

    def _inv(self, audit: Dict, code: str, ts: datetime, detail: str) -> None:
        audit["invariants"].append({
            "date": self.date, "code": code, "time": ts.isoformat(), "detail": detail,
        })

    def _diag_row(self, wait: Optional[WaitState], ts: datetime, price: float,
                  reasons: List[str], bst_line: Optional[float] = None,
                  entry_would: Optional[float] = None,
                  stop_would: Optional[float] = None) -> Dict:
        """Диагностическая строка (та же, что пишет родитель в rejected_entries.csv)."""
        return self._reject_row(wait, ts, price, reasons, bst_line,
                                entry_would=entry_would, stop_would=stop_would)

    # --- отказ кандидата (терминальные причины) -------------------------

    def _reject_wait(self, rejects: List[Dict], cand: Optional[Dict], wait: WaitState,
                     reason: str, ts: datetime, local_naive: datetime, bst_line,
                     price: float, funnel: Dict, funnel_key: Optional[str]) -> None:
        """Терминальный отказ fresh-кандидата: строка rejected_entries, счётчик
        воронки, завершение кандидата. Вызывающий код сбрасывает wait/active_cand."""
        row = self._reject_row(wait, ts, price, [reason], bst_line)
        rejects.append(row)
        if funnel_key:
            funnel[funnel_key] += 1
        if cand is not None:
            cand["diag"] = row
            _finish_candidate(cand, reason, ts, local_naive,
                              REASON_CATEGORY.get(reason, CAT_ERROR))

    # --- основной цикл (зеркало MatrixReplay.run) ----------------------
    # Семантика идентична родителю. Отличия только инструментальные:
    # воронка, журнал кандидатов, инварианты. ВАЖНО: невалидный стоп
    # (INVALID_STOP/INVALID_STOP_UNKNOWN) в родителе НЕ отменяет ожидание —
    # кандидат остаётся активным и повторяет попытки на следующих тиках;
    # зеркало повторяет это поведение (проверено эквивалентностью).

    def run(self, stream: Sequence[Tuple], ev_idx: Sequence[int]) -> DayResult:
        result = DayResult(self.date)
        audit = self._new_audit()
        self.audit = audit
        funnel = audit["funnel"]
        candidates = audit["candidates"]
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
        active_cand: Optional[Dict] = None
        position: Optional[Dict] = None
        last_local: Optional[datetime] = None
        seq = 0

        def cand_id() -> str:
            return "%s|%s|%s|%s|%03d" % (self.date, self.entry_mode, self.filter_set,
                                         self.adx_mode or "-", seq)

        def new_candidate(kind: str, ts_arm: datetime, price: float, bst_line,
                          reuse_of: Optional[datetime]) -> Dict:
            return {
                "cand_id": cand_id(),
                "date": self.date,
                "entry_mode": self.entry_mode,
                "filter_set": self.filter_set,
                "adx_mode": self.adx_mode or "",
                "cand_type": kind,
                "signal_time": (reuse_of if reuse_of is not None else ts_arm).isoformat(),
                "armed_at": ts_arm.isoformat(),
                "price_at_signal": round(price, 6),
                "bst_line_at_signal": None if bst_line is None else round(bst_line, 6),
                "events": [],
                "final_reason": None,
                "final_time": None,
                "category": None,
                "diag": {},
            }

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
                        # ИНВАРИАНТ: сброс происходит именно на тике с
                        # mst_down/macd_down — иначе условие не сработало бы.
                        if mst_down and macd_down:
                            funnel["reset_both"] += 1
                        if mst_down:
                            funnel["reset_mst"] += 1
                        if macd_down:
                            funnel["reset_macd"] += 1
                        self._reject_wait(rejects, active_cand, wait, R_PERMISSION_RESET,
                                          ts, local_naive, bst_line, price, funnel,
                                          "cand_reset")
                        wait = None
                        active_cand = None
                elif warmed and bse:
                    if mst_up:
                        mst_ready = True
                    if macd_up:
                        macd_ready = True

            # 3. Армирование сигнала: BST вверх последним/одновременно при
            #    готовых МСТ и MACD (entry_mode='baseline' базового движка).
            if position is None and warmed and bse and bst_up and mst_ready and macd_ready:
                if wait is None:
                    result.signals += 1
                    seq += 1
                    funnel["formed_fresh"] += 1
                    cand = new_candidate("fresh", ts, price, bst_line, None)
                    cand["events"].append("ARMED@" + local_naive.strftime("%H:%M:%S"))
                    candidates.append(cand)
                    if self.stop_mode != "BST" and bar_open is None:
                        # Стоп требует открытия сигнальной свечи, а оно неизвестно.
                        rejects.append(self._reject_row(None, ts, price, [R_UNKNOWN_SIGNAL_OPEN], bst_line))
                        funnel["unknown_signal_open"] += 1
                        _finish_candidate(cand, R_UNKNOWN_SIGNAL_OPEN, ts, local_naive,
                                          REASON_CATEGORY[R_UNKNOWN_SIGNAL_OPEN])
                    else:
                        wait = WaitState(ts, price, bar_open, bar_low)
                        active_cand = cand
                else:
                    # Повторный сигнал при активном ожидании не используется повторно.
                    result.signals += 1
                    seq += 1
                    funnel["second_signal"] += 1
                    cand = new_candidate("second", ts, price, bst_line, wait.ts)
                    cand["events"].append("SECOND_SIGNAL@" + local_naive.strftime("%H:%M:%S"))
                    candidates.append(cand)
                    row = self._reject_row(wait, ts, price, [R_SECOND_SIGNAL], bst_line)
                    rejects.append(row)
                    cand["diag"] = row
                    _finish_candidate(cand, R_SECOND_SIGNAL, ts, local_naive,
                                      REASON_CATEGORY[R_SECOND_SIGNAL])
            elif bst_up:
                # bst_up без армирования — классифицируем по состоянию (для воронки).
                if position is not None:
                    if warmed and bse:
                        funnel["open_position_blocks"] += 1
                    else:
                        funnel["outside_window_bst_up"] += 1
                elif not (warmed and bse):
                    funnel["outside_window_bst_up"] += 1
                elif not (mst_ready and macd_ready):
                    funnel["order_blocked"] += 1

            # 4. Обработка ожидающего сигнала (тики строго после сигнального).
            if wait is not None and ts > wait.ts:
                if bst_dir != 1:
                    self._reject_wait(rejects, active_cand, wait, R_BST_DOWN,
                                      ts, local_naive, bst_line, price, funnel,
                                      "cand_bst_down")
                    wait = None
                    active_cand = None
                elif local_naive.time() >= session_end:
                    self._reject_wait(rejects, active_cand, wait, R_SESSION_END,
                                      ts, local_naive, bst_line, price, funnel,
                                      "cand_session_end")
                    wait = None
                    active_cand = None
                else:
                    pulled_before = bool(wait.pulled)
                    decision, reason = wait.on_entry_tick(self.entry_mode, ts, price,
                                                          e_dist, timeout_sec)
                    cand = active_cand
                    if decision == "cancel":
                        key = {"TIMEOUT_5MIN": "cand_timeout",
                               "DISTANCE_FROM_LOW": "cand_distance"}.get(reason)
                        if not pulled_before and wait.pulled:
                            if cand is not None:
                                cand["events"].append("PULLBACK_MET@" + local_naive.strftime("%H:%M:%S"))
                        self._reject_wait(rejects, cand, wait, reason, ts, local_naive,
                                          bst_line, price, funnel, key)
                        wait = None
                        active_cand = None
                    elif decision == "enter":
                        if not pulled_before and wait.pulled:
                            if cand is not None:
                                cand["events"].append("PULLBACK_MET@" + local_naive.strftime("%H:%M:%S"))
                        if cand is not None:
                            cand["events"].append("ENTER_DECISION@" + local_naive.strftime("%H:%M:%S"))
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
                            funnel["cand_filters"] += 1
                            for code in freasons:
                                if code.startswith("ADX"):
                                    funnel["filter_adx"] += 1
                                elif code.startswith("EMA"):
                                    funnel["filter_ema"] += 1
                                elif code.startswith("RSI"):
                                    funnel["filter_rsi"] += 1
                                elif code.startswith("VWAP"):
                                    funnel["filter_vwap"] += 1
                            if cand is not None:
                                cand["diag"] = row
                                cand["events"].append("FILTER_BLOCK@" + local_naive.strftime("%H:%M:%S"))
                                _finish_candidate(cand, freasons[0], ts, local_naive,
                                                  REASON_CATEGORY.get(freasons[0], CAT_ERROR))
                            wait = None
                            active_cand = None
                        else:
                            stop, stop_reason = stop_for_mode(self.stop_mode, wait.bar_open, bst_line, fill)
                            if stop is None:
                                # Как в родителе: ожидание НЕ отменяется, попытки продолжаются.
                                rejects.append(self._reject_row(wait, ts, price,
                                                                [stop_reason or R_INVALID_STOP_UNKNOWN],
                                                                bst_line, entry_would=fill))
                                funnel["cand_invalid_stop"] += 1
                                if cand is not None:
                                    cand["events"].append("INVALID_STOP_RETRY@" + local_naive.strftime("%H:%M:%S"))
                            elif stop >= fill:
                                rejects.append(self._reject_row(wait, ts, price, [R_INVALID_STOP],
                                                                bst_line, entry_would=fill,
                                                                stop_would=stop))
                                funnel["cand_invalid_stop"] += 1
                                if cand is not None:
                                    cand["events"].append("INVALID_STOP_RETRY@" + local_naive.strftime("%H:%M:%S"))
                            else:
                                position = self._open_position(wait, ts, price, fill, stop,
                                                               bst_line, vals)
                                trades.append(position)
                                wait = None
                                entered_this_tick = True
                                funnel["entries"] += 1
                                if cand is not None:
                                    cand["events"].append("ENTERED@" + local_naive.strftime("%H:%M:%S"))
                                    _finish_candidate(cand, "ENTERED", ts, local_naive, None,
                                                      entry_price=fill, initial_stop=stop)
                                active_cand = None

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
                funnel["entry_unfilled"] += 1
            else:
                position["exit_reason"] = EXIT_OPEN_AT_DATA_END
                result.open_at_end = 1
                funnel["entry_open_at_data_end"] += 1
            finalize_trade_row(position)
            position = None

        # Кандидаты, оставшиеся в ожидании до конца дня.
        if wait is not None:
            funnel["pending_at_end"] += 1
            if active_cand is not None and active_cand["final_reason"] is None:
                active_cand["events"].append("PENDING_AT_END@" +
                                             (last_local.strftime("%H:%M:%S") if last_local else "?"))
                _finish_candidate(active_cand, "PENDING_AT_END", None, last_local,
                                  REASON_CATEGORY["PENDING_AT_END"])

        # ИНВАРИАНТ: дубликат signal_time среди fresh-кандидатов дня.
        fresh_times = [c["signal_time"] for c in candidates if c["cand_type"] == "fresh"]
        dups = [t for t, c in Counter(fresh_times).items() if c > 1]
        for t in dups:
            self._inv(audit, "INV_DUPLICATE_SIGNAL_TIME",
                      datetime.fromisoformat(t), "два fresh-кандидата с одним signal_time")

        # Консервация воронки: fresh-кандидаты = входы + терминальные отказы +
        # ожидающие на конец дня. second-сигналы завершаются сразу при
        # формировании и в уравнение не входят. INVALID_STOP не терминален
        # (ожидание продолжается, как в родителе), поэтому в уравнение не входит.
        f = funnel
        fresh_terminal = (f["cand_bst_down"] + f["cand_reset"] + f["cand_timeout"] +
                          f["cand_distance"] + f["cand_session_end"] + f["cand_filters"] +
                          f["unknown_signal_open"] + f["entries"] + f["pending_at_end"])
        f["conservation_ok"] = int(f["formed_fresh"] == fresh_terminal)
        f["conservation_gap"] = f["formed_fresh"] - fresh_terminal
        f["formed_total"] = f["formed_fresh"] + f["second_signal"]
        f["terminal_total"] = fresh_terminal
        if not f["conservation_ok"]:
            self._inv(audit, "INV_FUNNEL_CONSERVATION",
                      datetime.combine(datetime.strptime(self.date, "%Y-%m-%d").date(),
                                       session_end),
                      "formed_fresh=%d != terminal=%d" % (f["formed_fresh"], fresh_terminal))
        return result


# ---------------------------------------------------------------------------
# Вспомогательные функции воронки (привязка кандидатов к WaitState и завершение)
# ---------------------------------------------------------------------------

def _finish_candidate(cand: Dict, reason: str, ts: Optional[datetime],
                      local_naive: Optional[datetime], category: Optional[str],
                      entry_price: Optional[float] = None,
                      initial_stop: Optional[float] = None) -> None:
    cand["final_reason"] = reason
    cand["final_time"] = ts.isoformat() if ts is not None else None
    cand["final_local"] = local_naive.isoformat() if local_naive is not None else None
    cand["category"] = category if category is not None else ""
    if entry_price is not None:
        cand["entry_price"] = round(entry_price, 6)
    if initial_stop is not None:
        cand["initial_stop"] = round(initial_stop, 6)


# ---------------------------------------------------------------------------
# Виртуальная сделка по модели исполнения V3 (Этап 6 ТЗ)
# ---------------------------------------------------------------------------

def simulate_virtual_trade(stream: Sequence[Tuple], entry_idx: int, fill: float,
                           stop: float, ctx: EngineContext) -> Dict:
    """Независимая гипотетическая сделка по СУЩЕСТВУЮЩЕЙ модели исполнения V3.

    Вход на тике entry_idx (fill уже включает проскальзывание покупки),
    начальный СТОП — линия BST на тике виртуального входа (передаётся явно,
    НЕ по MST). Дальше — точная модель PositionGuard V3: СТАРЫЙ стоп
    проверяется на каждом уникальном тике, BE/TS поднимают стоп только с
    ОЧЕРЕДНОГО тика, комиссии и проскальзывание продажи как в V3, закрытие
    на первом тике после cutoff сессии. Сделка независима от реального
    последовательного бэктеста и ни с чем не суммируется.
    """
    guard = PositionGuard(ctx)
    session_end = ctx.session_end
    vpos: Dict = {
        "entry_time": stream[entry_idx][0].isoformat(),
        "entry_price": fill,
        "initial_stop_bst": stop,
        "stop_price": stop,
        "stop_type": EXIT_INITIAL_BST_SL,
        "entry_commission": fill * ctx.commission_buy,
        "be_active": False,
        "be_stop_price": None,
        "ts_active": False,
        "trail_peak_price": None,
        "trail_step_anchor": None,
        "trail_next_step_price": None,
    }
    mfe = None
    mae = None
    n = len(stream)
    i = entry_idx + 1
    while i < n:
        rec = stream[i]
        ts, price, local_naive = rec[0], rec[1], rec[13]
        # Порядок как в MatrixReplay: сначала конец сессии, потом защита.
        if local_naive.time() >= session_end:
            guard.close_session_end(vpos, ts, price)
            mfe = price if mfe is None else max(mfe, price)
            mae = price if mae is None else min(mae, price)
            break
        reason = guard.manage(vpos, ts, price)
        mfe = price if mfe is None else max(mfe, price)
        mae = price if mae is None else min(mae, price)
        if reason is not None:
            break
        i += 1
    if vpos.get("exit_price") is None:
        last_local = stream[-1][13] if stream else None
        if last_local is not None and last_local.time() >= session_end:
            guard.mark_unfilled(vpos,
                                datetime.combine(last_local.date(), session_end).isoformat(),
                                "NO_UNAMBIGUOUS_TICK_BEFORE_DATA_END")
        else:
            vpos["exit_reason"] = EXIT_OPEN_AT_DATA_END
    finalize_trade_row(vpos)
    duration = None
    if vpos.get("exit_time"):
        try:
            duration = (_msk_naive(datetime.fromisoformat(vpos["exit_time"])) -
                        _msk_naive(datetime.fromisoformat(vpos["entry_time"]))).total_seconds() / 60.0
        except (ValueError, TypeError):
            duration = None
    mfe_pct = None if mfe is None else round((mfe - fill) / fill * 100.0, 4)
    mae_pct = None if mae is None else round((mae - fill) / fill * 100.0, 4)
    return {
        "entry_time": vpos["entry_time"],
        "entry_price": round(fill, 6),
        "initial_stop": round(stop, 6),
        "exit_time": vpos.get("exit_time"),
        "exit_price": vpos.get("exit_price"),
        "exit_reason": vpos.get("exit_reason"),
        "gross_pnl_per_share": vpos.get("gross_pnl_per_share"),
        "net_pnl_per_share": vpos.get("net_pnl_per_share"),
        "mfe_price": None if mfe is None else round(mfe, 6),
        "mae_price": None if mae is None else round(mae, 6),
        "mfe_pct": mfe_pct,
        "mae_pct": mae_pct,
        "duration_min": None if duration is None else round(duration, 2),
        "be_active": bool(vpos.get("be_active")),
        "ts_active": bool(vpos.get("ts_active")),
        "final_stop_type": vpos.get("final_stop_type") or vpos.get("stop_type"),
    }


def trade_excursions(stream: Sequence[Tuple], trade: Dict,
                     idx_by_ts: Dict[datetime, int]) -> Tuple[Optional[float], Optional[float]]:
    """MFE/MAE реальной сделки V3 по уникальным тикам между входом и выходом."""
    try:
        e_i = idx_by_ts.get(datetime.fromisoformat(trade["entry_time"]))
        x_i = idx_by_ts.get(datetime.fromisoformat(trade["exit_time"])) if trade.get("exit_time") else None
    except (ValueError, TypeError, KeyError):
        return None, None
    if e_i is None:
        return None, None
    end_i = len(stream) - 1 if x_i is None else x_i
    mfe = None
    mae = None
    fill = trade["entry_price"]
    for j in range(e_i + 1, end_i + 1):
        p = stream[j][1]
        mfe = p if mfe is None else max(mfe, p)
        mae = p if mae is None else min(mae, p)
    if mfe is None:
        return None, None
    return round((mfe - fill) / fill * 100.0, 4), round((mae - fill) / fill * 100.0, 4)


# ---------------------------------------------------------------------------
# Проверка эквивалентности FunnelReplay и MatrixReplay (Этап 9 ТЗ)
# ---------------------------------------------------------------------------

def replay_equivalence(res_m: DayResult, res_f: DayResult, aud_f: Dict) -> List[str]:
    """Построчная сверка trades/rejects/signals двух прогонов одного дня."""
    problems: List[str] = []
    if res_m.signals != res_f.signals:
        problems.append("signals: %d != %d" % (res_m.signals, res_f.signals))
    if len(res_m.trades) != len(res_f.trades):
        problems.append("trades: %d != %d" % (len(res_m.trades), len(res_f.trades)))
    else:
        for k, (tm, tf) in enumerate(zip(res_m.trades, res_f.trades)):
            for field in ("signal_time", "entry_time", "entry_price", "initial_stop",
                          "exit_time", "exit_price", "exit_reason", "net_pnl_per_share"):
                vm, vf = tm.get(field), tf.get(field)
                if isinstance(vm, float) and isinstance(vf, float):
                    if abs(vm - vf) > 1e-9:
                        problems.append("trade[%d].%s: %r != %r" % (k, field, vm, vf))
                elif vm != vf:
                    problems.append("trade[%d].%s: %r != %r" % (k, field, vm, vf))
    if len(res_m.rejects) != len(res_f.rejects):
        problems.append("rejects: %d != %d" % (len(res_m.rejects), len(res_f.rejects)))
    else:
        for k, (rm, rf) in enumerate(zip(res_m.rejects, res_f.rejects)):
            for field in ("signal_time", "reject_time", "reasons", "price_at_eval",
                          "entry_price_would_be", "initial_stop_would_be"):
                vm, vf = rm.get(field), rf.get(field)
                if isinstance(vm, float) and isinstance(vf, float):
                    if abs(vm - vf) > 1e-9:
                        problems.append("reject[%d].%s: %r != %r" % (k, field, vm, vf))
                elif vm != vf:
                    problems.append("reject[%d].%s: %r != %r" % (k, field, vm, vf))
    if res_m.open_at_end != res_f.open_at_end:
        problems.append("open_at_end: %d != %d" % (res_m.open_at_end, res_f.open_at_end))
    if not aud_f["funnel"].get("conservation_ok"):
        problems.append("funnel conservation gap=%d" % aud_f["funnel"].get("conservation_gap", 0))
    return problems


# ---------------------------------------------------------------------------
# Признаки всех переключений BST вверх (Этап 5 ТЗ)
# ---------------------------------------------------------------------------

FEATURE_SUCCESS_TH = 0.005  # ±0.50%: уровень активации BE/TS стратегии V3 —
# исследовательская метка «успешного пробоя»; при решениях НЕ используется.

BST_FEATURE_FIELDS = [
    "date", "period", "idx", "ts_utc", "time_msk", "price",
    "warmed", "before_session_end",
    "bst_dir", "bst_line", "dist_to_bst_pct",
    "mst_dir", "mst_line", "bst_slope_per_min", "mst_slope_per_min",
    "macd_hist", "macd_above_signal",
    "cur_body_pct", "cur_upper_wick_pct", "cur_lower_wick_pct",
    "prev_body_pct", "prev_upper_wick_pct", "prev_lower_wick_pct",
    "cur_rel_volume", "prev_volume",
    "atr14", "atr14_pct", "adx14", "adx_prev1", "rsi14", "vwap", "ema200",
    "bst_up_cnt_10m", "bst_up_cnt_20m", "bst_up_cnt_30m",
    "dist_60m_high_pct", "pos_in_60m_range", "dist_day_high_pct",
    # --- исследовательские метки будущего движения (НЕ используются при решении) ---
    "mfe10_pct", "mae10_pct", "mfe15_pct", "mae15_pct",
    "mfe30_pct", "mae30_pct", "mfe60_pct", "mae60_pct",
    "mfe_eod_pct", "mae_eod_pct",
    "success15", "success30", "success_eod",
    "time_to_touch30_min", "time_to_touch_eod_min",
]


def extract_bst_features(date: str, period: str, stream: Sequence[Tuple],
                         ext: Sequence[Tuple], series, vwap_day: Optional[VwapDay],
                         candles: Sequence[Dict], tick_rows: Sequence[Tuple]) -> Tuple[List[Dict], Dict]:
    """Признаки всех переключений BST вверх за день.

    Признаки — ТОЛЬКО данные, доступные на момент тика-события. Будущие
    движения (mfe/mae/success) — отдельные исследовательские метки.
    Возвращает (строки признаков, дневная сводка для агрегатов).
    """
    n = len(stream)
    times = [r[13] for r in stream]
    prices = [r[1] for r in stream]
    # Накопленный объём по тикам на каждый индекс потока (без будущего).
    tick_naive = [_msk_naive(r[0]) for r in tick_rows]
    cumv = [0.0] * n
    p_t = 0
    p_c = 0.0
    for i in range(n):
        T = times[i]
        while p_t < len(tick_naive) and tick_naive[p_t] <= T:
            p_c += float(tick_rows[p_t][2])
            p_t += 1
        cumv[i] = p_c
    # Суффиксные max/min для меток до конца дня.
    suf_max = [None] * (n + 1)
    suf_min = [None] * (n + 1)
    s_max = None
    s_min = None
    for i in range(n - 1, -1, -1):
        p = prices[i]
        s_max = p if s_max is None else max(s_max, p)
        s_min = p if s_min is None else min(s_min, p)
        suf_max[i] = s_max
        suf_min[i] = s_min
    # ATR14 по ЗАКРЫТЫМ свечам (SMA от TR); lookup по моменту.
    candle_ends: List[datetime] = []
    candle_atr: List[Optional[float]] = []
    candle_vol: List[float] = []
    prev_close = None
    trs: List[float] = []
    for c in candles:
        if c["high"] is None or c["low"] is None:
            continue
        tr = c["high"] - c["low"]
        if prev_close is not None:
            tr = max(tr, abs(c["high"] - prev_close), abs(c["low"] - prev_close))
        if c["close"] is not None:
            prev_close = c["close"]
        trs.append(tr)
        candle_ends.append(c["end"])
        candle_atr.append(sum(trs[-14:]) / len(trs[-14:]) if len(trs) >= 14 else None)
        candle_vol.append(float(c.get("volume") or 0.0))
    # Состояние формирующейся минуты по потоку.
    minute_stats: Dict[datetime, Dict] = {}
    day_high = None
    bst_event_times: List[datetime] = []
    rows_out: List[Dict] = []
    day_summary = {"date": date, "period": period, "bst_up_total": 0,
                   "bst_up_window": 0, "success15": 0, "success30": 0,
                   "success_eod": 0}
    for i in range(n):
        rec = stream[i]
        (ts, price, mst_up, mst_down, macd_up, macd_down,
         bst_up, bst_dir, bst_line, bar_open, bar_low,
         warmed, bse, local_naive) = rec
        minute = local_naive.replace(second=0, microsecond=0)
        st = minute_stats.get(minute)
        if st is None:
            st = {"first_idx": i, "last_idx_prev": None, "open": price,
                  "high": price, "low": price, "last_idx": i}
            minute_stats[minute] = st
        else:
            st["high"] = max(st["high"], price)
            st["low"] = min(st["low"], price)
            st["last_idx"] = i
        day_high = price if day_high is None else max(day_high, price)
        if not bst_up:
            continue
        day_summary["bst_up_total"] += 1
        mst_dir, mst_line, macd_line, macd_sig, macd_hist = ext[i]
        # Наклоны BST/MST: сравнение с последним тиком предыдущей минуты.
        prev_min = minute - timedelta(minutes=1)
        st_prev = minute_stats.get(prev_min)
        bst_slope = mst_slope = None
        if st_prev is not None:
            j_prev = st_prev["last_idx"]
            if bst_line is not None and stream[j_prev][8] is not None:
                bst_slope = bst_line - stream[j_prev][8]
            if mst_line is not None and ext[j_prev][1] is not None:
                mst_slope = mst_line - ext[j_prev][1]
        # Тело/тени формирующейся минуты (без будущего этой минуты).
        open_p = st["open"]
        cur_body = (price - open_p) / price * 100.0
        cur_uw = (st["high"] - max(open_p, price)) / price * 100.0
        cur_lw = (min(open_p, price) - st["low"]) / price * 100.0
        # Предыдущая ЗАКРЫТАЯ свеча из build_candles (end == minute).
        k = bisect.bisect_left(candle_ends, minute) - 1
        prev_body = prev_uw = prev_lw = None
        c = _candle_by_end(candles, minute)
        if c is not None and c["open"] is not None and c["close"] is not None:
            pc = c["close"]
            prev_body = (pc - c["open"]) / pc * 100.0
            prev_uw = (c["high"] - max(c["open"], pc)) / pc * 100.0
            prev_lw = (min(c["open"], pc) - c["low"]) / pc * 100.0
        # Относительный объём: минута на тик / средний объём 30 закрытых свечей.
        cur_vol = cumv[i] - (cumv[st["first_idx"] - 1] if st["first_idx"] > 0 else 0.0)
        avg30 = sum(candle_vol[max(0, k - 29):k + 1]) / 30.0 if k >= 0 and candle_vol else None
        cur_rel_volume = (cur_vol / avg30) if (avg30 and avg30 > 0) else None
        atr14 = candle_atr[k] if k >= 0 else None
        # ADX/RSI/EMA/VWAP на момент решения (последняя ЗАКРЫТАЯ свеча).
        snap = series.snapshot_at(local_naive) if series is not None else None
        adx14 = adx_prev1 = rsi14 = ema200 = None
        if snap is not None:
            adx14, adx_prev1, rsi14 = snap["adx"], snap["adx_prev1"], snap["rsi"]
            ema200 = snap["ema_slow"]
        vwap_v = vwap_day.at(ts) if vwap_day is not None else None
        # Счётчики BST вверх за окна.
        bst_event_times.append(local_naive)
        t = local_naive
        def cnt(window_min: float) -> int:
            hi = bisect.bisect_right(bst_event_times, t)
            lo = bisect.bisect_right(bst_event_times, t - timedelta(minutes=window_min))
            return hi - lo - 1  # без текущего события
        # Окно 60 минут: максимум/минимум цены (индексный сдвиг по времени).
        j0 = bisect.bisect_right(times, t - timedelta(minutes=60))
        win = prices[j0:i + 1]
        hi60 = max(win) if win else None
        lo60 = min(win) if win else None
        dist_60m_high = (price / hi60 - 1.0) * 100.0 if hi60 else None
        pos_in_range = ((price - lo60) / (hi60 - lo60)) if (hi60 and lo60 and hi60 > lo60) else None
        dist_day_high = (price / day_high - 1.0) * 100.0 if day_high else None
        # --- Метки будущего движения (исследовательские) ---
        def window_label(h_min: float) -> Tuple[Optional[float], Optional[float]]:
            j = bisect.bisect_right(times, t + timedelta(minutes=h_min))
            if j <= i + 1:
                return None, None
            seg = prices[i + 1:j]
            mx, mn = max(seg), min(seg)
            return (mx - price) / price * 100.0, (mn - price) / price * 100.0
        mfe10, mae10 = window_label(10)
        mfe15, mae15 = window_label(15)
        mfe30, mae30 = window_label(30)
        mfe60, mae60 = window_label(60)
        mfe_eod = (suf_max[i + 1] - price) / price * 100.0 if i + 1 < n else None
        mae_eod = (suf_min[i + 1] - price) / price * 100.0 if i + 1 < n else None

        def first_touch(i_from: int, i_to: int) -> Tuple[Optional[int], Optional[float]]:
            """Индекс первого тика, коснувшегося ±0.5%, и время до него (мин)."""
            up = price * (1.0 + FEATURE_SUCCESS_TH)
            dn = price * (1.0 - FEATURE_SUCCESS_TH)
            for j in range(i_from, i_to):
                p = prices[j]
                if p >= up:
                    return j, 1.0
                if p <= dn:
                    return j, 0.0
            return None, None

        def success_label(h_min: Optional[float], i_to: int,
                          suffix_max: Optional[float], suffix_min: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
            if i_to <= i + 1:
                return None, None
            up = price * (1.0 + FEATURE_SUCCESS_TH)
            dn = price * (1.0 - FEATURE_SUCCESS_TH)
            if suffix_max is not None and suffix_max < up and suffix_min is not None and suffix_min > dn:
                return None, None  # касание невозможно — сканирование не нужно
            j, outcome = first_touch(i + 1, i_to)
            if j is None:
                return None, None
            ttm = (times[j] - t).total_seconds() / 60.0
            return outcome, ttm

        j15 = bisect.bisect_right(times, t + timedelta(minutes=15))
        s15, tt15 = success_label(15, j15, None, None)
        j30 = bisect.bisect_right(times, t + timedelta(minutes=30))
        s30, tt30 = success_label(30, j30, None, None)
        s_eod, tt_eod = success_label(None, n, suf_max[i + 1] if i + 1 < n else None,
                                      suf_min[i + 1] if i + 1 < n else None)
        in_window = bool(warmed and bse)
        if in_window:
            day_summary["bst_up_window"] += 1
        if s15 == 1.0:
            day_summary["success15"] += 1
        if s30 == 1.0:
            day_summary["success30"] += 1
        if s_eod == 1.0:
            day_summary["success_eod"] += 1
        row = {
            "date": date, "period": period, "idx": i,
            "ts_utc": ts.isoformat(), "time_msk": local_naive.isoformat(),
            "price": round(price, 6),
            "warmed": int(warmed), "before_session_end": int(bse),
            "bst_dir": bst_dir,
            "bst_line": None if bst_line is None else round(bst_line, 6),
            "dist_to_bst_pct": None if (bst_line is None or bst_line == 0) else round((price / bst_line - 1.0) * 100.0, 4),
            "mst_dir": mst_dir,
            "mst_line": None if mst_line is None else round(mst_line, 6),
            "bst_slope_per_min": None if bst_slope is None else round(bst_slope, 6),
            "mst_slope_per_min": None if mst_slope is None else round(mst_slope, 6),
            "macd_hist": None if macd_hist is None else round(macd_hist, 6),
            "macd_above_signal": None if (macd_line is None or macd_sig is None) else int(macd_line > macd_sig),
            "cur_body_pct": round(cur_body, 4),
            "cur_upper_wick_pct": round(cur_uw, 4),
            "cur_lower_wick_pct": round(cur_lw, 4),
            "prev_body_pct": None if prev_body is None else round(prev_body, 4),
            "prev_upper_wick_pct": None if prev_uw is None else round(prev_uw, 4),
            "prev_lower_wick_pct": None if prev_lw is None else round(prev_lw, 4),
            "cur_rel_volume": None if cur_rel_volume is None else round(cur_rel_volume, 4),
            "prev_volume": None if (k < 0 or not candle_vol) else candle_vol[k],
            "atr14": None if atr14 is None else round(atr14, 6),
            "atr14_pct": None if (atr14 is None or price == 0) else round(atr14 / price * 100.0, 4),
            "adx14": None if adx14 is None else round(adx14, 4),
            "adx_prev1": None if adx_prev1 is None else round(adx_prev1, 4),
            "rsi14": None if rsi14 is None else round(rsi14, 4),
            "vwap": None if vwap_v is None else round(vwap_v, 6),
            "ema200": None if ema200 is None else round(ema200, 6),
            "bst_up_cnt_10m": cnt(10),
            "bst_up_cnt_20m": cnt(20),
            "bst_up_cnt_30m": cnt(30),
            "dist_60m_high_pct": None if dist_60m_high is None else round(dist_60m_high, 4),
            "pos_in_60m_range": None if pos_in_range is None else round(pos_in_range, 4),
            "dist_day_high_pct": None if dist_day_high is None else round(dist_day_high, 4),
            "mfe10_pct": None if mfe10 is None else round(mfe10, 4),
            "mae10_pct": None if mae10 is None else round(mae10, 4),
            "mfe15_pct": None if mfe15 is None else round(mfe15, 4),
            "mae15_pct": None if mae15 is None else round(mae15, 4),
            "mfe30_pct": None if mfe30 is None else round(mfe30, 4),
            "mae30_pct": None if mae30 is None else round(mae30, 4),
            "mfe60_pct": None if mfe60 is None else round(mfe60, 4),
            "mae60_pct": None if mae60 is None else round(mae60, 4),
            "mfe_eod_pct": None if mfe_eod is None else round(mfe_eod, 4),
            "mae_eod_pct": None if mae_eod is None else round(mae_eod, 4),
            "success15": None if s15 is None else int(s15),
            "success30": None if s30 is None else int(s30),
            "success_eod": None if s_eod is None else int(s_eod),
            "time_to_touch30_min": None if tt30 is None else round(tt30, 2),
            "time_to_touch_eod_min": None if tt_eod is None else round(tt_eod, 2),
        }
        rows_out.append(row)
    return rows_out, day_summary


def _candle_by_end(candles: Sequence[Dict], minute: datetime) -> Optional[Dict]:
    """Свеча, закрывающаяся ровно в minute (end == minute)."""
    lo, hi = 0, len(candles) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        e = candles[mid]["end"]
        if e == minute:
            return candles[mid]
        if e < minute:
            lo = mid + 1
        else:
            hi = mid - 1
    return None


# ---------------------------------------------------------------------------
# Реестры периодов (Этап 7 ТЗ): границы проверяются по исходным отчётам
# ---------------------------------------------------------------------------

def load_registries(rep: Report) -> Tuple[List[str], List[str], Dict]:
    """(old_dates, all_dates, info). Старый период — reports/vkco_tester_v3/
    config_used.json (resolved_dates); полный — reports/vkco_extended_test/
    data_coverage.csv (used_in_main_test=yes), резерв — validated_full_dates."""
    old_dates: List[str] = []
    cfg_path = ROOT / "reports" / "vkco_tester_v3" / "config_used.json"
    if cfg_path.is_file():
        try:
            dates = json.loads(cfg_path.read_text(encoding="utf-8")).get("resolved_dates") or []
            old_dates = sorted(d for d in dates if isinstance(d, str) and len(d) == 10)
        except Exception as exc:
            rep.error("реестр старого периода не прочитан (%s): %s" % (cfg_path.name, exc))
    if not old_dates:
        old_dates = list(OLD_PERIOD_FALLBACK)
        rep.error("старый период: использован встроенный резерв (%d дней)" % len(old_dates))

    all_dates: List[str] = []
    if REF_COVERAGE.is_file():
        with REF_COVERAGE.open("r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if (row.get("used_in_main_test") or "").strip().lower() == "yes":
                    all_dates.append((row.get("date") or "").strip())
        all_dates = sorted(set(all_dates))
    if not all_dates:
        all_dates = validated_full_dates(ROOT / "data")
        rep.error("data_coverage.csv не найден: полный период по validated_full_dates (%d дней)"
                  % len(all_dates))
    old_set = set(old_dates)
    new_dates = [d for d in all_dates if d not in old_set]
    info = {
        "old_count": len(old_dates), "old_first": old_dates[0], "old_last": old_dates[-1],
        "full_count": len(all_dates), "full_first": all_dates[0], "full_last": all_dates[-1],
        "new_count": len(new_dates), "new_first": new_dates[0], "new_last": new_dates[-1],
        "expected": {"old": 30, "new": 99, "full": 129},
    }
    if len(old_dates) != 30:
        rep.error("старый период: %d дней вместо 30 (границы %s..%s)"
                  % (len(old_dates), old_dates[0], old_dates[-1]))
    if len(new_dates) != 99:
        rep.error("новый период: %d дней вместо 99 (границы %s..%s)"
                  % (len(new_dates), new_dates[0], new_dates[-1]))
    if len(all_dates) != 129:
        rep.error("полный период: %d дней вместо 129" % len(all_dates))
    return old_dates, all_dates, info


def period_of(date: str, old_set: set) -> str:
    return "старый" if date in old_set else "новый"


# ---------------------------------------------------------------------------
# Подготовка дня (реплика prepare_day из V3: одно чтение файла тиков)
# ---------------------------------------------------------------------------

def prepare_day_rows(data_dir: Path, date: str) -> Tuple[List[Tick], List[Tuple], Path]:
    path = find_tick_file(data_dir, date)
    if path is None:
        return [], [], None
    rows_full = []
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        n = 1
        for row in csv.DictReader(f):
            if row.get("TRADE_SOURCE") != "EXCHANGE":
                continue
            ts = datetime.fromisoformat(row["TRADE_TS"].replace("Z", "+00:00"))
            rows_full.append((ts, float(row["PRICE"]), int(row["QUANTITY"]),
                              row.get("DIRECTION"), row.get("TRADE_SOURCE"), n))
            n += 1
    rows_full.sort(key=lambda x: x[0])
    ticks = [Tick(ts, price, qty, dirn, src, num)
             for ts, price, qty, dirn, src, num in rows_full]
    rows = [(ts, price, qty) for ts, price, qty, _d, _s, _n in rows_full]
    return ticks, rows, path


# ---------------------------------------------------------------------------
# ADX-аудит одного дня (Этапы 2 и 6 ТЗ)
# ---------------------------------------------------------------------------

ADX_BUCKETS = [(0.0, 15.0, "<15"), (15.0, 20.0, "15-20"), (20.0, 22.0, "20-22"),
               (22.0, 25.0, "22-25")]


def adx_bucket(v: Optional[float]) -> str:
    if v is None:
        return ""
    for lo, hi, name in ADX_BUCKETS:
        if lo <= v < hi:
            return name
    return ">=25" if v >= 25.0 else ""


def analyze_day_adx(date: str, period: str, entry: str,
                    res_none: DayResult, aud_none: Dict,
                    res_adx: DayResult, aud_adx: Dict,
                    stream: Sequence[Tuple], ext: Sequence[Tuple],
                    series, ctx: EngineContext, cfg: Dict, rep: Report
                    ) -> Tuple[List[Dict], List[Dict], Dict]:
    """Сопоставление ADX-блокировок с сигналами базового прогона.

    Возвращает (строки adx_impact, строки hypothetical_trades, дневной итог).
    Сопоставление — по ИДЕНТИФИКАТОРУ исходного сигнала (date, signal_time),
    не только по времени входа.
    """
    adx_a_min = float(cfg["filters"]["adx"]["adx_a_min"])
    trades_none = res_none.trades
    trade_by_signal = {t["signal_time"]: t for t in trades_none if t.get("signal_time")}
    aud_adx_funnel = aud_adx["funnel"]
    idx_by_ts = {rec[0]: i for i, rec in enumerate(stream)}
    blocked = [c for c in aud_adx["candidates"]
               if c["cand_type"] == "fresh"
               and c["final_reason"] in ADJUSTABLE_REASONS]
    # formed-времена fresh-кандидатов ADX-конфига для расчёта запаздывания
    formed_times = sorted(c["armed_at"] for c in aud_adx["candidates"] if c["cand_type"] == "fresh")
    impact_rows: List[Dict] = []
    hypo_rows: List[Dict] = []
    day_agg = {"blocked": 0, "matched": 0, "virtual": 0, "unsimulable": 0,
               "wins_blocked": 0, "losses_blocked": 0,
               "profit_lost": 0.0, "loss_prevented": 0.0, "direct_removed": 0.0}
    for cand in blocked:
        diag = cand.get("diag") or {}
        sig_time = cand["signal_time"]
        block_ts = datetime.fromisoformat(cand["final_time"]) if cand.get("final_time") else None
        block_local = _msk_naive(block_ts) if block_ts else None
        # --- запаздывание разрешения входа ---
        lag_adx = None
        if block_local is not None and series is not None:
            for snap in series.snaps:
                if snap["end"] > block_local and snap["adx"] is not None and snap["adx"] > adx_a_min:
                    lag_adx = round((snap["end"] - block_local).total_seconds() / 60.0, 1)
                    break
        lag_next_cand = None
        if cand.get("final_time"):
            later = [t for t in formed_times if t > cand["final_time"]]
            if later:
                lag_next_cand = round((datetime.fromisoformat(later[0]) - block_ts).total_seconds() / 60.0, 1)
        base = trade_by_signal.get(sig_time)
        source = ""
        outcome: Dict = {}
        classification = ""
        if base is not None:
            source = "BASELINE_TRADE"
            classification = "Совпадение по идентификатору сигнала: сделка без ADX уже есть в базовом прогоне"
            mfe, mae = trade_excursions(stream, base, idx_by_ts)
            outcome = {
                "entry_time": base["entry_time"], "entry_price": base["entry_price"],
                "initial_stop": base["initial_stop"],
                "exit_time": base.get("exit_time"), "exit_price": base.get("exit_price"),
                "exit_reason": base.get("exit_reason"),
                "gross_pnl_per_share": base.get("gross_pnl_per_share"),
                "net_pnl_per_share": base.get("net_pnl_per_share"),
                "mfe_pct": mfe, "mae_pct": mae,
                "duration_min": None,
            }
            try:
                if base.get("exit_time"):
                    outcome["duration_min"] = round(
                        (_msk_naive(datetime.fromisoformat(base["exit_time"])) -
                         _msk_naive(datetime.fromisoformat(base["entry_time"]))).total_seconds() / 60.0, 2)
            except (ValueError, TypeError):
                pass
        else:
            # Классификация: почему в базовом прогоне этого входа нет.
            classification = classify_missing_baseline(cand, res_none, aud_none, stream)
            fill = diag.get("entry_price_would_be")
            stop = diag.get("initial_stop_would_be")
            if fill is None or stop is None or stop >= fill:
                source = "NOT_SIMULABLE"
                outcome = {"net_pnl_per_share": None}
            else:
                source = "VIRTUAL"
                e_i = idx_by_ts.get(block_ts) if block_ts is not None else None
                if e_i is None:
                    source = "NOT_SIMULABLE"
                    outcome = {"net_pnl_per_share": None}
                else:
                    outcome = simulate_virtual_trade(stream, e_i, fill, stop, ctx)
        net = outcome.get("net_pnl_per_share")
        day_agg["blocked"] += 1
        day_agg["matched"] += 1 if source == "BASELINE_TRADE" else 0
        day_agg["virtual"] += 1 if source == "VIRTUAL" else 0
        day_agg["unsimulable"] += 1 if source == "NOT_SIMULABLE" else 0
        if net is not None:
            if net > 0:
                day_agg["wins_blocked"] += 1
                day_agg["profit_lost"] += net
            elif net < 0:
                day_agg["losses_blocked"] += 1
                day_agg["loss_prevented"] += -net
            day_agg["direct_removed"] += net
        adx14 = diag.get("adx14")
        row = {
            "row_type": "EVENT", "date": date, "period": period,
            "entry_mode": entry, "adx_mode": "ADX_A",
            "cand_id": cand["cand_id"], "signal_time": sig_time,
            "block_time": cand.get("final_time"),
            "block_local_time": block_local.isoformat() if block_local else "",
            "price_at_eval": diag.get("price_at_eval"),
            "entry_price_would_be": diag.get("entry_price_would_be"),
            "initial_stop_would_be": diag.get("initial_stop_would_be"),
            "bst_line": diag.get("bst_line"),
            "adx14": adx14, "adx_prev1": diag.get("adx_prev1"),
            "adx_prev2": diag.get("adx_prev2"),
            "adx_bucket": adx_bucket(adx14),
            "plus_di": diag.get("plus_di"), "minus_di": diag.get("minus_di"),
            "rsi14": diag.get("rsi14"), "vwap": diag.get("vwap"),
            "block_reason": cand["final_reason"],
            "result_source": source,
            "classification": classification,
            "outcome_entry_time": outcome.get("entry_time", ""),
            "outcome_exit_time": outcome.get("exit_time", ""),
            "outcome_exit_price": outcome.get("exit_price", ""),
            "outcome_exit_reason": outcome.get("exit_reason", ""),
            "outcome_gross_pnl": outcome.get("gross_pnl_per_share", ""),
            "outcome_net_pnl": net if net is not None else "",
            "outcome_mfe_pct": outcome.get("mfe_pct", "") if outcome.get("mfe_pct") is not None else "",
            "outcome_mae_pct": outcome.get("mae_pct", "") if outcome.get("mae_pct") is not None else "",
            "outcome_duration_min": outcome.get("duration_min", "") if outcome.get("duration_min") is not None else "",
            "lag_to_adx_cross_min": lag_adx if lag_adx is not None else "",
            "lag_to_next_candidate_min": lag_next_cand if lag_next_cand is not None else "",
        }
        impact_rows.append(row)
        if source in ("VIRTUAL", "BASELINE_TRADE"):
            hypo = {
                "hypo_id": "%s|%s|%s" % (date, entry, sig_time),
                "date": date, "period": period, "entry_mode": entry,
                "signal_time": sig_time, "entry_time_block": cand.get("final_time"),
                "block_reason": cand["final_reason"],
                "result_source": source,
                "entry_time": outcome.get("entry_time", ""),
                "entry_price": outcome.get("entry_price", ""),
                "initial_stop_bst": outcome.get("initial_stop", ""),
                "exit_time": outcome.get("exit_time", ""),
                "exit_price": outcome.get("exit_price", ""),
                "exit_reason": outcome.get("exit_reason", ""),
                "gross_pnl_per_share": outcome.get("gross_pnl_per_share", ""),
                "net_pnl_per_share": net if net is not None else "",
                "mfe_pct": outcome.get("mfe_pct", "") if outcome.get("mfe_pct") is not None else "",
                "mae_pct": outcome.get("mae_pct", "") if outcome.get("mae_pct") is not None else "",
                "duration_min": outcome.get("duration_min", "") if outcome.get("duration_min") is not None else "",
                "adx14": adx14 if adx14 is not None else "",
                "stop_rule": "BST_LINE_AT_VIRTUAL_ENTRY (не MST)",
                "note": "Независимая гипотетическая сделка; с реальным бэктестом не суммируется",
            }
            hypo_rows.append(hypo)
    return impact_rows, hypo_rows, day_agg


def classify_missing_baseline(cand: Dict, res_none: DayResult, aud_none: Dict,
                              stream: Sequence[Tuple]) -> str:
    """Почему у базового прогона нет сделки с этим идентификатором сигнала."""
    sig = cand["signal_time"]
    final_time = cand.get("final_time") or ""
    for t in res_none.trades:
        if t.get("entry_time") and t.get("exit_time"):
            if t["entry_time"] <= final_time <= t["exit_time"]:
                return "BASELINE_POSITION_OPEN (в базовом прогоне в этот момент была открытая позиция)"
    for c in aud_none["candidates"]:
        if c["cand_type"] == "fresh" and c["signal_time"] == sig:
            if c["final_reason"] and c["final_reason"] != "ENTERED":
                return "BASELINE_CANDIDATE_CANCELLED_EARLIER (%s)" % c["final_reason"]
            if c["final_reason"] == "ENTERED":
                return "BASELINE_TRADE_MISMATCH (сделка была, но signal_time не совпал — проверить)"
    return "SIGNAL_NOT_FORMED_IN_BASELINE (в базовом прогоне сигнал не сформировался: позиции/разрешения разошлись)"


def aggregate_adx(impact_rows: List[Dict], net_none: Optional[float], net_adx: Optional[float]
                  ) -> Dict:
    """Агрегаты финансового эффекта фильтра по набору событий."""
    agg = {"blocked": 0, "wins_blocked": 0, "losses_blocked": 0,
           "profit_lost": 0.0, "loss_prevented": 0.0, "direct_removed": 0.0,
           "by_bucket": {}}
    for r in impact_rows:
        if r["row_type"] != "EVENT":
            continue
        net = r.get("outcome_net_pnl")
        if net == "" or net is None:
            continue
        agg["blocked"] += 1
        net = float(net)
        if net > 0:
            agg["wins_blocked"] += 1
            agg["profit_lost"] += net
        elif net < 0:
            agg["losses_blocked"] += 1
            agg["loss_prevented"] += -net
        agg["direct_removed"] += net
        b = r.get("adx_bucket") or "?"
        bb = agg["by_bucket"].setdefault(b, {"n": 0, "wins": 0, "net": 0.0,
                                             "mfe": [], "mae": []})
        bb["n"] += 1
        if net > 0:
            bb["wins"] += 1
        bb["net"] += net
        mfe = r.get("outcome_mfe_pct")
        mae = r.get("outcome_mae_pct")
        if mfe not in ("", None):
            bb["mfe"].append(float(mfe))
        if mae not in ("", None):
            bb["mae"].append(float(mae))
    agg["profit_lost"] = round(agg["profit_lost"], 6)
    agg["loss_prevented"] = round(agg["loss_prevented"], 6)
    agg["direct_removed"] = round(agg["direct_removed"], 6)
    if net_none is not None and net_adx is not None:
        agg["config_diff"] = round(net_adx - net_none, 6)
        agg["sequence_effect"] = round(net_adx - net_none + agg["direct_removed"], 6)
    else:
        agg["config_diff"] = None
        agg["sequence_effect"] = None
    return agg


# ---------------------------------------------------------------------------
# Оркестрация одного дня
# ---------------------------------------------------------------------------

RAW_STAGE_FUNNEL_KEYS = ["order_blocked", "second_signal", "formed_fresh",
                         "cand_bst_down", "cand_reset", "cand_timeout",
                         "cand_distance", "cand_session_end", "cand_filters",
                         "cand_invalid_stop", "unknown_signal_open",
                         "open_position_blocks", "outside_window_bst_up",
                         "entries", "pending_at_end", "reset_mst", "reset_macd",
                         "reset_both", "filter_adx", "filter_ema", "filter_rsi",
                         "filter_vwap", "entry_open_at_data_end", "entry_unfilled"]


def process_day(date: str, period: str, cfg: Dict, ctx: EngineContext,
                coordinator: CandleHistory, old_registry: Sequence[str],
                data_dir: Path, rep: Report) -> Dict:
    """Полный конвейер одного дня: поток → серия → 4 конфигурации → воронка →
    ADX-аудит → признаки BST. Возвращает дневные артефакты."""
    ticks, rows, path = prepare_day_rows(data_dir, date)
    if not ticks:
        rep.error("[%s] нет биржевых сделок — день пропущен" % date)
        return None
    coordinator._candles_by_date[date] = build_candles(rows, TRADING_TF_MIN)
    vwap = VwapDay(rows)
    rec = AuditRecorder(warmup_bars=int(cfg["warmup_bars"]),
                        commission_rate=float(cfg["commission_sell"]),
                        slippage_rate=float(cfg["slippage_sell"]),
                        session_end=cfg["_session_end_time"])
    rec.run(ticks)
    stream = rec.stream
    ext = rec.ext
    ev_idx = event_indices(stream)
    del ticks
    # Прогрев индикаторов фильтров — РОВНО как в V3 run_all:
    # все валидированные дни старого реестра до тестовой даты.
    warmups = [d for d in old_registry if d < date]
    series = build_series(coordinator, cfg, date, warmups)

    # Сырые переключения индикаторов (не зависят от конфигурации).
    raw = {
        "bst_up_raw": sum(1 for r in stream if r[6]),
        "mst_up_raw": sum(1 for r in stream if r[2]),
        "macd_up_raw": sum(1 for r in stream if r[4]),
        "stream_ticks": len(stream),
        "ambiguous_batches": rec.ambiguous_batches,
        "bars_committed": rec.bar_count,
    }

    day = {
        "date": date, "period": period, "raw": raw,
        "configs": {}, "funnel_rows": [], "candidate_rows": [],
        "adx_impact_rows": [], "hypo_rows": [], "feature_rows": [],
        "feature_summary": None, "invariants": [], "equiv_problems": 0,
    }
    results = {}
    audits = {}
    for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
        res_m = MatrixReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN", date,
                             series, vwap).run(stream, ev_idx)
        replay_f = FunnelReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN", date,
                                series, vwap)
        res_f = replay_f.run(stream, ev_idx)
        problems = replay_equivalence(res_m, res_f, replay_f.audit)
        day["equiv_problems"] = len(problems)
        for p in problems:
            rep.error("[%s][%s] эквивалентность FunnelReplay/MatrixReplay: %s" % (date, short, p))
        for inv in replay_f.audit["invariants"]:
            rep.error("[%s][%s] инвариант %s: %s" % (date, short, inv["code"], inv["detail"]))
        day["invariants"].extend(replay_f.audit["invariants"])
        results[short] = res_m
        audits[short] = replay_f.audit
        fr = dict(replay_f.audit["funnel"])
        row = {"date": date, "period": period, "entry_mode": entry,
               "filter_set": fs, "adx_mode": adx_mode or "", "config": short}
        row.update({k: raw[k] for k in ("bst_up_raw", "mst_up_raw", "macd_up_raw")})
        for k in RAW_STAGE_FUNNEL_KEYS:
            row[k] = fr.get(k, 0)
        row["formed_total"] = fr.get("formed_total", 0)
        row["conservation_ok"] = fr.get("conservation_ok", 0)
        row["conservation_gap"] = fr.get("conservation_gap", 0)
        day["funnel_rows"].append(row)
        # Кандидаты → blocked_candidates
        trades_by_signal = {t["signal_time"]: t for t in res_m.trades if t.get("signal_time")}
        for cand in replay_f.audit["candidates"]:
            diag = cand.get("diag") or {}
            trade = trades_by_signal.get(cand["signal_time"]) if cand["cand_type"] == "fresh" else None
            cr = {
                "cand_id": cand["cand_id"], "date": date, "period": period,
                "entry_mode": entry, "filter_set": fs, "adx_mode": adx_mode or "",
                "cand_type": cand["cand_type"],
                "signal_time": cand["signal_time"], "armed_at": cand["armed_at"],
                "price_at_signal": cand["price_at_signal"],
                "bst_line_at_signal": cand["bst_line_at_signal"],
                "events_chain": " -> ".join(cand["events"]),
                "final_reason": cand["final_reason"],
                "final_time": cand["final_time"],
                "category": cand.get("category", ""),
                "price_at_eval": diag.get("price_at_eval", ""),
                "reject_reasons": diag.get("reasons", ""),
                "entry_price_would_be": diag.get("entry_price_would_be", ""),
                "initial_stop_would_be": diag.get("initial_stop_would_be", ""),
                "bst_line_at_eval": diag.get("bst_line", ""),
                "adx14": diag.get("adx14", ""), "adx_prev1": diag.get("adx_prev1", ""),
                "adx_prev2": diag.get("adx_prev2", ""),
                "rsi14": diag.get("rsi14", ""), "vwap": diag.get("vwap", ""),
                "ema200": diag.get("ema200", ""),
                "plus_di": diag.get("plus_di", ""), "minus_di": diag.get("minus_di", ""),
                "entered_entry_price": (trade.get("entry_price", "") if trade else ""),
                "entered_exit_reason": (trade.get("exit_reason", "") if trade else ""),
                "entered_net_pnl": (trade.get("net_pnl_per_share", "") if trade else ""),
            }
            cr["hypothetical_possible"] = ""
            if cand["final_reason"] in ADJUSTABLE_REASONS:
                fill = diag.get("entry_price_would_be")
                stop = diag.get("initial_stop_would_be")
                cr["hypothetical_possible"] = (
                    "yes" if (fill is not None and stop is not None and stop < fill)
                    else "no (стоп >= входа или неизвестен)")
            day["candidate_rows"].append(cr)
    # ADX-аудит для C и D
    adx_day = {}
    for entry in ("C", "D"):
        short_none = "%s/NONE" % entry
        short_adx = "%s/ADX_A" % entry
        impact_rows, hypo_rows, dagg = analyze_day_adx(
            date, period, entry, results[short_none], audits[short_none],
            results[short_adx], audits[short_adx], stream, ext, series, ctx, cfg, rep)
        day["adx_impact_rows"].extend(impact_rows)
        day["hypo_rows"].extend(hypo_rows)
        adx_day[entry] = dagg
    day["adx_day"] = adx_day
    # Признаки BST (rows — те же (ts, price, qty), накопленный объём без повторного чтения файла)
    feature_rows, fsum = extract_bst_features(date, period, stream, ext, series, vwap,
                                              coordinator._candles_by_date[date], rows)
    day["feature_rows"] = feature_rows
    day["feature_summary"] = fsum
    day["results"] = results
    del rec, stream, ext, ev_idx, series, rows
    coordinator._candles_by_date.pop(date, None)  # свечи дня больше не нужны
    return day


def build_reference_check(rep: Report, totals: Dict[str, Dict]) -> List[str]:
    """Сверка итогов аудита с эталоном расширенного теста (run_full/comparison.csv)."""
    if not REF_COMPARISON.is_file():
        rep.error("эталон %s не найден — сверка пропущена" % REF_COMPARISON.name)
        return ["reference missing"]
    ref_rows = {}
    with REF_COMPARISON.open("r", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r.get("phase") == "MAIN":
                key = (r.get("filter_set", ""), r.get("adx_mode", "") or "", r.get("entry_mode", ""))
                ref_rows[key] = r
    key_map = {"C/NONE": ("NONE", "", "C"), "D/NONE": ("NONE", "", "D"),
               "C/ADX_A": ("ADX", "ADX_A", "C"), "D/ADX_A": ("ADX", "ADX_A", "D")}
    deviations = []
    for short, key in key_map.items():
        mine = totals.get(short)
        ref = ref_rows.get(key)
        if mine is None or ref is None:
            rep.error("сверка с эталоном %s: строка не найдена (mine=%s, ref=%s)"
                      % (short, bool(mine), bool(ref)))
            continue
        pairs = [
            ("signals", mine["signals"], int(ref.get("signals") or 0)),
            ("entries_opened", mine["entries"], int(ref.get("entries_opened") or 0)),
            ("trades_closed", mine["closed"], int(ref.get("trades_closed") or 0)),
            ("rejected_signals", mine["rejected"], int(ref.get("rejected_signals") or 0)),
            ("net_pnl", round(mine["net"], 4), round(float(ref.get("net_pnl") or 0), 4)),
            ("win_rate", round(mine["win_rate"], 4), round(float(ref.get("win_rate") or 0), 4)),
        ]
        for field, mv, rv in pairs:
            if isinstance(mv, float) or isinstance(rv, float):
                ok = abs(float(mv) - float(rv)) <= 5e-4
            else:
                ok = mv == rv
            if not ok:
                msg = "сверка с эталоном %s.%s: эталон %s -> факт %s" % (short, field, rv, mv)
                rep.error(msg)
                deviations.append(msg)
    if not deviations:
        rep.log("  Сверка с эталоном reports/vkco_extended_test/run_full: все 4 конфигурации совпали.")
    return deviations


# ---------------------------------------------------------------------------
# Агрегация и запись отчётов
# ---------------------------------------------------------------------------

def write_csv_bom(path: Path, fields: Sequence[str], rows: Sequence[Dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fields})


def fmt_num(v, nd=4) -> str:
    try:
        if v is None or v == "":
            return ""
        return ("%." + str(nd) + "f") % float(v)
    except (TypeError, ValueError):
        return str(v)


DAILY_FUNNEL_FIELDS = [
    "date", "period", "config", "entry_mode", "filter_set", "adx_mode",
    # ступени 1-3: сырые переключения
    "stage1_bst_up_raw", "stage2_mst_up_raw", "stage3_macd_up_raw",
    # ступень 4: сформированные кандидаты
    "stage4_formed_candidates",
    # ступень 5: порядок сигналов
    "stage5a_order_blocked", "stage5b_second_signal",
    # ступени 6-8: отмены кандидатов
    "stage6_bst_down", "stage7_reset_mst_down", "stage8_reset_macd_down",
    "reset_rows_total", "reset_both",
    # ступень 9: фильтры
    "stage9_filters",
    # ступень 10: открытая позиция
    "stage10_open_position",
    # ступень 11: некорректный стоп
    "stage11_invalid_stop",
    # ступень 12: конец сессии
    "stage12_session_end",
    # ступень 13: входы
    "stage13_entries",
    # прочие исходы (для сохранения суммы)
    "timeout_5min", "distance_from_low", "unknown_signal_open",
    "outside_window_bst_up", "pending_at_end",
    "conservation_ok", "conservation_gap",
    "stream_ticks", "bars_committed", "ambiguous_batches",
]


def daily_funnel_rows(all_funnel: List[Dict]) -> List[Dict]:
    out = []
    for r in all_funnel:
        out.append({
            "date": r["date"], "period": r["period"], "config": r["config"],
            "entry_mode": r["entry_mode"], "filter_set": r["filter_set"],
            "adx_mode": r["adx_mode"],
            "stage1_bst_up_raw": r["bst_up_raw"],
            "stage2_mst_up_raw": r["mst_up_raw"],
            "stage3_macd_up_raw": r["macd_up_raw"],
            "stage4_formed_candidates": r["formed_fresh"] + r["second_signal"],
            "stage5a_order_blocked": r["order_blocked"],
            "stage5b_second_signal": r["second_signal"],
            "stage6_bst_down": r["cand_bst_down"],
            "stage7_reset_mst_down": r["reset_mst"],
            "stage8_reset_macd_down": r["reset_macd"],
            "reset_rows_total": r["cand_reset"],
            "reset_both": r["reset_both"],
            "stage9_filters": r["cand_filters"],
            "stage10_open_position": r["open_position_blocks"],
            "stage11_invalid_stop": r["cand_invalid_stop"],
            "stage12_session_end": r["cand_session_end"],
            "stage13_entries": r["entries"],
            "timeout_5min": r["cand_timeout"],
            "distance_from_low": r["cand_distance"],
            "unknown_signal_open": r["unknown_signal_open"],
            "outside_window_bst_up": r["outside_window_bst_up"],
            "pending_at_end": r["pending_at_end"],
            "conservation_ok": r["conservation_ok"],
            "conservation_gap": r["conservation_gap"],
            "stream_ticks": r["stream_ticks"] if "stream_ticks" in r else "",
            "bars_committed": r["bars_committed"] if "bars_committed" in r else "",
            "ambiguous_batches": r["ambiguous_batches"] if "ambiguous_batches" in r else "",
        })
    return out


def aggregate_funnel(rows: List[Dict]) -> Dict:
    agg = {}
    for r in rows:
        for k in ("bst_up_raw", "mst_up_raw", "macd_up_raw", "formed_fresh",
                  "second_signal", "order_blocked", "open_position_blocks",
                  "outside_window_bst_up", "cand_bst_down", "cand_reset",
                  "reset_mst", "reset_macd", "cand_timeout", "cand_distance",
                  "cand_session_end", "cand_filters", "filter_adx",
                  "cand_invalid_stop", "unknown_signal_open", "entries",
                  "pending_at_end", "entry_open_at_data_end", "entry_unfilled"):
            agg[k] = agg.get(k, 0) + (r.get(k) or 0)
        agg["conservation_ok_days"] = agg.get("conservation_ok_days", 0) + (r.get("conservation_ok") or 0)
        agg["conservation_gap_sum"] = agg.get("conservation_gap_sum", 0) + (r.get("conservation_gap") or 0)
    return agg


BLOCKED_FIELDS = [
    "cand_id", "date", "period", "entry_mode", "filter_set", "adx_mode",
    "cand_type", "signal_time", "armed_at", "price_at_signal",
    "bst_line_at_signal", "events_chain", "final_reason", "final_time",
    "category", "price_at_eval", "reject_reasons", "entry_price_would_be",
    "initial_stop_would_be", "bst_line_at_eval", "adx14", "adx_prev1",
    "adx_prev2", "rsi14", "vwap", "ema200", "plus_di", "minus_di",
    "entered_entry_price", "entered_exit_reason", "entered_net_pnl",
    "hypothetical_possible",
]

HYPPO_FIELDS = [
    "hypo_id", "date", "period", "entry_mode", "signal_time",
    "entry_time_block", "block_reason", "result_source", "entry_time",
    "entry_price", "initial_stop_bst", "exit_time", "exit_price",
    "exit_reason", "gross_pnl_per_share", "net_pnl_per_share",
    "mfe_pct", "mae_pct", "duration_min", "adx14", "stop_rule", "note",
]

ADX_IMPACT_FIELDS = [
    "row_type", "date", "period", "entry_mode", "adx_mode", "cand_id",
    "signal_time", "block_time", "block_local_time", "price_at_eval",
    "entry_price_would_be", "initial_stop_would_be", "bst_line",
    "adx14", "adx_prev1", "adx_prev2", "adx_bucket", "plus_di", "minus_di",
    "rsi14", "vwap", "block_reason", "result_source", "classification",
    "outcome_entry_time", "outcome_exit_time", "outcome_exit_price",
    "outcome_exit_reason", "outcome_gross_pnl", "outcome_net_pnl",
    "outcome_mfe_pct", "outcome_mae_pct", "outcome_duration_min",
    "lag_to_adx_cross_min", "lag_to_next_candidate_min",
]


def comparison_rows(periods_data: Dict, adx_agg_by: Dict, days_in: Dict) -> List[Dict]:
    """Строки comparison.csv: период × конфигурация (воронка + сделки + ADX)."""
    out = []
    for period in ("старый", "новый", "полный"):
        for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
            fun = periods_data[(period, short)]["funnel"]
            met = periods_data[(period, short)]["metrics"]
            days = max(days_in.get((period, short), 0), 1)
            row = {
                "period": period, "period_days": days_in.get((period, short), 0),
                "config": short, "entry_mode": entry, "filter_set": fs,
                "adx_mode": adx_mode or "",
                "bst_up_per_day": round(fun.get("bst_up_raw", 0) / days, 2),
                "mst_up_per_day": round(fun.get("mst_up_raw", 0) / days, 2),
                "macd_up_per_day": round(fun.get("macd_up_raw", 0) / days, 2),
                "order_blocked_per_day": round(fun.get("order_blocked", 0) / days, 2),
                "formed_candidates_per_day": round((fun.get("formed_fresh", 0) + fun.get("second_signal", 0)) / days, 2),
                "second_signal_per_day": round(fun.get("second_signal", 0) / days, 2),
                "cand_bst_down_per_day": round(fun.get("cand_bst_down", 0) / days, 2),
                "cand_reset_per_day": round(fun.get("cand_reset", 0) / days, 2),
                "cand_timeout_per_day": round(fun.get("cand_timeout", 0) / days, 2),
                "cand_filters_per_day": round(fun.get("cand_filters", 0) / days, 2),
                "open_position_blocks_per_day": round(fun.get("open_position_blocks", 0) / days, 2),
                "invalid_stop_per_day": round(fun.get("cand_invalid_stop", 0) / days, 2),
                "session_end_per_day": round(fun.get("cand_session_end", 0) / days, 2),
                "entries_per_day": round(fun.get("entries", 0) / days, 2),
                "pending_per_day": round(fun.get("pending_at_end", 0) / days, 2),
                "conservation_ok_days": fun.get("conservation_ok_days", 0),
                "conservation_days_total": days_in.get((period, short), 0),
                "signals": met["signals"],
                "entries_opened": met["entries_opened"],
                "trades_closed": met["trades_closed"],
                "trades_unclosed": met["trades_unclosed"],
                "wins": met["profitable_trades"], "losses": met["losing_trades"],
                "win_rate_pct": fmt_num(None if met["win_rate"] is None else met["win_rate"] * 100.0, 2),
                "gross_profit_rub": fmt_num(met["gross_pnl_per_share_total"], 5),
                "gross_loss_rub": fmt_num(met["net_pnl_per_share_total"] - met["gross_pnl_per_share_total"], 5),
                "net_profit_rub_per_share": fmt_num(met["net_pnl_per_share_total"], 5),
                "avg_trade_rub": fmt_num(met["net_pnl_per_trade_avg"], 5),
                "profit_factor": fmt_num(met["profit_factor"], 4),
                "max_drawdown_rub": fmt_num(met["max_drawdown_per_share"], 5),
                "avg_win_rub": fmt_num(met["avg_win"], 5),
                "avg_loss_rub": fmt_num(met["avg_loss"], 5),
                "avg_duration_min": fmt_num(met["avg_duration_min"], 1),
                "exits_initial_sl": met["exits_initial_sl"],
                "exits_breakeven": met["exits_breakeven"],
                "exits_trailing": met["exits_trailing"],
                "exits_session_end": met["exits_session_end"],
            }
            aa = adx_agg_by.get((entry, period))
            if aa is not None and adx_mode:
                row.update({
                    "adx_blocked_candidates": aa["blocked"],
                    "adx_wins_blocked": aa["wins_blocked"],
                    "adx_losses_blocked": aa["losses_blocked"],
                    "adx_profit_lost_rub": fmt_num(aa["profit_lost"], 5),
                    "adx_loss_prevented_rub": fmt_num(aa["loss_prevented"], 5),
                    "adx_direct_removed_rub": fmt_num(aa["direct_removed"], 5),
                    "adx_config_diff_rub": fmt_num(aa["config_diff"], 5),
                    "adx_sequence_effect_rub": fmt_num(aa["sequence_effect"], 5),
                })
            out.append(row)
    return out


def rejection_reason_rows(periods_data: Dict, days_in: Dict) -> List[Dict]:
    """rejection_reasons.csv: причина × категория × период × конфиг."""
    reason_key_map = [
        (R_PERMISSION_RESET, "cand_reset"),
        (R_BST_DOWN, "cand_bst_down"),
        (R_TIMEOUT_5MIN, "cand_timeout"),
        (R_DISTANCE_FROM_LOW, "cand_distance"),
        (R_SESSION_END, "cand_session_end"),
        (R_INVALID_STOP, "cand_invalid_stop"),
        (R_UNKNOWN_SIGNAL_OPEN, "unknown_signal_open"),
        (R_SECOND_SIGNAL, "second_signal"),
        ("ORDER_BLOCKED", "order_blocked"),
        ("OPEN_POSITION_BLOCK", "open_position_blocks"),
        ("OUTSIDE_WINDOW_BST_UP", "outside_window_bst_up"),
        ("PENDING_AT_END", "pending_at_end"),
    ]
    filter_reason_map = [
        (R_ADX_TOO_LOW, "filter_adx"),
        (R_EMA_FILTER_FAILED, "filter_ema"),
        (R_RSI_TOO_LOW, "filter_rsi"),
        (R_VWAP_FILTER_FAILED, "filter_vwap"),
    ]
    out = []
    for period in ("старый", "новый", "полный"):
        for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
            fun = periods_data[(period, short)]["funnel"]
            days = max(days_in.get((period, short), 1), 1)
            formed = fun.get("formed_fresh", 0)
            bst_up = fun.get("bst_up_raw", 0)
            entries = [
                (reason_key_map, formed if formed else None, "fresh-кандидат"),
                (filter_reason_map, formed if formed else None, "fresh-кандидат"),
            ]
            for rmap, denom, kind in entries:
                for reason, key in rmap:
                    cnt = fun.get(key, 0)
                    if reason in filter_reason_map_names():
                        cnt = fun.get(key, 0)
                    if cnt == 0:
                        continue
                    out.append({
                        "period": period, "config": short, "entry_mode": entry,
                        "filter_set": fs, "adx_mode": adx_mode or "",
                        "reason": reason,
                        "category": REASON_CATEGORY.get(reason, CAT_ERROR),
                        "count": cnt,
                        "count_per_day": round(cnt / days, 3),
                        "denominator": ("formed_fresh=%d" % denom) if denom else "",
                        "share_pct": fmt_num(cnt / denom * 100.0, 1) if denom else "",
                        "note": REASON_NOTE.get(reason, ""),
                    })
            # событийные причины с другим знаменателем
            for reason, key, denom_val, denom_name in [
                ("ORDER_BLOCKED", "order_blocked", bst_up, "bst_up_raw"),
                ("OPEN_POSITION_BLOCK", "open_position_blocks", bst_up, "bst_up_raw"),
                ("OUTSIDE_WINDOW_BST_UP", "outside_window_bst_up", bst_up, "bst_up_raw"),
                ("PENDING_AT_END", "pending_at_end", formed, "formed_fresh"),
            ]:
                cnt = fun.get(key, 0)
                if cnt == 0:
                    continue
                out.append({
                    "period": period, "config": short, "entry_mode": entry,
                    "filter_set": fs, "adx_mode": adx_mode or "",
                    "reason": reason,
                    "category": REASON_CATEGORY.get(reason, CAT_ERROR),
                    "count": cnt,
                    "count_per_day": round(cnt / days, 3),
                    "denominator": "%s=%d" % (denom_name, denom_val),
                    "share_pct": fmt_num(cnt / denom_val * 100.0, 1) if denom_val else "",
                    "note": REASON_NOTE.get(reason, ""),
                })
    return out


def filter_reason_map_names():
    return (R_ADX_TOO_LOW, R_EMA_FILTER_FAILED, R_RSI_TOO_LOW, R_VWAP_FILTER_FAILED)


def adx_aggregate_rows(impact_rows: List[Dict], agg_by: Dict) -> List[Dict]:
    """Строки-агрегаты в adx_impact.csv (row_type=AGGREGATE)."""
    out = []
    for (entry, period), agg in sorted(agg_by.items()):
        row = {
            "row_type": "AGGREGATE", "date": "", "period": period,
            "entry_mode": entry, "adx_mode": "ADX_A",
            "block_reason": "ADX_A (adx <= 25) на тике решения",
            "result_source": "blocked=%d matched=%d virtual=%d unsimulable=%d" % (
                agg["blocked"], agg.get("matched", 0), agg.get("virtual", 0), agg.get("unsimulable", 0)),
            "classification": "прямой эффект + эффект последовательности, см. поля ниже",
            "outcome_net_pnl": agg["direct_removed"],
            "adx_config_diff": agg.get("config_diff"),
            "adx_sequence_effect": agg.get("sequence_effect"),
            "adx_blocked_candidates": agg["blocked"],
            "adx_wins_blocked": agg["wins_blocked"],
            "adx_losses_blocked": agg["losses_blocked"],
            "adx_profit_lost_rub": agg["profit_lost"],
            "adx_loss_prevented_rub": agg["loss_prevented"],
        }
        # распределение по значениям ADX
        buckets = agg.get("by_bucket", {})
        row["adx_distribution"] = "; ".join(
            "%s: n=%d wins=%d net=%.3f" % (b, v["n"], v["wins"], v["net"])
            for b, v in sorted(buckets.items()))
        out.append(row)
    return out


def feature_analysis_rows(feature_rows: List[Dict]) -> Tuple[List[Dict], Dict]:
    """Этап 5: какие признаки отличают успешные пробои (success30) от ложных.

    Возвращает (таблица сравнения групп, агрегаты для сводки). Пороги не
    подбираются: только описательная статистика групп.
    """
    groups = {1: [], 0: []}
    for r in feature_rows:
        if r.get("success30") is None or r.get("success30") == "":
            continue
        s = int(r["success30"])
        if s in groups:
            groups[s].append(r)
    features = [
        "dist_to_bst_pct", "bst_slope_per_min", "mst_slope_per_min",
        "macd_hist", "cur_body_pct", "prev_body_pct", "cur_upper_wick_pct",
        "cur_lower_wick_pct", "cur_rel_volume", "atr14_pct", "adx14",
        "bst_up_cnt_10m", "bst_up_cnt_20m", "bst_up_cnt_30m",
        "dist_60m_high_pct", "pos_in_60m_range", "dist_day_high_pct",
    ]
    rows_out = []

    def stats(vals: List[float]) -> Tuple[Optional[float], Optional[float]]:
        clean = [v for v in vals if v not in (None, "")]
        if not clean:
            return None, None
        return median(clean), sum(clean) / len(clean)

    for f in features:
        row = {"feature": f}
        for label, lst in ((1, groups[1]), (0, groups[0])):
            med, avg = stats([r.get(f) for r in lst])
            row["median_success" if label else "median_false"] = fmt_num(med, 4)
            row["mean_success" if label else "mean_false"] = fmt_num(avg, 4)
        # простая разделимость: |разница медиан| / средний размах групп
        def clean(lst):
            return [float(r[f]) for r in lst if r.get(f) not in (None, "")]
        a, b = clean(groups[1]), clean(groups[0])
        if len(a) >= 3 and len(b) >= 3:
            ma, mb = median(a), median(b)
            spread = (sum(abs(x - median(a)) for x in a) / len(a) +
                      sum(abs(x - median(b)) for x in b) / len(b))
            row["separation"] = fmt_num(abs(ma - mb) / spread, 3) if spread > 0 else ""
        else:
            row["separation"] = ""
        rows_out.append(row)
    summary = {
        "n_success30": len(groups[1]),
        "n_false30": len(groups[0]),
        "n_total": sum(len(g) for g in groups.values()),
    }
    return rows_out, summary


def make_zip(rep: Report) -> Path:
    zpath = ROOT / "vkco_signal_audit.zip"
    if zpath.exists():
        zpath.unlink()
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(OUT_DIR.iterdir()):
            if p.is_file():
                z.write(p, "vkco_signal_audit/%s" % p.name)
    rep.log("  Архив: %s (%.1f КБ)" % (zpath.name, zpath.stat().st_size / 1024))
    return zpath


# ---------------------------------------------------------------------------
# Итоговый русский отчёт (Этап 8 ТЗ: прямые ответы на 6 вопросов)
# ---------------------------------------------------------------------------

def build_summary_ru(s: Dict) -> str:
    L: List[str] = []
    add = L.append
    add("АУДИТ СИГНАЛОВ И БЛОКИРОВОК СТРАТЕГИИ VKCO (V3) — ИТОГОВЫЙ ОТЧЁТ")
    add("=" * 74)
    add("Сгенерировано (Москва): %s" % s["now"])
    add("Скрипт: run_vkco_signal_audit.py (тестер V3 и движок не изменялись).")
    add("Только исторические данные и виртуальные сделки; реальных операций нет.")
    add("")
    add("1. ДАННЫЕ, ПЕРИОДЫ И КОНФИГУРАЦИИ")
    add("-" * 74)
    info = s["registry"]
    add("  Старый период: %d дней, %s .. %s (реестр reports/vkco_tester_v3/config_used.json)" %
        (info["old_count"], info["old_first"], info["old_last"]))
    add("  Новый период: %d ранее не использовавшихся дней, %s .. %s" %
        (info["new_count"], info["new_first"], info["new_last"]))
    add("  Полный период: %d дней, %s .. %s (реестр reports/vkco_extended_test/data_coverage.csv)" %
        (info["full_count"], info["full_first"], info["full_last"]))
    add("  Ожидание ТЗ: старый 30 / новый 99 / полный 129 — %s." %
        ("СОВПАДАЕТ" if (info["old_count"], info["new_count"], info["full_count"]) == (30, 99, 129)
         else "РАСХОЖДЕНИЕ, см. errors.log"))
    add("  Конфигурации: входы C и D без фильтра (NONE) и с ADX_A (ADX(14) > 25 по последней")
    add("  закрытой минутной свече); стоп BST (линия BST в момент входа, не MST); BE +0.50%/+0.14%,")
    add("  TS +0.50%/шаг 1.00%/отступ 0.40%; комиссии 0.05%/сторона, проскальзывание 0.02%/сторона.")
    add("  Параметры взяты из vkco_tester_v3_config.json и не изменялись.")
    add("  Прогрев индикаторов фильтров — междневной по старому реестру, ровно как в V3.")
    if s["ref_ok"]:
        add("  Сверка с эталоном reports/vkco_extended_test/run_full/comparison.csv: СОВПАЛА")
        add("  (signals, entries, trades_closed, rejected, net, win_rate по всем 4 конфигурациям).")
    else:
        add("  Сверка с эталоном: ЕСТЬ РАСХОЖДЕНИЯ (%d) — см. errors.log." % s["ref_dev_count"])
    add("")
    add("2. МЕТОДОЛОГИЯ И КОНТРОЛЬ КОРРЕКТНОСТИ")
    add("-" * 74)
    add("  Воронка и кандидаты получены FunnelReplay — инструментированной копией цикла")
    add("  MatrixReplay.run. Эквивалентность FunnelReplay и MatrixReplay проверена построчно")
    add("  на каждом дне и каждой конфигурации: %d прогонов, расхождений %d." %
        (s["equiv_checks"], s["equiv_problems"]))
    add("  Консервация воронки (кандидаты = входы + отказы + ожидающие на конец дня)")
    add("  выполнена в %d из %d дневных прогонов; двойной подсчёт исключён архитектурой:" %
        (s["equiv_checks"] - s["conservation_gaps"], s["equiv_checks"]))
    add("  сырые переключения BST/MST/MACD (ступени 1-3) считаются отдельно от кандидатов (4),")
    add("  каждая отмена относится к одному кандидату по одной финальной причине.")
    add("  Инвариантов нарушено: %d (сброс разрешений только на mst_down/macd_down, BST_DOWN" % s["inv_count"])
    add("  только при реальной смене направления, входы только при валидном стопе и т.д.).")
    add("  Сопоставление ADX-блокировок — по идентификатору исходного сигнала (дата,")
    add("  signal_time армирования), не только по времени входа.")
    add("  Виртуальные сделки: модель исполнения V3 без изменений (проскальзывание, комиссии,")
    add("  BE/TS), начальный СТОП — линия BST на тике виртуального входа (не MST); это")
    add("  НЕЗАВИСИМЫЕ гипотезы и с реальным последовательным бэктестом не суммируются.")
    add("  Признаки BST-пробоев используют только данные на момент решения; будущие движения")
    add("  записаны отдельными исследовательскими метками (mfe/mae/success), при решениях не участвуют.")
    add("")
    add("3. ВОРОНКА СИГНАЛОВ В СРЕДНЕМ ЗА ТОРГОВЫЙ ДЕНЬ (Этап 3)")
    add("-" * 74)
    add("  Конфиг   период    BST↑  MST↑  MACD↑ | порБСТ  кандид  повтС | BST↓  сброс  таймаут  фильтр  позиция  входы")
    for short in ("C/NONE", "D/NONE", "C/ADX_A", "D/ADX_A"):
        for period in ("старый", "новый", "полный"):
            d = s["per_day"].get((period, short))
            if not d:
                continue
            add("  %-8s %-8s %5.1f %5.1f %6.1f | %6.1f %7.1f %6.1f | %5.1f %6.1f %8.1f %7.1f %8.1f %6.2f" % (
                short, period, d["bst_up_raw"], d["mst_up_raw"], d["macd_up_raw"],
                d["order_blocked"], d["formed"], d["second_signal"],
                d["cand_bst_down"], d["cand_reset"], d["cand_timeout"],
                d["cand_filters"], d["open_position_blocks"], d["entries"]))
    add("  порБСТ = BST↑ при плоской позиции внутри окна, но без готовых MST/MACD (порядок сигналов);")
    add("  кандид = сформированные кандидаты (BST↑ последним при готовых разрешениях); повтС = повторный сигнал.")
    add("  Распределение кандидатов по дням (полный период, D/NONE): медиана %.0f, p90 %.0f, max %.0f." %
        (s["formed_dist"].get("median", 0), s["formed_dist"].get("p90", 0), s["formed_dist"].get("max", 0)))
    add("")
    add("4. ВОПРОС 1. ПОЧЕМУ ADX_A УХУДШИЛ РЕЗУЛЬТАТ НА НОВОМ ПЕРИОДЕ")
    add("-" * 74)
    for entry in ("C", "D"):
        for period in ("старый", "новый", "полный"):
            a = s["adx_agg"].get((entry, period))
            if not a:
                continue
            add("  Вход %s, период %s: заблокировано %d кандидатов (прибыльных %d, убыточных %d)." %
                (entry, period, a["blocked"], a["wins_blocked"], a["losses_blocked"]))
            add("    Прибыль, которую фильтр отрезал: %.3f руб/акц; убытков предотвращено на %.3f руб/акц;" %
                (a["profit_lost"], a["loss_prevented"]))
            add("    прямой эффект фильтра (удалённый чистый итог): %+.3f руб/акц." % a["direct_removed"])
            if a.get("config_diff") is not None:
                add("    Разница чистых итогов конфигураций (ADX_A − NONE): %+.3f руб/акц;" % a["config_diff"])
                add("    эффект последовательности сделок: %+.3f руб/акц." % a["sequence_effect"])
            src = a.get("sources", {})
            if src:
                add("    Источники результатов: %s." % "; ".join("%s=%d" % kv for kv in sorted(src.items())))
            lags = a.get("lags", {})
            if lags.get("adx_cross_median") is not None:
                add("    Запаздывание: медиана %s мин до первого закрытия с ADX > 25 после блокировки;" %
                    fmt_num(lags["adx_cross_median"], 1))
                add("    медиана %s мин до следующего сформированного кандидата." %
                    fmt_num(lags.get("next_cand_median"), 1) if lags.get("next_cand_median") is not None else
                    "    следующего кандидата в этот день не было.")
        add("")
    add("  Вывод по вопросу 1 (см. также раздел 4 сводки ниже):")
    for line in s["q1_conclusion"]:
        add("  " + line)
    add("")
    add("5. ВОПРОС 2. КАКОЕ УСЛОВИЕ БЛОКИРУЕТ БОЛЬШЕ ВСЕГО КАНДИДАТОВ")
    add("-" * 74)
    for period in ("старый", "новый", "полный"):
        for short in ("C/NONE", "D/NONE"):
            f = s["periods_data"][(period, short)]["funnel"]
            add("  %s, %s: сброс разрешений (MST/MACD вниз) %d; BST вниз %d; порядок сигналов %d;" %
                (short, period, f.get("cand_reset", 0), f.get("cand_bst_down", 0), f.get("order_blocked", 0)))
            add("    таймаут отката %d; открытая позиция (BST↑ при позиции) %d; ADX %d; стоп %d." %
                (f.get("cand_timeout", 0), f.get("open_position_blocks", 0),
                 f.get("filter_adx", 0), f.get("cand_invalid_stop", 0)))
    top = s["top_blockers"]
    add("  Больше всего кандидатов блокирует: %s." % top)
    add("")
    add("6. ВОПРОС 3. СКОЛЬКО ПОТЕНЦИАЛЬНЫХ ВХОДОВ ВОЗНИКАЕТ ЗА ДЕНЬ")
    add("-" * 74)
    for period in ("старый", "новый", "полный"):
        d = s["per_day"].get((period, "D/NONE"))
        fs = s["feat_per_day"].get(period, {})
        if d:
            add("  %s период (D/NONE): BST↑ всего %.1f/день; из них внутри окна %.1f/день;" %
                (period, d["bst_up_raw"], fs.get("bst_up_window", d["bst_up_raw"])))
            add("    кандидатов формируется %.1f/день; фактических входов %.2f/день." %
                (d["formed"], d["entries"]))
    add("  Исследовательская метка «успешный пробой» (цена достигает +0.50% раньше -0.50%")
    add("  за 30 минут; уровень = активация BE/TS стратегии; НЕ новый фильтр):")
    for period in ("старый", "новый", "полный"):
        fs = s["feat_per_day"].get(period, {})
        if fs:
            add("  %s период: %.2f успешных BST↑ в день (из %.1f переключений BST↑ всего)" %
                (period, fs.get("success30_per_day", 0), fs.get("bst_up_per_day", 0)))
    add("  Ответ на вопрос 3 (обоснование гипотезы пользователя) — см. раздел 10.")
    add("")
    add("7. ВОПРОС 4. ЕСТЬ ЛИ ОШИБКИ В ЛОГИКЕ БЛОКИРОВОК")
    add("-" * 74)
    if s["inv_count"] == 0 and s["equiv_problems"] == 0 and s["conservation_gaps"] == 0:
        add("  Ошибок реализации не обнаружено: инвариантов нарушено 0, построчная эквивалентность")
        add("  FunnelReplay/MatrixReplay на %d прогонов совпала, консервация воронки сходится." % s["equiv_checks"])
    else:
        add("  Обнаружены проблемы: инварианты %d, эквивалентность %d, консервация %d — см. errors.log." %
            (s["inv_count"], s["equiv_problems"], s["conservation_gaps"]))
    add("  Проверенные особенности архитектуры (правила V3, не ошибки):")
    add("    * порядок BST-последним: BST↑ без готовых MST/MACD не формирует кандидата,")
    add("      но разрешения сохраняются до первого сброса (среднее %.1f таких событий в день);" %
        s["per_day"][("полный", "D/NONE")]["order_blocked"])
    add("    * сброс РАЗРЕШЕНИЙ: любое переключение MST или MACD вниз обнуляет ОБА разрешения")
    add("      (mst_ready и macd_ready) — это правило базового движка; кандидат при активном")
    add("      ожидании отменяется (PERMISSION_RESET), накопленные подтверждения теряются;")
    add("    * повторные сигналы: BST↑ при активном ожидании не используется повторно")
    add("      (SECOND_SIGNAL_SKIPPED), ожидание продолжается по исходному сигналу;")
    add("    * открытая позиция: BST↑ при позиции не формирует кандидата; после закрытия")
    add("      позиции разрешения обнуляются, кандидаты не формируются до новых MST↑/MACD↑;")
    add("    * переход между днями: дни независимы, ночных позиций нет, разрешения")
    add("      начинаются с False, прогрев индикаторов — междневной по закрытым свечам;")
    add("    * данные на момент решения: индикаторы фильтров — по последней ЗАКРЫТОЙ")
    add("      минутной свече (end <= t), VWAP — накопительный, BST/MST — preview без побочных эффектов.")
    add("")
    add("8. ВОПРОС 5. ПРИЗНАКИ ЛОЖНЫХ ПРОБОЕВ BST ДЛЯ ДАЛЬНЕЙШЕГО ИССЛЕДОВАНИЯ")
    add("-" * 74)
    fa = s["feature_analysis"]
    add("  Выборка: %d переключений BST↑ с определённым исходом (успех30=%d, ложные=%d)." %
        (fa["summary"]["n_total"], fa["summary"]["n_success30"], fa["summary"]["n_false30"]))
    add("  Топ признаков по разделимости (|Δ медиан| / средний размах групп; больше = сильнее):")
    ranked = sorted([r for r in fa["rows"] if r.get("separation") not in ("", None)],
                    key=lambda r: -float(r["separation"]))[:6]
    for r in ranked:
        add("    %-22s успех: медиана %8s, ложный: медиана %8s, разделимость %s" %
            (r["feature"], r["median_success"], r["median_false"], r["separation"]))
    add("  Полная таблица: раздел «Признаки» ниже в этом файле и bst_breakout_features.csv.")
    add("  Пороги не подбирались и новые фильтры не предлагаются — только направления исследования.")
    add("")
    add("9. ВОПРОС 6. НАСКОЛЬКО ОБОСНОВАНА ГИПОТЕЗА «~3 ХОРОШИХ ВХОДА В ДЕНЬ»")
    add("-" * 74)
    for period in ("старый", "новый", "полный"):
        fs = s["feat_per_day"].get(period, {})
        if fs:
            add("  %s период: %.2f «успешных30» BST↑ в день (метка ±0.50%% за 30 мин)." %
                (period, fs.get("success30_per_day", 0)))
    for line in s["q6_conclusion"]:
        add("  " + line)
    add("")
    add("10. ВИРТУАЛЬНЫЕ СДЕЛКИ ЗАБЛОКИРОВАННЫХ ВХОДОВ (Этап 6)")
    add("-" * 74)
    add("  Гипотетических сделок: %d (ADX-блокировки, где моделирование корректно)." % s["hypo_count"])
    add("  Кандидаты, не дошедшие до решения о входе (порядок сигналов, BST↓, сбросы,")
    add("  таймаут, позиция), НЕ моделируются: тик входа для них не определён без изменения")
    add("  правил стратегии — моделирование было бы подгонкой гипотезы.")
    add("")
    add("11. ОГРАНИЧЕНИЯ")
    add("-" * 74)
    add("  * метка «успешный пробой» — исследовательская (уровень активации BE/TS ±0.50%,")
    add("    горизонт 30 минут); это НЕ валидация стратегии и НЕ новый фильтр;")
    add("  * гипотетические сделки независимы: их суммы не складываются с результатами")
    add("    последовательного бэктеста (позиция и разрешения в реальном прогоне меняют доступность входов);")
    add("  * ADX-аудит покрывает только конфигурации C и D с ADX_A; другие режимы не рассматривались;")
    add("  * статистика по 129 торговым дням 2026-06-29..2026-12-25; выборки малые — выводы")
    add("    о причинах носят исследовательский характер и помечены как гипотезы там, где данных мало.")
    add("")
    add("12. ФАЙЛЫ ОТЧЁТА (reports/vkco_signal_audit/)")
    add("-" * 74)
    for name in ("adx_impact.csv", "signal_funnel.csv", "daily_funnel.csv",
                 "blocked_candidates.csv", "hypothetical_trades.csv",
                 "bst_breakout_features.csv", "rejection_reasons.csv",
                 "comparison.csv", "summary_ru.txt", "errors.log"):
        add("    %s" % name)
    add("  Архив: vkco_signal_audit.zip (в корне репозитория).")
    add("")
    add("13. СРАВНЕНИЕ КОНФИГУРАЦИЙ ПО ПЕРИОДАМ (сделки реального бэктеста V3)")
    add("-" * 74)
    add("  период  конфиг   вход фильтр   сигн входы сделок  WR%     net ₽/акц   PF    просадка  SL  BE  TS  СЕ")
    for row in s["comparison"]:
        add("  %-7s %-8s %-4s %-7s %4d %5d %6d %6.1f %10.3f %6s %9.3f %3d %3d %3d %3d" % (
            row["period"], row["config"], row["entry_mode"], row["filter_set"] + ("/" + row["adx_mode"] if row["adx_mode"] else ""),
            row["signals"], row["entries_opened"], row["trades_closed"],
            float(row["win_rate_pct"] or 0), float(row["net_profit_rub_per_share"] or 0),
            row["profit_factor"] or "-", float(row["max_drawdown_rub"] or 0),
            row["exits_initial_sl"], row["exits_breakeven"], row["exits_trailing"], row["exits_session_end"]))
    add("")
    add("14. ПРИЗНАКИ УСПЕШНЫХ/ЛОЖНЫХ ПРОБОЕВ (описательная статистика групп)")
    add("-" * 74)
    add("  признак                  медиана(успех) медиана(ложный)  среднее(успех) среднее(ложный) разделимость")
    for r in fa["rows"]:
        add("  %-24s %14s %15s %14s %15s %s" % (
            r["feature"], r["median_success"], r["median_false"],
            r["mean_success"], r["mean_false"], r.get("separation", "")))
    add("")
    add("15. РАСПРЕДЕЛЕНИЕ ADX-БЛОКИРОВОК ПО ЗНАЧЕНИЯМ ADX (все значения <= 25 по правилу ADX_A)")
    add("-" * 74)
    for (entry, period), agg in sorted(s["adx_agg"].items()):
        buckets = agg.get("by_bucket") or {}
        if not buckets:
            continue
        parts = ["%s: n=%d, прибыльных %d, чистый %+.3f" % (b, v["n"], v["wins"], v["net"])
                 for b, v in sorted(buckets.items())]
        add("  %s, %s: %s" % (entry, period, "; ".join(parts)))
    add("")
    add("16. КЛАССИФИКАЦИЯ ADX-БЛОКИРОВОК, НЕ СОВПАВШИХ СО СДЕЛКАМИ БЕЗ ФИЛЬТРА")
    add("-" * 74)
    for (k, cnt) in sorted(s["missing_class"].items(), key=lambda kv: -kv[1]):
        add("  %d × %s" % (cnt, k))
    add("")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# Главная функция
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Аудит сигналов и блокировок VKCO V3")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--dates", nargs="*", default=None, help="подмножество дат (для отладки)")
    parser.add_argument("--limit-days", type=int, default=None, help="ограничить число дней")
    parser.add_argument("--skip-features", action="store_true", help="пропустить признаки BST")
    args = parser.parse_args(argv)

    rep = Report(OUT_DIR)
    rep.log("АУДИТ СИГНАЛОВ И БЛОКИРОВОК VKCO V3 — run_vkco_signal_audit.py")
    rep.log("Шаг 1/7. Данные, реестры периодов, конфигурация")
    cfg = load_config(args.config)
    data_dir = ROOT / cfg["data_dir"]
    old_registry, all_dates, reg_info = load_registries(rep)
    rep.log("  старый период: %d дней %s..%s; полный: %d дней %s..%s" %
            (reg_info["old_count"], reg_info["old_first"], reg_info["old_last"],
             reg_info["full_count"], reg_info["full_first"], reg_info["full_last"]))
    if args.dates:
        all_dates = sorted(set(args.dates) & set(all_dates)) or sorted(set(args.dates))
        rep.log("  отладочное подмножество дат: %d" % len(all_dates))
    if args.limit_days:
        all_dates = all_dates[:args.limit_days]
        rep.log("  ограничение --limit-days: %d дней" % len(all_dates))
    missing = [d for d in all_dates if find_tick_file(data_dir, d) is None]
    for d in missing:
        rep.error("[%s] нет файла тиков — день пропущен" % d)
    run_dates = [d for d in all_dates if d not in set(missing)]
    old_set = set(old_registry)
    ctx = EngineContext(cfg, BE_TS_NEW)
    coordinator = CandleHistory(data_dir, TRADING_TF_MIN)

    rep.log("Шаг 2/7. Прогон дней: потоки, 4 конфигурации, воронка, ADX, признаки")
    days = []
    t_start = time.time()
    for k, date in enumerate(run_dates, 1):
        period = period_of(date, old_set)
        day = process_day(date, period, cfg, ctx, coordinator, old_registry, data_dir, rep)
        if day is not None:
            days.append(day)
        if k % 10 == 0 or k == len(run_dates):
            rep.log("  ... %d/%d дней (%.0f с)" % (k, len(run_dates), time.time() - t_start))
    rep.log("  дней обработано: %d за %.0f с" % (len(days), time.time() - t_start))

    rep.log("Шаг 3/7. Сверка с эталоном расширенного теста")
    totals = {}
    day_results_by_cfg = {}
    for short in ("C/NONE", "D/NONE", "C/ADX_A", "D/ADX_A"):
        drs = []
        for day in days:
            res = day["results"].get(short)
            if res is not None:
                drs.append(res)
        day_results_by_cfg[short] = drs
        met = v3.compute_metrics(drs)
        totals[short] = {
            "signals": met["signals"], "entries": met["entries_opened"],
            "closed": met["trades_closed"], "rejected": met["rejected_signals"],
            "net": met["net_pnl_per_share_total"], "win_rate": (met["win_rate"] or 0.0),
        }
        rep.log("  %s: сигналов %d, входов %d, сделок %d, net %.3f руб/акц" %
                (short, met["signals"], met["entries_opened"], met["trades_closed"],
                 met["net_pnl_per_share_total"]))
    if args.dates or args.limit_days:
        ref_dev = []
        rep.log("  отладочный прогон: сверка с эталоном 129 дней пропущена (сравнение некорректно).")
    else:
        ref_dev = build_reference_check(rep, totals)
    equiv_checks = len(days) * len(AUDITED_CONFIGS)
    equiv_problems = sum(d.get("equiv_problems", 0) for d in days)
    conservation_gaps = sum(1 for day in days for r in day["funnel_rows"] if not r["conservation_ok"])
    inv_total = sum(len(d["invariants"]) for d in days)

    rep.log("Шаг 4/7. Агрегация по периодам и конфигурациям")
    periods_data = {}
    days_in = {}
    for period in ("старый", "новый", "полный"):
        for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
            sel_days = [d for d in days if d["period"] == period or period == "полный"]
            if period == "полный":
                sel_days = days
            rows = []
            drs = []
            for day in sel_days:
                fr = next(r for r in day["funnel_rows"] if r["config"] == short)
                rows.append(fr)
                res = day["results"].get(short)
                if res is not None:
                    drs.append(res)
            periods_data[(period, short)] = {
                "funnel": aggregate_funnel(rows),
                "metrics": v3.compute_metrics(drs),
            }
            days_in[(period, short)] = len(rows)
    # per-day averages for summary
    per_day = {}
    for period in ("старый", "новый", "полный"):
        for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
            f = periods_data[(period, short)]["funnel"]
            n = max(days_in[(period, short)], 1)
            per_day[(period, short)] = {
                "bst_up_raw": f.get("bst_up_raw", 0) / n,
                "mst_up_raw": f.get("mst_up_raw", 0) / n,
                "macd_up_raw": f.get("macd_up_raw", 0) / n,
                "order_blocked": f.get("order_blocked", 0) / n,
                "formed": (f.get("formed_fresh", 0) + f.get("second_signal", 0)) / n,
                "second_signal": f.get("second_signal", 0) / n,
                "cand_bst_down": f.get("cand_bst_down", 0) / n,
                "cand_reset": f.get("cand_reset", 0) / n,
                "cand_timeout": f.get("cand_timeout", 0) / n,
                "cand_filters": f.get("cand_filters", 0) / n,
                "open_position_blocks": f.get("open_position_blocks", 0) / n,
                "entries": f.get("entries", 0) / n,
            }
    # ADX-агрегаты
    all_impact = [r for day in days for r in day["adx_impact_rows"]]
    all_hypo = [r for day in days for r in day["hypo_rows"]]
    adx_agg_by = {}
    for entry in ("C", "D"):
        net_none = periods_data[("полный", "%s/NONE" % entry)]["metrics"]["net_pnl_per_share_total"]
        net_adx = periods_data[("полный", "%s/ADX_A" % entry)]["metrics"]["net_pnl_per_share_total"]
        for period in ("старый", "новый", "полный"):
            rows = [r for r in all_impact if r["entry_mode"] == entry and
                    (period == "полный" or r["period"] == period)]
            agg = aggregate_adx(rows, None, None)
            # эффекты последовательности по периодам — против net этого периода
            nn = periods_data[(period, "%s/NONE" % entry)]["metrics"]["net_pnl_per_share_total"]
            na = periods_data[(period, "%s/ADX_A" % entry)]["metrics"]["net_pnl_per_share_total"]
            agg2 = aggregate_adx(rows, nn, na)
            src_count = Counter(r["result_source"] for r in rows if r["row_type"] == "EVENT")
            agg2["sources"] = dict(src_count)
            lags_cross = [float(r["lag_to_adx_cross_min"]) for r in rows
                          if r["row_type"] == "EVENT" and r["lag_to_adx_cross_min"] not in ("", None)]
            lags_next = [float(r["lag_to_next_candidate_min"]) for r in rows
                         if r["row_type"] == "EVENT" and r["lag_to_next_candidate_min"] not in ("", None)]
            agg2["lags"] = {
                "adx_cross_median": median(lags_cross) if lags_cross else None,
                "next_cand_median": median(lags_next) if lags_next else None,
            }
            adx_agg_by[(entry, period)] = agg2
    missing_class = Counter(
        (r["classification"].split(" (")[0] if r["classification"] else "?")
        for r in all_impact if r["row_type"] == "EVENT" and r["result_source"] != "BASELINE_TRADE")

    # Признаки BST: сводка по периодам
    all_features = [] if args.skip_features else [r for day in days for r in day["feature_rows"]]
    feat_per_day = {}
    for period in ("старый", "новый", "полный"):
        sums = [day["feature_summary"] for day in days
                if day["feature_summary"] and (period == "полный" or day["period"] == period)]
        n = max(len(sums), 1)
        total_bst = sum(x["bst_up_total"] for x in sums)
        feat_per_day[period] = {
            "bst_up_per_day": total_bst / n,
            "bst_up_window": sum(x["bst_up_window"] for x in sums) / n,
            "success30_per_day": sum(x["success30"] for x in sums) / n,
            "success15_per_day": sum(x["success15"] for x in sums) / n,
            "success_eod_per_day": sum(x["success_eod"] for x in sums) / n,
        }
    feature_analysis, fa_summary = feature_analysis_rows(all_features)
    # распределение кандидатов по дням (полный период, D/NONE)
    formed_days = sorted(r["formed_fresh"] + r["second_signal"] for day in days
                         for r in day["funnel_rows"] if r["config"] == "D/NONE")
    formed_dist = {}
    if formed_days:
        formed_dist = {
            "median": median(formed_days),
            "p90": formed_days[min(len(formed_days) - 1, int(0.9 * len(formed_days)))],
            "max": max(formed_days),
        }

    rep.log("Шаг 5/7. Выводы для сводки")
    # --- Выводы по вопросу 1 (по знакам фактических чисел) ---
    q1_conclusion = []
    for entry in ("C", "D"):
        an = adx_agg_by.get((entry, "новый"))
        ao = adx_agg_by.get((entry, "старый"))
        if an and ao:
            q1_conclusion.append(
                "вход %s: на новом периоде фильтр заблокировал %d кандидатов (прямой эффект %+.3f руб/акц, "
                "последовательностный %+.3f), на старом — %d (%+.3f, %+.3f)." % (
                    entry, an["blocked"], an["direct_removed"],
                    an["sequence_effect"] if an["sequence_effect"] is not None else 0.0,
                    ao["blocked"], ao["direct_removed"],
                    ao["sequence_effect"] if ao["sequence_effect"] is not None else 0.0))
            if an["direct_removed"] > 0:
                q1_conclusion.append(
                    "  интерпретация (%s, новый период): фильтр отрезал прибыли на %.3f руб/акц больше, чем "
                    "предотвратил убытков (прибыльных кандидатов %d против убыточных %d) — ПРЯМОЙ эффект "
                    "ухудшает итог; разница чистых итогов конфигураций %+.3f руб/акц." %
                    (entry, an["direct_removed"], an["wins_blocked"], an["losses_blocked"],
                     an["config_diff"] if an["config_diff"] is not None else 0.0))
            else:
                q1_conclusion.append(
                    "  интерпретация (%s, новый период): прямой эффект фильтра слегка ПОЛЕЗЕН (%+.3f руб/акц — "
                    "отрезаны в основном убыточные кандидаты), но разница чистых итогов конфигураций %+.3f руб/акц "
                    "складывается с эффектом последовательности %+.3f руб/акц; суммарно ADX_A на новом периоде %s." %
                    (entry, an["direct_removed"],
                     an["config_diff"] if an["config_diff"] is not None else 0.0,
                     an["sequence_effect"] if an["sequence_effect"] is not None else 0.0,
                     "лучше безфильтрового варианта" if (an["config_diff"] or 0) > 0 else "хуже безфильтрового варианта"))
    q1_conclusion.append(
        "Положительный прямой эффект означает, что фильтр отрезал больше прибыли, чем предотвратил "
        "убытков; эффект последовательности — остальную разницу чистых итогов конфигураций.")
    # --- Гипотеза 3 входов (вывод по фактическим числам) ---
    q6_conclusion = []
    s30 = feat_per_day.get("полный", {}).get("success30_per_day", 0)
    s30n = feat_per_day.get("новый", {}).get("success30_per_day", 0)
    formed_full = per_day.get(("полный", "D/NONE"), {}).get("formed", 0)
    entries_full = per_day.get(("полный", "D/NONE"), {}).get("entries", 0)
    if 1.5 <= s30 <= 4.5:
        q6_conclusion.append(
            "Гипотеза подтверждается количественно: «успешных30» переключений BST — %.2f/день "
            "(полный период; %.2f/день на новом), что близко к наблюдаемым пользователем ~3 качественным "
            "входам в день. Стратегия же совершает %.2f входов/день — расхождение в десятки раз." % (s30, s30n, entries_full))
    elif s30 > 4.5:
        q6_conclusion.append(
            "Метка «успешных30» даёт %.2f/день — больше 3: пользователь, вероятно, видит часть "
            "сырых пробоев BST (%.1f/день), из которых качественных меньше. Точную границу «качества» "
            "можно установить только дополнительным исследованием, не подгонкой." % (s30, feat_per_day.get("полный", {}).get("bst_up_per_day", 0)))
    else:
        q6_conclusion.append(
            "Метка «успешных30» даёт %.2f/день — меньше 3: наблюдение пользователя включает события, "
            "которые метка не считает успешными (например, пробои с последующим медленным ростом "
            "вне 30-минутного окна). Число сформированных кандидатов стратегии — %.2f/день." % (s30, formed_full))
    q6_conclusion.append(
        "Разрыв между визуальными сигналами и сделками объясняется архитектурой разрешений: "
        "BST должен быть ПОСЛЕДНИМ подтверждением, любое переключение MST/MACD вниз сбрасывает ОБА "
        "разрешения, а открытая позиция исключает остальные сигналы.")
    q6_conclusion.append(
        "Гипотеза проверена, а не подогнана: правила и параметры стратегии не менялись.")

    rep.log("Шаг 6/7. Запись отчётов")
    all_funnel_rows = [r for day in days for r in day["funnel_rows"]]
    all_candidates = [r for day in days for r in day["candidate_rows"]]
    all_features_rows = all_features
    comp = comparison_rows(periods_data, adx_agg_by, days_in)
    rej_rows = rejection_reason_rows(periods_data, days_in)
    signal_funnel = []
    for period in ("старый", "новый", "полный"):
        for entry, fs, filters, adx_mode, short in AUDITED_CONFIGS:
            f = periods_data[(period, short)]["funnel"]
            n = max(days_in[(period, short)], 1)
            formed_counts = [r["formed_fresh"] + r["second_signal"]
                             for r in all_funnel_rows if r["period"] == period and r["config"] == short]
            entry_counts = [r["entries"] for r in all_funnel_rows
                            if r["period"] == period and r["config"] == short]
            row = {
                "period": period, "period_days": days_in[(period, short)],
                "config": short, "entry_mode": entry, "filter_set": fs, "adx_mode": adx_mode or "",
            }
            for key, label in [("bst_up_raw", "stage1_bst_up"), ("mst_up_raw", "stage2_mst_up"),
                               ("macd_up_raw", "stage3_macd_up"),
                               ("order_blocked", "stage5a_order_blocked"),
                               ("second_signal", "stage5b_second_signal"),
                               ("cand_bst_down", "stage6_bst_down"),
                               ("reset_mst", "stage7_reset_mst"), ("reset_macd", "stage8_reset_macd"),
                               ("cand_filters", "stage9_filters"),
                               ("open_position_blocks", "stage10_open_position"),
                               ("cand_invalid_stop", "stage11_invalid_stop"),
                               ("cand_session_end", "stage12_session_end"),
                               ("entries", "stage13_entries"),
                               ("cand_timeout", "timeout_5min"),
                               ("pending_at_end", "pending_at_end")]:
                row["%s_total" % label] = f.get(key, 0)
                row["%s_per_day" % label] = round(f.get(key, 0) / n, 3)
            row["formed_total"] = f.get("formed_fresh", 0) + f.get("second_signal", 0)
            row["formed_per_day"] = round(row["formed_total"] / n, 3)
            row["formed_median"] = median(formed_counts) if formed_counts else ""
            row["formed_p90"] = (sorted(formed_counts)[min(len(formed_counts) - 1, int(0.9 * len(formed_counts)))]
                                 if formed_counts else "")
            row["formed_max"] = max(formed_counts) if formed_counts else ""
            row["entries_median"] = median(entry_counts) if entry_counts else ""
            row["conservation_ok_days"] = f.get("conservation_ok_days", 0)
            row["conservation_gap_sum"] = f.get("conservation_gap_sum", 0)
            signal_funnel.append(row)

    SIGNAL_FUNNEL_FIELDS = (["period", "period_days", "config", "entry_mode", "filter_set", "adx_mode"] +
                            [c for row in signal_funnel[:1] for c in row if c not in
                             ("period", "period_days", "config", "entry_mode", "filter_set", "adx_mode")])
    write_csv_bom(OUT_DIR / "signal_funnel.csv", SIGNAL_FUNNEL_FIELDS, signal_funnel)
    write_csv_bom(OUT_DIR / "daily_funnel.csv", DAILY_FUNNEL_FIELDS, daily_funnel_rows(all_funnel_rows))
    write_csv_bom(OUT_DIR / "blocked_candidates.csv", BLOCKED_FIELDS, all_candidates)
    write_csv_bom(OUT_DIR / "hypothetical_trades.csv", HYPPO_FIELDS, all_hypo)
    impact_out = all_impact + adx_aggregate_rows(all_impact, adx_agg_by)
    write_csv_bom(OUT_DIR / "adx_impact.csv", ADX_IMPACT_FIELDS + ["adx_distribution", "adx_config_diff",
                                                                   "adx_sequence_effect", "adx_blocked_candidates",
                                                                   "adx_wins_blocked", "adx_losses_blocked",
                                                                   "adx_profit_lost_rub", "adx_loss_prevented_rub"],
                  impact_out)
    write_csv_bom(OUT_DIR / "bst_breakout_features.csv", BST_FEATURE_FIELDS, all_features_rows)
    write_csv_bom(OUT_DIR / "rejection_reasons.csv",
                  ["period", "config", "entry_mode", "filter_set", "adx_mode", "reason", "category",
                   "count", "count_per_day", "denominator", "share_pct", "note"], rej_rows)
    write_csv_bom(OUT_DIR / "comparison.csv",
                  ["period", "period_days", "config", "entry_mode", "filter_set", "adx_mode",
                   "bst_up_per_day", "mst_up_per_day", "macd_up_per_day", "order_blocked_per_day",
                   "formed_candidates_per_day", "second_signal_per_day", "cand_bst_down_per_day",
                   "cand_reset_per_day", "cand_timeout_per_day", "cand_filters_per_day",
                   "open_position_blocks_per_day", "invalid_stop_per_day", "session_end_per_day",
                   "entries_per_day", "pending_per_day", "conservation_ok_days",
                   "conservation_days_total", "signals", "entries_opened", "trades_closed",
                   "trades_unclosed", "wins", "losses", "win_rate_pct", "gross_profit_rub",
                   "gross_loss_rub", "net_profit_rub_per_share", "avg_trade_rub", "profit_factor",
                   "max_drawdown_rub", "avg_win_rub", "avg_loss_rub", "avg_duration_min",
                   "exits_initial_sl", "exits_breakeven", "exits_trailing", "exits_session_end",
                   "adx_blocked_candidates", "adx_wins_blocked", "adx_losses_blocked",
                   "adx_profit_lost_rub", "adx_loss_prevented_rub", "adx_direct_removed_rub",
                   "adx_config_diff_rub", "adx_sequence_effect_rub"], comp)

    summary_text = build_summary_ru({
        "now": datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
        "registry": reg_info,
        "ref_ok": not ref_dev, "ref_dev_count": len(ref_dev),
        "equiv_checks": equiv_checks, "equiv_problems": equiv_problems,
        "inv_count": inv_total, "inv_total": inv_total,
        "conservation_gaps": conservation_gaps,
        "per_day": per_day, "formed_dist": formed_dist,
        "adx_agg": adx_agg_by,
        "q1_conclusion": q1_conclusion,
        "top_blockers": s_top_blockers(periods_data),
        "feat_per_day": feat_per_day,
        "q6_conclusion": q6_conclusion,
        "hypo_count": len(all_hypo),
        "feature_analysis": {"rows": feature_analysis, "summary": fa_summary},
        "missing_class": missing_class,
        "periods_data": periods_data,
        "comparison": comp,
    })
    (OUT_DIR / "summary_ru.txt").write_text(summary_text, encoding="utf-8")

    rep.log("Шаг 7/7. Архив и завершение")
    make_zip(rep)
    rep.save()
    rep.log("Готово. Отчёты: %s" % OUT_DIR)
    if rep.errors:
        rep.log("ВНИМАНИЕ: %d ошибок — см. errors.log" % len(rep.errors))
        return 1
    return 0


def s_top_blockers(periods_data: Dict) -> str:
    f = periods_data[("полный", "D/NONE")]["funnel"]
    counts = {
        "сброс разрешений MST/MACD вниз (PERMISSION_RESET)": f.get("cand_reset", 0),
        "переключение BST вниз (BST_DOWN)": f.get("cand_bst_down", 0),
        "порядок сигналов — BST↑ без готовых MST/MACD (ORDER_BLOCKED)": f.get("order_blocked", 0),
        "открытая позиция (правило одной позиции)": f.get("open_position_blocks", 0),
        "таймаут отката 300 с (модель входа C/D)": f.get("cand_timeout", 0),
        "фильтр ADX_A": f.get("filter_adx", 0),
    }
    top = max(counts.items(), key=lambda kv: kv[1])
    return "%s — %d событий за 129 дней" % (top[0], top[1])


if __name__ == "__main__":
    sys.exit(main())






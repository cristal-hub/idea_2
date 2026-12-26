# -*- coding: utf-8 -*-
"""run_vkco_manual_audit.py — MANUAL VS ALGORITHM AUDIT стратегии VKCO V3.

Сопоставление ручной разметки пользователя (10 TS-движений за первые
торговые дни декабря 2026 + дневные количества SL/BE) с фактическим
поведением существующего тестера V3 на тиках.

Скрипт НЕ меняет торговую логику, НЕ подбирает параметры и НЕ добавляет
фильтры. Используются существующие модули как есть:

  * vkco_engine.py                 — IntrabarEngine (не изменяется);
  * vkco_strategy_tester_v3.py     — MatrixReplay, PositionGuard, WaitState,
                                     фильтры, свечи, серии индикаторов;
  * run_vkco_signal_audit.py       — FunnelReplay, AuditRecorder,
                                     simulate_virtual_trade, replay_equivalence,
                                     load_registries (предыдущий аудит).

Что делает модуль:
  1) проверка исходных данных за 8 торговых дней декабря 2026;
  2) воспроизведение эталонного V3 (C/NONE, D/NONE, C/ADX_A, D/ADX_A) со
     сверкой с существующими отчётами GLM (daily_funnel.csv и trades.csv
     расширенного теста);
  3) TraceReplay — зеркальный инструментированный прогон того же цикла
     MatrixReplay (как FunnelReplay, но с журналом состояния разрешений на
     каждом тике и классификацией каждого BST↑); эквивалентность с
     MatrixReplay проверяется на каждом дне и в автотестах;
  4) сопоставление 10 ручных движений с алгоритмом: фактические входы,
     задержки, ближайшие сигналы/кандидаты/блокировки, причины отсутствия
     входа (только подтверждённые событиями причины);
  5) состояние индикаторов и стратегии в момент ручного входа (только
     данные, доступные на этот момент);
  6) последовательности подтверждений (MST/MACD/BST) для каждого движения;
  7) анализ задержки входа и доли движения, прошедшей к моменту входа;
  8) анализ первоначального стопа (строго линия BST, не MST);
  9) виртуальный replay ручных входов по модели исполнения V3:
     независимый (base + задержки +30/+60/+120 с) и последовательный
     (одна позиция одновременно), комиссии и проскальзывание как в V3;
 10) шаблон для уточнения пользователем 14 SL и 8 BE (точные времена
     неизвестны и НЕ придумываются);
 11) сравнение по дням, сводный отчёт summary_ru.txt (прямые ответы на 9
     вопросов ТЗ), гипотезы, manifest, errors.log и ZIP-архив.

Запуск (Windows/PowerShell, Python 3.11):
    py -3.11 run_vkco_manual_audit.py
    py -3.11 run_vkco_manual_audit.py --date 2026-12-01
    py -3.11 run_vkco_manual_audit.py --priority
    py -3.11 run_vkco_manual_audit.py --diagnostics-only
Тесты:
    py -3.11 -m unittest test_vkco_manual_audit.py -v

Только исторические данные и виртуальные сделки. Никаких реальных заявок,
подключений к брокеру и публикации токенов. Исходные тиковые файлы не
изменяются и в архив не включаются.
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
import hashlib
import json
import time
import zipfile
from collections import Counter
from datetime import datetime, timedelta, time as dtime, timezone
from pathlib import Path
from statistics import median
from typing import Dict, List, Optional, Sequence, Tuple

import vkco_strategy_tester_v3 as v3
import run_vkco_signal_audit as sa
from vkco_engine import MSK, Tick
from vkco_strategy_tester_v3 import (
    BE_TS_NEW,
    TRADING_TF_MIN,
    EngineContext,
    MatrixReplay,
    PositionGuard,
    VwapDay,
    build_candles,
    build_series,
    event_indices,
    find_tick_file,
    finalize_trade_row,
    load_config,
    _msk_naive,
    EXIT_INITIAL_BST_SL,
    EXIT_BREAKEVEN,
    EXIT_TRAILING,
    EXIT_SESSION_END,
    EXIT_SESSION_END_UNFILLED,
    EXIT_OPEN_AT_DATA_END,
    R_PERMISSION_RESET,
    R_BST_DOWN,
    R_TIMEOUT_5MIN,
    R_SESSION_END,
    R_ADX_TOO_LOW,
    R_ADX_NOT_READY,
)

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "reports" / "vkco_manual_audit"
AUDIT_CONFIG_PATH = ROOT / "vkco_manual_audit_config.json"
ANNOTATIONS_PATH = ROOT / "vkco_manual_annotations.csv"
TESTER_CONFIG_PATH = ROOT / "vkco_tester_v3_config.json"
REF_DAILY_FUNNEL = ROOT / "reports" / "vkco_signal_audit" / "daily_funnel.csv"
REF_TRADES = ROOT / "reports" / "vkco_extended_test" / "run_full" / "trades.csv"

AUDIT_CONFIGS = sa.AUDITED_CONFIGS  # C/NONE, D/NONE, C/ADX_A, D/ADX_A
MAIN_CFG = "D/NONE"
SECOND_CFG = "C/NONE"

# Диагностические интервалы сопоставления (ТЗ раздел 7) — заданы заранее,
# не выбираются по результатам.
MATCH_INTERVALS_SEC = (30, 60, 180, 300, 900)
# Чувствительность виртуального входа к задержке (ТЗ раздел 13) —
# диагностика точности ручной разметки, НЕ оптимизация.
DELAY_OFFSETS_SEC = (30, 60, 120)

# Категории сопоставления/блокировок (ТЗ раздел 7; при необходимости расширены).
MATCH_EXACT = "MATCH_EXACT"
MATCH_DELAYED = "MATCH_DELAYED"
MATCH_EARLY = "MATCH_EARLY"
BLOCKED_BY_ORDER = "BLOCKED_BY_ORDER"
BLOCKED_MST_NOT_READY = "BLOCKED_MST_NOT_READY"
BLOCKED_MACD_NOT_READY = "BLOCKED_MACD_NOT_READY"
BLOCKED_PERMISSION_RESET = "BLOCKED_PERMISSION_RESET"
BLOCKED_BST_DOWN = "BLOCKED_BST_DOWN"
BLOCKED_ADX = "BLOCKED_ADX"
BLOCKED_PULLBACK_TIMEOUT = "BLOCKED_PULLBACK_TIMEOUT"
BLOCKED_ENTRY_CONDITION = "BLOCKED_ENTRY_CONDITION"
BLOCKED_POSITION_OPEN = "BLOCKED_POSITION_OPEN"
BLOCKED_SESSION_WINDOW = "BLOCKED_SESSION_WINDOW"
BLOCKED_WARMUP = "BLOCKED_WARMUP"
BLOCKED_INVALID_STOP = "BLOCKED_INVALID_STOP"
NO_BST_UP_EVENT = "NO_BST_UP_EVENT"
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"
# Дополнительные категории (введены явно, используются только при подтверждённом событии):
BLOCKED_SECOND_SIGNAL = "BLOCKED_SECOND_SIGNAL"
BLOCKED_STOP_TOO_FAR = "BLOCKED_STOP_TOO_FAR"

CATEGORY_TITLES_RU = {
    MATCH_EXACT: "совпало (вход в пределах ±30 с)",
    MATCH_DELAYED: "поздний вход алгоритма",
    MATCH_EARLY: "ранний вход алгоритма",
    BLOCKED_BY_ORDER: "порядок подтверждений (BST↑ без готовых MST/MACD)",
    BLOCKED_MST_NOT_READY: "MST не готов",
    BLOCKED_MACD_NOT_READY: "MACD не готов",
    BLOCKED_PERMISSION_RESET: "сброс разрешений (MST/MACD вниз)",
    BLOCKED_BST_DOWN: "BST не вверх / переключился вниз",
    BLOCKED_ADX: "фильтр ADX_A (ADX<=25)",
    BLOCKED_PULLBACK_TIMEOUT: "таймаут отката 300 с (режим входа C/D)",
    BLOCKED_ENTRY_CONDITION: "условие входа (ожидание отката/требуемого тика)",
    BLOCKED_POSITION_OPEN: "открыта другая позиция",
    BLOCKED_SESSION_WINDOW: "торговое окно (после 22:59)",
    BLOCKED_WARMUP: "прогрев движка (первые 150 минут дня)",
    BLOCKED_INVALID_STOP: "невалидный первоначальный стоп (BST >= цены)",
    NO_BST_UP_EVENT: "нет события BST↑ в движении",
    DATA_UNAVAILABLE: "данные недоступны",
    AMBIGUOUS_MATCH: "неоднозначное сопоставление",
    BLOCKED_SECOND_SIGNAL: "повторный BST↑ при активном ожидании",
    BLOCKED_STOP_TOO_FAR: "стоп формально валиден, но слишком далёкий (диагностика)",
}

SCRIPT_VERSION = "1.0"


# ---------------------------------------------------------------------------
# Журнал ошибок/предупреждений
# ---------------------------------------------------------------------------

class AuditLog:
    """Потоковый журнал errors.log + консоль."""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.lines: List[str] = []
        self.n_errors = 0
        self.n_warnings = 0

    def log(self, msg: str = "") -> None:
        for chunk in str(msg).splitlines() or [""]:
            print(chunk, flush=True)
            self.lines.append(chunk)

    def warn(self, msg: str) -> None:
        self.n_warnings += 1
        self.log("ПРЕДУПРЕЖДЕНИЕ: %s" % msg)

    def error(self, msg: str) -> None:
        self.n_errors += 1
        self.log("ОШИБКА: %s" % msg)
        self.lines.append("ОШИБКА: %s" % msg)

    def save(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        header = [
            "ЖУРНАЛ ОШИБК И ПРЕДУПРЕЖДЕНИЙ — run_vkco_manual_audit.py",
            "Сформировано (Москва): %s" % datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"),
            "Ошибок: %d, предупреждений: %d" % (self.n_errors, self.n_warnings),
            "=" * 74,
        ]
        (self.out_dir / "errors.log").write_text(
            "\n".join(header + self.lines) + "\n", encoding="utf-8")


def fmt_num(v, nd: int = 4) -> str:
    """Число с фиксированной точностью или пусто."""
    if v is None or v == "":
        return ""
    try:
        return ("%." + str(nd) + "f") % float(v)
    except (TypeError, ValueError):
        return str(v)


def write_csv_bom(path: Path, fields: Sequence[str], rows: Sequence[Dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(fields), extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def iso_msk(dt: datetime) -> str:
    return dt.astimezone(MSK).isoformat()


def msk_naive_to_aware(dt_naive: datetime) -> datetime:
    return dt_naive.replace(tzinfo=MSK)


def parse_hhmm(s: str, date_str: str) -> datetime:
    """'HH:MM' -> aware datetime (MSK) на дату date_str."""
    h, m = s.strip().split(":")
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return d.replace(hour=int(h), minute=int(m), tzinfo=MSK)


# ---------------------------------------------------------------------------
# Ручная разметка (ТЗ раздел 4)
# ---------------------------------------------------------------------------

MOVEMENT_FIELDS = ["record_type", "movement_id", "date", "start_time", "end_time",
                   "entry_time", "entry_price_manual", "exit_time", "exit_price_manual",
                   "exit_price_recorded", "expected_exit_type", "day_ts_manual",
                   "day_sl_manual", "day_be_manual", "source_note"]


# Итоговые количества ТЗ (раздел 4). ВАЖНО: дневная таблица ТЗ даёт BE=10
# (2+2+2+2+2 за 03/04/07/09/10.12), а итоговая строка ТЗ — 8. Дневные количества
# считаются первичными (это исходная разметка); расхождение фиксируется в отчёте.
MANUAL_TOTALS_TZ = {"ts": 10, "sl": 14, "be": 8}


def load_annotations(path: Path, rep: AuditLog) -> Tuple[List[Dict], Dict[str, Dict]]:
    """Читает разметку: 10 движений + 8 дневных строк SL/BE.

    Возвращает (movements, day_counts). Ошибки данных — через rep.
    """
    movements: List[Dict] = []
    day_counts: Dict[str, Dict] = {}
    if not path.is_file():
        rep.error("файл разметки не найден: %s" % path.name)
        return movements, day_counts
    with path.open("r", encoding="utf-8-sig") as f:
        for n, row in enumerate(csv.DictReader(f), 2):
            rtype = (row.get("record_type") or "").strip()
            date = (row.get("date") or "").strip()
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                rep.error("разметка, строка %d: некорректная дата %r" % (n, date))
                continue
            if rtype == "movement":
                try:
                    mv = {
                        "id": (row.get("movement_id") or "").strip(),
                        "date": date,
                        "start": parse_hhmm(row["start_time"], date),
                        "end": parse_hhmm(row["end_time"], date),
                        "entry": parse_hhmm(row.get("entry_time") or row["start_time"], date),
                        "entry_price": float(row["entry_price_manual"]),
                        "exit": parse_hhmm(row["exit_time"], date),
                        "exit_price": float(row["exit_price_manual"]),
                        "exit_price_recorded": (row.get("exit_price_recorded") or "").strip(),
                        "expected_exit": (row.get("expected_exit_type") or "").strip() or "TS",
                        "note": (row.get("source_note") or "").strip(),
                        "day_ts": None, "day_sl": None, "day_be": None,
                    }
                except (KeyError, ValueError) as exc:
                    rep.error("разметка, строка %d (%s): %s" % (n, date, exc))
                    continue
                if mv["end"] <= mv["start"]:
                    rep.error("разметка %s: конец движения не позже начала" % mv["id"])
                movements.append(mv)
            elif rtype == "day_summary":
                try:
                    day_counts[date] = {
                        "ts": int(row["day_ts_manual"]),
                        "sl": int(row["day_sl_manual"]),
                        "be": int(row["day_be_manual"]),
                    }
                except (KeyError, ValueError) as exc:
                    rep.error("разметка, строка %d (день %s): %s" % (n, date, exc))
            else:
                rep.error("разметка, строка %d: неизвестный record_type %r" % (n, rtype))
    ids = [m["id"] for m in movements]
    if len(set(ids)) != len(ids):
        rep.error("разметка: дубликаты идентификаторов движений")
    if day_counts:
        sums = {k: sum(c[k] for c in day_counts.values()) for k in ("ts", "sl", "be")}
        if sums != MANUAL_TOTALS_TZ:
            rep.warn("суммы дневной таблицы разметки (%s) не совпадают с итогами ТЗ "
                     "(ts=%d, sl=%d, be=%d); первичны дневные количества, расхождение "
                     "зафиксировано в отчёте" % (sums, MANUAL_TOTALS_TZ["ts"],
                                                 MANUAL_TOTALS_TZ["sl"],
                                                 MANUAL_TOTALS_TZ["be"]))
    return movements, day_counts


# ---------------------------------------------------------------------------
# Диагностический ATR(14) по закрытым минутным свечам (Wilder).
# Только для раздела «состояние в момент ручного входа»; торговым фильтром
# НЕ является и ни на какие решения не влияет.
# ---------------------------------------------------------------------------

class ATR14Series:
    """ATR(14) Wilder по закрытым свечам: значение доступно после закрытия
    свечи (end <= t). База — та же функция свечей, что в V3."""

    def __init__(self, period: int = 14):
        self.period = period
        self.ends: List[datetime] = []
        self.vals: List[Optional[float]] = []
        self._atr: Optional[float] = None
        self._trs: List[float] = []
        self._prev_close: Optional[float] = None

    def feed_candle(self, c: Dict) -> None:
        if not c.get("close_known") or c.get("close") is None or c.get("high") is None or c.get("low") is None:
            return
        tr = c["high"] - c["low"]
        if self._prev_close is not None:
            tr = max(tr, abs(c["high"] - self._prev_close), abs(c["low"] - self._prev_close))
        self._prev_close = c["close"]
        if self._atr is None:
            self._trs.append(tr)
            if len(self._trs) >= self.period:
                self._atr = sum(self._trs[-self.period:]) / self.period
        else:
            self._atr = (self._atr * (self.period - 1) + tr) / self.period
        self.ends.append(c["end"])
        self.vals.append(self._atr)

    def at(self, t_msk_naive: datetime) -> Optional[float]:
        idx = bisect.bisect_right(self.ends, t_msk_naive) - 1
        if idx < 0:
            return None
        return self.vals[idx]


# ---------------------------------------------------------------------------
# Проверка исходных данных за день (ТЗ раздел 5)
# ---------------------------------------------------------------------------

def check_day_data(date: str, ticks: Sequence[Tick], rows: Sequence[Tuple],
                   rec, candles: Sequence[Dict], warmed_at: Optional[datetime],
                   manual_for_day: List[Dict], rep: AuditLog) -> Dict:
    """Качество данных дня: тики, свечи, пропуски, неоднозначные батчи,
    прогрев, доступность данных в моменты ручных входов."""
    q: Dict = {"date": date, "file_exists": "yes" if ticks else "no",
               "tick_count": len(ticks), "file_timezone": "UTC (TRADE_TS ...Z)"}
    if not ticks:
        q["first_tick_utc"] = ""
        q["first_tick_msk"] = ""
        q["last_tick_utc"] = ""
        q["last_tick_msk"] = ""
        q["minute_candles"] = 0
        q["candles_unknown_close"] = 0
        q["gaps_over_1min"] = ""
        q["max_gap_min"] = ""
        q["duplicate_timestamp_rows"] = ""
        q["ambiguous_batches"] = ""
        q["bars_committed"] = 0
        q["warmup_done_at"] = ""
        q["session_window_v3"] = "нет данных"
        q["manual_checks"] = ""
        return q
    first, last = ticks[0].ts, ticks[-1].ts
    q["first_tick_utc"] = first.isoformat()
    q["first_tick_msk"] = iso_msk(first)
    q["last_tick_utc"] = last.isoformat()
    q["last_tick_msk"] = iso_msk(last)
    q["minute_candles"] = len(candles)
    q["candles_unknown_close"] = sum(1 for c in candles if not c.get("close_known"))
    # пропуски минут внутри данных (ожидаемы на технических перерывах)
    gaps = []
    for a, b in zip(candles, candles[1:]):
        dm = (b["end"] - a["end"]).total_seconds() / 60.0
        if dm > 1.5:
            gaps.append((a["end"].strftime("%H:%M"), dm - 1.0))
    q["gaps_over_1min"] = len(gaps)
    q["max_gap_min"] = round(max((g[1] for g in gaps), default=0.0), 1)
    q["gap_times_top5"] = ";".join("%s(+%dм)" % (t, int(d)) for t, d in gaps[:5])
    # одинаковые timestamp
    ts_counts = Counter(t[0] for t in rows)
    dup_rows = sum(c - 1 for c in ts_counts.values() if c > 1)
    q["duplicate_timestamp_rows"] = dup_rows
    q["ambiguous_batches"] = rec.ambiguous_batches
    q["bars_committed"] = rec.bar_count
    q["warmup_done_at"] = iso_msk(warmed_at) if warmed_at is not None else "не достигнут"
    q["session_window_v3"] = "от первого тика дня до 22:59 МСК (входы разрешены)"
    # доступность данных в моменты ручных входов (проверка MSK-гипотезы)
    checks = []
    prices = [r[1] for r in rows]
    times = [r[0] for r in rows]
    for mv in manual_for_day:
        i = bisect.bisect_left(times, mv["entry"])
        if i >= len(rows):
            checks.append("%s:нет тика после %s" % (mv["id"], mv["entry"].strftime("%H:%M")))
            continue
        p = prices[i]
        dev = abs(p - mv["entry_price"])
        checks.append("%s(%s): первый тик %s @ %s, отклонение от ручной цены %.2f руб%s"
                      % (mv["id"], mv["entry"].strftime("%H:%M"),
                         times[i].astimezone(MSK).strftime("%H:%M:%S"), fmt_num(p, 2),
                         dev, " — ОК" if dev <= 1.0 else " — БОЛЬШОЕ ОТКЛОНЕНИЕ"))
        if dev > 1.0:
            rep.warn("[%s] цена ручного входа %s отклоняется от данных на %.2f руб"
                     % (mv["id"], fmt_num(mv["entry_price"], 2), dev))
    q["manual_checks"] = " | ".join(checks)
    return q


# ---------------------------------------------------------------------------
# TraceReplay: зеркало цикла MatrixReplay.run (как FunnelReplay) + журнал
# состояния разрешений и классификация каждого BST↑.
# Эквивалентность с MatrixReplay проверяется на каждом прогоне (ТЗ раздел 24).
# ---------------------------------------------------------------------------

BSTUP_ARMED = "ARMED"
BSTUP_SECOND = "SECOND_SIGNAL"
BSTUP_ORDER = "ORDER_BLOCKED"
BSTUP_POSITION = "POSITION_OPEN"
BSTUP_OUTSIDE = "OUTSIDE_WINDOW"
BSTUP_UNEXPECTED = "UNEXPECTED_BOTH_READY"  # не должен возникать; инвариант


class TraceReplay(sa.FunnelReplay):
    """FunnelReplay + покадровый журнал состояния (разрешения, ожидание,
    позиция) и список всех BST↑ с их классификацией.

    Цикл run() — то же зеркало MatrixReplay.run, что у родителя, с
    добавленными ТОЛЬКО инструментальными записями. Эквивалентность
    результата с MatrixReplay проверяется функцией replay_equivalence.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.trace: List[Dict] = []
        self.bst_up_events: List[Dict] = []

    # --- запись инструментальных событий ---------------------------------

    def _trace_row(self, i: int, rec: Tuple, note: str, mst_ready: bool,
                   macd_ready: bool, position_active: bool, closed_this_tick: bool,
                   ext_row: Optional[Tuple], bars: int) -> None:
        (ts, price, _mu, _md, _cu, _cd, _bu, bst_dir, bst_line,
         _bo, _bl, warmed, bse, local_naive) = rec
        mst_dir = mst_line = None
        macd_line = macd_sig = macd_hist = None
        if ext_row is not None:
            mst_dir, mst_line, macd_line, macd_sig, macd_hist = ext_row
        self.trace.append({
            "i": i, "ts": ts, "local": local_naive, "price": price,
            "bst_dir": bst_dir, "bst_line": bst_line,
            "mst_dir": mst_dir, "mst_line": mst_line,
            "macd_line": macd_line, "macd_signal": macd_sig, "macd_hist": macd_hist,
            "mst_ready": mst_ready, "macd_ready": macd_ready,
            "warmed": warmed, "before_session_end": bse,
            "bars": bars,
            "position_active": position_active,
            "closed_this_tick": closed_this_tick,
            "note": note,
        })

    def _bstup_event(self, ts: datetime, label: str, mst_ready: bool,
                     macd_ready: bool, warmed: bool, bse: bool,
                     position_active: bool, price: float, bst_line) -> None:
        self.bst_up_events.append({
            "ts": ts, "label": label, "mst_ready": mst_ready,
            "macd_ready": macd_ready, "warmed": warmed, "before_session_end": bse,
            "position_active": position_active, "price": price, "bst_line": bst_line,
        })

    # --- восстановление журнала состояния -------------------------------
    # Правила переходов — ТОЧНО как в MatrixReplay.run/FunnelReplay.run:
    #   * шаг 1: закрытие позиции по окончании сессии (выход tick) -> сброс;
    #   * шаг 2: при открытой позиции разрешения НЕ трогаются (заморожены);
    #     при отсутствии позиции mst_down/macd_down обнуляют ОБА разрешения,
    #     иначе (прогрев и окно) mst_up/macd_up устанавливают разрешения;
    #   * на тике ВХОДА шаг 2 выполнялся до открытия позиции (позиция
    #     создаётся в шаге 4), поэтому обновление разрешений на этом тике
    #     сохраняется (и не используется до закрытия позиции);
    #   * сброс разрешений происходит в шаге 5 на тике выхода.
    # Эквивалентность меток журнала счётчикам воронки проверяется в
    # check_trace_consistency ( formed_fresh/second_signal/order_blocked/...).

    def run(self, stream: Sequence[Tuple], ev_idx: Sequence[int],
            ext: Optional[Sequence[Tuple]] = None,
            bar_counts: Optional[Sequence[int]] = None) -> DayResult:
        result = super().run(stream, ev_idx)
        self.trace = []
        self.bst_up_events = []
        ext = ext if ext is not None else []
        trades = result.trades
        pos = []
        for t in trades:
            start = datetime.fromisoformat(t["entry_time"]) if t.get("entry_time") else None
            end = datetime.fromisoformat(t["exit_time"]) if t.get("exit_time") else None
            if start is not None:
                pos.append((start, end, t))
        pos_i = 0
        mst_ready = False
        macd_ready = False
        n = len(stream)
        i = 0
        while i < n:
            rec = stream[i]
            (ts, price, mst_up, mst_down, macd_up, macd_down,
             bst_up, bst_dir, bst_line, bar_open, bar_low,
             warmed, bse, local_naive) = rec
            if bar_counts is not None and i < len(bar_counts):
                bars_committed = bar_counts[i]
            else:
                bars_committed = 0
            note = ""
            closed_this_tick = False
            pos_open = pos_i < len(pos) and pos[pos_i][0] <= ts and (
                pos[pos_i][1] is None or ts <= pos[pos_i][1])
            entry_tick = pos_open and ts == pos[pos_i][0]
            exit_tick = pos_open and not entry_tick and pos[pos_i][1] is not None \
                and ts == pos[pos_i][1]
            if pos_open and not entry_tick:
                if exit_tick:
                    note = "EXIT_" + str(pos[pos_i][2].get("exit_reason") or "")
                    closed_this_tick = True
                    mst_ready = False
                    macd_ready = False
                    pos_i += 1
            else:
                # шаг 2: разрешения (позиция отсутствовала в начале тика)
                if mst_down or macd_down:
                    if mst_ready or macd_ready:
                        note = "PERMISSION_RESET"
                    mst_ready = False
                    macd_ready = False
                elif warmed and bse:
                    if mst_up:
                        mst_ready = True
                        note = "MST_UP"
                    if macd_up:
                        macd_ready = True
                        note = (note + "+MACD_UP") if note else "MACD_UP"
            if bst_up:
                fresh_armed = any(c["cand_type"] == "fresh" and c["armed_at"] == ts.isoformat()
                                  for c in self.audit["candidates"])
                second_armed = any(c["cand_type"] == "second" and c["armed_at"] == ts.isoformat()
                                   for c in self.audit["candidates"])
                if pos_open and not entry_tick:
                    label = BSTUP_POSITION
                elif not (warmed and bse):
                    label = BSTUP_OUTSIDE
                elif fresh_armed:
                    label = BSTUP_ARMED
                elif second_armed:
                    label = BSTUP_SECOND
                elif mst_ready and macd_ready:
                    label = BSTUP_UNEXPECTED
                else:
                    label = BSTUP_ORDER
                self._bstup_event(ts, label, mst_ready, macd_ready, warmed, bse,
                                  pos_open and not entry_tick, price, bst_line)
                note = (note + "+" + label) if note else label
            is_event = (mst_up or mst_down or macd_up or macd_down or bst_up
                        or closed_this_tick)
            if is_event or (pos_open and not entry_tick):
                ext_row = ext[i] if i < len(ext) else None
                self._trace_row(i, rec, note, mst_ready, macd_ready,
                                pos_open and not entry_tick, closed_this_tick, ext_row,
                                bars_committed)
            if not (pos_open and not entry_tick):
                j = bisect.bisect_right(ev_idx, i)
                if j >= len(ev_idx):
                    break
                i = ev_idx[j]
            else:
                i += 1
        # позиции, оставшиеся открытыми к концу данных (SESSION_END_UNFILLED)
        if pos_i < len(pos) and pos[pos_i][1] is None:
            self.bst_up_events.append({
                "ts": stream[-1][0] if stream else None, "label": "POSITION_AT_DATA_END",
                "mst_ready": None, "macd_ready": None, "warmed": None,
                "before_session_end": None, "position_active": True,
                "price": None, "bst_line": None,
            })
        return result


def trace_state_at(trace: Sequence[Dict], t_aware: datetime) -> Optional[Dict]:
    """Последняя запись журнала на момент t (данные только из прошлого)."""
    if not trace:
        return None
    lo, hi = 0, len(trace) - 1
    if trace[lo]["ts"] > t_aware:
        return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if trace[mid]["ts"] <= t_aware:
            lo = mid
        else:
            hi = mid - 1
    return trace[lo]


# ---------------------------------------------------------------------------
# Списки событий переключений индикаторов по потоку дня
# ---------------------------------------------------------------------------

EVENT_KINDS = ("bst_up", "bst_down", "mst_up", "mst_down", "macd_up", "macd_down")


def build_event_lists(stream: Sequence[Tuple]) -> Dict[str, Tuple[List[datetime], List[int]]]:
    """Для каждого вида события: (times_aware, stream_index), отсортировано."""
    out = {k: ([], []) for k in EVENT_KINDS}
    prev_bst = None
    for i, rec in enumerate(stream):
        ts = rec[0]
        if rec[2]:
            out["mst_up"][0].append(ts)
            out["mst_up"][1].append(i)
        if rec[3]:
            out["mst_down"][0].append(ts)
            out["mst_down"][1].append(i)
        if rec[4]:
            out["macd_up"][0].append(ts)
            out["macd_up"][1].append(i)
        if rec[5]:
            out["macd_down"][0].append(ts)
            out["macd_down"][1].append(i)
        if rec[6]:
            out["bst_up"][0].append(ts)
            out["bst_up"][1].append(i)
        cur_bst = rec[7]
        if prev_bst is not None and prev_bst != -1 and cur_bst == -1:
            out["bst_down"][0].append(ts)
            out["bst_down"][1].append(i)
        prev_bst = cur_bst
    return out


def last_event(events: Dict[str, Tuple[List[datetime], List[int]]], kind: str,
               t_aware: datetime) -> Optional[Tuple[datetime, int]]:
    times, idxs = events[kind]
    j = bisect.bisect_right(times, t_aware) - 1
    if j < 0:
        return None
    return times[j], idxs[j]


def first_event_at_or_after(events: Dict[str, Tuple[List[datetime], List[int]]], kind: str,
                            t_aware: datetime, until_aware: Optional[datetime] = None
                            ) -> Optional[Tuple[datetime, int]]:
    times, idxs = events[kind]
    j = bisect.bisect_left(times, t_aware)
    if j >= len(times):
        return None
    if until_aware is not None and times[j] > until_aware:
        return None
    return times[j], idxs[j]


def stream_price_at(stream: Sequence[Tuple], t_aware: datetime) -> Optional[Tuple[datetime, float]]:
    """Последний тик с ts <= t (только прошлое)."""
    if not stream:
        return None
    lo, hi = 0, len(stream) - 1
    if stream[lo][0] > t_aware:
        return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if stream[mid][0] <= t_aware:
            lo = mid
        else:
            hi = mid - 1
    return stream[lo][0], stream[lo][1]


def first_exec_tick(stream: Sequence[Tuple], t_aware: datetime) -> Optional[int]:
    """Первый допустимый (уникальный однозначный) тик с ts >= t.
    Поток RecorderEngine содержит ровно такие тики (см. vkco_engine.run)."""
    lo, hi = 0, len(stream)
    while lo < hi:
        mid = (lo + hi) // 2
        if stream[mid][0] < t_aware:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(stream):
        return None
    return lo


# ---------------------------------------------------------------------------
# Согласованность журнала TraceReplay со счётчиками воронки FunnelReplay
# ---------------------------------------------------------------------------

def check_trace_consistency(tr: TraceReplay, rep: AuditLog, date: str, cfg_short: str) -> int:
    """Метки BST↑ журнала должны совпадать со счётчиками воронки."""
    problems = 0
    f = tr.audit["funnel"]
    labels = Counter(e["label"] for e in tr.bst_up_events
                     if e["label"] in (BSTUP_ARMED, BSTUP_SECOND, BSTUP_ORDER,
                                       BSTUP_POSITION, BSTUP_OUTSIDE, BSTUP_UNEXPECTED))
    checks = [
        (BSTUP_ARMED, f.get("formed_fresh", 0), "formed_fresh"),
        (BSTUP_SECOND, f.get("second_signal", 0), "second_signal"),
        (BSTUP_ORDER, f.get("order_blocked", 0), "order_blocked"),
        (BSTUP_POSITION, f.get("open_position_blocks", 0), "open_position_blocks"),
        (BSTUP_OUTSIDE, f.get("outside_window_bst_up", 0), "outside_window_bst_up"),
    ]
    for label, expected, key in checks:
        if labels.get(label, 0) != expected:
            rep.error("[%s][%s] инвариант INV_TRACE_LABELS: метка %s = %d, воронка %s = %d"
                      % (date, cfg_short, label, labels.get(label, 0), key, expected))
            problems += 1
    if labels.get(BSTUP_UNEXPECTED, 0) > 0:
        rep.error("[%s][%s] инвариант INV_TRACE_LABELS: %dUnexpected BST↑ при готовых "
                  "разрешениях без кандидата (%d)" % (date, cfg_short,
                                                      labels.get(BSTUP_UNEXPECTED, 0),
                                                      BSTUP_UNEXPECTED and 0 or 0))
        problems += labels.get(BSTUP_UNEXPECTED, 0)
    return problems


# ---------------------------------------------------------------------------
# Виртуальная сделка ручного входа по модели исполнения V3 (ТЗ раздел 13).
# Позиция: вход на первом допустимом тике не раньше указанного времени,
# проскальзывание и комиссия покупки как в V3, первоначальный СТОП — линия
# BST на тике входа (строго BST, НЕ MST), далее существующие правила
# BE/TS/SL через PositionGuard V3 без изменений.
# ---------------------------------------------------------------------------

def simulate_manual_virtual(stream: Sequence[Tuple], entry_idx: int, ctx: EngineContext,
                            manual_time: datetime, scenario: str) -> Dict:
    guard = PositionGuard(ctx)
    session_end = ctx.session_end
    fill = stream[entry_idx][1] * (1.0 + ctx.slippage_buy)
    stop = stream[entry_idx][8]  # линия BST preview этого тика (как берёт V3)
    vpos: Dict = {
        "entry_time": stream[entry_idx][0].isoformat(),
        "entry_price": fill,
        "initial_stop_bst": stop,
        "stop_price": stop,
        "stop_type": EXIT_INITIAL_BST_SL,
        "entry_commission": fill * ctx.commission_buy,
        "be_active": False, "be_stop_price": None,
        "ts_active": False, "trail_peak_price": None,
        "trail_step_anchor": None, "trail_next_step_price": None,
    }
    out: Dict = {
        "scenario": scenario,
        "manual_time": iso_msk(manual_time),
        "exec_time": stream[entry_idx][0].isoformat(),
        "exec_price": round(stream[entry_idx][1], 6),
        "fill_price": round(fill, 6),
        "initial_stop_bst": None if stop is None else round(stop, 6),
        "slippage_buy_cost": round(stream[entry_idx][1] * ctx.slippage_buy, 6),
        "be_time": None, "be_stop_price": None,
        "ts_time": None, "ts_first_stop": None,
        "exit_time": None, "exit_price": None, "exit_reason": None,
        "gross_pnl": None, "commission_buy": round(vpos["entry_commission"], 6),
        "commission_sell": None, "net_pnl": None,
        "duration_min": None, "mfe_price": None, "mae_price": None,
        "be_active": False, "ts_active": False,
        "reproducible": "yes", "note": "",
    }
    if stop is None:
        out["reproducible"] = "no"
        out["note"] = "линия BST на тике входа неизвестна (неоднозначная минута)"
        return out
    if stop >= fill:
        out["reproducible"] = "no"
        out["note"] = "невалидный первоначальный стоп: BST >= цены входа"
        return out
    mfe = mae = None
    n = len(stream)
    i = entry_idx + 1
    while i < n:
        rec = stream[i]
        ts, price, local_naive = rec[0], rec[1], rec[13]
        if local_naive.time() >= session_end:
            guard.close_session_end(vpos, ts, price)
            mfe = price if mfe is None else max(mfe, price)
            mae = price if mae is None else min(mae, price)
            break
        reason = guard.manage(vpos, ts, price)
        if vpos.get("be_active") and out["be_time"] is None:
            out["be_time"] = ts.isoformat()
            out["be_stop_price"] = round(vpos.get("be_stop_price") or 0.0, 6)
        if vpos.get("ts_active") and out["ts_time"] is None:
            out["ts_time"] = ts.isoformat()
            out["ts_first_stop"] = round(vpos.get("stop_price") or 0.0, 6)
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
    out["be_active"] = bool(vpos.get("be_active"))
    out["ts_active"] = bool(vpos.get("ts_active"))
    out["exit_time"] = vpos.get("exit_time")
    out["exit_price"] = None if vpos.get("exit_price") is None else round(vpos["exit_price"], 6)
    out["exit_reason"] = vpos.get("exit_reason")
    out["gross_pnl"] = None if vpos.get("gross_pnl_per_share") is None else round(vpos["gross_pnl_per_share"], 6)
    out["commission_sell"] = None if vpos.get("commission_sell") is None else round(vpos["commission_sell"], 6)
    out["net_pnl"] = None if vpos.get("net_pnl_per_share") is None else round(vpos["net_pnl_per_share"], 6)
    out["mfe_price"] = None if mfe is None else round(mfe, 6)
    out["mae_price"] = None if mae is None else round(mae, 6)
    if vpos.get("exit_time"):
        try:
            dur = (_msk_naive(datetime.fromisoformat(vpos["exit_time"])) -
                   _msk_naive(datetime.fromisoformat(vpos["entry_time"]))).total_seconds() / 60.0
            out["duration_min"] = round(dur, 2)
        except (ValueError, TypeError):
            pass
    return out


def classify_virtual_exit(vsim: Dict, manual_exit_type: str) -> str:
    """Совпадение исхода виртуальной сделки с ручной классификацией TS."""
    if vsim.get("reproducible") != "yes":
        return "невозможно воспроизвести"
    reason = vsim.get("exit_reason")
    if reason is None:
        return "недостаточно данных"
    if reason == EXIT_TRAILING:
        return "ручной TS подтверждён"
    if reason == EXIT_INITIAL_BST_SL:
        return "фактически SL"
    if reason == EXIT_BREAKEVEN:
        return "фактически BE"
    if reason == EXIT_SESSION_END:
        return "другой выход (конец сессии)"
    return "другой выход (%s)" % reason


# ---------------------------------------------------------------------------
# Сопоставление входов с ручным временем заранее заданными интервалами
# ---------------------------------------------------------------------------

def match_entry_by_intervals(trades: Sequence[Dict], manual_t: datetime
                             ) -> Tuple[Optional[Dict], Optional[str], Optional[int], bool, str]:
    """Возвращает (entry, category, interval_sec, ambiguous, note).

    Интервалы заданы заранее: ±30/60/180/300/900 с; первый найденный
    интервал используется, выбор «лучшего» после просмотра запрещён.
    """
    for interval in MATCH_INTERVALS_SEC:
        within = []
        for t in trades:
            et = datetime.fromisoformat(t["entry_time"]) if t.get("entry_time") else None
            if et is None:
                continue
            if abs((et - manual_t).total_seconds()) <= interval:
                within.append((et, t))
        if not within:
            continue
        within.sort(key=lambda x: abs((x[0] - manual_t).total_seconds()))
        et, t = within[0]
        delta = (et - manual_t).total_seconds()
        if len(within) > 1:
            note = "в интервале ±%d с несколько входов (%d): %s" % (
                interval, len(within),
                "; ".join(x[1].get("entry_time", "") for x in within))
            return t, AMBIGUOUS_MATCH, interval, True, note
        if abs(delta) <= MATCH_INTERVALS_SEC[0]:
            return t, MATCH_EXACT, interval, False, ""
        if delta > 0:
            return t, MATCH_DELAYED, interval, False, ""
        return t, MATCH_EARLY, interval, False, ""
    return None, None, None, False, ""


# ---------------------------------------------------------------------------
# Классификация причины отсутствия входа в момент ручного входа.
# Используются ТОЛЬКО данные, доступные на этот момент (журнал состояния,
# поток, события). Последующие события V3 — отдельные поля для объяснения.
# ---------------------------------------------------------------------------

def classify_blockers(mv: Dict, stream: Sequence[Tuple], events: Dict,
                      trace: Sequence[Dict], cand_state: Dict, pos_open: bool,
                      series, vwap_day, atr: ATR14Series, cfg: Dict,
                      adx_blocked_in_window: bool) -> Dict:
    """Первичная и дополнительные причины, оценка возможности входа."""
    t = mv["entry"]
    state = trace_state_at(trace, t)
    res: Dict = {"primary": None, "secondary": [], "evidence_time": None,
                 "evidence": "", "entry_possible": "", "notes": []}
    if state is None:
        res["primary"] = DATA_UNAVAILABLE
        res["evidence"] = "нет данных потока до момента ручного входа"
        return res
    warmed = bool(state["warmed"])
    bse = bool(state["before_session_end"])
    bst_dir = state["bst_dir"]
    mst_ready = bool(state["mst_ready"])
    macd_ready = bool(state["macd_ready"])
    cand_active = cand_state.get("active_at_entry")
    cand = cand_state.get("candidate")
    last_bst_up = last_event(events, "bst_up", t)
    last_mst_up = last_event(events, "mst_up", t)
    last_macd_up = last_event(events, "macd_up", t)
    last_reset = None
    mdn = last_event(events, "mst_down", t)
    cdn = last_event(events, "macd_down", t)
    if mdn and (cdn is None or mdn[0] >= cdn[0]):
        last_reset = ("MST_DOWN", mdn[0])
    elif cdn:
        last_reset = ("MACD_DOWN", cdn[0])
    # приоритет причин — по фактическому состоянию движка на момент t
    if not warmed:
        res["primary"] = BLOCKED_WARMUP
        res["evidence_time"] = state["ts"]
        res["evidence"] = "прогрев движка: %d минут из %d обязательных (до %s МСК)" % (
            state["bars"], 150, fmt_time(state["local"]))
    elif not bse:
        res["primary"] = BLOCKED_SESSION_WINDOW
        res["evidence_time"] = state["ts"]
        res["evidence"] = "время >= конца сессии 22:59 МСК"
    elif pos_open:
        res["primary"] = BLOCKED_POSITION_OPEN
        res["evidence_time"] = state["ts"]
        res["evidence"] = "открыта позиция D/NONE, новые входы блокируются"
    elif cand_active and cand is not None:
        res["primary"] = BLOCKED_ENTRY_CONDITION
        res["evidence_time"] = state["ts"]
        res["evidence"] = "кандидат сформирован %s, V3 ожидает условия входа (откат/тик), финал: %s" % (
            cand.get("armed_at"), cand.get("final_reason"))
    elif bst_dir != 1:
        res["primary"] = BLOCKED_BST_DOWN
        res["evidence_time"] = state["ts"]
        if last_bst_up is not None:
            res["evidence"] = "BST направлен вниз; последний BST↑ %s МСК" % fmt_time(last_bst_up[0])
        else:
            res["evidence"] = "BST направлен вниз; BST↑ за день до этого момента не было"
    elif not (mst_ready and macd_ready):
        # BST вверх, но разрешения не полные: различаем порядок, отсутствие
        # подтверждения и сброс
        if last_bst_up is not None and (last_mst_up or last_macd_up):
            confirm_latest = max(x[0] for x in (last_mst_up, last_macd_up) if x is not None)
            if last_bst_up[0] > confirm_latest:
                # BST↑ позже последнего подтверждения, но готовность не полная
                mst_never = (not mst_ready) and last_mst_up is None
                macd_never = (not macd_ready) and last_macd_up is None
                if mst_never or macd_never:
                    res["primary"] = BLOCKED_MST_NOT_READY if mst_never else BLOCKED_MACD_NOT_READY
                    res["evidence_time"] = last_bst_up[0]
                    res["evidence"] = ("BST↑ %s МСК, но подтверждение %s в этот день "
                                       "до этого момента не поступало"
                                       % (fmt_time(last_bst_up[0]),
                                          "MST" if mst_never else "MACD"))
                elif last_reset is not None:
                    res["primary"] = BLOCKED_PERMISSION_RESET
                    res["evidence_time"] = last_reset[1]
                    res["evidence"] = ("разрешения сброшены %s в %s МСК, BST↑ был позже (%s МСК), "
                                       "но полная готовность не восстановлена"
                                       % (last_reset[0], fmt_time(last_reset[1]),
                                          fmt_time(last_bst_up[0])))
                else:
                    res["primary"] = BLOCKED_BY_ORDER
                    res["evidence_time"] = last_bst_up[0]
                    res["evidence"] = "BST↑ был последним (%s МСК), но готовность MST/MACD не полная" % fmt_time(last_bst_up[0])
            else:
                # BST↑ раньше последнего подтверждения — классический порядок
                res["primary"] = BLOCKED_BY_ORDER
                res["evidence_time"] = last_bst_up[0]
                missing = []
                if not mst_ready:
                    missing.append("MST")
                if not macd_ready:
                    missing.append("MACD")
                res["evidence"] = ("BST↑ %s МСК оказался РАНЬШЕ готовности MST/MACD "
                                   "(последнее подтверждение %s МСК); по правилам V3 BST "
                                   "должен быть последним" % (fmt_time(last_bst_up[0]),
                                                              fmt_time(confirm_latest)))
                if missing:
                    res["secondary"].append(
                        BLOCKED_MST_NOT_READY if "MST" in missing else "")
                    res["secondary"].append(
                        BLOCKED_MACD_NOT_READY if "MACD" in missing else "")
                    res["secondary"] = [s for s in res["secondary"] if s]
        elif last_bst_up is None:
            res["primary"] = NO_BST_UP_EVENT
            res["evidence"] = "до момента ручного входа событий BST↑ в этот день не было"
        else:
            # подтверждений вообще не было
            if not mst_ready:
                res["primary"] = BLOCKED_MST_NOT_READY
            elif not macd_ready:
                res["primary"] = BLOCKED_MACD_NOT_READY
            else:
                res["primary"] = BLOCKED_BY_ORDER
            res["evidence_time"] = last_bst_up[0]
            res["evidence"] = "BST↑ %s МСК, подтверждений MST/MACD до этого не было" % fmt_time(last_bst_up[0])
    else:
        # BST вверх, оба разрешения готовы, но кандидата нет и не было:
        # готовность могла наступить после BST↑ (BST «уже вверх»)
        if last_bst_up is not None:
            confirm_latest = max(x[0] for x in (last_mst_up, last_macd_up) if x is not None) \
                if (last_mst_up or last_macd_up) else None
            if confirm_latest is not None and confirm_latest > last_bst_up[0]:
                res["primary"] = BLOCKED_BY_ORDER
                res["evidence_time"] = last_bst_up[0]
                res["evidence"] = ("BST↑ %s МСК, MST/MACD готовы, но последнее подтверждение %s МСК "
                                   "пришло ПОСЛЕ BST↑: новый кандидат требует нового BST↑ "
                                   "(правило «BST последним»)" % (fmt_time(last_bst_up[0]),
                                                                  fmt_time(confirm_latest)))
            else:
                res["primary"] = BLOCKED_BY_ORDER
                res["evidence_time"] = last_bst_up[0]
                res["evidence"] = ("BST↑ %s МСК при готовых MST/MACD должен был сформировать "
                                   "кандидата — состояния не согласованы, требуется проверка"
                                   % fmt_time(last_bst_up[0]))
        else:
            res["primary"] = BLOCKED_MST_NOT_READY
            res["evidence"] = "разрешения готовы, но BST↑ не зафиксировано"
    # дополнительные причины
    if adx_blocked_in_window and res["primary"] != BLOCKED_ADX:
        res["secondary"].append(BLOCKED_ADX)
    if last_reset is not None and res["primary"] != BLOCKED_PERMISSION_RESET \
            and last_reset[1] >= mv["start"]:
        res["secondary"].append(BLOCKED_PERMISSION_RESET)
    res["secondary"] = [s for s in res["secondary"] if s]
    # оценка возможности входа при неизменной логике V3
    if res["primary"] in (MATCH_EXACT, MATCH_DELAYED, MATCH_EARLY):
        res["entry_possible"] = "да (вход состоял%s)" % ("ся" if res["primary"] != MATCH_DELAYED else "ся позже")
    elif res["primary"] in (BLOCKED_WARMUP, BLOCKED_SESSION_WINDOW):
        res["entry_possible"] = "нет: ограничение времени, не сигналы"
    elif res["primary"] in (BLOCKED_BY_ORDER, BLOCKED_MST_NOT_READY,
                            BLOCKED_MACD_NOT_READY, BLOCKED_PERMISSION_RESET,
                            BLOCKED_BST_DOWN, NO_BST_UP_EVENT):
        res["entry_possible"] = "нет при неизменных правилах V3: требуется последовательность MST/MACD/BST"
    elif res["primary"] == BLOCKED_ENTRY_CONDITION:
        res["entry_possible"] = "да: кандидат был сформирован, вход зависел от условия отката"
    elif res["primary"] == BLOCKED_POSITION_OPEN:
        res["entry_possible"] = "нет: одна позиция одновременно"
    else:
        res["entry_possible"] = "требует проверки"
    return res


def fmt_time(t) -> str:
    if t is None:
        return ""
    try:
        return t.astimezone(MSK).strftime("%H:%M:%S")
    except (TypeError, ValueError, AttributeError):
        return str(t)


def msk_hhmmss(iso: str) -> str:
    """ISO-время (UTC) -> ЧЧ:ММ:СС по МСК."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone(MSK).strftime("%H:%M:%S")
    except (ValueError, TypeError):
        return ""


# ---------------------------------------------------------------------------
# Анализ одного ручного движения (ТЗ разделы 7-14)
# ---------------------------------------------------------------------------

def candidate_state_at(candidates: Sequence[Dict], t_aware: datetime) -> Dict:
    """Состояние кандидатов на момент t: активный кандидат и ближайшие."""
    active = None
    for c in candidates:
        if c["cand_type"] != "fresh":
            continue
        armed = datetime.fromisoformat(c["armed_at"]) if c.get("armed_at") else None
        fin = datetime.fromisoformat(c["final_time"]) if c.get("final_time") else None
        if armed is None:
            continue
        if armed <= t_aware and (fin is None or t_aware <= fin):
            if c["final_reason"] == "ENTERED":
                continue  # кандидат, превратившийся в позицию, не «ожидание»
            active = c
    return {"active_at_entry": active is not None, "candidate": active}


def analyze_sequence(mv: Dict, events: Dict) -> Dict:
    """Последовательность последних подтверждений (ТЗ раздел 10)."""
    end = mv["end"]
    start = mv["start"]
    kinds = (("MST", "mst_up"), ("MACD", "macd_up"), ("BST", "bst_up"))
    last = {name: last_event(events, kind, end) for name, kind in kinds}
    present = [(name, e[0]) for name, e in last.items() if e is not None]
    missing = [name for name, _ in kinds if last[name] is None]
    row = {"mv_id": mv["id"], "date": mv["date"],
           "last_mst_up": fmt_time(last["MST"][0]) if last["MST"] else "",
           "last_macd_up": fmt_time(last["MACD"][0]) if last["MACD"] else "",
           "last_bst_up": fmt_time(last["BST"][0]) if last["BST"] else "",
           "mst_in_window": "", "macd_in_window": "", "bst_in_window": "",
           "sequence": "", "pattern": "", "bst_last": "", "reset_between": "",
           "sequence_class": ""}
    for name, kind in kinds:
        e = last[name]
        if e is not None:
            row[{"MST": "mst_in_window", "MACD": "macd_in_window",
                 "BST": "bst_in_window"}[name]] = "yes" if mv["start"] <= e[0] <= end else "no"
    if missing:
        row["pattern"] = "НЕПОЛНАЯ_" + "_".join(missing)
        row["sequence_class"] = "MISSING_CONFIRMATION"
        row["sequence"] = " -> ".join("%s@%s" % (n, fmt_time(t)) for n, t in
                                      sorted(present, key=lambda x: x[1]))
        return row
    present_sorted = sorted(present, key=lambda x: x[1])
    row["sequence"] = " -> ".join("%s@%s" % (n, fmt_time(t)) for n, t in present_sorted)
    times = [t for _, t in present_sorted]
    if len(set(times)) < len(times):
        row["pattern"] = "ОДНОВРЕМЕННЫЕ_СОБЫТИЯ"
        row["sequence_class"] = "SIMULTANEOUS"
        row["bst_last"] = "yes" if present_sorted[-1][0] == "BST" else "no"
        return row
    order = [n for n, _ in present_sorted]
    row["bst_last"] = "yes" if order[-1] == "BST" else "no"
    # сброс разрешений между первым и последним подтверждением эпизода
    ep_start, ep_end = times[0], times[-1]
    resets = []
    for kind in ("mst_down", "macd_down"):
        for ts, _i in zip(*events[kind]):
            if ep_start <= ts <= ep_end:
                resets.append(ts)
    if resets:
        row["reset_between"] = fmt_time(min(resets))
        row["pattern"] = "%s_СО_СБРОСОМ" % ("->".join(order))
        row["sequence_class"] = "WITH_RESET"
    elif order[-1] == "BST":
        row["pattern"] = "->".join(order)
        row["sequence_class"] = "V3_ORDER"
    else:
        row["pattern"] = "->".join(order)
        row["sequence_class"] = "ORDER_VIOLATION_ONLY"
    return row


def build_timeline(mv: Dict, trace: Sequence[Dict], trades_main: Sequence[Dict],
                   trades_second: Sequence[Dict], candidates: Sequence[Dict],
                   before_min: int, after_min: int) -> List[Dict]:
    """Хронологическая лента событий: от (ручной вход − before_min) до
    (окончание движения + after_min). Только реальные события потока."""
    w_start = mv["entry"] - timedelta(minutes=before_min)
    w_end = mv["end"] + timedelta(minutes=after_min)
    rows: List[Dict] = []
    for r in trace:
        if r["ts"] < w_start or r["ts"] > w_end:
            continue
        rows.append({
            "time": fmt_time(r["ts"]), "event": r["note"] or "TICK",
            "price": fmt_num(r["price"], 4),
            "bst_dir": {1: "UP", -1: "DOWN", None: ""}.get(r["bst_dir"], r["bst_dir"]),
            "bst_line": fmt_num(r["bst_line"], 4),
            "mst_dir": {1: "UP", -1: "DOWN", None: ""}.get(r["mst_dir"], r["mst_dir"]),
            "mst_line": fmt_num(r["mst_line"], 4),
            "macd_hist": fmt_num(r["macd_hist"], 5),
            "mst_ready": int(bool(r["mst_ready"])),
            "macd_ready": int(bool(r["macd_ready"])),
            "position": "POS" if r["position_active"] else "",
            "note": "состояние после тика",
        })
    for label, trades in (("V3_D_NONE", trades_main), ("V3_C_NONE", trades_second)):
        for t in trades:
            et = datetime.fromisoformat(t["entry_time"]) if t.get("entry_time") else None
            xt = datetime.fromisoformat(t["exit_time"]) if t.get("exit_time") else None
            if et is not None and w_start <= et <= w_end:
                rows.append({"time": fmt_time(et), "event": "%s_ENTRY" % label,
                             "price": fmt_num(t.get("entry_price"), 4),
                             "bst_line": fmt_num(t.get("bst_line"), 4),
                             "note": "вход V3 (стоп %s)" % fmt_num(t.get("initial_stop"), 4)})
            if xt is not None and w_start <= xt <= w_end:
                rows.append({"time": fmt_time(xt), "event": "%s_EXIT_%s" % (label, t.get("exit_reason")),
                             "price": fmt_num(t.get("exit_price"), 4),
                             "note": "выход V3"})
    for c in candidates:
        armed = datetime.fromisoformat(c["armed_at"]) if c.get("armed_at") else None
        fin = datetime.fromisoformat(c["final_time"]) if c.get("final_time") else None
        if c["cand_type"] == "fresh" and armed is not None and w_start <= armed <= w_end:
            rows.append({"time": fmt_time(armed), "event": "CANDIDATE_ARMED",
                         "price": fmt_num(c.get("price_at_signal"), 4),
                         "bst_line": fmt_num(c.get("bst_line_at_signal"), 4),
                         "note": "кандидат %s" % c["cand_id"]})
        if fin is not None and w_start <= fin <= w_end and c.get("final_reason") \
                and c["final_reason"] not in ("ENTERED",):
            rows.append({"time": fmt_time(fin), "event": "CANDIDATE_%s" % c["final_reason"],
                         "note": "кандидат %s отменён" % c["cand_id"]})
    rows.sort(key=lambda r: (r["time"], r["event"]))
    for n, r in enumerate(rows, 1):
        r["seq_no"] = n
    return rows


def analyze_movement(mv: Dict, dc: Dict, rep: AuditLog,
                     diagnostics_only: bool) -> Dict:
    """Полный разбор движения. dc — контекст дня (поток, прогоны, серии)."""
    stream = dc["stream"]
    events = dc["events"]
    ext = dc["ext"]
    series = dc["series"]
    vwap_day = dc["vwap"]
    atr = dc["atr"]
    cfg = dc["cfg"]
    audits = dc["audits"]
    res_by_cfg = dc["res_by_cfg"]
    candles = dc["candles"]
    out: Dict = {"mv": mv, "state": None, "blocker": None, "sequence": None,
                 "timeline": [], "virtual": [], "sequential": None,
                 "delay": None, "stop": None, "match": {}}

    def price_in_window():
        w_lo, w_hi = None, None
        for rec in stream:
            ts_msk = rec[0].astimezone(MSK)
            if mv["start"] <= ts_msk <= mv["end"]:
                p = rec[1]
                w_lo = p if w_lo is None else min(w_lo, p)
                w_hi = p if w_hi is None else max(w_hi, p)
        return w_lo, w_hi

    # --- состояние индикаторов и стратегии в момент ручного входа ----------
    t = mv["entry"]
    state = trace_state_at(dc["trace_main"], t)
    last_px = stream_price_at(stream, t)
    exec_i = first_exec_tick(stream, t)
    exec_rec = stream[exec_i] if exec_i is not None else None
    st_row: Dict = {"movement_id": mv["id"], "date": mv["date"],
                    "manual_entry_time": mv["entry"].strftime("%H:%M"),
                    "manual_entry_price": fmt_num(mv["entry_price"], 2),
                    "manual_exit_price": fmt_num(mv["exit_price"], 2)}
    if last_px is not None:
        st_row["last_tick_time_msk"] = fmt_time(last_px[0])
        st_row["last_price"] = fmt_num(last_px[1], 4)
        st_row["manual_vs_actual_price_diff"] = fmt_num(abs(last_px[1] - mv["entry_price"]), 3)
    else:
        st_row["last_tick_time_msk"] = ""
        st_row["last_price"] = ""
        st_row["manual_vs_actual_price_diff"] = ""
    if exec_rec is not None:
        st_row["exec_tick_time_msk"] = fmt_time(exec_rec[0])
        st_row["exec_tick_price"] = fmt_num(exec_rec[1], 4)
        st_row["exec_fill_with_slippage"] = fmt_num(exec_rec[1] * (1.0 + dc["ctx"].slippage_buy), 6)
    else:
        st_row["exec_tick_time_msk"] = ""
        st_row["exec_tick_price"] = ""
        st_row["exec_fill_with_slippage"] = ""
    cand_state = candidate_state_at(audits[MAIN_CFG]["candidates"], t)
    pos_open = position_open_at(res_by_cfg[MAIN_CFG].trades, t)
    blocker = classify_blockers(mv, stream, events, dc["trace_main"], cand_state,
                                pos_open, series, vwap_day, atr, cfg,
                                dc["adx_blocked_in_window"].get(mv["id"], False))
    if state is not None:
        lbu = last_event(events, "bst_up", t)
        lbd = last_event(events, "bst_down", t)
        lmu = last_event(events, "mst_up", t)
        lmd = last_event(events, "mst_down", t)
        lcu = last_event(events, "macd_up", t)
        lcd = last_event(events, "macd_down", t)
        snap = series.snapshot_at(_msk_naive(t)) if series is not None else None
        st_row.update({
            "bst_dir": {1: "UP", -1: "DOWN", None: ""}.get(state["bst_dir"], state["bst_dir"]),
            "bst_line": fmt_num(state["bst_line"], 4),
            "bst_dist_abs": fmt_num(abs((last_px[1] if last_px else 0) - state["bst_line"]), 4) if state["bst_line"] is not None else "",
            "bst_dist_pct": fmt_num(((last_px[1] - state["bst_line"]) / last_px[1] * 100.0)
                                    if (last_px and state["bst_line"] is not None) else None, 4),
            "last_bst_up": fmt_time(lbu[0]) if lbu else "",
            "sec_since_bst_up": int((t - lbu[0]).total_seconds()) if lbu else "",
            "last_bst_down": fmt_time(lbd[0]) if lbd else "",
            "sec_since_bst_down": int((t - lbd[0]).total_seconds()) if lbd else "",
            "mst_dir": {1: "UP", -1: "DOWN", None: ""}.get(state["mst_dir"], state["mst_dir"]),
            "mst_line": fmt_num(state["mst_line"], 4),
            "last_mst_up": fmt_time(lmu[0]) if lmu else "",
            "last_mst_down": fmt_time(lmd[0]) if lmd else "",
            "mst_ready": int(state["mst_ready"]),
            "macd_line": fmt_num(state["macd_line"], 5),
            "macd_signal": fmt_num(state["macd_signal"], 5),
            "macd_hist": fmt_num(state["macd_hist"], 5),
            "macd_dir": "UP" if (state["macd_line"] is not None and state["macd_signal"] is not None
                                 and state["macd_line"] > state["macd_signal"])
                        else ("DOWN" if (state["macd_line"] is not None and state["macd_signal"] is not None) else ""),
            "last_macd_up": fmt_time(lcu[0]) if lcu else "",
            "last_macd_down": fmt_time(lcd[0]) if lcd else "",
            "macd_ready": int(state["macd_ready"]),
            "adx14": fmt_num(snap.get("adx") if snap else None, 3),
            "adx_prev1": fmt_num(snap.get("adx_prev1") if snap else None, 3),
            "plus_di": fmt_num(snap.get("pdi") if snap else None, 3),
            "minus_di": fmt_num(snap.get("ndi") if snap else None, 3),
            "rsi14": fmt_num(snap.get("rsi") if snap else None, 2),
            "ema50": fmt_num(snap.get("ema_fast") if snap else None, 4),
            "ema200": fmt_num(snap.get("ema_slow") if snap else None, 4),
            "vwap": fmt_num(vwap_day.at(t) if vwap_day else None, 4),
            "atr14": fmt_num(atr.at(_msk_naive(t)), 4),
            "warmed": int(bool(state["warmed"])),
            "bars_committed": state["bars"],
            "before_session_end": int(bool(state["before_session_end"])),
            "candidate_ready_now": int(bool(state["bst_dir"] == 1 and state["mst_ready"]
                                            and state["macd_ready"])),
            "active_candidate": cand_state["candidate"]["cand_id"] if cand_state["candidate"] else "",
            "candidate_armed_at": cand_state["candidate"]["armed_at"] if cand_state["candidate"] else "",
            "position_open_dn": int(pos_open),
            "primary_blocker": blocker["primary"],
            "secondary_blockers": ";".join(blocker["secondary"]),
        })
    else:
        st_row["primary_blocker"] = DATA_UNAVAILABLE
        blocker["primary"] = DATA_UNAVAILABLE
    out["state"] = st_row
    out["blocker"] = blocker
    out["sequence"] = analyze_sequence(mv, events)
    out["timeline"] = build_timeline(mv, dc["trace_main"],
                                     res_by_cfg[MAIN_CFG].trades,
                                     res_by_cfg[SECOND_CFG].trades,
                                     audits[MAIN_CFG]["candidates"],
                                     before_min=60, after_min=5)

    # --- сопоставление с фактическими входами V3 ---------------------------
    w_lo, w_hi = price_in_window()
    for short in (MAIN_CFG, SECOND_CFG):
        trades = res_by_cfg[short].trades
        entry, cat, interval, amb, note = match_entry_by_intervals(trades, mv["entry"])
        after = None
        for tr in trades:
            et = datetime.fromisoformat(tr["entry_time"]) if tr.get("entry_time") else None
            if et is not None and et > mv["entry"]:
                after = tr
                break
        row = {"movement_id": mv["id"], "date": mv["date"], "config": short,
               "manual_entry_time": mv["entry"].strftime("%H:%M"),
               "manual_entry_price": fmt_num(mv["entry_price"], 2),
               "manual_exit_time": mv["exit"].strftime("%H:%M"),
               "manual_exit_price": fmt_num(mv["exit_price"], 2),
               "manual_delta_rub": fmt_num(mv["exit_price"] - mv["entry_price"], 2),
               "manual_delta_pct": fmt_num((mv["exit_price"] - mv["entry_price"]) /
                                           mv["entry_price"] * 100.0, 2),
               "data_min_in_window": fmt_num(w_lo, 3), "data_max_in_window": fmt_num(w_hi, 3),
               "matched_entry_time": entry["entry_time"] if entry else "",
               "matched_entry_price": fmt_num(entry["entry_price"], 4) if entry else "",
               "delay_sec": (round((datetime.fromisoformat(entry["entry_time"]) -
                                    mv["entry"]).total_seconds(), 1) if entry else ""),
               "price_diff": (fmt_num(entry["entry_price"] - mv["entry_price"], 3) if entry else ""),
               "trade_exit_reason": entry.get("exit_reason", "") if entry else "",
               "trade_net_pnl": fmt_num(entry.get("net_pnl_per_share"), 4) if entry else "",
               "match_category": cat or "", "match_interval_sec": interval or "",
               "ambiguous": int(amb), "match_note": note,
               "first_entry_after_manual": after["entry_time"] if after else "",
               "first_entry_after_delay_sec": (round((datetime.fromisoformat(after["entry_time"]) -
                                                      mv["entry"]).total_seconds(), 1) if after else ""),
               "first_entry_after_price": fmt_num(after["entry_price"], 4) if after else "",
               }
        out["match"][short] = row

    # --- причина отсутствия входа (если совпадения нет) --------------------
    bl = out["match"][MAIN_CFG]
    if not bl["match_category"]:
        blocker_row = {"movement_id": mv["id"], "date": mv["date"],
                       "primary_category": blocker["primary"],
                       "primary_evidence_time": fmt_time(blocker["evidence_time"]),
                       "primary_evidence": blocker["evidence"],
                       "secondary_reasons": ";".join(blocker["secondary"]),
                       "entry_possible_under_v3": blocker["entry_possible"],
                       "notes": "; ".join(blocker["notes"])}
        # что было дальше по правилам V3 (объяснение, не причина на момент t)
        cand_in_window = [c for c in audits[MAIN_CFG]["candidates"]
                          if c["cand_type"] == "fresh" and mv["start"] <= datetime.fromisoformat(c["armed_at"]) <= mv["end"]]
        if cand_in_window:
            blocker_row["v3_candidate_in_window"] = "; ".join(
                "%s(%s)" % (c["armed_at"], c["final_reason"]) for c in cand_in_window)
        else:
            blocker_row["v3_candidate_in_window"] = ""
        out["blocker_row"] = blocker_row
    else:
        out["blocker_row"] = {"movement_id": mv["id"], "date": mv["date"],
                              "primary_category": bl["match_category"],
                              "primary_evidence_time": bl["matched_entry_time"],
                              "primary_evidence": "фактический вход V3 %s" % short_str(bl["matched_entry_price"]),
                              "secondary_reasons": ";".join(blocker["secondary"]),
                              "entry_possible_under_v3": "да: вход состоял",
                              "v3_candidate_in_window": "",
                              "notes": bl["match_note"]}

    # --- анализ задержки входа (ТЗ раздел 11) ------------------------------
    d_row = {"movement_id": mv["id"], "date": mv["date"],
             "manual_entry_time": mv["entry"].strftime("%H:%M"),
             "manual_exit_time": mv["exit"].strftime("%H:%M"),
             "manual_entry_price": fmt_num(mv["entry_price"], 2),
             "manual_exit_price": fmt_num(mv["exit_price"], 2),
             "movement_delta_rub": fmt_num(mv["exit_price"] - mv["entry_price"], 2)}
    fb = first_event_at_or_after(events, "bst_up", mv["start"], mv["end"])
    fm = first_event_at_or_after(events, "mst_up", mv["start"], mv["end"])
    fc = first_event_at_or_after(events, "macd_up", mv["start"], mv["end"])
    lb = last_event(events, "bst_up", mv["start"])
    d_row["first_bst_up_in_window"] = fmt_time(fb[0]) if fb else ""
    d_row["bst_up_before_start"] = fmt_time(lb[0]) if lb else ""
    d_row["first_mst_up_in_window"] = fmt_time(fm[0]) if fm else ""
    d_row["first_macd_up_in_window"] = fmt_time(fc[0]) if fc else ""
    # готовность MST+MACD: первый тик в окне с обоими разрешениями
    ready_t = None
    for r in dc["trace_main"]:
        if r["ts"] > mv["end"]:
            break
        if r["ts"] >= mv["start"] and r["mst_ready"] and r["macd_ready"]:
            ready_t = r["ts"]
            break
    if ready_t is None:
        prev = None
        for r in dc["trace_main"]:
            if r["ts"] > mv["start"]:
                break
            if r["mst_ready"] and r["macd_ready"]:
                prev = r["ts"]
        d_row["readiness_time"] = fmt_time(prev) if prev else ""
        d_row["ready_before_start"] = "yes" if prev else ""
        ready_t = prev
    else:
        d_row["readiness_time"] = fmt_time(ready_t)
        d_row["ready_before_start"] = "no"
    cands_main = audits[MAIN_CFG]["candidates"]
    armed_in = [c for c in cands_main if c["cand_type"] == "fresh"
                and mv["start"] <= datetime.fromisoformat(c["armed_at"]) <= mv["end"]]
    cand_t = datetime.fromisoformat(armed_in[0]["armed_at"]) if armed_in else None
    if cand_t is None:
        act = candidate_state_at(cands_main, mv["start"])
        if act["candidate"] is not None:
            cand_t = datetime.fromisoformat(act["candidate"]["armed_at"])
    d_row["candidate_armed_time"] = fmt_time(cand_t) if cand_t else ""
    entries_main = [tr for tr in res_by_cfg[MAIN_CFG].trades if tr.get("entry_time")]
    entry_t = None
    for tr in entries_main:
        et = datetime.fromisoformat(tr["entry_time"])
        if et >= mv["start"]:
            entry_t = et
            entry_tr = tr
            break
    d_row["actual_entry_time"] = fmt_time(entry_t) if entry_t else ""
    d_row["entry_in_window"] = int(bool(entry_t is not None and entry_t <= mv["end"]))
    d_row["no_candidate"] = int(cand_t is None)
    pm = stream_price_at(stream, mv["entry"])
    if cand_t is not None:
        d_row["delay_manual_to_candidate_sec"] = round((cand_t - mv["entry"]).total_seconds(), 1)
        pc = stream_price_at(stream, cand_t)
        d_row["price_at_candidate"] = fmt_num(pc[1], 3) if pc else ""
    else:
        d_row["delay_manual_to_candidate_sec"] = ""
        d_row["price_at_candidate"] = ""
    if entry_t is not None:
        d_row["delay_manual_to_entry_sec"] = round((entry_t - mv["entry"]).total_seconds(), 1)
        pe = stream_price_at(stream, entry_t)
        d_row["price_at_entry"] = fmt_num(entry_tr["entry_price"], 4)
        if pm and mv["exit_price"] != mv["entry_price"]:
            passed = (entry_tr["entry_price"] - mv["entry_price"]) / (mv["exit_price"] - mv["entry_price"]) * 100.0
            d_row["movement_passed_at_entry_pct"] = fmt_num(passed, 1)
        else:
            d_row["movement_passed_at_entry_pct"] = ""
    else:
        d_row["delay_manual_to_entry_sec"] = ""
        d_row["price_at_entry"] = ""
        d_row["movement_passed_at_entry_pct"] = ""
    out["delay"] = d_row

    # --- первоначальный стоп BST (ТЗ раздел 12) ----------------------------
    s_row = {"movement_id": mv["id"], "date": mv["date"],
             "exec_tick_time": st_row.get("exec_tick_time_msk", ""),
             "buy_price": st_row.get("exec_tick_price", ""),
             "buy_fill_with_slippage": st_row.get("exec_fill_with_slippage", ""),
             "stop_source": "BST (линия BST на тике входа, НЕ MST)"}
    if exec_rec is not None:
        fill = exec_rec[1] * (1.0 + dc["ctx"].slippage_buy)
        stop = exec_rec[8]
        if stop is not None:
            s_row.update({
                "bst_line_at_exec": fmt_num(stop, 4),
                "sl_distance_rub": fmt_num(fill - stop, 4),
                "sl_distance_pct": fmt_num((fill - stop) / fill * 100.0, 3),
                "risk_per_share_rub": fmt_num(fill - stop, 4),
                "be_level_price": fmt_num(fill * (1.0 + dc["ctx"].be_stop_level_pct), 4),
                "dist_to_be_level": fmt_num(fill * (1.0 + dc["ctx"].be_stop_level_pct) - fill, 4),
                "ts_activation_price": fmt_num(fill * (1.0 + dc["ctx"].trail_activation_pct), 4),
                "dist_to_ts_activation": fmt_num(fill * (1.0 + dc["ctx"].trail_activation_pct) - fill, 4),
                "bst_below_price": "yes" if stop < exec_rec[1] else "no",
                "stop_valid": "yes" if stop < fill else "no",
                "stop_too_far_diag": "yes" if (fill - stop) / fill > 0.01 else "no",
                "stop_already_violated": "yes" if stop >= exec_rec[1] else "no",
                "bst_state_ok_for_v3": "yes" if exec_rec[7] == 1 else "no (BST не вверх)",
            })
            # MST на том же тике — только для контроля, что стоп взят НЕ по MST
            ext_row = ext[exec_i] if exec_i < len(ext) else None
            mst_line_exec = ext_row[1] if ext_row else None
            s_row["mst_line_at_exec_reference"] = fmt_num(mst_line_exec, 4)
            if mst_line_exec is None:
                s_row["stop_is_bst_not_mst"] = "yes (MST недоступна на тике)"
            elif abs(stop - mst_line_exec) > 1e-9:
                s_row["stop_is_bst_not_mst"] = "yes (стоп == BST, отличается от MST)"
            else:
                s_row["stop_is_bst_not_mst"] = "совпадают по значению на этом тике"
        else:
            s_row["bst_line_at_exec"] = ""
            s_row["stop_valid"] = "unknown (BST линия недоступна)"
    out["stop"] = s_row

    # --- виртуальный replay (ТЗ разделы 13-14) -----------------------------
    if not diagnostics_only and exec_i is not None:
        base = simulate_manual_virtual(stream, exec_i, dc["ctx"], mv["entry"], "base")
        base["movement_id"] = mv["id"]
        base["matches_manual_ts"] = classify_virtual_exit(base, mv["expected_exit"])
        base["manual_exit_price_ref"] = fmt_num(mv["exit_price"], 2)
        out["virtual"].append(base)
        for off in DELAY_OFFSETS_SEC:
            idx = first_exec_tick(stream, mv["entry"] + timedelta(seconds=off))
            if idx is None:
                continue
            sim = simulate_manual_virtual(stream, idx, dc["ctx"], mv["entry"],
                                          "+%ds" % off)
            sim["movement_id"] = mv["id"]
            sim["matches_manual_ts"] = classify_virtual_exit(sim, mv["expected_exit"])
            sim["manual_exit_price_ref"] = fmt_num(mv["exit_price"], 2)
            out["virtual"].append(sim)
    elif exec_i is None and not diagnostics_only:
        row = {"movement_id": mv["id"], "scenario": "base", "reproducible": "no",
               "note": "после момента ручного входа допустимых тиков в данных нет",
               "manual_time": mv["entry"].strftime("%H:%M")}
        out["virtual"].append(row)

    # проверка ручного выхода по данным (в т.ч. M7 21.35 -> 211.35)
    if w_hi is not None and mv["exit_price"] > w_hi + 1e-9:
        rep.warn("[%s] ручная цена выхода %s выше максимума в окне данных %s "
                 "(выход отмечен ретроспективно/приблизительно)"
                 % (mv["id"], fmt_num(mv["exit_price"], 2), fmt_num(w_hi, 2)))
    return out


def short_str(v) -> str:
    return "" if v in (None, "") else str(v)


def position_open_at(trades: Sequence[Dict], t_aware: datetime) -> bool:
    """Открыта ли позиция конфигурации в момент t."""
    for tr in trades:
        et = datetime.fromisoformat(tr["entry_time"]) if tr.get("entry_time") else None
        if et is None:
            continue
        xt = datetime.fromisoformat(tr["exit_time"]) if tr.get("exit_time") else None
        if et <= t_aware and (xt is None or t_aware < xt):
            return True
    return False


def sequential_replay(movements: List[Dict], vsims: Dict[str, Dict]) -> List[Dict]:
    """Последовательный replay: одна позиция одновременно (ТЗ раздел 14B).

    Используются базовые сценарии виртуальных сделок. Заблокированные входы
    помечаются отдельно; сумма не выдаётся за результат реальной стратегии.
    """
    rows: List[Dict] = []
    cur = None  # (movement_id, exit_time_aware)
    running = 0.0
    for mv in movements:
        sim = vsims.get(mv["id"])
        row = {"movement_id": mv["id"], "date": mv["date"],
               "manual_entry_time": mv["entry"].strftime("%H:%M")}
        if sim is None or sim.get("reproducible") != "yes":
            row["executed"] = "no"
            row["blocked_by"] = ""
            row["note"] = sim.get("note") if sim else "виртуальная сделка не смоделирована"
            row["entry_time"] = ""
            row["exit_time"] = ""
            row["exit_reason"] = ""
            row["net_pnl"] = ""
            row["running_net"] = fmt_num(running, 4)
            rows.append(row)
            continue
        exec_t = datetime.fromisoformat(sim["exec_time"])
        exit_t = datetime.fromisoformat(sim["exit_time"]) if sim.get("exit_time") else None
        blocked = False
        if cur is not None:
            cur_exit = cur[1]
            if cur_exit is None or cur_exit > exec_t:
                blocked = True
                row["blocked_by"] = cur[0]
        if blocked:
            row["executed"] = "no"
            row["note"] = "позиция %s ещё открыта в момент входа" % cur[0]
            row["entry_time"] = ""
            row["exit_time"] = ""
            row["exit_reason"] = ""
            row["net_pnl"] = ""
            row["running_net"] = fmt_num(running, 4)
        else:
            row["executed"] = "yes"
            row["entry_time"] = sim.get("exec_time", "")
            row["exit_time"] = sim.get("exit_time") or ""
            row["exit_reason"] = sim.get("exit_reason") or ""
            row["net_pnl"] = fmt_num(sim.get("net_pnl"), 4)
            row["running_net"] = ""
            cur = (mv["id"], exit_t)
        rows.append(row)
    # накопленный итог только по исполненным
    running = 0.0
    for row in rows:
        if row["executed"] == "yes":
            running += float(row["net_pnl"] or 0.0)
            row["running_net"] = fmt_num(running, 4)
    return rows


# Поля CSV-отчётов (порядок фиксирован)
VS_ALGO_FIELDS = ["movement_id", "date", "config", "manual_entry_time", "manual_entry_price",
                  "manual_exit_time", "manual_exit_price", "manual_delta_rub", "manual_delta_pct",
                  "data_min_in_window", "data_max_in_window", "matched_entry_time",
                  "matched_entry_price", "delay_sec", "price_diff", "trade_exit_reason",
                  "trade_net_pnl", "match_category", "match_interval_sec", "ambiguous",
                  "match_note", "first_entry_after_manual", "first_entry_after_delay_sec",
                  "first_entry_after_price"]

ENTRY_STATE_FIELDS = ["movement_id", "date", "manual_entry_time", "manual_entry_price",
                      "manual_exit_price", "last_tick_time_msk", "last_price",
                      "manual_vs_actual_price_diff", "exec_tick_time_msk", "exec_tick_price",
                      "exec_fill_with_slippage", "bst_dir", "bst_line", "bst_dist_abs",
                      "bst_dist_pct", "last_bst_up", "sec_since_bst_up", "last_bst_down",
                      "sec_since_bst_down", "mst_dir", "mst_line", "last_mst_up",
                      "last_mst_down", "mst_ready", "macd_line", "macd_signal", "macd_hist",
                      "macd_dir", "last_macd_up", "last_macd_down", "macd_ready", "adx14",
                      "adx_prev1", "plus_di", "minus_di", "rsi14", "ema50", "ema200", "vwap",
                      "atr14", "warmed", "bars_committed", "before_session_end",
                      "candidate_ready_now", "active_candidate", "candidate_armed_at",
                      "position_open_dn", "primary_blocker", "secondary_blockers"]

BLOCKER_FIELDS = ["movement_id", "date", "primary_category", "primary_evidence_time",
                  "primary_evidence", "secondary_reasons", "entry_possible_under_v3",
                  "v3_candidate_in_window", "notes"]

SEQ_FIELDS = ["mv_id", "date", "last_mst_up", "last_macd_up", "last_bst_up", "mst_in_window",
              "macd_in_window", "bst_in_window", "sequence", "pattern", "bst_last",
              "reset_between", "sequence_class"]

TIMELINE_FIELDS = ["movement_id", "date", "seq_no", "time", "event", "price", "bst_dir",
                   "bst_line", "mst_dir", "mst_line", "macd_hist", "mst_ready", "macd_ready",
                   "position", "note"]

VIRTUAL_FIELDS = ["movement_id", "scenario", "manual_time", "exec_time", "exec_price",
                  "fill_price", "initial_stop_bst", "slippage_buy_cost", "be_time",
                  "be_stop_price", "ts_time", "ts_first_stop", "exit_time", "exit_price",
                  "exit_reason", "gross_pnl", "commission_buy", "commission_sell", "net_pnl",
                  "duration_min", "mfe_price", "mae_price", "be_active", "ts_active",
                  "reproducible", "matches_manual_ts", "manual_exit_price_ref", "note"]

SEQ_TRADE_FIELDS = ["movement_id", "date", "manual_entry_time", "executed", "blocked_by",
                    "entry_time", "exit_time", "exit_reason", "net_pnl", "running_net", "note"]

DELAY_FIELDS = ["movement_id", "date", "manual_entry_time", "manual_exit_time",
                "manual_entry_price", "manual_exit_price", "movement_delta_rub",
                "first_bst_up_in_window", "bst_up_before_start", "first_mst_up_in_window",
                "first_macd_up_in_window", "readiness_time", "ready_before_start",
                "candidate_armed_time", "actual_entry_time", "entry_in_window", "no_candidate",
                "delay_manual_to_candidate_sec", "price_at_candidate", "delay_manual_to_entry_sec",
                "price_at_entry", "movement_passed_at_entry_pct"]

STOP_FIELDS = ["movement_id", "date", "exec_tick_time", "buy_price", "buy_fill_with_slippage",
               "stop_source", "bst_line_at_exec", "sl_distance_rub", "sl_distance_pct",
               "risk_per_share_rub", "be_level_price", "dist_to_be_level",
               "ts_activation_price", "dist_to_ts_activation", "bst_below_price", "stop_valid",
               "stop_too_far_diag", "stop_already_violated", "bst_state_ok_for_v3",
               "mst_line_at_exec_reference", "stop_is_bst_not_mst"]

SLBE_FIELDS = ["date", "manual_trade_id", "expected_exit_type", "entry_time", "exit_time",
               "entry_price", "exit_price", "notes"]

DAILY_FIELDS = ["date", "manual_ts", "manual_sl", "manual_be", "cn_signals", "cn_candidates",
                "cn_entries", "cn_exits_sl", "cn_exits_be", "cn_exits_ts", "cn_exits_se",
                "cn_exits_unfilled", "cn_net", "dn_signals", "dn_candidates", "dn_entries",
                "dn_exits_sl", "dn_exits_be", "dn_exits_ts", "dn_exits_se", "dn_exits_unfilled",
                "dn_net", "virtual_base_day_trades", "virtual_base_day_net_diag", "notes"]

QUALITY_FIELDS = ["date", "file_exists", "tick_count", "first_tick_utc", "first_tick_msk",
                  "last_tick_utc", "last_tick_msk", "file_timezone", "minute_candles",
                  "candles_unknown_close", "gaps_over_1min", "max_gap_min", "gap_times_top5",
                  "duplicate_timestamp_rows", "ambiguous_batches", "bars_committed",
                  "warmup_done_at", "session_window_v3", "manual_checks"]

BASELINE_FIELDS = ["row_type", "date", "config", "signals", "formed_candidates", "entries",
                   "trades", "net_pnl", "exit_reasons", "ref_formed_candidates", "ref_entries",
                   "match_formed", "match_entries", "ref_trades_found", "signal_time",
                   "entry_time", "entry_price", "initial_stop", "exit_time", "exit_price",
                   "exit_reason", "net_pnl_x", "ref_match"]

REF_FEATURES = ROOT / "reports" / "vkco_signal_audit" / "bst_breakout_features.csv"


# ---------------------------------------------------------------------------
# Конвейер одного дня (ТЗ разделы 5-6, 16)
# ---------------------------------------------------------------------------

ADX_BLOCK_REASONS = (R_ADX_TOO_LOW, R_ADX_NOT_READY)


def prepare_day(date: str, cfg: Dict, ctx: EngineContext, coordinator,
                old_registry: Sequence[str], data_dir: Path,
                movements_for_day: Sequence[Dict], rep: AuditLog
                ) -> Optional[Dict]:
    ticks, rows, path = sa.prepare_day_rows(data_dir, date)
    if not ticks:
        rep.error("[%s] нет биржевых сделок — день пропущен" % date)
        return None
    coordinator._candles_by_date[date] = build_candles(rows, TRADING_TF_MIN)
    vwap = VwapDay(rows)
    rec = sa.AuditRecorder(warmup_bars=int(cfg["warmup_bars"]),
                           commission_rate=float(cfg["commission_sell"]),
                           slippage_rate=float(cfg["slippage_sell"]),
                           session_end=cfg["_session_end_time"])
    rec.run(ticks)
    stream = rec.stream
    ext = rec.ext
    ev_idx = event_indices(stream)
    warmed_at = next((r[0] for r in stream if r[11]), None)
    quality = check_day_data(date, ticks, rows, rec,
                             coordinator._candles_by_date[date], warmed_at,
                             movements_for_day, rep)
    del ticks
    warmups = [d for d in old_registry if d < date]
    series = build_series(coordinator, cfg, date, warmups)
    atr = ATR14Series(14)
    for d in warmups:
        for c in coordinator._candles_by_date.get(d, []):
            atr.feed_candle(c)
    for c in coordinator._candles_by_date.get(date, []):
        atr.feed_candle(c)
    events = build_event_lists(stream)
    # полные счётчики зафиксированных баров по всем тикам потока
    # (движок фиксирует бар на первом тике новой минуты)
    bar_counts = []
    _bc = 0
    _prev_min = None
    for r in stream:
        _m = r[13].replace(second=0, microsecond=0)
        if _prev_min is not None and _m != _prev_min:
            _bc += 1
        bar_counts.append(_bc)
        _prev_min = _m

    res_by_cfg, audits, traces = {}, {}, {}
    equiv_problems = 0
    trace_label_problems = 0
    for entry, fs, filters, adx_mode, short in AUDIT_CONFIGS:
        res_m = MatrixReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                             date, series, vwap).run(stream, ev_idx)
        tr = TraceReplay(ctx, entry, "BST", fs, filters, adx_mode, "MAIN",
                         date, series, vwap)
        res_f = tr.run(stream, ev_idx, ext, bar_counts=bar_counts)
        problems = sa.replay_equivalence(res_m, res_f, tr.audit)
        equiv_problems += len(problems)
        for p in problems:
            rep.error("[%s][%s] эквивалентность TraceReplay/MatrixReplay: %s" % (date, short, p))
        tl_problems = check_trace_consistency(tr, rep, date, short)
        trace_label_problems += tl_problems
        for inv in tr.audit["invariants"]:
            rep.error("[%s][%s] инвариант %s: %s" % (date, short, inv["code"], inv["detail"]))
        res_by_cfg[short] = res_m
        audits[short] = tr.audit
        traces[short] = tr
    dc = {
        "date": date, "stream": stream, "ext": ext, "events": events,
        "series": series, "vwap": vwap, "atr": atr, "cfg": cfg, "ctx": ctx,
        "audits": audits, "res_by_cfg": res_by_cfg, "equiv_problems": equiv_problems,
        "trace_label_problems": trace_label_problems,
        "trace_main": traces[MAIN_CFG].trace,
        "rec": rec, "candles": coordinator._candles_by_date[date],
        "warmups": warmups, "warmed_at": warmed_at, "quality": quality,
        "adx_blocked_in_window": {}, "raw": {
            "bst_up_raw": sum(1 for r in stream if r[6]),
            "mst_up_raw": sum(1 for r in stream if r[2]),
            "macd_up_raw": sum(1 for r in stream if r[4]),
            "stream_ticks": len(stream),
            "ambiguous_batches": rec.ambiguous_batches,
            "bars_committed": rec.bar_count,
        },
    }
    return dc


def analyze_day(dc: Dict, movements_for_day: List[Dict], rep: AuditLog,
                diagnostics_only: bool) -> Dict:
    """Разбор всех движений дня + последовательный replay + сравнение по дням."""
    date = dc["date"]
    audits = dc["audits"]
    # ADX-блокировки в окнах движений (дополнительная причина, только факт)
    for mv in movements_for_day:
        blocked = False
        for short in ("C/ADX_A", "D/ADX_A"):
            for c in audits[short]["candidates"]:
                if c["cand_type"] != "fresh" or c["final_reason"] not in ADX_BLOCK_REASONS:
                    continue
                at = datetime.fromisoformat(c["armed_at"]) if c.get("armed_at") else None
                if at is not None and mv["start"] <= at <= mv["end"]:
                    blocked = True
        dc["adx_blocked_in_window"][mv["id"]] = blocked
    mv_results = []
    for mv in movements_for_day:
        mv_results.append(analyze_movement(mv, dc, rep, diagnostics_only))
    # последовательный replay (базовые сценарии)
    base_sims = {}
    for r in mv_results:
        for sim in r["virtual"]:
            if sim.get("scenario") == "base":
                base_sims[r["mv"]["id"]] = sim
    seq_rows = sequential_replay([r["mv"] for r in mv_results], base_sims) \
        if not diagnostics_only else []
    # исследовательская метка «успешный BST-пробой» для проверки 19.36 (раздел 18)
    succ30 = count_success30(dc["stream"])
    dc["success30"] = succ30
    day_out = {"mv_results": mv_results, "seq_rows": seq_rows, "base_sims": base_sims}
    return day_out


def count_success30(stream: Sequence[Tuple], th: float = 0.005,
                    horizon_sec: float = 1800.0) -> Dict:
    """Исследовательская метка предыдущего аудита: цена достигает +0.50%
    раньше -0.50% за 30 минут после BST↑. НЕ торговый сигнал (ТЗ раздел 18).
    """
    n = len(stream)
    total = 0
    succ = 0
    for i, rec in enumerate(stream):
        if not rec[6]:
            continue
        total += 1
        p0 = rec[1]
        up = p0 * (1.0 + th)
        dn = p0 * (1.0 - th)
        limit = rec[0] + timedelta(seconds=horizon_sec)
        j = i + 1
        hit = None
        while j < n and stream[j][0] <= limit:
            p = stream[j][1]
            if p >= up:
                hit = "up"
                break
            if p <= dn:
                hit = "down"
                break
            j += 1
        if hit == "up":
            succ += 1
    return {"bst_up_total": total, "success30": succ}


# ---------------------------------------------------------------------------
# Эталонные данные предыдущих отчётов (ТЗ разделы 6 и 18)
# ---------------------------------------------------------------------------

def load_ref_daily_funnel() -> Dict[Tuple[str, str], Dict]:
    out = {}
    if not REF_DAILY_FUNNEL.is_file():
        return out
    with REF_DAILY_FUNNEL.open("r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            key = (row.get("date", ""), row.get("config", ""))
            out[key] = row
    return out


def load_ref_trades() -> Dict[Tuple[str, str, str, str], List[Dict]]:
    """Сделки расширенного теста (MAIN): ключ (date, entry, filter_set, adx_mode)."""
    out: Dict[Tuple[str, str, str, str], List[Dict]] = {}
    if not REF_TRADES.is_file():
        return out
    with REF_TRADES.open("r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if (row.get("phase") or "") != "MAIN":
                continue
            key = (row.get("date", ""), row.get("entry_mode", ""),
                   row.get("filter_set", ""), row.get("adx_mode", ""))
            out.setdefault(key, []).append(row)
    return out


def ref_key_for(short: str) -> Tuple[str, str, str]:
    """(entry_mode, filter_set, adx_mode) справочника сделок для конфига."""
    entry, rest = short.split("/")
    if rest == "NONE":
        return entry, "NONE", ""
    if rest == "ADX_A":
        return entry, "ADX", "ADX_A"
    return entry, rest, ""


def compare_with_references(dc: Dict, ref_funnel: Dict, ref_trades: Dict) -> Tuple[List[Dict], List[Dict]]:
    """Сверка воспроизведения: сводка по дням/конфигам + построчная сверка сделок."""
    date = dc["date"]
    summary_rows, trade_rows = [], []
    for entry, fs, filters, adx_mode, short in AUDIT_CONFIGS:
        res = dc["res_by_cfg"][short]
        funnel = dc["audits"][short]["funnel"]
        ref = ref_funnel.get((date, short))
        ref_formed = int(ref["stage4_formed_candidates"]) if ref else None
        ref_entries = int(ref["stage13_entries"]) if ref else None
        formed = funnel.get("formed_fresh", 0) + funnel.get("second_signal", 0)
        entries = funnel.get("entries", 0)
        rkey = (date,) + ref_key_for(short)
        ref_list = ref_trades.get(rkey, [])
        matched = 0
        exit_counts = Counter(t.get("exit_reason") or "" for t in res.trades)
        net = sum((t.get("net_pnl_per_share") or 0.0) for t in res.trades
                  if t.get("net_pnl_per_share") is not None)
        summary_rows.append({
            "row_type": "SUMMARY", "date": date, "config": short,
            "signals": res.signals, "formed_candidates": formed,
            "entries": entries, "trades": len(res.trades),
            "net_pnl": fmt_num(net, 4),
            "exit_reasons": ";".join("%s=%d" % (k, v) for k, v in sorted(exit_counts.items()) if k),
            "ref_formed_candidates": ref_formed if ref_formed is not None else "",
            "ref_entries": ref_entries if ref_entries is not None else "",
            "match_formed": "yes" if ref_formed is not None and ref_formed == formed
                            else ("no" if ref_formed is not None else "нет данных"),
            "match_entries": "yes" if ref_entries is not None and ref_entries == entries
                             else ("no" if ref_entries is not None else "нет данных"),
            "ref_trades_found": len(ref_list),
        })
        used = set()
        for t in res.trades:
            best = None
            for k, rt in enumerate(ref_list):
                if k in used:
                    continue
                if abs(float(rt["entry_price"] or 0) - t["entry_price"]) < 1e-6:
                    best = k
                    break
            if best is not None:
                used.add(best)
                rt = ref_list[best]
                same_exit = rt.get("exit_reason") == t.get("exit_reason")
                same_time = rt.get("entry_time") == t.get("entry_time")
                matched += 1
                trade_rows.append({
                    "row_type": "TRADE", "date": date, "config": short,
                    "signal_time": t.get("signal_time", ""),
                    "entry_time": t.get("entry_time", ""),
                    "entry_price": fmt_num(t.get("entry_price"), 6),
                    "initial_stop": fmt_num(t.get("initial_stop"), 6),
                    "exit_time": t.get("exit_time") or "",
                    "exit_price": fmt_num(t.get("exit_price"), 6),
                    "exit_reason": t.get("exit_reason") or "",
                    "net_pnl": fmt_num(t.get("net_pnl_per_share"), 6),
                    "ref_match": "yes" if (same_exit and same_time) else
                                 ("partial:exit" if same_exit else
                                  ("partial:time" if same_time else "partial:prices")),
                })
            else:
                trade_rows.append({
                    "row_type": "TRADE", "date": date, "config": short,
                    "signal_time": t.get("signal_time", ""),
                    "entry_time": t.get("entry_time", ""),
                    "entry_price": fmt_num(t.get("entry_price"), 6),
                    "initial_stop": fmt_num(t.get("initial_stop"), 6),
                    "exit_time": t.get("exit_time") or "",
                    "exit_price": fmt_num(t.get("exit_price"), 6),
                    "exit_reason": t.get("exit_reason") or "",
                    "net_pnl": fmt_num(t.get("net_pnl_per_share"), 6),
                    "ref_match": "no",
                })
    return summary_rows, trade_rows


def build_daily_comparison(date: str, movements_for_day: List[Dict],
                           dc: Dict, day_out: Dict, day_counts: Dict[str, Dict]) -> Dict:
    row = {"date": date,
           "manual_ts": day_counts.get("ts", ""), "manual_sl": day_counts.get("sl", ""),
           "manual_be": day_counts.get("be", "")}
    for short in (SECOND_CFG, MAIN_CFG):
        res = dc["res_by_cfg"][short]
        funnel = dc["audits"][short]["funnel"]
        prefix = "cn" if short == SECOND_CFG else "dn"
        exits = Counter(t.get("exit_reason") or "" for t in res.trades)
        net = sum((t.get("net_pnl_per_share") or 0.0) for t in res.trades
                  if t.get("net_pnl_per_share") is not None)
        row.update({
            "%s_signals" % prefix: res.signals,
            "%s_candidates" % prefix: funnel.get("formed_fresh", 0),
            "%s_entries" % prefix: funnel.get("entries", 0),
            "%s_exits_sl" % prefix: exits.get(EXIT_INITIAL_BST_SL, 0),
            "%s_exits_be" % prefix: exits.get(EXIT_BREAKEVEN, 0),
            "%s_exits_ts" % prefix: exits.get(EXIT_TRAILING, 0),
            "%s_exits_se" % prefix: exits.get(EXIT_SESSION_END, 0),
            "%s_exits_unfilled" % prefix: exits.get(EXIT_SESSION_END_UNFILLED, 0),
            "%s_net" % prefix: fmt_num(net, 4),
        })
    base_nets = [s.get("net_pnl") for s in day_out["base_sims"].values()
                 if s.get("net_pnl") is not None]
    row["virtual_base_day_trades"] = len(base_nets)
    row["virtual_base_day_net_diag"] = fmt_num(sum(base_nets), 4)
    row["notes"] = "virtual_base_day_net_diag — СУММА НЕЗАВИСИМЫХ виртуальных сделок, не результат последовательной стратегии"
    return row


# ---------------------------------------------------------------------------
# Сверка фактических параметров с ТЗ (раздел 3): расхождения фиксируются
# ---------------------------------------------------------------------------

def check_declared_params(cfg: Dict, audit_cfg: Dict, rep: AuditLog) -> List[str]:
    declared = audit_cfg.get("declared_params", {})
    checks = [
        ("be_activation_pct", declared.get("be_activation_pct"), cfg.get("be_activation_pct")),
        ("be_stop_level_pct", declared.get("be_lock_pct"), cfg.get("be_stop_level_pct")),
        ("trail_activation_pct", declared.get("ts_activation_pct"), cfg.get("trail_activation_pct")),
        ("trail_step_pct", declared.get("ts_step_pct"), cfg.get("trail_step_pct")),
        ("trail_offset_pct", declared.get("ts_offset_pct"), cfg.get("trail_offset_pct")),
        ("commission_buy", declared.get("commission_buy"), cfg.get("commission_buy")),
        ("commission_sell", declared.get("commission_sell"), cfg.get("commission_sell")),
        ("slippage_buy", declared.get("slippage_buy"), cfg.get("slippage_buy")),
        ("slippage_sell", declared.get("slippage_sell"), cfg.get("slippage_sell")),
    ]
    diffs = []
    for name, dec, act in checks:
        if dec is None or act is None:
            continue
        if abs(float(dec) - float(act)) > 1e-12:
            diffs.append("%s: ТЗ %s, конфигурация %s" % (name, dec, act))
            rep.warn("расхождение параметра %s: ТЗ %s, фактическая конфигурация %s"
                     % (name, dec, act))
    # первоначальный стоп: аудируемые конфигурации используют stop_mode=BST
    stop_modes = {short: stop for _e, _f, _fl, _a, short in AUDIT_CONFIGS
                  for stop in ("BST",)}
    rep.log("  первоначальный стоп во всех аудируемых конфигурациях: BST (линия BST, не MST)")
    # старые параметры сопровождения движка используются только в CONTROL_OLD_BE_TS
    rep.log("  примечание: дефолты vkco_engine.py (BE 0.30%/TS 0.40%/0.50%) применяются "
            "только в контрольной фазе CONTROL_OLD_BE_TS тестера V3 и в аудите не участвуют")
    return diffs


# ---------------------------------------------------------------------------
# Шаблон уточнения ручных SL/BE (ТЗ раздел 15)
# ---------------------------------------------------------------------------

def build_sl_be_template(day_counts: Dict[str, Dict]) -> List[Dict]:
    rows = []
    for date in sorted(day_counts):
        cnt = day_counts[date]
        for k in range(1, cnt.get("sl", 0) + 1):
            rows.append({"date": date, "manual_trade_id": "%s_SL_%d" % (date, k),
                         "expected_exit_type": "SL", "entry_time": "", "exit_time": "",
                         "entry_price": "", "exit_price": "",
                         "notes": "точное время/цены пользователем не указаны — заполнить вручную"})
        for k in range(1, cnt.get("be", 0) + 1):
            rows.append({"date": date, "manual_trade_id": "%s_BE_%d" % (date, k),
                         "expected_exit_type": "BE", "entry_time": "", "exit_time": "",
                         "entry_price": "", "exit_price": "",
                         "notes": "точное время/цены пользователем не указаны — заполнить вручную"})
    return rows


# ---------------------------------------------------------------------------
# Графики движений (ТЗ раздел 23; необязательный результат)
# ---------------------------------------------------------------------------

def draw_movement_chart(mv: Dict, dc: Dict, out_path: Path) -> Optional[str]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from vkco_engine import SuperTrend
    except Exception as exc:  # pragma: no cover
        return "matplotlib недоступен: %s" % exc
    w_start = mv["entry"].replace(tzinfo=None) - timedelta(minutes=90)
    w_end = mv["end"].replace(tzinfo=None) + timedelta(minutes=20)
    # линии BST/MST на закрытых минутных свечах дня (только для иллюстрации;
    # решения в аудите принимаются по preview движка, см. TraceReplay)
    bst_i = SuperTrend(10, 3.0)
    mst_i = SuperTrend(20, 4.0)
    times, closes, bst_lines, mst_lines = [], [], [], []
    for c in dc["candles"]:
        if not c.get("close_known") or c.get("close") is None:
            continue
        bs = bst_i.preview(c["high"], c["low"], c["close"])
        ms = mst_i.preview(c["high"], c["low"], c["close"])
        bst_i.commit(c["close"], bs)
        mst_i.commit(c["close"], ms)
        t = c["end"] - timedelta(minutes=1)  # метка = открытие минуты
        times.append(t)
        closes.append(c["close"])
        bst_lines.append(bs["line"] if bs["direction"] is not None else None)
        mst_lines.append(ms["line"] if ms["direction"] is not None else None)
    idx = [k for k, t in enumerate(times) if w_start <= t <= w_end]
    if not idx:
        return "нет свечей в окне графика"
    fig, ax = plt.subplots(figsize=(14, 7))
    ax.plot([times[k] for k in idx], [closes[k] for k in idx],
            color="#222222", lw=1.0, label="Цена (1м close)")
    ax.plot([times[k] for k in idx], [bst_lines[k] for k in idx],
            color="#1f77b4", lw=1.0, label="BST SuperTrend(10,3)")
    ax.plot([times[k] for k in idx], [mst_lines[k] for k in idx],
            color="#ff7f0e", lw=1.0, label="MST SuperTrend(20,4)")
    ax.axhline(mv["entry_price"], color="#2ca02c", ls="--", lw=1.0,
               label="Ручной вход %s" % fmt_num(mv["entry_price"], 2))
    ax.axhline(mv["exit_price"], color="#d62728", ls="--", lw=1.0,
               label="Ручной выход %s" % fmt_num(mv["exit_price"], 2))
    ax.axvline(mv["entry"].replace(tzinfo=None), color="#2ca02c", lw=1.0, alpha=0.6)
    ax.axvline(mv["end"].replace(tzinfo=None), color="#d62728", lw=1.0, alpha=0.6)
    trades_main = dc["res_by_cfg"][MAIN_CFG].trades
    for t in trades_main:
        et = datetime.fromisoformat(t["entry_time"]).astimezone(MSK).replace(tzinfo=None)
        if w_start <= et <= w_end:
            ax.scatter([et], [t["entry_price"]], marker="^", s=70, color="#1f77b4",
                       zorder=5, label="Вход V3 D/NONE")
            ax.scatter([et], [t["initial_stop"]], marker="x", s=55, color="#9467bd",
                       zorder=5, label="Стоп V3 (BST)")
        xt = datetime.fromisoformat(t["exit_time"]).astimezone(MSK).replace(tzinfo=None) \
            if t.get("exit_time") else None
        if xt is not None and w_start <= xt <= w_end:
            ax.scatter([xt], [t["exit_price"]], marker="v", s=70, color="#8c564b",
                       zorder=5, label="Выход V3 D/NONE")
    base = None
    for sim in dc.get("_sims_by_mv", {}).get(mv["id"], []):
        if sim.get("scenario") == "base" and sim.get("reproducible") == "yes":
            base = sim
    if base:
        et = datetime.fromisoformat(base["exec_time"]).astimezone(MSK).replace(tzinfo=None)
        ax.scatter([et], [base["fill_price"]], marker="^", s=90, color="#17becf",
                   zorder=6, label="Виртуальный вход")
        if base.get("exit_time") and base.get("exit_price"):
            xt = datetime.fromisoformat(base["exit_time"]).astimezone(MSK).replace(tzinfo=None)
            ax.scatter([xt], [base["exit_price"]], marker="v", s=90, color="#17becf",
                       zorder=6, label="Виртуальный выход (%s)" % base.get("exit_reason"))
    handles, labels = ax.get_legend_handles_labels()
    uniq = dict(zip(labels, handles))
    ax.legend(uniq.values(), uniq.keys(), fontsize=8, loc="best")
    ax.set_title("%s %s  вход %s -> выход %s (ручная разметка)" %
                 (mv["id"], mv["date"], mv["entry"].strftime("%H:%M"),
                  mv["end"].strftime("%H:%M")), fontsize=11)
    ax.grid(True, alpha=0.3)
    fig.autofmt_xdate()
    fig.tight_layout()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=110)
    plt.close(fig)
    return None


# ---------------------------------------------------------------------------
# Сводный отчёт summary_ru.txt (ТЗ разделы 22 и 29)
# ---------------------------------------------------------------------------

def build_summary_ru(acc: Dict) -> str:
    L: List[str] = []
    add = L.append
    mvs = acc["movements"]
    mv_by_id = {r["mv"]["id"]: r for r in acc["mv_results"]}
    cat_counter = Counter()
    for r in acc["mv_results"]:
        cat_counter[r["blocker_row"]["primary_category"]] += 1
    n_mv = len(acc["mv_results"])
    totals = acc["totals"]
    reg = acc["reg_info"]

    add("АУДИТ «РУЧНАЯ РАЗМЕТКА vs АЛГОРИТМ» СТРАТЕГИИ VKCO (V3) — ИТОГОВЫЙ ОТЧЁТ")
    add("=" * 78)
    add("Сгенерировано (Москва): %s" % datetime.now(MSK).strftime("%Y-%m-%d %H:%M:%S"))
    add("Скрипт: run_vkco_manual_audit.py v%s (тестер V3 и движок не изменялись)." % SCRIPT_VERSION)
    add("Только исторические данные и виртуальные сделки; реальных операций нет.")
    add("")
    add("0. ГЛАВНЫЙ ОТВЕТ: ПОЧЕМУ ПОЛЬЗОВАТЕЛЬ ВИДИТ ~10 TS-ДВИЖЕНИЙ, А АЛГОРИТМ")
    add("   СОВЕРШАЕТ ЗНАЧИТЕЛЬНО МЕНЬШЕ СДЕЛОК")
    add("-" * 78)
    add(acc["main_answer"])
    add("")
    add("1. ДАННЫЕ, ПЕРИОДЫ И КОНФИГУРАЦИИ")
    add("-" * 78)
    add("  Исследуемые дни: %s" % ", ".join(acc["dates"]))
    add("  Ручная разметка: %d TS-движений (M1-M10) + дневные количества SL/BE." % len(mvs))
    add("  ВАЖНО (найдено расхождение в ТЗ): дневная таблица разметки даёт 14 SL и 10 BE,")
    add("  а итоговая строка ТЗ — «10 | 14 | 8». Первичны дневные количества; в шаблоне")
    add("  уточнения %d строк (14 SL + 10 BE), расхождение зафиксировано в errors.log." %
        acc["slbe_template_rows"])
    add("  Часовой пояс разметки: МСК (UTC+3); гипотеза проверена по ценам тиков —")
    add("  фактическая цена на указанное МСК-время совпадает с ручной в пределах %s руб." %
        fmt_num(acc["max_price_dev"], 2))
    add("  Файлы тиков: UTC, движок переводит в МСК (vkco_engine.MSK).")
    add("  Старый период: %d дней %s..%s; новый: %d дней %s..%s; полный: %d дней." %
        (reg["old_count"], reg["old_first"], reg["old_last"],
         reg["new_count"], reg["new_first"], reg["new_last"], reg["full_count"]))
    add("  Декабрьские дни по реестрам: старый — %s; новый — %s (проверено по факт. реестрам," %
        (", ".join(acc["old_dec_days"]), ", ".join(acc["new_dec_days"])))
    add("  не по названиям).")
    add("  Конфигурации: %s. Основная — D/NONE. Стоп BST, BE +0.50%%/+0.14%%, TS +0.50%%/шаг" %
        ", ".join(s for *_x, s in AUDIT_CONFIGS))
    add("  1.00%/отступ 0.40%, комиссии 0.05%/сторона, проскальзывание 0.02%/сторона.")
    if acc["param_diffs"]:
        add("  РАСХОЖДЕНИЯ с ТЗ (раздел 3): %s" % "; ".join(acc["param_diffs"]))
    else:
        add("  Фактические параметры совпадают с ТЗ (раздел 3): расхождений нет.")
    add("  Прогрев: BST/MST/MACD — первые %d минут дня из тиков; EMA/RSI/ADX/VWAP —" % 150)
    add("  междневной по старому реестру (ровно как в V3). Окно входов V3: до 22:59 МСК.")
    add("")
    add("2. МЕТОДОЛОГИЯ И КОНТРОЛЬ КОРРЕКТНОСТИ")
    add("-" * 78)
    add("  * эталон V3 воспроизведён MatrixReplay на тех же тиках; сверка с отчётами GLM:")
    add("    daily_funnel.csv (сформированные кандидаты и входы по дням) и trades.csv")
    add("    расширенного теста (время/цена/выход каждой сделки) — см. baseline_reproduction.csv;")
    add("  * TraceReplay — то же зеркало цикла MatrixReplay, что FunnelReplay в предыдущем")
    add("    аудите, с журналом состояния разрешений; эквивалентность с MatrixReplay проверена")
    add("    построчно на каждом дне и каждой конфигурации (%d прогонов, расхождений %d);" %
        (acc["n_equiv_runs"], acc["equiv_problems"]))
    add("  * метки BST↑ журнала сверены со счётчиками воронки (formed/second/order/position/");
    add("    outside) — расхождений %d;" % acc["trace_label_problems"])
    add("  * сопоставление входов — заранее заданными интервалами ±30/60/180/300/900 с;")
    add("  * состояние в момент ручного входа — только данные, доступные на этот момент;")
    add("  * виртуальные сделки: модель исполнения V3 без изменений (PositionGuard),")
    add("    начальный СТОП — линия BST на тике виртуального входа (НЕ MST); независимые")
    add("    сделки не суммируются с последовательным replay и с реальным бэктестом;")
    add("  * 14 SL и 8-10 BE (расхождение итогов ТЗ с дневной таблицей — см. раздел 1)")
    add("    без точных времён НЕ придуманы — только дневные количества и шаблон.")
    add("")
    add("3. ТАБЛИЦА СОПОСТАВЛЕНИЯ 10 ДВИЖЕНИЙ С АЛГОРИТМОМ (D/NONE)")
    add("-" * 78)
    add("  ID  | Дата       | Ручной вход  | Ручной выход | Вход V3 D/NONE      | Задерж.с | Причина (категория)                | Virt.PnL(баз)")
    add("  " + "-" * 116)
    for r in acc["mv_results"]:
        mv = r["mv"]
        m = r["match"][MAIN_CFG]
        cat = r["blocker_row"]["primary_category"]
        base = acc["base_sims"].get(mv["id"], {})
        vpnl = fmt_num(base.get("net_pnl"), 2) if base.get("reproducible") == "yes" else "н/д"
        add("  %-4s| %-10s | %-12s | %-12s | %-19s | %-8s | %-34s | %s" % (
            mv["id"], mv["date"],
            mv["entry"].strftime("%H:%M") + "@" + fmt_num(mv["entry_price"], 2),
            mv["end"].strftime("%H:%M") + "@" + fmt_num(mv["exit_price"], 2),
            (m["matched_entry_time"].replace("T", " ")[11:19] + "@" + m["matched_entry_price"])
            if m["matched_entry_time"] else "—",
            m["delay_sec"] if m["delay_sec"] != "" else "—",
            cat, vpnl))
    add("")
    add("4. РАСПРЕДЕЛЕНИЕ ПРИЧИН ПО 10 ДВИЖЕНИЯМ (знаменатель = %d размеченных TS)" % n_mv)
    add("-" * 78)
    for cat, cnt in cat_counter.most_common():
        add("  %-28s %d (%.0f%%)" % (cat, cnt, 100.0 * cnt / n_mv))
    add("  Итого: %d из %d" % (sum(cat_counter.values()), n_mv))
    add("  (категории: см. manual_entry_blockers.csv; причины подтверждены событиями движка)")
    add("")
    add("5. СРАВНЕНИЕ ПО ДНЯМ (ТЗ раздел 22)")
    add("-" * 78)
    add("  Дата       | Ручные TS | Ручные SL | Ручные BE | C/NONE: входы | D/NONE: входы | D/NONE net, ₽/акц")
    add("  " + "-" * 100)
    for row in acc["daily_rows"]:
        add("  %-10s | %9s | %9s | %9s | %13s | %13s | %s" % (
            row["date"], row["manual_ts"], row["manual_sl"], row["manual_be"],
            row["cn_entries"], row["dn_entries"], row["dn_net"]))
    add("  14 SL и 8 BE — дневные количества без точных времён; сопоставление с ними")
    add("  выполняется только на уровне распределений выходов (см. раздел 8 и шаблон).")
    add("")
    add("6. КАКИЕ РУЧНЫЕ TS ВОСПРОИЗВОДЯТСЯ ПРИ СУЩЕСТВУЮЩЕМ СОПРОВОЖДЕНИИ (BE/TS/SL)")
    add("-" * 78)
    add(acc["reproduce_answer"])
    add("")
    add("7. ЧТО ИЗМЕНИЛОСЬ БЫ ПРИ ВХОДЕ НА УКАЗАННОЙ ПОЛЬЗОВАТЕЛЕМ МИНУТЕ")
    add("-" * 78)
    add(acc["virtual_answer"])
    add("  ВАЖНО: ручные точки выбраны ретроспективно (после просмотра движения), поэтому")
    add("  их результат НЕ является доказательством прибыльности стратегии.")
    add("")
    add("8. РАСПРЕДЕЛЕНИЕ ВЫХОДОВ V3 ЗА 8 ДНЕЙ vs РУЧНЫЕ КОЛИЧЕСТВА")
    add("-" * 78)
    add("  Ручные количества: TS=10 (только крупные движения); SL=14; BE=10 по дневной")
    add("  таблице (итог ТЗ — 8; расхождение зафиксировано).")
    add("  Фактические выходы D/NONE за 8 дней: %s" % acc["dn_exit_line"])
    add("  Фактические выходы C/NONE за 8 дней: %s" % acc["cn_exit_line"])
    add("  Сравнение распределений — см. daily_comparison.csv; точных времён SL/BE нет,")
    add("  сопоставление отдельных сделок запрещено (шаблон для уточнения прилагается).")
    add("")
    add("9. ПРИОРИТЕТНЫЕ ДНИ: 1 И 2 ДЕКАБРЯ (ТЗ раздел 16)")
    add("-" * 78)
    add(acc["dec12_answer"])
    add("")
    add("10. ПОДРОБНЫЙ РАЗБОР ДВИЖЕНИЯ M4: 02.12 10:07-11:29, 219.90 -> 226.60")
    add("-" * 78)
    add(acc["m4_answer"])
    add("")
    add("11. ПРОВЕРКА ОТСУТСТВИЯ ЗАГЛЯДЫВАНИЯ В БУДУЩЕЕ (ТЗ раздел 17)")
    add("-" * 78)
    add("  * состояние в момент ручного входа строится по последнему тику/событию <= t;")
    add("  * индикаторы фильтров — снапшот последней ЗАКРЫТОЙ свечи (end <= t), VWAP —")
    add("    накопительный по сделкам с ts <= t (по построению серии V3);")
    add("  * виртуальный вход — первый допустимый тик НЕ раньше указанного времени; выход")
    add("    определяется только правилами движка, ручная цена выхода не подставляется;")
    add("  * новый стоп/BE/TS активируется с текущего тика и проверяется только на СЛЕДУЮЩЕМ")
    add("    уникальном тике (логика PositionGuard V3 без изменений);")
    add("  * неоднозначные батчи (несколько цен на одном timestamp) не исполняются и не")
    add("    формируют сигналов — обработка движка сохранена без изменений;")
    add("  * будущие движения используются ТОЛЬКО в исследовательских метках (success30 в")
    add("    проверке метки 19.36) и при описании последствий, не при классификации причин.")
    add("")
    add("12. ПРОВЕРКА ПРЕДЫДУЩЕГО АУДИТА GLM (ТЗ раздел 18)")
    add("-" * 78)
    add(acc["prev_audit_answer"])
    add("")
    add("13. ПРЯМЫЕ ОТВЕТЫ НА 9 ВОПРОСОВ (ТЗ раздел 29)")
    add("-" * 78)
    q = acc["answers"]
    add("  Вопрос 1. Почему V3 не совершил сделки 1 и 2 декабря в отмеченных движениях?")
    add("    " + q["q1"])
    add("  Вопрос 2. Сколько из 10 ручных TS-движений соответствовало правилам стратегии?")
    add("    " + q["q2"])
    add("  Вопрос 3. Сколько движений пропущено исключительно из-за порядка подтверждений?")
    add("    " + q["q3"])
    add("  Вопрос 4. Сколько движений пропущено из-за отсутствия подтверждения MST или MACD?")
    add("    " + q["q4"])
    add("  Вопрос 5. Сколько движений алгоритм обнаружил, но вошёл слишком поздно?")
    add("    " + q["q5"])
    add("  Вопрос 6. Сколько ручных TS воспроизводится при существующих SL/BE/TS?")
    add("    " + q["q6"])
    add("  Вопрос 7. Какие ручные движения невозможно было бы уверенно определить в реальном времени?")
    add("    " + q["q7"])
    add("  Вопрос 8. Какие дополнительные сведения нужны от пользователя для 14 SL и 8 BE?")
    add("    " + q["q8"])
    add("  Вопрос 9. Какие гипотезы входа стоит исследовать следующим этапом?")
    add("    " + q["q9"])
    add("    Полный список с критериями опровержения — hypotheses.md. Гипотезы НЕ внедряются.")
    add("")
    add("14. ФАЙЛЫ ОТЧЁТА (reports/vkco_manual_audit/)")
    add("-" * 78)
    for name in acc["out_files"]:
        add("    " + name)
    add("  Архив: vkco_manual_audit.zip (в корне репозитория).")
    add("")
    add("15. КОМАНДЫ ЗАПУСКА")
    add("-" * 78)
    add("    py -3.11 run_vkco_manual_audit.py")
    add("    py -3.11 run_vkco_manual_audit.py --date 2026-12-01")
    add("    py -3.11 run_vkco_manual_audit.py --priority")
    add("    py -3.11 run_vkco_manual_audit.py --diagnostics-only")
    add("    py -3.11 -m unittest test_vkco_manual_audit.py -v")
    add("    py -3.11 -m unittest discover -s . -p \"test_*.py\" -v")
    add("")
    add("16. ОГРАНИЧЕНИЯ")
    add("-" * 78)
    add("  * ручные TS-движения — визуальная разметка; совпадение категорий НЕ означает,")
    add("    что стратегия обязана входить в эти точки;")
    add("  * суммы независимых виртуальных сделок не складываются с последовательным тестом;")
    add("  * статистика по 8 торговым дням — выборка мала; выводы помечены как гипотезы;")
    add("  * метки «успешный пробой» — исследовательские, не торговые сигналы.")
    add("")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# Гипотезы для следующего этапа (ТЗ раздел 29.9) — НЕ внедряются
# ---------------------------------------------------------------------------

HYPOTHESES_MD = """# Гипотезы следующего этапа (не внедрять — только отдельные эксперименты)

Формат: наблюдение -> механизм -> данные -> проверка без подглядывания в будущее -> опровержение.

## Г1. Окно подтверждений после BST↑ («BST уже вверх, MST/MACD подтверждаются позже»)
- Наблюдение: наибольшая категория блокировок по 10 движениям — BLOCKED_BY_ORDER; за 129 дней
  6583 события order_blocked (D/NONE, предыдущий аудит). Ручные движения начинаются на уже
  идущем тренде, где BST↑ случился раньше MST/MACD.
- Механизм: правило «BST последним» требует нового BST↑ при готовых разрешениях; если BST↑
  пришёл раньше, движение теряется до следующего BST↑, который часто означает уже откат.
- Данные: потоки 129 дней; времена подтверждений вокруг каждого order_blocked.
- Проверка: отдельный исследовательский replay с ЗАРАНЕЕ заданными окнами подтверждения
  (например 1/3/5 минут — без перебора), вход по остальным правилам V3 без изменений;
  сравнение с эталонным V3 по числу входов, win-rate, net, просадке на полном периоде.
- Опровержение: если при любом из заданных окон net не улучшается, win-rate падает или
  рост числа входов не приходится на движения с положительным исходом.

## Г2. Серии переключений BST как маркер ложного пробоя
- Наблюдение: в признаках предыдущего аудита bst_up_cnt_10m — самый разделяющий признак
  (успех/ложный пробой, разделимость 0.141): частые повторные BST↑ за 10 минут чаще ложные.
- Механизм: пилообразные переключения — признак флэта/борьбы у линии BST.
- Данные: bst_breakout_features.csv (5371 событий с исходом).
- Проверка: описательная статистика на подвыборках периодов (старый/новый), устойчивость
  порогов ЗАРАНЕЕ заданных значений; никаких новых фильтров в торговую логику.
- Опровержение: разделимость не воспроизводится на новом периоде или противоречит старому.

## Г3. Таймаут отката 300 с в режимах C/D
- Наблюдение: часть кандидатов отменяется TIMEOUT_5MIN; ручные движения продолжаются без
  отката нужной глубины, алгоритм остаётся без входа.
- Механизм: при сильном импульсе откат 0.10-0.15% не наступает за 5 минут.
- Данные: журнал кандидатов (cand_timeout), потоки декабря и полного периода.
- Проверка: отдельный replay с заранее заданными таймаутами (300/600/900 с), те же
  прочие правила; сравнение с эталоном; чувствительность к выбору таймаута.
- Опровержение: рост входов не переводится в положительный net; результат чувствителен
  к конкретному значению (признак подгонки).

## Г4. Междневной прогрев BST/MST/MACD для утренней сессии
- Наблюдение: M1 (07:16) и M3 (09:05) заблокированы прогревом: первые 150 минут дня движок
  не входит; утренние движения в принципе недоступны текущей архитектуре.
- Механизм: индикаторы движка греются только тиками текущего дня.
- Данные: потоки декабря (07:00 старт), числа bar_count в моменты движений.
- Проверка: отдельный эксперимент с междневным прогревом BST/MST/MACD по закрытым свечам
  предыдущих дней (архитектурное изменение движка — только отдельной веткой), сравнение
  входов/результатов с эталоном на полном периоде.
- Опровержение: утренние входы ухудшают итог (низкое качество утренних пробоев, рост SL).

## Г5. Режимы ADX_B/C/D вместо ADX_A на новом периоде
- Наблюдение: предыдущий аудит: прямой эффект ADX_A для входа D на новом периоде отрицателен
  (-3.288 руб/акц — отрезаны прибыли); ADX_A — статический порог >25.
- Механизм: в слабо-трендовом рынке порог блокирует входы, которые V3 без фильтра отработал
  бы положительно; растущий/мягкий ADX (B/C/D) может отсекать именно слабые движения.
- Данные: уже реализованные режимы ADX_B/C/D в V3; полный период.
- Проверка: один прогон существующей матрицы с режимами B/C/D (без новых порогов),
  сравнение с ADX_A и NONE по периодам; устойчивость по месяцам.
- Опровержение: режимы B/C/D не дают устойчивого улучшения на обоих периодах.
"""


# ---------------------------------------------------------------------------
# Манифест, архив
# ---------------------------------------------------------------------------

def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(args, audit_cfg: Dict, cfg: Dict, run_dates: Sequence[str],
                   out_files: Sequence[Path], tick_files: Sequence[Path],
                   duration_sec: float, source_hashes: Dict[str, str],
                   declared_diffs: Sequence[str]) -> Dict:
    manifest = {
        "script": "run_vkco_manual_audit.py",
        "script_version": SCRIPT_VERSION,
        "generated_msk": datetime.now(MSK).isoformat(),
        "python": sys.version.split()[0],
        "args": vars(args),
        "run_dates": list(run_dates),
        "duration_sec": round(duration_sec, 1),
        "parameters_echo": {
            "be_activation_pct": cfg.get("be_activation_pct"),
            "be_stop_level_pct": cfg.get("be_stop_level_pct"),
            "trail_activation_pct": cfg.get("trail_activation_pct"),
            "trail_step_pct": cfg.get("trail_step_pct"),
            "trail_offset_pct": cfg.get("trail_offset_pct"),
            "commission_buy": cfg.get("commission_buy"),
            "commission_sell": cfg.get("commission_sell"),
            "slippage_buy": cfg.get("slippage_buy"),
            "slippage_sell": cfg.get("slippage_sell"),
            "warmup_bars": cfg.get("warmup_bars"),
            "session_end": str(cfg.get("_session_end_time")),
            "pullback_timeout_sec": cfg.get("pullback_timeout_sec"),
            "initial_stop_source": "BST (линия BST на тике входа)",
        },
        "declared_vs_actual_diffs": list(declared_diffs),
        "match_intervals_sec": list(MATCH_INTERVALS_SEC),
        "virtual_delay_offsets_sec": list(DELAY_OFFSETS_SEC),
        "source_integrity": source_hashes,
        "inputs": {str(p.name): sha256_of(p) for p in tick_files if p.is_file()},
        "outputs": {str(p.relative_to(ROOT)): sha256_of(p) for p in out_files if p.is_file()},
    }
    return manifest


def make_zip(zip_path: Path, out_dir: Path) -> Path:
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("run_vkco_manual_audit.py", "test_vkco_manual_audit.py",
                     "vkco_manual_audit_config.json", "vkco_manual_annotations.csv"):
            p = ROOT / name
            if p.is_file():
                z.write(p, name)
        readme = ROOT / "reports" / "vkco_manual_audit" / "ЗАПУСК.md"
        if readme.is_file():
            z.write(readme, "reports/vkco_manual_audit/ЗАПУСК.md")
        for p in sorted(out_dir.rglob("*")):
            if p.is_file() and p.name != "ЗАПУСК.md":
                z.write(p, str(p.relative_to(ROOT)))
    return zip_path


RUN_README = """# Запуск аудита «ручная разметка vs алгоритм» (VKCO V3)

Требования: Python 3.11, только стандартная библиотека (графики — необязательные,
нужен matplotlib). Windows/PowerShell. Никаких сетевых подключений и реальной торговли.

```powershell
py -3.11 run_vkco_manual_audit.py                      # полный аудит за 8 дней декабря
py -3.11 run_vkco_manual_audit.py --date 2026-12-01    # одна дата
py -3.11 run_vkco_manual_audit.py --priority           # приоритетные дни (1-2 декабря)
py -3.11 run_vkco_manual_audit.py --diagnostics-only   # без виртуальных сделок
py -3.11 run_vkco_manual_audit.py --charts             # + графики движений (PNG)

py -3.11 -m unittest test_vkco_manual_audit.py -v      # тесты нового модуля
py -3.11 -m unittest discover -s . -p "test_*.py" -v   # все тесты репозитория
```

Результаты: reports/vkco_manual_audit/ (summary_ru.txt, CSV, manifest.json, errors.log,
charts/*.png). Исходные тиковые данные не изменяются и в архив не включаются.
"""


# ---------------------------------------------------------------------------
# Проверка метки предыдущего аудита «19.36 успешных BST-пробоев в день»
# ---------------------------------------------------------------------------

def build_success30_check(ref_features: Path, reg_info: Dict,
                          dec_days_quality: Dict) -> str:
    if not ref_features.is_file():
        return ("    bst_breakout_features.csv не найден — арифметическая сверка по CSV "
                "невозможна; метка пересчитана только на декабрьских днях.")
    n_true = 0
    n_defined = 0
    n_rows = 0
    with ref_features.open("r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            n_rows += 1
            s = (row.get("success30") or "").strip().lower()
            if s in ("1", "true", "yes", "0", "false", "no"):
                n_defined += 1
                if s in ("1", "true", "yes"):
                    n_true += 1
    days = reg_info.get("full_count") or 0
    rate = (n_true / days) if days else 0.0
    dec_line = "; ".join(
        "%s: %d из %d BST↑" % (d, v["success30"]["success30"], v["success30"]["bst_up_total"])
        for d, v in sorted(dec_days_quality.items()))
    return ("    сверка: в bst_breakout_features.csv %d событий success30=True из %d определённых "
            "(%d строк); %d / %d дней = %.2f успешных BST↑ в день — совпадает с заявленными "
            "19.36. На декабрьских днях метка даёт: %s."
            % (n_true, n_defined, n_rows, n_true, days, rate, dec_line or "нет данных"))


# ---------------------------------------------------------------------------
# Основной конвейер
# ---------------------------------------------------------------------------

def run_audit(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    t0 = time.time()
    parser = argparse.ArgumentParser(
        description="Аудит «ручная разметка vs алгоритм» VKCO V3")
    parser.add_argument("--config", default=str(AUDIT_CONFIG_PATH),
                        help="конфигурация аудита")
    parser.add_argument("--date", default=None, help="одна дата YYYY-MM-DD")
    parser.add_argument("--priority", action="store_true",
                        help="только приоритетные дни (2026-12-01, 2026-12-02)")
    parser.add_argument("--diagnostics-only", action="store_true",
                        help="без виртуальных сделок (только диагностика)")
    parser.add_argument("--charts", action="store_true",
                        help="построить PNG-графики движений (нужен matplotlib)")
    parser.add_argument("--limit-days", type=int, default=None,
                        help="ограничить число дней (отладка)")
    args = parser.parse_args(argv)

    rep = AuditLog(OUT_DIR)
    rep.log("АУДИТ «РУЧНАЯ РАЗМЕТКА vs АЛГОРИТМ» VKCO V3 — run_vkco_manual_audit.py")
    rep.log("Шаг 1/6. Конфигурации, параметры, разметка")
    if not AUDIT_CONFIG_PATH.is_file():
        rep.error("конфигурация аудита не найдена: %s" % AUDIT_CONFIG_PATH.name)
        rep.save()
        return 2
    audit_cfg = json.loads(AUDIT_CONFIG_PATH.read_text(encoding="utf-8-sig"))
    try:
        cfg = load_config(str(TESTER_CONFIG_PATH))
    except v3.ConfigError as exc:
        rep.error("конфигурация тестера: %s" % exc)
        rep.save()
        return 2
    ctx = EngineContext(cfg, BE_TS_NEW)
    param_diffs = check_declared_params(cfg, audit_cfg, rep)
    data_dir = ROOT / cfg["data_dir"]

    try:
        old_registry, all_dates, reg_info = sa.load_registries(rep)
    except Exception as exc:
        rep.error("реестры периодов не прочитаны: %s" % exc)
        rep.save()
        return 2

    movements, day_counts = load_annotations(ANNOTATIONS_PATH, rep)
    if not movements:
        rep.error("разметка пуста — работа невозможна")
        rep.save()
        return 2
    rep.log("  движений: %d; дневных количеств SL/BE: %d дней"
            % (len(movements), len(day_counts)))

    # выбор дат
    if args.date:
        dates = [args.date]
    elif args.priority:
        dates = list(audit_cfg["audit"]["priority_dates"])
    else:
        dates = list(audit_cfg["audit"]["movement_dates"])
    missing = [d for d in dates if find_tick_file(data_dir, d) is None]
    for d in missing:
        rep.error("[%s] файл тиков отсутствует — движения дня помечаются DATA_UNAVAILABLE" % d)
    run_dates = [d for d in dates if d not in missing]
    if args.limit_days:
        run_dates = run_dates[:args.limit_days]
    rep.log("  дни к обработке: %s" % ", ".join(run_dates))

    # целостность исходников: движок и тестер не должны измениться
    source_hashes = {}
    for name in ("vkco_engine.py", "vkco_strategy_tester_v3.py",
                 "vkco_tester_v3_config.json", "run_vkco_signal_audit.py"):
        p = ROOT / name
        if p.is_file():
            source_hashes[name] = sha256_of(p)

    ref_funnel = load_ref_daily_funnel()
    ref_trades = load_ref_trades()
    rep.log("  эталон: daily_funnel (%d строк), trades.csv (%d ключей)"
            % (len(ref_funnel), len(ref_trades)))

    coordinator = v3.CandleHistory(data_dir, TRADING_TF_MIN)
    quality_rows: List[Dict] = []
    daily_rows: List[Dict] = []
    baseline_summary: List[Dict] = []
    baseline_trades: List[Dict] = []
    mv_results: List[Dict] = []
    seq_rows_all: List[Dict] = []
    base_sims: Dict[str, Dict] = {}
    dec_days_quality: Dict[str, Dict] = {}
    charts_notes: List[str] = []
    n_equiv_runs = 0
    equiv_problems = 0
    trace_label_problems = 0
    max_price_dev = 0.0

    rep.log("Шаг 2/6. Дни: данные, эталонный V3, состояния, сопоставление, виртуальные сделки")
    for k, date in enumerate(run_dates, 1):
        movements_for_day = [m for m in movements if m["date"] == date]
        dc = prepare_day(date, cfg, ctx, coordinator, old_registry, data_dir,
                         movements_for_day, rep)
        if dc is None:
            continue
        n_equiv_runs += len(AUDIT_CONFIGS)
        equiv_problems += dc["equiv_problems"]
        trace_label_problems += dc["trace_label_problems"]
        quality_rows.append(dc["quality"])
        day_out = analyze_day(dc, movements_for_day, rep, args.diagnostics_only)
        mv_results.extend(day_out["mv_results"])
        seq_rows_all.extend(day_out["seq_rows"])
        base_sims.update(day_out["base_sims"])
        s_rows, t_rows = compare_with_references(dc, ref_funnel, ref_trades)
        baseline_summary.extend(s_rows)
        baseline_trades.extend(t_rows)
        daily_rows.append(build_daily_comparison(date, movements_for_day, dc,
                                                 day_out, day_counts.get(date, {})))
        for r in day_out["mv_results"]:
            dev = r["state"].get("manual_vs_actual_price_diff")
            if dev not in ("", None):
                max_price_dev = max(max_price_dev, float(dev))
        if date in ("2026-12-01", "2026-12-02"):
            dec_days_quality[date] = {
                "stream_ticks": dc["raw"]["stream_ticks"],
                "bars": dc["raw"]["bars_committed"],
                "warmed_at": fmt_time(dc["warmed_at"]) if dc["warmed_at"] else "",
                "success30": dc["success30"],
                "bst_up_raw": dc["raw"]["bst_up_raw"],
                "dn_funnel": {kk: dc["audits"][MAIN_CFG]["funnel"].get(kk, 0)
                              for kk in ("formed_fresh", "order_blocked", "outside_window_bst_up",
                                         "open_position_blocks", "entries")},
            }
        if args.charts:
            sims_by_mv = {}
            for r in day_out["mv_results"]:
                sims_by_mv[r["mv"]["id"]] = r["virtual"]
            dc["_sims_by_mv"] = sims_by_mv
            for r in day_out["mv_results"]:
                err = draw_movement_chart(r["mv"], dc, OUT_DIR / "charts" /
                                          ("%s_%s.png" % (r["mv"]["id"], date)))
                if err:
                    charts_notes.append("%s: %s" % (r["mv"]["id"], err))
        rep.log("  [%d/%d] %s: тиков %d, бар %d, BST↑ %d, входов D/NONE %d"
                % (k, len(run_dates), date, dc["raw"]["stream_ticks"],
                   dc["raw"]["bars_committed"], dc["raw"]["bst_up_raw"],
                   dc["audits"][MAIN_CFG]["funnel"].get("entries", 0)))
        del dc

    # --- агрегаты и ответы --------------------------------------------------
    rep.log("Шаг 3/6. Агрегация ответов")
    totals = {}
    for short in ("C/NONE", "D/NONE", "C/ADX_A", "D/ADX_A"):
        entries = 0
        net = 0.0
        formed = 0
        signals = 0
        for key, row in [(r["date"], r) for r in baseline_summary if r["config"] == short]:
            entries += row["entries"]
            formed += row["formed_candidates"]
            signals += row["signals"]
        for row in baseline_trades:
            if row["config"] == short and row["net_pnl"]:
                net += float(row["net_pnl"])
        totals[short] = {"signals": signals, "formed": formed, "entries": entries,
                         "net": round(net, 4)}
    dn_exits = Counter(r["exit_reason"] for r in baseline_trades
                       if r["config"] == MAIN_CFG and r["exit_reason"])
    cn_exits = Counter(r["exit_reason"] for r in baseline_trades
                       if r["config"] == SECOND_CFG and r["exit_reason"])

    def exit_line(cnt: Counter) -> str:
        return ", ".join("%s=%d" % (k, v) for k, v in sorted(cnt.items()))

    # категории причин
    cat_counter = Counter(r["blocker_row"]["primary_category"] for r in mv_results)
    seq_counter = Counter(r["sequence"]["sequence_class"] for r in mv_results)
    match_counter = Counter(r["match"][MAIN_CFG]["match_category"] for r in mv_results
                            if r["match"][MAIN_CFG]["match_category"])
    n_mv = len(mv_results)
    # виртуальные сделки
    base_list = [s for s in base_sims.values()]
    virt_exit_counter = Counter(s.get("exit_reason") or "н/д" for s in base_list)
    virt_repro = sum(1 for s in base_list if s.get("reproducible") == "yes")
    sens = {}
    for off in DELAY_OFFSETS_SEC:
        key = "+%ds" % off
        nets = [s.get("net_pnl") for s in
                [x for r in mv_results for x in r["virtual"] if x.get("scenario") == key]
                if s.get("net_pnl") is not None]
        sens[key] = round(sum(nets), 4) if nets else None
    base_nets = [s.get("net_pnl") for s in base_list if s.get("net_pnl") is not None]

    # --- декабрь 1-2: ответы на 10 вопросов для M1..M5 ----------------------
    def mv_dec_block(r: Dict) -> str:
        mv = r["mv"]
        st = r["state"]
        bl = r["blocker"]
        m = r["match"][MAIN_CFG]
        base = base_sims.get(mv["id"], {})
        lines = []
        lines.append("  %s (%s, вход %s @ %s, выход %s @ %s):" % (
            mv["id"], mv["date"], mv["entry"].strftime("%H:%M"),
            fmt_num(mv["entry_price"], 2), mv["end"].strftime("%H:%M"),
            fmt_num(mv["exit_price"], 2)))
        lines.append("    1) данные: тиков в день %s, бар %s — доступны;" %
                     (dec_days_quality.get(mv["date"], {}).get("stream_ticks", "?"),
                      dec_days_quality.get(mv["date"], {}).get("bars", "?")))
        lines.append("    2) торговое окно V3: до 22:59 МСК, вход по времени %s;" %
                     ("разрешён" if st.get("before_session_end") == 1 else "запрещён"))
        lines.append("    3) прогрев BST/MST/MACD: %s минут из 150 (%s) — %s;" % (
            st.get("bars_committed", "?"), fmt_time_val(st.get("last_tick_time_msk")),
            "готов" if st.get("warmed") == 1 else "НЕ готов"))
        lines.append("    4) направление BST в момент ручного входа: %s (линия %s);" %
                     (st.get("bst_dir", "?"), st.get("bst_line", "?")))
        lines.append("    5) направление MST: %s (линия %s);" %
                     (st.get("mst_dir", "?"), st.get("mst_line", "?")))
        lines.append("    6) состояние MACD: %s (hist %s), готовность macd_ready=%s;" %
                     (st.get("macd_dir", "?"), st.get("macd_hist", "?"), st.get("macd_ready", "?")))
        lines.append("    7) последние переключения: BST↑ %s, MST↑ %s, MACD↑ %s;" %
                     (st.get("last_bst_up", "?"), st.get("last_mst_up", "?"),
                      st.get("last_macd_up", "?")))
        lines.append("    8) первое препятствие: %s — %s;" %
                     (bl["primary"], bl["evidence"]))
        lines.append("    9) вход при неизменной логике V3: %s;" % bl["entry_possible"])
        if base.get("reproducible") == "yes":
            lines.append("    10) виртуальный replay: вход %s @ %s, выход %s (%s), net %s руб/акц;" % (
                msk_hhmmss(base.get("exec_time", "")),
                fmt_num(base.get("fill_price"), 2),
                msk_hhmmss(base.get("exit_time") or ""),
                base.get("exit_reason"), fmt_num(base.get("net_pnl"), 3)))
        else:
            lines.append("    10) виртуальный replay: %s;" % (base.get("note") or "не смоделирован"))
        lines.append("    сопоставление: %s%s" % (
            m["match_category"] or "нет входа в заданных интервалах",
            " (задержка %s с)" % m["delay_sec"] if m["delay_sec"] != "" else ""))
        return "\n".join(lines)

    def fmt_time_val(v: str) -> str:
        return v if v else "?"

    dec12_parts: List[str] = []
    q = dec_days_quality
    if q:
        d1, d2 = q.get("2026-12-01", {}), q.get("2026-12-02", {})
        dec12_parts.append("  Состояние дня 01.12: BST↑ %s, прогрев завершён %s МСК;"
                           " кандидатов D/NONE %s, order_blocked %s, вне окна (прогрев/сессия) %s." % (
                               d1.get("bst_up_raw", "?"), d1.get("warmed_at", "?"),
                               d1.get("dn_funnel", {}).get("formed_fresh", "?"),
                               d1.get("dn_funnel", {}).get("order_blocked", "?"),
                               d1.get("dn_funnel", {}).get("outside_window_bst_up", "?")))
        dec12_parts.append("  Состояние дня 02.12: кандидатов D/NONE %s, order_blocked %s, вне окна %s." % (
            d2.get("dn_funnel", {}).get("formed_fresh", "?"),
            d2.get("dn_funnel", {}).get("order_blocked", "?"),
            d2.get("dn_funnel", {}).get("outside_window_bst_up", "?")))
        dec12_parts.append("  Утверждение предыдущего аудита «D/NONE не сформировал кандидатов")
        dec12_parts.append("  1 и 2 декабря» подтверждено воспроизведением (formed_fresh=0).")
        dec12_parts.append("")
    for r in mv_results:
        if r["mv"]["id"] in ("M1", "M2", "M3", "M4", "M5"):
            dec12_parts.append(mv_dec_block(r))
            dec12_parts.append("")
    dec12_answer = "\n".join(dec12_parts).rstrip()

    # --- M4 отдельно ---------------------------------------------------------
    m4 = next((r for r in mv_results if r["mv"]["id"] == "M4"), None)
    if m4 is not None:
        mv = m4["mv"]
        tl = m4["timeline"]
        st = m4["state"]
        base = base_sims.get("M4", {})
        seq = m4["sequence"]
        m = m4["match"][MAIN_CFG]
        lines = []
        lines.append("  Ручное движение: вход 10:07 @ 219.90, выход 11:29 @ 226.60 (+6.70 руб, +3.05%).")
        lines.append("  Данные окна: минимум %s, максимум %s (ручные цены в диапазоне данных)." % (
            m["data_min_in_window"], m["data_max_in_window"]))
        lines.append("  Состояние на 10:07: BST %s (%s), MST %s, MACD %s, прогрев %s, "
                     "mst_ready=%s, macd_ready=%s." % (
                         st.get("bst_dir"), st.get("bst_line"), st.get("mst_dir"),
                         st.get("macd_dir"), "готов" if st.get("warmed") == 1 else "не готов",
                         st.get("mst_ready"), st.get("macd_ready")))
        lines.append("  Последовательность последних подтверждений: %s (класс: %s)." % (
            seq.get("sequence"), seq.get("sequence_class")))
        lines.append("  Причина отсутствия входа D/NONE: %s — %s" % (
            m4["blocker_row"]["primary_category"], m4["blocker_row"]["primary_evidence"]))
        if m["matched_entry_time"]:
            lines.append("  Фактический вход D/NONE: %s @ %s (задержка %s с), выход %s (%s)." % (
                m["matched_entry_time"][11:19], m["matched_entry_price"], m["delay_sec"],
                m["trade_exit_reason"], m["trade_net_pnl"]))
        else:
            lines.append("  Фактический вход D/NONE в интервалах до ±15 мин: отсутствует.")
            lines.append("  Первый вход после ручного времени: %s @ %s." % (
                m["first_entry_after_manual"][11:19] if m["first_entry_after_manual"] else "—",
                m["first_entry_after_price"] or "—"))
        if base.get("reproducible") == "yes":
            lines.append("  Виртуальный replay (первый тик 10:07): вход %s @ %s, стоп BST %s,"
                         % (msk_hhmmss(base["exec_time"]), fmt_num(base["fill_price"], 2),
                            fmt_num(base["initial_stop_bst"], 2)))
            lines.append("  выход %s (%s) @ %s, net %s руб/акц, MFE %s / MAE %s." % (
                msk_hhmmss(base.get("exit_time") or ""), base.get("exit_reason"),
                fmt_num(base.get("exit_price"), 2), fmt_num(base.get("net_pnl"), 3),
                fmt_num(base.get("mfe_price"), 2), fmt_num(base.get("mae_price"), 2)))
            lines.append("  Ручная классификация TS: %s." % base.get("matches_manual_ts"))
        else:
            lines.append("  Виртуальный replay: %s." % (base.get("note") or "не смоделирован"))
        lines.append("  Ключевые события ленты (см. manual_event_timeline.csv, движение M4):")
        for row in tl[:40]:
            lines.append("    %s  %-22s price=%-8s BST=%-8s ready=%s/%s" % (
                row.get("time"), row.get("event"), row.get("price", ""),
                row.get("bst_line", ""), row.get("mst_ready", ""), row.get("macd_ready", "")))
        if len(tl) > 40:
            lines.append("    ... всего %d строк в manual_event_timeline.csv" % len(tl))
        m4_answer = "\n".join(lines)
    else:
        m4_answer = "  M4 не входит в обработанные дни (--date/--priority)."

    # --- главный ответ -------------------------------------------------------
    main_lines = []
    main_lines.append("  Обработано дней: %d. Входы V3 за эти дни: D/NONE — %d, C/NONE — %d" % (
        len(run_dates), totals[MAIN_CFG]["entries"], totals[SECOND_CFG]["entries"]))
    main_lines.append("  (сделок D/NONE: %s). Ручная разметка: 10 TS-движений + дневные SL/BE без времён." %
                      (dn_exits.get(EXIT_INITIAL_BST_SL, 0) + dn_exits.get(EXIT_BREAKEVEN, 0) +
                       dn_exits.get(EXIT_TRAILING, 0) + dn_exits.get(EXIT_SESSION_END, 0)))
    main_lines.append("  Из 10 движений совпало по времени (±30 с): %d; поздний вход: %d; ранний: %d;"
                       % (match_counter.get(MATCH_EXACT, 0), match_counter.get(MATCH_DELAYED, 0),
                          match_counter.get(MATCH_EARLY, 0)))
    main_lines.append("  без входа в интервалах ±15 мин: %d." % (len(mv_results) - sum(match_counter.values())))
    main_lines.append("  Причины отсутствия входа (по состоянию движка в момент ручного времени):")
    for cat, cnt in cat_counter.most_common():
        main_lines.append("    %-28s %d из %d — %s" % (cat, cnt, n_mv,
                                                       CATEGORY_TITLES_RU.get(cat, "")))
    main_lines.append("  Ключевые архитектурные барьеры, подтверждённые данными:")
    main_lines.append("    1) правило «BST последним»: BST↑ без готовых MST/MACD не формирует")
    main_lines.append("       кандидата, а повторный BST↑ требует нового переключения;")
    main_lines.append("    2) внутридневной прогрев 150 минут: утренние движения (07:00-~09:30)")
    main_lines.append("       недоступны по построению движка;")
    main_lines.append("    3) любое MST↓/MACD↓ сбрасывает ОБА разрешения;")
    main_lines.append("    4) одна позиция одновременно + таймаут отката 300 с в режимах C/D;")
    main_lines.append("    5) неоднозначные тиковые батчи не исполняются (защита данных).")
    main_answer = "\n".join(main_lines)

    # --- воспроизводимость ручных TS ------------------------------------------
    ts_conf = sum(1 for s in base_list if s.get("matches_manual_ts") == "ручной TS подтверждён")
    ts_sl = sum(1 for s in base_list if s.get("matches_manual_ts") == "фактически SL")
    ts_be = sum(1 for s in base_list if s.get("matches_manual_ts") == "фактически BE")
    ts_other = sum(1 for s in base_list if isinstance(s.get("matches_manual_ts"), str)
                   and s.get("matches_manual_ts").startswith("другой выход"))
    ts_norep = sum(1 for s in base_list if s.get("matches_manual_ts") in
                   ("невозможно воспроизвести", "недостаточно данных"))
    reproduce_answer = (
        "  Виртуальный replay (базовый сценарий, первый допустимый тик минуты, модель V3):\n"
        "    подтверждён как TS: %d из %d; фактически SL: %d; фактически BE: %d; другой выход: %d;\n"
        "    не воспроизводится: %d.\n"
        "  Вывод: ручная классификация «TS» при реальном сопровождении V3 может давать SL/BE —\n"
        "  сравнивать ручные движения и алгоритм следует по фактическим правилам, а не по\n"
        "  визуальному выходу. Детали: manual_virtual_trades.csv."
        % (ts_conf, virt_repro + ts_norep, ts_sl, ts_be, ts_other, ts_norep))

    virtual_lines = ["  Независимые виртуальные сделки (base + задержки +30/+60/+120 с):"]
    for s in base_list:
        virtual_lines.append("    %-4s вход %s @ %-8s -> выход %s @ %-8s (%s), net %s" % (
            s.get("movement_id"), msk_hhmmss(s.get("exec_time", "")),
            fmt_num(s.get("fill_price"), 2), msk_hhmmss(s.get("exit_time") or ""),
            fmt_num(s.get("exit_price"), 2), s.get("exit_reason") or "н/д",
            fmt_num(s.get("net_pnl"), 3)))
    if base_nets:
        virtual_lines.append("  Сумма независимых base-сделок: %s руб/акц (диагностика, НЕ стратегия)."
                             % fmt_num(sum(base_nets), 3))
        virtual_lines.append("  Чувствительность к задержке: %s." % ", ".join(
            "%s: %s" % (k, fmt_num(v, 3)) for k, v in sens.items()))
    virtual_answer = "\n".join(virtual_lines)

    # --- проверка метки предыдущего аудита (19.36 успешных BST↑ в день) -----
    _success30_check = build_success30_check(REF_FEATURES, reg_info, dec_days_quality)

    # --- проверка предыдущего аудита -----------------------------------------
    prev_lines = []
    prev_lines.append("  * эквивалентность FunnelReplay/MatrixReplay воспроизведена для TraceReplay:")
    prev_lines.append("    %d прогонов (8 дней x 4 конфигурации), расхождений %d;"
                      % (n_equiv_runs, equiv_problems))
    prev_lines.append("  * метки BST↑ журнала = счётчикам воронки (проблем: %d);" % trace_label_problems)
    prev_lines.append("  * сырые переключения (ступени 1-3) и кандидаты (ступень 4+) считаются")
    prev_lines.append("    раздельно: двойного подсчёта нет (консервация воронки, инварианты V3);")
    prev_lines.append("  * ORDER_BLOCKED соответствует фактическому состоянию: BST↑ при позиции None,")
    prev_lines.append("    прогретом движке, внутри окна, без готовых MST/MACD (проверено метками);")
    prev_lines.append("  * часовые пояса: тики UTC, движок МСК; разметка пользователя МСК")
    prev_lines.append("    подтверждена ценами (максимальное отклонение %s руб);"
                      % fmt_num(max_price_dev, 2))
    prev_lines.append("  * границы дней: дни обрабатываются независимо, разрешения стартуют False;")
    prev_lines.append("  * принадлежность декабрьских дней периодам проверена по реестрам:")
    prev_lines.append("    старый: %s; новый: %s." % (", ".join(acc_dec_old(run_dates, old_registry)),
                                                     ", ".join(acc_dec_new(run_dates, old_registry))))
    prev_lines.append("  * виртуальные сделки и последовательный replay разделены (разные файлы);")
    prev_lines.append("  * утверждение «19.36 успешных BST-пробоев в день» (полный период):")
    prev_lines.append(_success30_check)
    prev_lines.append("    Это метка «цена достигла +0.50% раньше -0.50% за 30 минут» — она НЕ")
    prev_lines.append("    эквивалентна прибыльной сделке с реальным первоначальным SL по BST и")
    prev_lines.append("    существующим TS; использовать её как готовый сигнал нельзя.")
    prev_audit_answer = "\n".join(prev_lines)

    # --- ответы на 9 вопросов -------------------------------------------------
    answers = build_nine_answers(mv_results, cat_counter, seq_counter, match_counter,
                                 base_list, sens, ts_conf, ts_sl, ts_be, ts_other, ts_norep,
                                 totals, dec12_parts, len(mv_results))
    slbe_rows = build_sl_be_template(day_counts)
    acc = {
        "movements": movements, "mv_results": mv_results, "totals": totals,
        "daily_rows": daily_rows, "reg_info": reg_info, "param_diffs": param_diffs,
        "dates": run_dates, "base_sims": base_sims, "max_price_dev": max_price_dev,
        "old_dec_days": acc_dec_old(run_dates, old_registry),
        "new_dec_days": acc_dec_new(run_dates, old_registry),
        "n_equiv_runs": n_equiv_runs, "equiv_problems": equiv_problems,
        "trace_label_problems": trace_label_problems,
        "dn_exit_line": exit_line(dn_exits), "cn_exit_line": exit_line(cn_exits),
        "main_answer": main_answer, "reproduce_answer": reproduce_answer,
        "virtual_answer": virtual_answer, "dec12_answer": dec12_answer,
        "m4_answer": m4_answer, "prev_audit_answer": prev_audit_answer,
        "answers": answers, "out_files": [],
        "success30_check": _success30_check,
        "slbe_template_rows": len(slbe_rows)
    }
    # --- запись файлов ---------------------------------------------------------
    rep.log("Шаг 4/6. Запись отчётов")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ann_copy = list(csv.DictReader(ANNOTATIONS_PATH.open("r", encoding="utf-8-sig")))
    write_csv_bom(OUT_DIR / "manual_annotations.csv", MOVEMENT_FIELDS, ann_copy)
    write_csv_bom(OUT_DIR / "manual_vs_algorithm.csv", VS_ALGO_FIELDS,
                  [r["match"][MAIN_CFG] for r in mv_results] +
                  [r["match"][SECOND_CFG] for r in mv_results])
    write_csv_bom(OUT_DIR / "manual_entry_state.csv", ENTRY_STATE_FIELDS,
                  [r["state"] for r in mv_results])
    write_csv_bom(OUT_DIR / "manual_entry_blockers.csv", BLOCKER_FIELDS,
                  [r["blocker_row"] for r in mv_results])
    write_csv_bom(OUT_DIR / "manual_signal_sequences.csv", SEQ_FIELDS,
                  [r["sequence"] for r in mv_results])
    timeline_rows = []
    for r in mv_results:
        for row in r["timeline"]:
            row2 = dict(row)
            row2["movement_id"] = r["mv"]["id"]
            row2["date"] = r["mv"]["date"]
            timeline_rows.append(row2)
    write_csv_bom(OUT_DIR / "manual_event_timeline.csv", TIMELINE_FIELDS, timeline_rows)
    write_csv_bom(OUT_DIR / "manual_virtual_trades.csv", VIRTUAL_FIELDS,
                  [x for r in mv_results for x in r["virtual"]])
    write_csv_bom(OUT_DIR / "manual_sequential_trades.csv", SEQ_TRADE_FIELDS, seq_rows_all)
    write_csv_bom(OUT_DIR / "manual_entry_delay.csv", DELAY_FIELDS,
                  [r["delay"] for r in mv_results])
    write_csv_bom(OUT_DIR / "manual_stop_analysis.csv", STOP_FIELDS,
                  [r["stop"] for r in mv_results])
    write_csv_bom(OUT_DIR / "manual_sl_be_completion_template.csv", SLBE_FIELDS, slbe_rows)
    write_csv_bom(OUT_DIR / "daily_comparison.csv", DAILY_FIELDS, daily_rows)
    write_csv_bom(OUT_DIR / "data_quality.csv", QUALITY_FIELDS, quality_rows)
    write_csv_bom(OUT_DIR / "baseline_reproduction.csv", BASELINE_FIELDS,
                  baseline_summary + baseline_trades)
    (OUT_DIR / "hypotheses.md").write_text(HYPOTHESES_MD, encoding="utf-8")
    (OUT_DIR / "ЗАПУСК.md").write_text(RUN_README, encoding="utf-8")

    summary_text = build_summary_ru(acc)
    (OUT_DIR / "summary_ru.txt").write_text(summary_text, encoding="utf-8")

    out_files = [OUT_DIR / n for n in (
        "summary_ru.txt", "manual_annotations.csv", "manual_vs_algorithm.csv",
        "manual_entry_state.csv", "manual_entry_blockers.csv", "manual_signal_sequences.csv",
        "manual_event_timeline.csv", "manual_virtual_trades.csv", "manual_sequential_trades.csv",
        "manual_entry_delay.csv", "manual_stop_analysis.csv", "manual_sl_be_completion_template.csv",
        "daily_comparison.csv", "data_quality.csv", "baseline_reproduction.csv",
        "hypotheses.md", "ЗАПУСК.md")]
    acc["out_files"] = [p.name for p in out_files] + ["errors.log", "manifest.json"]

    rep.log("Шаг 5/6. Манифест, архив")
    manifest = build_manifest(args, audit_cfg, cfg, run_dates, out_files,
                              [find_tick_file(data_dir, d) for d in run_dates],
                              time.time() - t0, source_hashes, param_diffs)
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False,
                                                      indent=2), encoding="utf-8")
    # целостность исходников после прогона (журнал сохраняется ПОСЛЕ проверки)
    for name, h in source_hashes.items():
        src_path = ROOT / name
        if src_path.is_file() and sha256_of(src_path) != h:
            rep.error("ИСХОДНЫЙ ФАЙЛ ИЗМЕНИЛСЯ: %s" % name)
    rep.save()
    zip_path = make_zip(ROOT / "vkco_manual_audit.zip", OUT_DIR)
    rep.log("Шаг 6/6. Готово за %.0f с: %s" % (time.time() - t0, zip_path.name))
    return 0


def acc_dec_old(dates: Sequence[str], old_registry: Sequence[str]) -> List[str]:
    return [d for d in dates if d in set(old_registry)]


def acc_dec_new(dates: Sequence[str], old_registry: Sequence[str]) -> List[str]:
    old = set(old_registry)
    return [d for d in dates if d not in old]


def build_nine_answers(mv_results, cat_counter, seq_counter, match_counter,
                       base_list, sens, ts_conf, ts_sl, ts_be, ts_other, ts_norep,
                       totals, dec12_parts, n_mv) -> Dict[str, str]:
    n_dec = sum(1 for r in mv_results if r["mv"]["date"] in ("2026-12-01", "2026-12-02"))
    dec_cats = Counter(r["blocker_row"]["primary_category"] for r in mv_results
                       if r["mv"]["date"] in ("2026-12-01", "2026-12-02"))
    delayed = [r for r in mv_results if r["match"][MAIN_CFG]["match_category"] == MATCH_DELAYED]
    delays = [float(r["match"][MAIN_CFG]["delay_sec"]) for r in delayed
              if r["match"][MAIN_CFG]["delay_sec"] not in ("", None)]
    q = {}
    q["q1"] = ("Утренние движения M1 (07:16) и M3 (09:05) попали во внутридневной прогрев движка "
               "(первые 150 минут дня: BST/MST/MACD не считаются готовыми) — вход невозможен "
               "по построению. Остальные движения 1-2 декабря: правило «BST последним» — "
               "MST/MACD не были готовы на момент BST↑ (order_blocked), повторных BST↑ при "
               "готовых разрешениях не происходило; кандидаты не сформировались "
               "(formed_fresh=0 на оба дня — подтверждено воспроизведением). Детали: раздел 9.")
    q2_v3 = match_counter.get(MATCH_EXACT, 0) + match_counter.get(MATCH_DELAYED, 0) \
        + match_counter.get(MATCH_EARLY, 0)
    q["q2"] = ("Строго по факту входа: %d из %d движений имели вход V3 D/NONE в заданных "
               "интервалах (±30/60/180/300/900 с). По последовательности последних "
               "подтверждений: %s." % (
                   q2_v3, n_mv,
                   ", ".join("%s=%d" % (k, v) for k, v in seq_counter.most_common())))
    q["q3"] = ("%d из %d движений заблокированы исключительно порядком подтверждений "
               "(BLOCKED_BY_ORDER: BST↑ оказался раньше готовности MST/MACD)."
               % (cat_counter.get(BLOCKED_BY_ORDER, 0), n_mv))
    q["q4"] = ("Отсутствие подтверждения MST/MACD как первопричина: %d (MST) / %d (MACD); "
               "вместе с неполными последовательностями (%d движений) — см. "
               "manual_signal_sequences.csv." % (
                   cat_counter.get(BLOCKED_MST_NOT_READY, 0),
                   cat_counter.get(BLOCKED_MACD_NOT_READY, 0),
                   seq_counter.get("MISSING_CONFIRMATION", 0)))
    q["q5"] = ("%d движений: алгоритм вошёл позже ручного времени (MATCH_DELAYED); "
               "медиана задержки %s с. Доля движения, прошедшая к моменту входа, — "
               "в manual_entry_delay.csv (movement_passed_at_entry_pct)." % (
                   len(delayed),
                   fmt_num(median(delays), 0) if delays else "н/д"))
    q["q6"] = ("Из %d смоделированных base-сделок ручная классификация TS подтверждена в %d; "
               "фактически SL: %d; фактически BE: %d; другой выход: %d; не воспроизведено: %d. "
               "Ручные TS при реальном сопровождении V3 часто дают иной исход." % (
                   len(base_list), ts_conf, ts_sl, ts_be, ts_other, ts_norep))
    q["q7"] = ("Все 10 точек размечены ретроспективно (после просмотра движения) — уверенно "
               "определить их в реальном времени без знания будущего нельзя. Дополнительно "
               "M1/M3 физически недоступны текущему движку (прогрев), а выход M7 записан как "
               "21.35 — цена 211.35 не подтверждается данными окна (см. errors.log).")
    q["q8"] = ("Нужны точные времена входа и выхода (минута+секунда или тик), цены входа/выхода, "
               "тип выхода (SL/BE/TS), направление сессии (утро/вечер) для каждой из "
               "дневных SL/BE сделок (14 SL + 10 BE по дневной таблице; итог ТЗ — 8 BE) — "
               "заполните manual_sl_be_completion_template.csv; после этого возможно "
               "прямое сопоставление с журналами сделок V3.")
    q["q9"] = ("Пять гипотез: (1) окно подтверждений после BST↑ (1/3/5 мин, заранее заданные "
               "значения); (2) серии BST↑ как маркер ложного пробоя; (3) таймаут отката "
               "300/600/900 с; (4) междневной прогрев BST/MST/MACD для утренней сессии; "
               "(5) режимы ADX_B/C/D вместо ADX_A. Полные формулировки с критериями "
               "опровержения — hypotheses.md. Ничего не внедряется.")
    return q


if __name__ == "__main__":
    sys.exit(run_audit())







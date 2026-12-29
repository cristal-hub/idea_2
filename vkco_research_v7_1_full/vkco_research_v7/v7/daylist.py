"""V7 day selection + warmup lists.

Two modes:
  * repro (V6.2.2-exact): delegate to the engine's full_session_days() and
    prior_trading_days() — bit-identical 81-day protocol;
  * v7 (two-year): MAIN tick files only (partials excluded), EXCHANGE
    trades required, candles required for the day, DEALER-only days
    excluded (config list + auto-detect), diagnostic days excluded, days
    with chronology violations in the MAIN file excluded.  Warmup walks
    back over candle files with a configurable earliest bound (the engine
    hardcodes 2026-08-01, which cannot serve 2024-12).
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd


def list_main_tick_days(data_root: Path) -> list:
    td = data_root / "data" / "ticks_tbank"
    days = []
    for p in sorted(td.glob("VKCO_ticks_*.csv")):
        name = p.name
        if name.endswith(".partial.csv"):
            continue
        day = name.replace("VKCO_ticks_", "").replace(".csv", "")
        days.append((day, p))
    return days


def list_candle_days(data_root: Path) -> set:
    cd = data_root / "data" / "candles"
    return {p.name.replace("VKCO_1m_", "").replace(".csv", "")
            for p in cd.glob("VKCO_1m_*.csv")}


def prior_trading_days_v7(day: str, k: int, earliest: str,
                          candle_days: set) -> list:
    """Chronological (oldest -> newest) prior k trading days with candles,
    excluding `day` itself; configurable earliest bound (V7)."""
    d = datetime.fromisoformat(day).date()
    e = datetime.fromisoformat(earliest).date()
    out = []
    while len(out) < k and d > e:
        d -= timedelta(days=1)
        if d.isoformat() in candle_days:
            out.append(d.isoformat())
    out.reverse()
    return out


def select_days(data_root: Path, cfg: dict, qa_by_day: dict) -> tuple:
    """V7 day selection.  qa_by_day: per-day QA stats from data_quality
    (must be built first).  Returns (days, excluded) where excluded is a
    list of {day, reason}."""
    start = cfg["period"]["start"]
    end = cfg["period"]["end"]
    diag = set(cfg.get("diagnostic_days_excluded", []))
    dealer_cfg = set(cfg.get("dealer_only_days_excluded", []))
    candle_days = list_candle_days(data_root)
    days, excluded = [], []
    for day, path in list_main_tick_days(data_root):
        if not (start <= day <= end):
            excluded.append({"day": day, "reason": "outside_period"})
            continue
        if day not in candle_days:
            excluded.append({"day": day, "reason": "no_candles"})
            continue
        if day in diag:
            excluded.append({"day": day, "reason": "diagnostic_day"})
            continue
        q = qa_by_day.get(day)
        if q is None:
            excluded.append({"day": day, "reason": "no_qa_stats"})
            continue
        if q["exchange_rows"] == 0:
            excluded.append({"day": day, "reason": "dealer_only"})
            continue
        if cfg.get("exclude_days_with_chronology_violations", False) and \
                q["chronology_violations"] > 0:
            excluded.append({"day": day,
                             "reason": f"chronology_violations:"
                                       f"{q['chronology_violations']}"})
            continue
        days.append(day)
    for d in sorted(dealer_cfg):
        if d not in days and not any(e["day"] == d for e in excluded):
            excluded.append({"day": d, "reason": "dealer_only(config)"})
    days = sorted(set(days))
    return days, excluded


def warmup_lists(days: list, cfg: dict, data_root: Path) -> dict:
    """Per-day chronological warmup lists (V7 rules, configurable earliest)."""
    candle_days = list_candle_days(data_root)
    k = cfg["warmup"]["days"]
    earliest = cfg["warmup"]["earliest"]
    return {d: prior_trading_days_v7(d, k, earliest, candle_days)
            for d in days}

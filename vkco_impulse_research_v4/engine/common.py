"""Shared utilities for the V4 research layer: paths, config, day lists,
chronological 60/20/20 split, strong-move (impulse) definition.

Only historical simulation; no trading operations. Python 3.11+, stdlib.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from vkco_accum_core import MSK, msk, load_day_rows, continuous_days  # noqa: E402

V4_ROOT = REPO_ROOT / "vkco_impulse_research_v4"
REPORTS = V4_ROOT / "reports"
CHARTS = V4_ROOT / "charts"
LOGS = V4_ROOT / "logs"
MANUAL = V4_ROOT / "manual_audit"

TARGET_START = "2026-08-24"
TARGET_END = "2026-12-25"

# fixed a-priori impulse definition (same as the M9 control study):
# from the close of minute b, price reaches +0.60% before -0.60% within 30 min
IMPULSE_PCT = 0.006
IMPULSE_WINDOW_MIN = 30

# Trading day window for coverage checks (MSK session bounds seen in data)
SESSION_START_HHMM = "06:50"
SESSION_END_HHMM = "23:59"


def load_v4_config() -> Dict:
    with (V4_ROOT / "config.json").open(encoding="utf-8") as f:
        return json.load(f)


def all_tick_days() -> List[str]:
    return continuous_days()


def full_days_in_target(min_rows: int = 5000) -> List[str]:
    """Full trading days inside the target window (>= min_rows exchange trades)."""
    out = []
    for d in all_tick_days():
        if not (TARGET_START <= d <= TARGET_END):
            continue
        rows = load_day_rows(d)
        if len(rows) >= min_rows:
            out.append(d)
    return out


def split_60_20_20(days: List[str]) -> Tuple[List[str], List[str], List[str]]:
    """Chronological split: 60% development, 20% validation, 20% final OOS."""
    n = len(days)
    n_dev = round(n * 0.6)
    n_val = round(n * 0.2)
    dev = days[:n_dev]
    val = days[n_dev:n_dev + n_val]
    oos = days[n_dev + n_val:]
    return dev, val, oos


def strong_moves_for_day(candles: List[dict]) -> List[dict]:
    """Fixed a-priori definition; no tuning (same as M9 control study)."""
    out = []
    n = len(candles)
    up = 1 + IMPULSE_PCT
    dn = 1 - IMPULSE_PCT
    for i in range(n):
        b = candles[i]
        end = min(n, i + 1 + IMPULSE_WINDOW_MIN)
        hit_up = hit_dn = None
        for j in range(i + 1, end):
            c = candles[j]
            if hit_up is None and c["high"] >= b["close"] * up:
                hit_up = j
            if hit_dn is None and c["low"] <= b["close"] * dn:
                hit_dn = j
            if hit_up is not None and hit_dn is not None:
                break
        if hit_up is not None and (hit_dn is None or hit_up < hit_dn):
            out.append({"start_minute": b["minute"],
                        "target_minute": candles[hit_up]["minute"],
                        "start_close": b["close"],
                        "target_high": candles[hit_up]["high"]})
    return out


def write_csv(path: Path, rows: List[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    fields: List[str] = []
    for r in rows:
        for k in r.keys():
            if k not in fields:
                fields.append(k)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def read_csv_rows(path: Path) -> List[dict]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def hhmm(dt_msk: datetime) -> str:
    return dt_msk.strftime("%H:%M")


def day_metrics_from_trades(trades: List[dict]) -> Dict:
    """Core daily aggregation used by ranking and reports."""
    closed = [t for t in trades if t.get("exit_price") is not None]
    wins = [t for t in closed if t["net_pnl_per_share"] > 0]
    losses = [t for t in closed if t["net_pnl_per_share"] <= 0]
    gross_win = sum(t["net_pnl_per_share"] for t in wins)
    gross_loss = sum(-t["net_pnl_per_share"] for t in losses)
    net = gross_win - gross_loss
    return {
        "trades_entered": len(trades),
        "trades_closed": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "net": round(net, 6),
        "gross_win": round(gross_win, 6),
        "gross_loss": round(gross_loss, 6),
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "winrate": round(len(wins) / len(closed), 4) if closed else None,
    }

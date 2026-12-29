"""V7 common analytics over full-precision trade records."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone


def _msk(ts_iso: str) -> datetime:
    return datetime.fromisoformat(ts_iso).astimezone(
        timezone(timedelta(hours=3)))


def summarize(trades: list) -> dict:
    nets = [t["net_pnl"] for t in trades]
    n = len(nets)
    if n == 0:
        return {"trades": 0}
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gw, gl = sum(wins), -sum(losses)
    # max drawdown & losing streak in chronological order
    eq = peak = dd = ml = cur = 0.0
    streak = 0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        if x <= 0:
            streak += 1
            ml = max(ml, streak)
        else:
            streak = 0
    monthly = defaultdict(float)
    for t in trades:
        monthly[t["entry_ts"][:7]] += t["net_pnl"]
    durs = [t["duration_sec"] for t in trades if t.get("duration_sec")]
    return {
        "trades": n,
        "net_pnl": round(sum(nets), 6),
        "gross_pnl": round(sum(t["gross_pnl"] for t in trades), 6),
        "pf": (round(gw / gl, 4) if gl > 0 else None),
        "winrate": round(len(wins) / n, 4),
        "expectancy": round(sum(nets) / n, 6),
        "avg_win": round(gw / len(wins), 4) if wins else None,
        "avg_loss": round(gl / len(losses), 4) if losses else None,
        "max_loss": round(min(nets), 4),
        "max_dd": round(dd, 4),
        "max_losing_streak": ml,
        "avg_hold_min": (round(sum(durs) / len(durs) / 60, 1) if durs
                         else None),
        "commission_total": round(sum(t["commission"] for t in trades), 6),
        "slippage_total": round(sum(t["slippage"] for t in trades), 6),
        "monthly": {k: round(v, 4) for k, v in sorted(monthly.items())},
    }


def entry_bucket(trade: dict, minutes: int = 15) -> int:
    loc = _msk(trade["entry_ts"])
    return (loc.hour * 60 + loc.minute) // minutes


def bucket_label(b: int, minutes: int = 15) -> str:
    lo = b * minutes
    return f"{lo // 60:02d}:{lo % 60:02d}-{((lo + minutes) // 60):02d}:{(lo + minutes) % 60:02d}"


def entry_msk_time(trade: dict) -> str:
    loc = _msk(trade["entry_ts"])
    return loc.strftime("%H:%M")

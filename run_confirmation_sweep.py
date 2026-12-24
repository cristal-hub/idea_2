from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from vkco_engine import IntrabarEngine, load_ticks


def write_run(root: Path, ticks, seconds: int) -> dict:
    engine = IntrabarEngine(confirm_seconds=seconds).run(ticks)
    out = root / "reports" / "confirmation_sweep" / f"{seconds}s"
    out.mkdir(parents=True, exist_ok=True)

    summary = engine.summary(len(ticks))
    closed = [t for t in engine.trades if t.get("exit_price") is not None]
    pnls = [float(t.get("net_pnl_per_share", 0.0)) for t in closed]
    equity = peak = max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    positive = sum(x for x in pnls if x > 0)
    negative = -sum(x for x in pnls if x < 0)
    exits = Counter(t.get("exit_reason", "OPEN") for t in engine.trades)
    summary.update({
        "confirm_seconds": seconds,
        "max_drawdown_per_share": round(max_drawdown, 6),
        "net_profit_factor": round(positive / negative, 6) if negative else None,
        "winning_trades": sum(x > 0 for x in pnls),
        "losing_trades": sum(x < 0 for x in pnls),
        "breakeven_activated_trades": sum(bool(t.get("be_active")) for t in engine.trades),
        "trailing_activated_trades": sum(bool(t.get("ts_active")) for t in engine.trades),
        "exit_reasons": dict(exits),
        "warmup_bars": engine.warmup_bars,
        "warmup_note": "First 150 tick-built minutes excluded from entries; no pre-period candle history included.",
    })
    (out / "engine_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "events.json").write_text(json.dumps(engine.events, indent=2), encoding="utf-8")
    with (out / "trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = sorted({key for trade in engine.trades for key in trade})
        if fields:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(engine.trades)
    return summary


def main():
    root = Path(__file__).resolve().parent
    dates = ["2026-12-21", "2026-12-22", "2026-12-23"]
    tick_paths = [root / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv" for day in dates]
    missing = [str(path) for path in tick_paths if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing tick files:\n" + "\n".join(missing))
    ticks = load_ticks(tick_paths)

    summaries = [write_run(root, ticks, seconds) for seconds in (2, 3, 5, 10)]
    comparison = []
    for item in summaries:
        comparison.append({
            "confirm_seconds": item["confirm_seconds"],
            "trades_entered": item["trades_entered"],
            "trades_closed": item["trades_closed"],
            "net_pnl_per_share_sum": item["net_pnl_per_share_sum"],
            "max_drawdown_per_share": item["max_drawdown_per_share"],
            "net_profit_factor": item["net_profit_factor"],
            "winning_trades": item["winning_trades"],
            "losing_trades": item["losing_trades"],
            "breakeven_activated_trades": item["breakeven_activated_trades"],
            "trailing_activated_trades": item["trailing_activated_trades"],
            "exit_reasons": item["exit_reasons"],
        })

    out = root / "reports" / "confirmation_sweep"
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(comparison, indent=2), encoding="utf-8")
    columns = list(comparison[0])
    with (out / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(comparison)
    print(json.dumps({
        "ticks_processed_per_run": len(ticks),
        "runs": comparison,
        "output_directory": str(out),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

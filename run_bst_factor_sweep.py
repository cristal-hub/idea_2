from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from vkco_engine import IntrabarEngine, load_ticks


def replay(root: Path, ticks, factor: float) -> dict:
    engine = IntrabarEngine(bst_factor=factor).run(ticks)
    output = root / "reports" / "bst_factor_sweep" / f"bst_10_{factor:g}"
    output.mkdir(parents=True, exist_ok=True)

    summary = engine.summary(len(ticks))
    closed = [t for t in engine.trades if t.get("exit_price") is not None]
    pnls = [float(t.get("net_pnl_per_share", 0.0)) for t in closed]
    equity = peak = max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    gross_profit = sum(x for x in pnls if x > 0)
    gross_loss = -sum(x for x in pnls if x < 0)
    summary.update({
        "bst_atr_length": 10,
        "bst_factor": factor,
        "max_drawdown_per_share": round(max_drawdown, 6),
        "net_profit_factor": round(gross_profit / gross_loss, 6) if gross_loss else None,
        "winning_trades": sum(x > 0 for x in pnls),
        "losing_trades": sum(x < 0 for x in pnls),
        "breakeven_activated_trades": sum(bool(t.get("be_active")) for t in engine.trades),
        "trailing_activated_trades": sum(bool(t.get("ts_active")) for t in engine.trades),
        "exit_reasons": dict(Counter(t.get("exit_reason", "OPEN") for t in engine.trades)),
        "warmup_bars": engine.warmup_bars,
        "warmup_note": "First 150 tick-built minutes excluded from entries; no pre-period candle history included.",
    })
    (output / "engine_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (output / "events.json").write_text(json.dumps(engine.events, indent=2), encoding="utf-8")
    with (output / "trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = sorted({key for trade in engine.trades for key in trade})
        if fields:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(engine.trades)
    return summary


def main():
    root = Path(__file__).resolve().parent
    dates = ["2026-12-21", "2026-12-22", "2026-12-23"]
    paths = [root / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv" for day in dates]
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise FileNotFoundError("Missing real VKCO tick files:\\n" + "\\n".join(missing))
    ticks = load_ticks(paths)

    # Only BST SuperTrend factor changes. All other engine parameters remain defaults.
    results = [replay(root, ticks, factor) for factor in (2.0, 1.0)]
    comparison = [{
        "bst": f"10/{item['bst_factor']:g}",
        "ticks_processed": item["ticks_processed"],
        "bars_committed": item["bars_committed"],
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
    } for item in results]

    output = root / "reports" / "bst_factor_sweep"
    output.mkdir(parents=True, exist_ok=True)
    (output / "comparison.json").write_text(json.dumps(comparison, indent=2), encoding="utf-8")
    with (output / "comparison.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(comparison[0]))
        writer.writeheader()
        writer.writerows(comparison)

    print(json.dumps({
        "dates": dates,
        "ticks_processed_per_run": len(ticks),
        "only_changed_parameter": "BST SuperTrend factor",
        "runs": comparison,
        "output_directory": str(output),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Replay baseline and emergency BST exit on the same VKCO tape."""
import csv
import json
from pathlib import Path
from vkco_engine import IntrabarEngine, load_ticks
from vkco_emergency_bst import EmergencyBSTEngine

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports" / "bst_emergency"


def metrics(engine, count):
    s = engine.summary(count)
    closed = [t for t in engine.trades if t.get("exit_price") is not None]
    pnls = [t["net_pnl_per_share"] for t in closed]
    equity = peak = dd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        dd = max(dd, peak-equity)
    wins = sum(x for x in pnls if x > 0)
    losses = -sum(x for x in pnls if x < 0)
    reasons = {}
    for t in closed:
        r = t["exit_reason"]
        reasons[r] = reasons.get(r, 0) + 1
    s.update(max_drawdown_per_share=round(dd, 6), profit_factor=wins/losses if losses else None,
             wins=sum(x > 0 for x in pnls), losses=sum(x < 0 for x in pnls),
             exit_reasons=reasons)
    return s


def main():
    ticks = load_ticks([ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_2026-12-{d}.csv" for d in (21,22,23)])
    comparison = {}
    for name, cls in (("baseline", IntrabarEngine), ("emergency", EmergencyBSTEngine)):
        engine = cls().run(ticks)
        out = OUT / name
        out.mkdir(parents=True, exist_ok=True)
        s = metrics(engine, len(ticks))
        comparison[name] = s
        (out / "engine_summary.json").write_text(json.dumps(s, indent=2), encoding="utf-8")
        (out / "events.json").write_text(json.dumps(engine.events, indent=2), encoding="utf-8")
        fields = sorted({k for t in engine.trades for k in t})
        with (out / "trades.csv").open("w", newline="", encoding="utf-8-sig") as f:
            if fields:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(engine.trades)
    (OUT / "comparison.json").write_text(json.dumps(comparison, indent=2), encoding="utf-8")
    print(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    main()

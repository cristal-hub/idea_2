"""VKCO research-only BST/MST grid; fixed risk settings, no live orders."""
import csv
import json
from pathlib import Path
from vkco_engine import SuperTrend, load_ticks
from vkco_emergency_bst import EmergencyBSTEngine
from run_bst_emergency import metrics

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports" / "supertrend_grid"
# (ATR period, multiplier); small exploratory grid, not universal optima.
BST = [(7, 2.0), (7, 3.0), (10, 2.0), (10, 3.0), (14, 3.0)]
MST = [(14, 3.0), (14, 4.0), (20, 3.0), (20, 4.0), (30, 4.0)]
BASE = (10, 3.0, 20, 4.0)

def run_case(ticks, bp, bf, mp, mf):
    engine = EmergencyBSTEngine()
    engine.bst = SuperTrend(bp, bf)
    engine.mst = SuperTrend(mp, mf)
    engine.run(ticks)
    m = metrics(engine, len(ticks))
    closed = [t for t in engine.trades if t.get("exit_price") is not None]
    be = [t for t in closed if t.get("be_active")]
    be_exits = [t for t in closed if t.get("exit_reason") == "BREAKEVEN_STOP"]
    row = dict(bst_period=bp, bst_factor=bf, mst_period=mp, mst_factor=mf,
               baseline=(bp,bf,mp,mf)==BASE,
               trades=m["trades_closed"], entered=m["trades_entered"],
               wins=m["wins"], losses=m["losses"],
               net_pnl=m["net_pnl_per_share_sum"],
               profit_factor=m["profit_factor"],
               max_drawdown=m["max_drawdown_per_share"],
               be_activated=len(be),
               be_activated_net_loss=sum(t["net_pnl_per_share"] < 0 for t in be),
               be_exit_count=len(be_exits),
               be_exit_net_loss=sum(t["net_pnl_per_share"] < 0 for t in be_exits),
               be_exit_net_pnl=round(sum(t["net_pnl_per_share"] for t in be_exits),6),
               ts_activated=sum(bool(t.get("ts_active")) for t in closed),
               unfilled=m["unexecuted_session_closes"], open=m["open_positions"],
               ambiguous=m["ambiguous_timestamp_batches"],
               exit_reasons=json.dumps(m["exit_reasons"], sort_keys=True))
    return row, engine.trades

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    ticks = load_ticks([ROOT/"data"/"ticks_tbank"/f"VKCO_ticks_2026-12-{d}.csv" for d in (21,22,23)])
    rows = []
    for bp,bf in BST:
        for mp,mf in MST:
            row, trades = run_case(ticks,bp,bf,mp,mf)
            rows.append(row)
            name = f"bst{bp}_{bf}_mst{mp}_{mf}"
            (OUT/(name+".json")).write_text(json.dumps(trades,indent=2),encoding="utf-8")
            print(name, "trades",row["trades"],"net",row["net_pnl"],flush=True)
    rows.sort(key=lambda r:r["net_pnl"],reverse=True)
    with (OUT/"ranking.csv").open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    (OUT/"ranking.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
    print("TOP 5",json.dumps(rows[:5],indent=2))
    print("BASELINE",json.dumps(next(r for r in rows if r["baseline"]),indent=2))

if __name__=="__main__":
    main()

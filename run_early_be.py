"""Research only: earlier BE activation, fixed +0.14% stop."""
import csv
import json
from pathlib import Path
from vkco_engine import SuperTrend, load_ticks
from vkco_emergency_bst import EmergencyBSTEngine
from run_bst_emergency import metrics

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports" / "early_be"
# Two leading combinations from the previous exploratory grid.
PAIRS = [(10, 3.0, 30, 4.0), (14, 3.0, 30, 4.0)]
ACTIVATIONS = [0.0015, 0.0020, 0.0025, 0.0030]
BE_STOP = 0.0014

def run_case(ticks, pair, activation):
    bp,bf,mp,mf = pair
    engine = EmergencyBSTEngine()
    engine.bst = SuperTrend(bp,bf)
    engine.mst = SuperTrend(mp,mf)
    engine.be_activation_pct = activation
    engine.be_stop_level_pct = BE_STOP
    engine.run(ticks)
    m = metrics(engine, len(ticks))
    closed = [t for t in engine.trades if t.get("exit_price") is not None]
    be = [t for t in closed if t.get("be_active")]
    exits = [t for t in closed if t.get("exit_reason") == "BREAKEVEN_STOP"]
    row = dict(bst_period=bp,bst_factor=bf,mst_period=mp,mst_factor=mf,
        be_activation_pct=activation*100,be_stop_pct=BE_STOP*100,
        baseline=activation==0.0030,
        trades=m["trades_closed"],entered=m["trades_entered"],
        wins=m["wins"],losses=m["losses"],
        net_pnl=m["net_pnl_per_share_sum"],profit_factor=m["profit_factor"],
        max_drawdown=m["max_drawdown_per_share"],
        be_activated=len(be),be_activated_net_loss=sum(t["net_pnl_per_share"]<0 for t in be),
        be_exit_count=len(exits),be_exit_net_loss=sum(t["net_pnl_per_share"]<0 for t in exits),
        be_exit_net_pnl=round(sum(t["net_pnl_per_share"] for t in exits),6),
        ts_activated=sum(bool(t.get("ts_active")) for t in closed),
        unfilled=m["unexecuted_session_closes"],open=m["open_positions"],
        ambiguous=m["ambiguous_timestamp_batches"],
        exit_reasons=json.dumps(m["exit_reasons"],sort_keys=True))
    return row,engine.trades

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    ticks=load_ticks([ROOT/"data"/"ticks_tbank"/f"VKCO_ticks_2026-12-{d}.csv" for d in (21,22,23)])
    rows=[]
    for pair in PAIRS:
        for activation in ACTIVATIONS:
            row,trades=run_case(ticks,pair,activation)
            rows.append(row)
            name=f"bst{pair[0]}_{pair[1]}_mst{pair[2]}_{pair[3]}_be{activation*100:.2f}"
            (OUT/(name+".json")).write_text(json.dumps(trades,indent=2),encoding="utf-8")
            print(name,"trades",row["trades"],"net",row["net_pnl"],flush=True)
    rows.sort(key=lambda r:r["net_pnl"],reverse=True)
    with (OUT/"ranking.csv").open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    (OUT/"ranking.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
    print("ALL RESULTS",json.dumps(rows,indent=2))

if __name__=="__main__":
    main()

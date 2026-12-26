"""Offline independent-day VKCO parameter sweep. Research only.
Run: py -3.11 sweep_vkco_grid.py
Embedded Python: run via runpy with repo root on sys.path.
"""
import csv
import itertools
import json
from pathlib import Path
from vkco_engine import SuperTrend, load_ticks
from vkco_emergency_bst import EmergencyBSTEngine
from run_bst_emergency import metrics

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports" / "vkco_grid_v1"
# Known incomplete tick days: exclude even if a normal filename exists.
PARTIAL = {"2026-10-30","2026-11-06","2026-11-13","2026-11-20","2026-12-18"}
MISSING = {"2026-11-03","2026-11-16","2026-11-27","2026-12-02","2026-12-04","2026-12-11","2026-12-14"}
TRAILS = [("current",.004,.005,.004),("tight",.004,.0015,.0025),("loose",.005,.002,.0035)]
GRID = list(itertools.product([6,10,14],[2,3,4],[20,30,40],[3,4,5],TRAILS))

def write_json(path, obj):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False),encoding="utf-8")
    tmp.replace(path)

def run(ticks, cfg):
    bp,bf,mp,mf,trail=cfg
    name,activation,step,offset=trail
    e=EmergencyBSTEngine(be_activation_pct=.0025,be_stop_level_pct=.0014,
        trail_activation_pct=activation,trail_step_pct=step,trail_offset_pct=offset)
    e.bst=SuperTrend(bp,bf)
    e.mst=SuperTrend(mp,mf)
    e.run(ticks)
    m=metrics(e,len(ticks))
    closed=[t for t in e.trades if t.get("exit_price") is not None]
    return {"trades":m["trades_closed"],"entered":m["trades_entered"],
        "wins":m["wins"],"losses":m["losses"],
        "unfilled":m["unexecuted_session_closes"],"open":m["open_positions"],
        "ambiguous":m["ambiguous_timestamp_batches"],
        "exit_reasons":m["exit_reasons"],
        "pnls":[t["net_pnl_per_share"] for t in closed],
        "ts_active":sum(bool(t.get("ts_active")) for t in closed),
        "be_active":sum(bool(t.get("be_active")) for t in closed)}

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    days=[]
    for p in sorted((ROOT/"data/ticks_tbank").glob("VKCO_ticks_2026-*.csv")):
        d=p.stem.removeprefix("VKCO_ticks_")
        if len(d)==10 and "2026-10-24"<=d<="2026-12-23" and d not in PARTIAL|MISSING:
            days.append((d,p))
    if not days:
        raise SystemExit("No eligible tick files")
    print("Days",len(days),"configurations",len(GRID),flush=True)
    results={}
    for day,path in days:
        dest=OUT/(day+".json")
        # Cache is valid only for unchanged input and engine; delete report folder after edits.
        import hashlib
        signature=hashlib.sha256(path.read_bytes()).hexdigest()
        for source in ["vkco_engine.py","vkco_emergency_bst.py","run_bst_emergency.py","sweep_vkco_grid.py"]:
            signature+=hashlib.sha256((ROOT/source).read_bytes()).hexdigest()
        saved=json.loads(dest.read_text(encoding="utf-8")) if dest.exists() else {}
        if saved.get("signature")!=signature:
            saved={"signature":signature,"results":{}}
        data=saved["results"]
        ticks=None
        for i,cfg in enumerate(GRID):
            key=str(i)
            if key not in data:
                if ticks is None:
                    ticks=load_ticks([path])
                    if not ticks:
                        print("Empty",day,flush=True)
                        break
                data[key]=run(ticks,cfg)
                write_json(dest,saved)
            if (i+1)%25==0:
                print(day,i+1,"/",len(GRID),flush=True)
        results[day]=data
        print("Day done",day,len(data),flush=True)
    # Only compare configurations with results on the same set of days.
    complete=[d for d,_ in days if len(results[d])==len(GRID)]
    if not complete:
        raise SystemExit("No complete days")
    rows=[]
    for i,cfg in enumerate(GRID):
        bp,bf,mp,mf,(name,act,step,offset)=cfg
        vals=[results[d][str(i)] for d in complete]
        pnls=[x for v in vals for x in v["pnls"]]
        equity=peak=dd=0.0
        for x in pnls:
            equity+=x; peak=max(peak,equity); dd=max(dd,peak-equity)
        profit=sum(x for x in pnls if x>0)
        loss=-sum(x for x in pnls if x<0)
        rows.append(dict(bst_period=bp,bst_factor=bf,mst_period=mp,mst_factor=mf,
            trail=name,trail_activation_pct=act*100,trail_step_pct=step*100,
            trail_offset_pct=offset*100,days=len(complete),trades=len(pnls),
            wins=sum(x>0 for x in pnls),losses=sum(x<0 for x in pnls),
            net_pnl=round(sum(pnls),6),profit_factor=round(profit/loss,4) if loss else "",
            max_drawdown=round(dd,6),positive_days=sum(sum(v["pnls"])>0 for v in vals),
            negative_days=sum(sum(v["pnls"])<0 for v in vals),
            unfilled=sum(v["unfilled"] for v in vals),open=sum(v["open"] for v in vals),
            ts_active=sum(v["ts_active"] for v in vals),be_active=sum(v["be_active"] for v in vals)))
    rows.sort(key=lambda r:r["net_pnl"],reverse=True)
    with (OUT/"ranking.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    write_json(OUT/"ranking.json",rows)
    write_json(OUT/"coverage.json",{"included_days":complete,"excluded_known_partial":sorted(PARTIAL),
        "known_missing":sorted(MISSING),"note":"Independent days, 150-bar warmup; no cross-day state. Verify tick completeness separately."})
    print("Complete days:",len(complete),"Report:",OUT,flush=True)
    for r in rows[:10]:
        print(r,flush=True)

if __name__=="__main__":
    main()

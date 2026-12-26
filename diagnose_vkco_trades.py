"""Offline diagnostic replay; no orders. Uses the same eligible days as grid v1."""
import csv
import json
from collections import Counter
from pathlib import Path
from vkco_engine import SuperTrend, load_ticks
from vkco_emergency_bst import EmergencyBSTEngine
from sweep_vkco_grid import PARTIAL, MISSING, TRAILS

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports" / "vkco_diagnostics_v1"
PAIRS = [(6,2,20,5),(10,3,20,5),(14,3,20,5)]

class DiagnosticEngine(EmergencyBSTEngine):
    def _manage_position_tick(self, ts, price):
        p = self.position
        if p is not None:
            t = self.trades[-1]
            t["observed_peak"] = max(t.get("observed_peak", p["entry_price"]), price)
            t["observed_low"] = min(t.get("observed_low", p["entry_price"]), price)
        return super()._manage_position_tick(ts, price)

def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w=csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    days=[]
    for p in sorted((ROOT/"data/ticks_tbank").glob("VKCO_ticks_2026-*.csv")):
        d=p.stem.removeprefix("VKCO_ticks_")
        if len(d)==10 and "2026-10-24"<=d<="2026-12-23" and d not in PARTIAL|MISSING:
            days.append((d,p))
    if not days:
        raise SystemExit("No eligible days")
    configs=[(pair, trail) for pair in PAIRS for trail in TRAILS if trail[0] in ("current","tight")]
    trades=[]
    for day,path in days:
        ticks=load_ticks([path])
        if not ticks:
            print("Empty:",day,flush=True)
            continue
        for pair,trail in configs:
            bp,bf,mp,mf=pair
            name,act,step,offset=trail
            e=DiagnosticEngine(be_activation_pct=.0025,be_stop_level_pct=.0014,
                trail_activation_pct=act,trail_step_pct=step,trail_offset_pct=offset)
            e.bst=SuperTrend(bp,bf)
            e.mst=SuperTrend(mp,mf)
            e.run(ticks)
            for t in e.trades:
                if t.get("exit_price") is None:
                    continue
                entry=t["entry_price"]
                peak=t.get("observed_peak",entry)
                exit_price=t["exit_price"]
                trades.append(dict(day=day,bst=f"{bp}/{bf}",mst=f"{mp}/{mf}",trail=name,
                    entry_time=t.get("entry_time"),exit_time=t.get("exit_time"),
                    entry_price=entry,initial_stop=t.get("initial_stop_bst"),
                    exit_price=exit_price,reason=t.get("exit_reason"),
                    net_pnl=t.get("net_pnl_per_share"),be_active=t.get("be_active"),
                    ts_active=t.get("ts_active"),observed_peak=peak,
                    mfe_pct=round((peak/entry-1)*100,5),
                    giveback_pct=round((peak-exit_price)/entry*100,5)))
        print("Done",day,flush=True)
    write_csv(OUT/"trades.csv",trades)
    summary=[]
    for pair,trail in configs:
        bp,bf,mp,mf=pair
        bst=f"{bp}/{bf}"; mst=f"{mp}/{mf}"; name=trail[0]
        group=[t for t in trades if t["bst"]==bst and t["mst"]==mst and t["trail"]==name]
        reasons=Counter(t["reason"] for t in group)
        n=len(group)
        summary.append(dict(bst=bst,mst=mst,trail=name,trades=n,
            net_pnl=round(sum(t["net_pnl"] for t in group),6),
            wins=sum(t["net_pnl"]>0 for t in group),
            avg_mfe_pct=round(sum(t["mfe_pct"] for t in group)/n,5) if n else 0,
            avg_giveback_pct=round(sum(t["giveback_pct"] for t in group)/n,5) if n else 0,
            be_active=sum(bool(t["be_active"]) for t in group),
            ts_active=sum(bool(t["ts_active"]) for t in group),
            exit_reasons=json.dumps(dict(reasons),ensure_ascii=False,sort_keys=True)))
    write_csv(OUT/"summary.csv",summary)
    print("Report:",OUT,flush=True)
    for row in summary:
        print(row,flush=True)

if __name__=="__main__":
    main()

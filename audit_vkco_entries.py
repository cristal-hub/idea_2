"""Offline diagnostics only: replay existing engine, no orders or strategy changes."""
import csv
from pathlib import Path
from vkco_engine import SuperTrend, load_ticks, MSK
from vkco_emergency_bst import EmergencyBSTEngine
from sweep_vkco_grid import PARTIAL, MISSING, TRAILS

ROOT=Path(__file__).resolve().parent
OUT=ROOT/"reports"/"vkco_entry_audit_v2"
PAIRS=[(6,2),(10,3),(14,3)]

class Audit(EmergencyBSTEngine):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.trace=[]
    def _one_price(self, ts, price):
        before=len(self.events)
        super()._one_price(ts,price)
        for e in self.events[before:]:
            self.trace.append(dict(e, tick_price=price, mst_ready=self.mst_ready,
                macd_ready=self.macd_ready, bars=self.bar_count))

def write(path, rows):
    fields=list(dict.fromkeys(k for r in rows for k in r))
    if not fields: fields=["status"]
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)

def swings(ticks):
    # Descriptive low-to-high moves only, not executable signals.
    # Exclude ambiguous timestamp batches, as in the engine.
    from itertools import groupby
    low=None; low_ts=None; high=None; high_ts=None
    for ts,group in groupby(ticks,key=lambda t:t.ts):
        prices={t.price for t in group}
        if len(prices)!=1: continue
        p=next(iter(prices))
        if low is None or p<low:
            if low is not None and high/low-1>=.02:
                yield low_ts,high_ts,low,high
            low=high=p; low_ts=high_ts=ts
        elif p>high:
            high=p; high_ts=ts
    if low is not None and high/low-1>=.02:
        yield low_ts,high_ts,low,high

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    import json
    from datetime import datetime
    trace=[]; trades=[]; moves=[]
    for path in sorted((ROOT/"data/ticks_tbank").glob("VKCO_ticks_2026-*.csv")):
        day=path.stem.removeprefix("VKCO_ticks_")
        if not "2026-10-24"<=day<="2026-12-23" or day in PARTIAL|MISSING: continue
        ticks=load_ticks([path])
        if not ticks: continue
        rises=list(swings(ticks))
        for bp,bf in PAIRS:
            for name,act,step,offset in TRAILS:
                if name not in ("current","tight"): continue
                cfg=dict(day=day,bst=f"{bp}/{bf}",mst="20/5",trail=name)
                e=Audit(be_activation_pct=.0025,be_stop_level_pct=.0014,
                    trail_activation_pct=act,trail_step_pct=step,trail_offset_pct=offset)
                e.bst=SuperTrend(bp,bf); e.mst=SuperTrend(20,5); e.run(ticks)
                for event in e.trace:
                    trace.append(dict(cfg,**event))
                for t in e.trades:
                    trades.append(dict(cfg,**t))
                for start,end,lo,hi in rises:
                    entries=[t for t in e.trades if start<=datetime.fromisoformat(t["entry_time"])<=end]
                    events=[v for v in e.trace if v.get("time") and start<=datetime.fromisoformat(v["time"])<=end]
                    from collections import Counter
                    moves.append(dict(cfg,start=start.astimezone(MSK).isoformat(),end=end.astimezone(MSK).isoformat(),
                        low=lo,high=hi,move_pct=round((hi/lo-1)*100,4),entries=len(entries),
                        first_entry=entries[0]["entry_time"] if entries else "",
                        first_entry_price=entries[0]["entry_price"] if entries else "",
                        event_counts=json.dumps(dict(Counter(v["event"] for v in events)))))
        print("Done",day,flush=True)
    write(OUT/"events.csv",trace); write(OUT/"trades.csv",trades); write(OUT/"moves_2pct.csv",moves)
    print("Reports:",OUT,flush=True)

if __name__=="__main__": main()

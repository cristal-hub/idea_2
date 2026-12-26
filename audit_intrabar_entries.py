"""Intrabar audit: run alongside comparison; no change to strategy parameters."""
from pathlib import Path
import argparse, csv, json
from datetime import timedelta
from vkco_engine import IntrabarEngine, load_ticks, MSK

class Audit(IntrabarEngine):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.signals=[]
        self.entries=[]
    def _one_price(self, ts, price):
        minute=ts.astimezone(MSK).replace(second=0,microsecond=0,tzinfo=None)
        same=self.current is not None and self.current.minute==minute
        old_b=self.bst_event if same else self.bst.direction
        old_m=self.mst_event if same else self.mst.direction
        start=len(self.events)
        super()._one_price(ts,price)
        c=self.current
        if c is None: return
        b=self.bst.preview(c.high,c.low,c.close)
        m=self.mst.preview(c.high,c.low,c.close)
        for name,old,state in [('BST',old_b,b),('MST',old_m,m)]:
            if old != 1 and state['direction']==1 and self.bar_count>=self.warmup_bars:
                self.signals.append(dict(time=ts.isoformat(),indicator=name,price=price,
                    minute_low=c.low,minute_high_so_far=c.high,
                    distance_from_low_pct=100*(price-c.low)/c.low))
        for e in self.events[start:]:
            if e['event']=='ENTRY':
                signal=self.position['signal_time'] if self.position else None
                from datetime import datetime
                delay=(ts-datetime.fromisoformat(signal)).total_seconds() if signal else None
                self.entries.append(dict(time=ts.isoformat(),signal_time=signal,
                    delay_seconds=delay,reference_price=price,fill=e['price'],
                    minute_low=c.low,distance_from_low_pct=100*(price-c.low)/c.low,
                    initial_stop_bst=e['initial_stop_bst']))

def write_csv(path,rows):
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        if rows:
            w=csv.DictWriter(f,fieldnames=sorted({k for row in rows for k in row}));w.writeheader();w.writerows(rows)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--dates',nargs='+',default=['2026-10-27','2026-12-09'])
    a=p.parse_args()
    root=Path(__file__).resolve().parent
    ticks=load_ticks([root/'data'/'ticks_tbank'/f'VKCO_ticks_{d}.csv' for d in a.dates])
    out=root/'reports'/'intrabar_audit';out.mkdir(parents=True,exist_ok=True)
    results=[]
    for mode in ('baseline','bst_immediate','mst_immediate','independent'):
        e=Audit(entry_mode=mode).run(ticks)
        dest=out/mode;dest.mkdir(exist_ok=True)
        write_csv(dest/'signals.csv',e.signals)
        write_csv(dest/'entries.csv',e.entries)
        write_csv(dest/'trades.csv',e.trades)
        (dest/'events.json').write_text(json.dumps(e.events,indent=2),encoding='utf-8')
        s=e.summary(len(ticks));s['mode']=mode
        s['signal_count']=len(e.signals)
        s['entry_count']=len(e.entries)
        s['entry_delays_seconds']=[x['delay_seconds'] for x in e.entries]
        results.append(s)
        print(mode,json.dumps(s,ensure_ascii=False))
    (out/'summary.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
if __name__=='__main__':main()

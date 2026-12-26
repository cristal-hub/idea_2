"""Compare entry timing on identical VKCO tick data. Research only."""
from pathlib import Path
import argparse, csv, json
from vkco_engine import IntrabarEngine, load_ticks

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--dates', nargs='+', default=['2026-10-27','2026-12-09'])
    p.add_argument('--out', default='reports/entry_comparison')
    a=p.parse_args()
    root=Path(__file__).resolve().parent
    ticks=load_ticks([root/'data'/'ticks_tbank'/f'VKCO_ticks_{d}.csv' for d in a.dates])
    out=root/a.out
    out.mkdir(parents=True,exist_ok=True)
    results=[]
    for mode in ('baseline','bst_immediate','mst_immediate','independent'):
        e=IntrabarEngine(entry_mode=mode).run(ticks)
        dest=out/mode
        dest.mkdir(exist_ok=True)
        summary=e.summary(len(ticks))
        summary['entry_mode']=mode
        summary['dates']=a.dates
        closed=[t for t in e.trades if t.get('exit_price') is not None]
        summary['winning_trades']=sum(t['net_pnl_per_share']>0 for t in closed)
        summary['losing_trades']=sum(t['net_pnl_per_share']<0 for t in closed)
        summary['win_rate_pct']=round(100*summary['winning_trades']/len(closed),2) if closed else None
        (dest/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
        (dest/'events.json').write_text(json.dumps(e.events,indent=2),encoding='utf-8')
        with (dest/'trades.csv').open('w',newline='',encoding='utf-8-sig') as f:
            fields=sorted({k for t in e.trades for k in t})
            if fields:
                w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(e.trades)
        results.append(summary)
        print(mode, json.dumps(summary,ensure_ascii=False))
    (out/'comparison.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
if __name__=='__main__': main()

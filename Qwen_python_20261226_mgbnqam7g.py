# -*- coding: utf-8 -*-
"""VKCO: 5 entry modes x 4 stops. Historical virtual trades only.
Run: py -3.11 Qwen_python_20261226_mgbnqam7g.py
"""
import argparse
import csv
import json
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from vkco_engine import IntrabarEngine, load_ticks, MSK

ENTRIES = {"A": None, "B": .0005, "C": .001, "D": .0015, "E": None}
STOPS = ("BST", "OPEN", "OPEN_MINUS_002", "OPEN_MINUS_005")

class MatrixEngine(IntrabarEngine):
    def __init__(self, mode, stop, distance=.001):
        super().__init__(entry_mode="baseline")
        self.mode, self.stop, self.distance = mode, stop, distance
        self.wait = None
        self.signals = 0

    def cancel(self, ts, reason):
        self.events.append({"time": ts.isoformat(), "event": "MATRIX_CANCEL", "reason": reason})
        self.wait = None

    def _one_price(self, ts, price):
        # Let the original engine calculate indicators, signals and exits.
        # Its pending entry is suppressed immediately after every tick.
        start = len(self.events)
        super()._one_price(ts, price)
        new = self.events[start:]
        self.pending_entry = False
        self.pending_signal_time = None
        if self.position is not None:
            self.wait = None
            return
        if self.wait is not None:
            if any(e["event"] == "PERMISSION_RESET" for e in new):
                self.cancel(ts, "PERMISSION_RESET")
            elif self.current is None or self.bst.preview(self.current.high, self.current.low, self.current.close)["direction"] != 1:
                self.cancel(ts, "BST_DOWN")
            elif ts.astimezone(MSK).time().replace(tzinfo=None) >= self.session_end:
                self.cancel(ts, "SESSION_END")
        # A signal is captured at the exact tick, not at candle close.
        armed = next((e for e in new if e["event"] == "ENTRY_ARMED"), None)
        if armed is not None and self.wait is None:
            if self.current is None or self.current.open is None:
                self.events.append({"time": ts.isoformat(), "event": "MATRIX_CANCEL", "reason": "UNKNOWN_SIGNAL_OPEN"})
                return
            self.signals += 1
            self.wait = dict(time=ts, open=self.current.open, low=self.current.low,
                             peak=price, previous=price, pulled=False)
            self.events.append({"time": ts.isoformat(), "event": "MATRIX_SIGNAL",
                                "open": self.current.open, "low": self.current.low})
            return
        w = self.wait
        if w is None or ts <= w["time"]:
            return
        if self.mode in ("B", "C", "D") and (ts-w["time"]).total_seconds() > 300:
            self.cancel(ts, "TIMEOUT_5MIN")
            return
        enter = self.mode == "A"
        if self.mode == "E":
            if price > w["low"] * (1+self.distance):
                self.cancel(ts, "DISTANCE_FROM_LOW")
                return
            enter = True
        if self.mode in ("B", "C", "D"):
            w["peak"] = max(w["peak"], price)
            if w["pulled"]:
                enter = price > w["previous"]
            elif (w["peak"]-price)/w["peak"] >= ENTRIES[self.mode]:
                w["pulled"] = True
            w["previous"] = price
        if not enter:
            return
        fill = price*(1+self.slippage_rate)
        bst = self.bst.preview(self.current.high, self.current.low, self.current.close)["line"]
        stop = {"BST": bst, "OPEN": w["open"], "OPEN_MINUS_002": w["open"]*.9998,
                "OPEN_MINUS_005": w["open"]*.9995}[self.stop]
        if stop is None or stop >= fill:
            self.cancel(ts, "INVALID_STOP")
            return
        self.position = dict(signal_time=w["time"].isoformat(), entry_time=ts.isoformat(),
            entry_price=fill, initial_stop_bst=stop, stop_price=stop,
            entry_commission=fill*self.commission_rate, stop_type="INITIAL_BST_SL" if self.stop=="BST" else "INITIAL_SL",
            be_active=False, be_stop_price=None, ts_active=False, trail_peak_price=None,
            trail_step_anchor=None, trail_next_step_price=None,
            signal_open=w["open"], signal_low=w["low"], stop_variant=self.stop)
        self.trades.append(self.position.copy())
        self.events.append({"time": ts.isoformat(), "event": "ENTRY", "price": fill, "stop": stop})
        self.wait = None

def write_csv(path, rows):
    fields = sorted({k for r in rows for k in r})
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        if fields:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)

def metrics(e, count):
    s = e.summary(count)
    closed = [t for t in e.trades if t.get("exit_price") is not None]
    pnls = [t["net_pnl_per_share"] for t in closed]
    equity = peak = dd = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        dd = max(dd, peak-equity)
    risks = [100*(t["entry_price"]-t["initial_stop_bst"])/t["entry_price"] for t in e.trades]
    reasons = {}
    for t in closed:
        r=t["exit_reason"]; reasons[r]=reasons.get(r,0)+1
    cancels={}
    for v in e.events:
        if v["event"]=="MATRIX_CANCEL":
            r=v["reason"]; cancels[r]=cancels.get(r,0)+1
    s.update(signals=e.signals, cancellations=cancels, exit_reasons=reasons,
             max_drawdown_per_share=dd, win_rate=sum(p>0 for p in pnls)/len(pnls) if pnls else None,
             mean_risk_pct=mean(risks) if risks else None, median_risk_pct=median(risks) if risks else None,
             mean_net_per_share=mean(pnls) if pnls else None)
    return s

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--dates", nargs="+", default=["2026-10-27","2026-12-09"])
    p.add_argument("--max-dist-threshold", type=float, default=.001)
    p.add_argument("--output", default="reports/entry_sl_matrix")
    a=p.parse_args()
    root=Path(__file__).resolve().parent
    paths=[root/"data"/"ticks_tbank"/f"VKCO_ticks_{d}.csv" for d in a.dates]
    missing=[str(x) for x in paths if not x.is_file()]
    if missing:
        p.error("Missing tick files: "+", ".join(missing))
    out=root/a.output
    out.mkdir(parents=True,exist_ok=True)
    ticks=load_ticks(paths)
    if not ticks:
        p.error("No EXCHANGE ticks")
    rows=[]
    for mode in ENTRIES:
        for stop in STOPS:
            # Separate sessions: no overnight positions or indicator carry-over.
            # Warmup is applied independently to each day.
            engines=[]
            for d in a.dates:
                day=[t for t in ticks if t.ts.astimezone(MSK).date().isoformat()==d]
                if not day:
                    p.error("No EXCHANGE ticks for "+d)
                e=MatrixEngine(mode,stop,a.max_dist_threshold).run(day)
                engines.append((d,e,len(day)))
            folder=out/(mode+"_"+stop)
            folder.mkdir(exist_ok=True)
            alltrades=[]; allevents=[]; daily=[]
            for d,e,n in engines:
                daily.append(dict(date=d,**metrics(e,n)))
                alltrades.extend(dict(date=d,**t) for t in e.trades)
                allevents.extend(dict(date=d,**v) for v in e.events)
            # Aggregate closed trades in chronological order for drawdown.
            combined=MatrixEngine(mode,stop,a.max_dist_threshold)
            combined.trades=alltrades
            combined.events=allevents
            combined.signals=sum(e.signals for _,e,_ in engines)
            combined.ambiguous_batches=sum(e.ambiguous_batches for _,e,_ in engines)
            combined.bar_count=sum(e.bar_count for _,e,_ in engines)
            s=metrics(combined,sum(n for _,_,n in engines))
            s.update(entry=mode,stop=stop,daily=daily)
            (folder/"summary.json").write_text(json.dumps(s,ensure_ascii=False,indent=2),encoding="utf-8")
            (folder/"events.json").write_text(json.dumps(allevents,ensure_ascii=False,indent=2),encoding="utf-8")
            write_csv(folder/"trades.csv",alltrades)
            rows.append(s)
            print(mode,stop,"signals",s["signals"],"closed",s["trades_closed"],"net/share",s["net_pnl_per_share_sum"],flush=True)
    (out/"comparison.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    write_csv(out/"comparison.csv",[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items() if k!="daily"} for r in rows])
    print("Reports:",out)

if __name__=="__main__":
    main()

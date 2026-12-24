from __future__ import annotations
import csv, json
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta, time as dtime
from pathlib import Path
from typing import Optional

MSK = timezone(timedelta(hours=3))

@dataclass
class Tick:
    ts: datetime
    price: float
    quantity: int
    direction: str
    source: str
    row_number: int

@dataclass
class Candle:
    minute: datetime
    open: Optional[float]
    high: float
    low: float
    close: Optional[float]
    close_known: bool = True

class SuperTrend:
    """Preview is side-effect-free; commit advances exactly one completed minute."""
    def __init__(self, period: int, factor: float):
        self.period, self.factor = period, factor
        self.prev_close = self.atr = self.final_upper = self.final_lower = None
        self.tr_values = []
        self.direction = None

    def preview(self, high, low, close):
        tr = high-low if self.prev_close is None else max(high-low, abs(high-self.prev_close), abs(low-self.prev_close))
        if self.atr is None:
            trs = self.tr_values + [tr]
            atr = sum(trs)/len(trs)
            ready = len(trs) >= self.period
        else:
            atr = (self.atr*(self.period-1)+tr)/self.period
            ready = True
        mid = (high+low)/2
        bu, bl = mid+self.factor*atr, mid-self.factor*atr
        fu = bu if self.final_upper is None or bu < self.final_upper or (self.prev_close is not None and self.prev_close > self.final_upper) else self.final_upper
        fl = bl if self.final_lower is None or bl > self.final_lower or (self.prev_close is not None and self.prev_close < self.final_lower) else self.final_lower
        if not ready:
            direction = None
        elif self.direction is None:
            direction = 1 if close >= mid else -1
        elif self.direction == 1:
            direction = -1 if close < fl else 1
        else:
            direction = 1 if close > fu else -1
        return {"atr":atr,"upper":fu,"lower":fl,"direction":direction,"line":fl if direction==1 else fu if direction==-1 else None,"tr":tr}

    def commit(self, close, state):
        if self.atr is None:
            self.tr_values.append(state["tr"])
            if len(self.tr_values) >= self.period:
                self.atr = sum(self.tr_values[-self.period:])/self.period
        else:
            self.atr = state["atr"]
        self.prev_close = close
        self.final_upper, self.final_lower = state["upper"], state["lower"]
        self.direction = state["direction"]

class MACD:
    def __init__(self, fast=12, slow=26, signal=9):
        self.fast,self.slow,self.signal_period=fast,slow,signal
        self.ema_fast=self.ema_slow=self.signal_ema=None
    @staticmethod
    def ema(previous,value,period):
        a=2/(period+1)
        return value if previous is None else previous+a*(value-previous)
    def preview(self,close):
        ef=self.ema(self.ema_fast,close,self.fast); es=self.ema(self.ema_slow,close,self.slow)
        line=ef-es; sig=self.ema(self.signal_ema,line,self.signal_period)
        return {"macd":line,"signal":sig,"hist":line-sig}
    def commit(self,state):
        self.ema_fast=self.ema(self.ema_fast,state["close"],self.fast)
        self.ema_slow=self.ema(self.ema_slow,state["close"],self.slow)
        self.signal_ema=self.ema(self.signal_ema,self.ema_fast-self.ema_slow,self.signal_period)

def load_ticks(paths):
    rows=[]
    for path in paths:
        with open(path,newline="",encoding="utf-8-sig") as f:
            for n,r in enumerate(csv.DictReader(f),2):
                if r.get("TRADE_SOURCE")!="EXCHANGE": continue
                ts=datetime.fromisoformat(r["TRADE_TS"].replace("Z","+00:00"))
                rows.append(Tick(ts,float(r["PRICE"]),int(r["QUANTITY"]),r["DIRECTION"],r["TRADE_SOURCE"],n))
    rows.sort(key=lambda x:x.ts)  # stable; identical rows are deliberately preserved
    return rows

class IntrabarEngine:
    def __init__(self,warmup_bars=150,commission_rate=.0005,slippage_rate=.0002,session_end=dtime(22,59),
                 be_activation_pct=.0030,be_stop_level_pct=.0014,
                 trail_activation_pct=.0040,trail_step_pct=.0050,trail_offset_pct=.0040,
                 confirm_seconds=0.0):
        self.mst,self.bst=SuperTrend(20,4.0),SuperTrend(10,3.0)
        self.macd=MACD(12,26,9); self.warmup_bars=warmup_bars
        self.commission_rate,self.slippage_rate=commission_rate,slippage_rate
        self.session_end=session_end
        self.be_activation_pct=be_activation_pct; self.be_stop_level_pct=be_stop_level_pct
        self.trail_activation_pct=trail_activation_pct; self.trail_step_pct=trail_step_pct
        self.trail_offset_pct=trail_offset_pct
        self.confirm_seconds=float(confirm_seconds)
        if self.confirm_seconds < 0: raise ValueError('confirm_seconds must be >= 0')
        self.bar_count=0; self.current=None
        self.mst_event=self.bst_event=None; self.macd_event=None
        self.mst_ready=self.macd_ready=False; self.pending_entry=False
        self.pending_signal_time=None; self.pending_since=None; self.position=None
        self.trades=[]; self.events=[]; self.ambiguous_batches=0

    def _commit_bar(self):
        if self.current is None:return
        # A timestamp batch with multiple prices has no known close. Do not
        # commit an arbitrary row as the minute close or contaminate indicators.
        if not self.current.close_known:
            self.current=None
            self.mst_event=self.bst_event=None; self.macd_event=None
            return
        ms=self.mst.preview(self.current.high,self.current.low,self.current.close)
        bs=self.bst.preview(self.current.high,self.current.low,self.current.close)
        mc=self.macd.preview(self.current.close)
        self.mst.commit(self.current.close,ms); self.bst.commit(self.current.close,bs)
        self.macd.commit({"close":self.current.close})
        self.bar_count+=1; self.current=None
        self.mst_event=self.bst_event=None; self.macd_event=None

    def _start_bar(self,minute,price):
        self.current=Candle(minute,price,price,price,price,True)
        self.mst_event=self.mst.direction; self.bst_event=self.bst.direction
        self.macd_event=None if self.macd.signal_ema is None else (self.macd.ema_fast-self.macd.ema_slow,self.macd.signal_ema)

    def _mark_session_unfilled(self, session_date, reason="NO_UNAMBIGUOUS_TICK_AFTER_CUTOFF"):
        if self.position is None:
            return
        trade=self.trades[-1]
        cutoff=datetime.combine(session_date,self.session_end,tzinfo=MSK)
        trade.update({"exit_time":None,"exit_price":None,"exit_reason":"SESSION_END_UNFILLED",
            "session_end_time":cutoff.isoformat(),"session_end_status":reason})
        self.events.append({"time":cutoff.isoformat(),"event":"SESSION_END_UNFILLED","reason":reason})
        self.position=None
        self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
        self.mst_ready=self.macd_ready=False

    def _close_at_session_end(self, ts, price):
        if self.position is None:
            return
        local=ts.astimezone(MSK)
        entry_local=datetime.fromisoformat(self.position["entry_time"]).astimezone(MSK)
        if local.date()>entry_local.date():
            self._mark_session_unfilled(entry_local.date())
            return
        if local.date()==entry_local.date() and local.time().replace(tzinfo=None)>=self.session_end:
            fill=price*(1-self.slippage_rate)
            gross=fill-self.position["entry_price"]
            trade=self.trades[-1]
            trade.update({"exit_time":ts.isoformat(),"exit_price":fill,"exit_reason":"SESSION_END",
                "gross_pnl_per_share":gross,"exit_commission":fill*self.commission_rate,
                "net_pnl_per_share":gross-self.position["entry_commission"]-fill*self.commission_rate})
            self.events.append({"time":ts.isoformat(),"event":"EXIT_SESSION_END","price":fill,
                "reference_trade_price":price})
            self.position=None
            self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
            self.mst_ready=self.macd_ready=False

    def _one_price(self,ts,price):
        self._close_at_session_end(ts,price)
        before_session_end=ts.astimezone(MSK).timetz().replace(tzinfo=None)<self.session_end
        minute=ts.astimezone(MSK).replace(second=0,microsecond=0,tzinfo=None)
        if self.current is None:self._start_bar(minute,price)
        elif minute!=self.current.minute:
            self._commit_bar(); self._start_bar(minute,price)
        else:
            self.current.high=max(self.current.high,price); self.current.low=min(self.current.low,price)
            self.current.close=price; self.current.close_known=True
        ms=self.mst.preview(self.current.high,self.current.low,self.current.close)
        bs=self.bst.preview(self.current.high,self.current.low,self.current.close)
        mc=self.macd.preview(self.current.close)
        mst_up=self.mst_event!=1 and ms["direction"]==1
        mst_down=self.mst_event==1 and ms["direction"]==-1
        bst_up=self.bst_event!=1 and bs["direction"]==1
        macd_up=self.macd_event is not None and self.macd_event[0]<=self.macd_event[1] and mc["macd"]>mc["signal"]
        macd_down=self.macd_event is not None and self.macd_event[0]>=self.macd_event[1] and mc["macd"]<mc["signal"]
        warmed=self.bar_count>=self.warmup_bars
        invalidated = self.position is None and (mst_down or macd_down)
        if invalidated:
            self.mst_ready=self.macd_ready=False; self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
            self.events.append({"time":ts.isoformat(),"event":"PERMISSION_RESET","mst_down":mst_down,"macd_down":macd_down})
        elif self.position is None and warmed and before_session_end:
            if mst_up:
                self.mst_ready=True; self.events.append({"time":ts.isoformat(),"event":"MST_UP"})
            if macd_up:
                self.macd_ready=True; self.events.append({"time":ts.isoformat(),"event":"MACD_CROSS_UP"})
        if self.position is None and warmed and before_session_end and bst_up:
            if self.mst_ready and self.macd_ready and not self.pending_entry:
                self.pending_entry=True; self.pending_signal_time=ts.isoformat(); self.pending_since=ts
                self.events.append({"time":ts.isoformat(),"event":"BST_UP_ARMED","bst_line":bs["line"],"confirm_seconds":self.confirm_seconds})
            else:self.events.append({"time":ts.isoformat(),"event":"BST_UP_IGNORED"})
        # A provisional BST signal must remain valid for the configured wall-clock
        # duration. No candle-close wait is used: confirmation is checked on each
        # next unambiguous trade tick, and the fill is made on that tick.
        if self.pending_entry and self.position is None:
            still_valid = (before_session_end and warmed and bs["direction"] == 1
                           and ms["direction"] == 1 and mc["macd"] > mc["signal"]
                           and self.mst_ready and self.macd_ready)
            if not still_valid:
                self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
                self.events.append({"time":ts.isoformat(),"event":"PENDING_ENTRY_CANCELLED_CONFIRMATION",
                    "bst_direction":bs["direction"],"mst_direction":ms["direction"],
                    "macd_bullish":mc["macd"] > mc["signal"]})
        entered_this_tick=False
        if self.pending_entry and self.position is None and warmed and before_session_end:
            elapsed=(ts-self.pending_since).total_seconds() if self.pending_since is not None else 0.0
            still_valid = (bs["direction"] == 1 and ms["direction"] == 1
                           and mc["macd"] > mc["signal"] and self.mst_ready and self.macd_ready)
            if self.pending_since is not None and ts > self.pending_since and elapsed >= self.confirm_seconds and still_valid:
                fill=price*(1+self.slippage_rate); stop=bs["line"]
                self.events.append({"time":ts.isoformat(),"event":"BST_CONFIRMATION_PASSED",
                    "elapsed_seconds":elapsed,"required_seconds":self.confirm_seconds})
                if stop is not None and stop<fill:
                    self.position={"signal_time":self.pending_signal_time,"entry_time":ts.isoformat(),
                        "entry_price":fill,"initial_stop_bst":stop,"stop_price":stop,
                        "confirm_seconds":self.confirm_seconds,
                        "entry_commission":fill*self.commission_rate,"stop_type":"INITIAL_BST_SL",
                        "be_active":False,"be_stop_price":None,
                        "ts_active":False,"trail_peak_price":None,
                        "trail_step_anchor":None,"trail_next_step_price":None}
                    self.trades.append(self.position.copy())
                    entered_this_tick=True
                    self.events.append({"time":ts.isoformat(),"event":"ENTRY","price":fill,
                        "initial_stop_bst":stop,"confirm_seconds":self.confirm_seconds})
                else:self.events.append({"time":ts.isoformat(),"event":"ENTRY_REJECTED_INVALID_BST_STOP","price":fill,"bst_line":stop})
                self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
        # Position protection is evaluated only on this unique trade timestamp.
        # First test the stop that was already active before this tick. Any stop
        # raised from this tick's price becomes active only on a later unique tick.
        if self.position is not None and not entered_this_tick:
            self._manage_position_tick(ts,price)
        self.mst_event,self.bst_event=ms["direction"],bs["direction"]
        self.macd_event=(mc["macd"],mc["signal"])

    def _manage_position_tick(self,ts,price):
        p=self.position
        if p is None:return
        entry=p["entry_price"]
        active_stop=p["stop_price"]
        if price<=active_stop:
            exit_price=price*(1-self.slippage_rate); gross=exit_price-entry
            reason=p.get("stop_type","INITIAL_BST_SL")
            trade=self.trades[-1]
            trade.update({"exit_time":ts.isoformat(),"exit_price":exit_price,"exit_reason":reason,
                "gross_pnl_per_share":gross,"exit_commission":exit_price*self.commission_rate,
                "net_pnl_per_share":gross-p["entry_commission"]-exit_price*self.commission_rate,
                "final_stop_price":active_stop,"final_stop_type":reason,
                "be_active":p.get("be_active",False),"ts_active":p.get("ts_active",False),
                "trail_peak_price":p.get("trail_peak_price")})
            self.events.append({"time":ts.isoformat(),"event":"EXIT_"+reason,
                "price":exit_price,"reference_trade_price":price,"active_stop":active_stop})
            self.position=None
            self.pending_entry=False; self.pending_signal_time=None; self.pending_since=None
            self.mst_ready=self.macd_ready=False
            return

        # BE is a one-time ratchet. It is not retroactively tested on this tick.
        if not p.get("be_active") and price>=entry*(1+self.be_activation_pct):
            be_stop=entry*(1+self.be_stop_level_pct)
            old=p["stop_price"]
            p["be_active"]=True
            p["be_stop_price"]=be_stop
            p["stop_price"]=max(old,be_stop)
            if p["stop_price"]>old:p["stop_type"]="BREAKEVEN_STOP"
            self.trades[-1].update({"be_active":True,"be_stop_price":be_stop,"stop_price":p["stop_price"],"stop_type":p.get("stop_type","INITIAL_BST_SL")})
            self.events.append({"time":ts.isoformat(),"event":"BE_ACTIVATED",
                "trigger_price":price,"be_stop":be_stop,"previous_stop":old,"new_stop":p["stop_price"]})

        # TS tracks the highest unique trade price after activation. The first
        # trail stop is created at activation; later ratchets require another
        # favourable move of trail_step_pct from the last ratchet anchor.
        if not p.get("ts_active") and price>=entry*(1+self.trail_activation_pct):
            p["ts_active"]=True
            p["trail_peak_price"]=price
            p["trail_step_anchor"]=price
            ts_stop=price*(1-self.trail_offset_pct)
            old=p["stop_price"]
            p["stop_price"]=max(old,ts_stop)
            if p["stop_price"]>old:p["stop_type"]="TRAILING_STOP"
            self.trades[-1].update({"ts_active":True,"trail_peak_price":price,"stop_price":p["stop_price"],"stop_type":p.get("stop_type","INITIAL_BST_SL")})
            p["trail_next_step_price"]=price*(1+self.trail_step_pct)
            self.events.append({"time":ts.isoformat(),"event":"TS_ACTIVATED",
                "trigger_price":price,"trail_peak_price":price,"previous_stop":old,
                "new_stop":p["stop_price"],"next_step_price":p["trail_next_step_price"]})
        elif p.get("ts_active"):
            p["trail_peak_price"]=max(p["trail_peak_price"],price)
            if price>=p["trail_next_step_price"]:
                old=p["stop_price"]
                ts_stop=p["trail_peak_price"]*(1-self.trail_offset_pct)
                p["stop_price"]=max(old,ts_stop)
                if p["stop_price"]>old:p["stop_type"]="TRAILING_STOP"
                self.trades[-1].update({"trail_peak_price":p["trail_peak_price"],"stop_price":p["stop_price"],"stop_type":p.get("stop_type","INITIAL_BST_SL")})
                p["trail_step_anchor"]=p["trail_peak_price"]
                p["trail_next_step_price"]=p["trail_step_anchor"]*(1+self.trail_step_pct)
                if p["stop_price"]>old:
                    self.events.append({"time":ts.isoformat(),"event":"TS_STOP_RAISED",
                        "trigger_price":price,"trail_peak_price":p["trail_peak_price"],
                        "previous_stop":old,"new_stop":p["stop_price"],
                        "next_step_price":p["trail_next_step_price"]})

    def run(self,ticks):
        i=0
        while i<len(ticks):
            j=i+1
            while j<len(ticks) and ticks[j].ts==ticks[i].ts:j+=1
            batch=ticks[i:j]; prices=[x.price for x in batch]
            if len(set(prices))>1:
                self.ambiguous_batches+=1
                minute=batch[0].ts.astimezone(MSK).replace(second=0,microsecond=0,tzinfo=None)
                if self.current is None:
                    self.current=Candle(minute,None,max(prices),min(prices),None,False)
                    self.mst_event=self.mst.direction; self.bst_event=self.bst.direction
                    self.macd_event=None if self.macd.signal_ema is None else (self.macd.ema_fast-self.macd.ema_slow,self.macd.signal_ema)
                elif minute!=self.current.minute:
                    self._commit_bar()
                    self.current=Candle(minute,None,max(prices),min(prices),None,False)
                    self.mst_event=self.mst.direction; self.bst_event=self.bst.direction
                    self.macd_event=None if self.macd.signal_ema is None else (self.macd.ema_fast-self.macd.ema_slow,self.macd.signal_ema)
                self.current.high=max(self.current.high,max(prices)); self.current.low=min(self.current.low,min(prices))
                # Any ambiguous batch makes the current minute close unknown
                # until a later unique timestamp supplies an unambiguous price.
                self.current.close_known=False
                # Do not choose an arbitrary close or infer an intrabatch signal/fill/stop.
            else:self._one_price(batch[0].ts,prices[0])
            i=j
        self._commit_bar()
        if self.position is not None and ticks:
            last_local=ticks[-1].ts.astimezone(MSK)
            entry_local=datetime.fromisoformat(self.position["entry_time"]).astimezone(MSK)
            if last_local.date()>entry_local.date() or (last_local.date()==entry_local.date() and last_local.timetz().replace(tzinfo=None)>=self.session_end):
                self._mark_session_unfilled(entry_local.date(),"NO_UNAMBIGUOUS_TICK_BEFORE_DATA_END")
        return self

    def summary(self,tick_count):
        closed=[t for t in self.trades if t.get("exit_price") is not None]
        unfilled=[t for t in self.trades if t.get("exit_reason")=="SESSION_END_UNFILLED"]
        return {"ticks_processed":tick_count,"bars_committed":self.bar_count,
            "trades_entered":len(self.trades),"trades_closed":len(closed),
            "open_positions":1 if self.position is not None else 0,
            "unexecuted_session_closes":len(unfilled),
            "ambiguous_timestamp_batches":self.ambiguous_batches,
            "net_pnl_per_share_sum":round(sum(t["net_pnl_per_share"] for t in closed),6),
            "confirm_seconds":self.confirm_seconds,
            "status":"RESEARCH_TRADE_TAPE_REPLAY_NOT_BID_ASK_EXECUTION"}

def run_from_files(root:Path,output:Path):
    dates=["2026-12-21","2026-12-22","2026-12-23"]
    ticks=load_ticks([root/"data"/"ticks_tbank"/f"VKCO_ticks_{d}.csv" for d in dates])
    engine=IntrabarEngine().run(ticks); output.mkdir(parents=True,exist_ok=True)
    summary=engine.summary(len(ticks))
    summary["warmup_bars"]=engine.warmup_bars
    summary["warmup_note"]="First 150 tick-built minutes are excluded from entries; no pre-period candle history is included."
    (output/"engine_summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    (output/"events.json").write_text(json.dumps(engine.events,indent=2),encoding="utf-8")
    with (output/"trades.csv").open("w",newline="",encoding="utf-8-sig") as f:
        fields=sorted({k for t in engine.trades for k in t})
        if fields:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(engine.trades)
    return summary

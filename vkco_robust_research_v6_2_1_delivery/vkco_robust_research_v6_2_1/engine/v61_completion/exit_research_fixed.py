"""FIXED copy of vkco_robust_research_v6_1/engine/exit_research.py.
The original file is NOT modified; this copy carries the fixes required by
ТЗ §5 and runs the full study on the full 81-day dataset:

FIX-1 (real bug): initial_stop_study() mode 'bst' for F4_n60_x1 used
      round_step_down(entry*0.992) — a duplicate of FIX08 — instead of the
      BST line captured at entry. The BST policy now uses the recorded
      bst_line for every family.
FIX-2: _replay_day() output now includes MFE/MAE (+ pct) and signal/entry
      timestamps per trade (ТЗ §6 mandatory fields); MFE/MAE are strictly
      post-entry (entry batch excluded — same rule as the fixed engine).
FIX-3: sequential_study() _restore() no longer writes a stale stop into a
      position opened in the same batch (restore only the same object).
FIX-4: fast npz tick loader (semantics identical to v61_engine.load_ticks).

Everything else (variant set X0/C1/C2/A1/A2/A3/S1 with their parameters,
entry configs, fold structure, cost model) is verbatim from the original.
NOTE (documented, not changed here): the original freezes entries from
SEQUENTIAL runs, so the frozen set depends on the family's own X0/X1 exit;
V6.2's Mode A uses the exit-independent signal stream instead.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timedelta, timezone, time as dtime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V61 = ROOT / "vkco_robust_research_v6_1"
sys.path.insert(0, str(V61 / "engine"))
from v61_engine import (MSK, SESSION_END, Position, V61Engine, default_exit,
                        prior_trading_days, round_step_down, Tick)  # noqa: E402
from run_stageBC import make_folds, full_session_days  # noqa: E402

FIXED = dict(x1_fix=True, entry_base_fix=True, peak_fix=True,
             mid_fix=True, warmup_hist_fix=True, reclaim_fix=True)

P_X0 = {"be_act": 0.0050, "be_level": 0.0014, "ts_act": 0.0050,
        "ts_step": 0.0100, "ts_off": 0.0040}

ENTRY_CONFIGS = {
    "F1_a":      {"entry": {"family": "F1", "mid": "prov"}, "exit": "X0"},
    "F4_n60_x1": {"entry": {"family": "F4", "lookback": 60}, "exit": "X1"},
    "F5_a_x1":   {"entry": {"family": "F5"}, "exit": "X1"},
}

import numpy as np


def fast_load_ticks(path) -> list:
    day = str(path).replace(".csv", "").split("VKCO_ticks_")[-1]
    npz = ROOT / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz"
    if not npz.exists():
        from v61_engine import load_ticks as _lt
        return _lt(Path(path))
    z = np.load(npz)
    ts_us, price = z["ts_us"], z["price"]
    from datetime import datetime as _dt
    out = []
    for us, p in zip(ts_us.tolist(), price.tolist()):
        out.append(Tick(_dt.fromtimestamp(us / 1e6, tz=timezone.utc), p, 1))
    return out


class TrailMgr:
    """V6 protocol §2/§3 registered variants — ported from trailing_stage3."""

    def __init__(self, kind, entry_price, initial_stop):
        self.kind = kind
        self.entry = entry_price
        self.stop = initial_stop
        self.stop_type = "INITIAL_SL"
        self.be_active = False
        self.ts_active = False
        self.peak = entry_price
        self.next_step = None

    def on_batch(self, b_close, b_high, b_low, atr=None, structural_low=None):
        if b_low <= self.stop:
            return min(self.stop, b_low)
        p = P_X0
        if b_high > self.peak:
            self.peak = b_high
        peak_pct = (self.peak - self.entry) / self.entry
        if not self.be_active and peak_pct >= p["be_act"]:
            be = self.entry * (1 + p["be_level"])
            if be > self.stop:
                self.stop = be
                self.stop_type = "BREAKEVEN_STOP"
            self.be_active = True
        k = self.kind
        if k == "X0":
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
                self.next_step = b_close * (1 + p["ts_step"])
                cand = self.peak * (1 - p["ts_off"])
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
            elif self.ts_active and b_close >= self.next_step:
                cand = self.peak * (1 - p["ts_off"])
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
                self.next_step = self.peak * (1 + p["ts_step"])
        elif k in ("C1", "C2"):
            off = 0.004 if k == "C1" else 0.008
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
            if self.ts_active:
                cand = self.peak * (1 - off)
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
        elif k in ("A1", "A2", "A3"):
            mult = {"A1": 1.5, "A2": 2.0, "A3": 2.5}[k]
            if not self.ts_active and b_close >= self.entry * (1 + p["ts_act"]):
                self.ts_active = True
            if self.ts_active and atr:
                cand = self.peak - mult * atr
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "TRAILING_STOP"
        elif k == "S1":
            if self.be_active and structural_low is not None:
                cand = structural_low * (1 - 0.001)
                if cand > self.stop:
                    self.stop = cand
                    self.stop_type = "STRUCTURAL_STOP"
        return None


def freeze_entries():
    days = full_session_days()
    folds = make_folds(days)
    seg_of = {}
    for k, fo in enumerate(folds):
        for d in fo["val"]:
            seg_of[d] = (k, "val")
        for d in fo["test"]:
            seg_of[d] = (k, "test")
    out = []
    for cname, ccfg in ENTRY_CONFIGS.items():
        for day in sorted(seg_of):
            warm = prior_trading_days(day, k=10)
            ticks = fast_load_ticks(ROOT / "data" / "ticks_tbank" /
                                    f"VKCO_ticks_{day}.csv")
            eng = V61Engine(ccfg["entry"], default_exit(ccfg["exit"]), warm, **FIXED)
            entries = []
            orig_maybe = eng._maybe_enter

            def hook(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                     mst_dir, bst_dir, macd_bull, bst_flip_up,
                     _eng=eng, _entries=entries, _day=day, _cfg=cname,
                     _seg=seg_of[day], _orig=orig_maybe):
                entered = _orig(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                                mst_dir, bst_dir, macd_bull, bst_flip_up)
                if entered:
                    pos = _eng.position
                    _entries.append({
                        "entry_id": f"{_cfg}__{_day}__{ts.isoformat()}",
                        "config": _cfg, "date": _day,
                        "fold": _seg[0], "segment": _seg[1],
                        "entry_time": pos.entry_time,
                        "entry_price": pos.entry_price,
                        "initial_stop": pos.initial_stop,
                        "bst_line": bs["line"], "bst_atr10": bs["atr"],
                        "mst_atr20": ms["atr"],
                    })
                return entered

            eng._maybe_enter = hook
            eng.run_day(ticks)
            out.extend(entries)
    d = V61 / "results" / "exit_research"
    d.mkdir(parents=True, exist_ok=True)
    with (d / "frozen_entries.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()) if out else ["none"])
        w.writeheader()
        w.writerows(out)
    print(f"frozen entries: {len(out)}", flush=True)
    return out


def _replay_day(ticks, entry_ts_iso, entry_price, initial_stop, kind,
                session_close=True):
    entry_ts = datetime.fromisoformat(entry_ts_iso)
    i, n = 0, len(ticks)
    mgr = TrailMgr(kind, entry_price, initial_stop)
    bar_lows = []
    cur_m = None
    cur_h = cur_l = cur_c = None
    prev_close = None
    atr10 = None
    trs = []
    mfe = 0.0        # FIX-2: post-entry excursions only
    mae = 0.0

    def commit_bar():
        nonlocal prev_close, atr10
        tr = (cur_h - cur_l) if prev_close is None else max(
            cur_h - cur_l, abs(cur_h - prev_close), abs(cur_l - prev_close))
        trs.append(tr)
        if len(trs) >= 10:
            atr10 = sum(trs[-10:]) / 10
        bar_lows.append(cur_l)
        prev_close = cur_c

    entry_idx = None
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        if ticks[j - 1].ts >= entry_ts:
            entry_idx = (i, j)
            break
        i = j
    if entry_idx is None:
        return None
    i, j = entry_idx
    exit_row = None
    first_batch = True
    while i < n:
        j = i + 1
        while j < n and ticks[j].ts == ticks[i].ts:
            j += 1
        batch = ticks[i:j]
        prices = [t.price for t in batch]
        ts = batch[-1].ts
        loc = ts.astimezone(MSK)
        for t in batch:
            m = t.ts.astimezone(MSK).replace(second=0, microsecond=0, tzinfo=None)
            if cur_m is None or m != cur_m:
                if cur_m is not None:
                    commit_bar()
                cur_m, cur_h, cur_l, cur_c = m, t.price, t.price, t.price
            else:
                cur_h = max(cur_h, t.price)
                cur_l = min(cur_l, t.price)
                cur_c = t.price
        if first_batch:
            # entry batch: pre-entry extremes never belong to the position
            first_batch = False
            i = j
            continue
        if loc.time().replace(tzinfo=None) >= SESSION_END:
            exit_row = {"exit_time": ts.isoformat(),
                        "exit_price": prices[-1] * (1 - 0.0002),
                        "exit_reason": "SESSION_END"}
            break
        b_low, b_high, b_close = min(prices), max(prices), prices[-1]
        mfe = max(mfe, (b_high - entry_price) / entry_price)   # FIX-2
        mae = min(mae, (b_low - entry_price) / entry_price)
        swing_low = min(bar_lows[-5:]) if len(bar_lows) >= 5 else None
        fill = mgr.on_batch(b_close, b_high, b_low, atr=atr10,
                            structural_low=swing_low)
        if fill is not None:
            exit_row = {"exit_time": ts.isoformat(),
                        "exit_price": fill * (1 - 0.0002),
                        "exit_reason": mgr.stop_type}
            break
        i = j
    if exit_row is None:
        exit_row = {"exit_time": ticks[-1].ts.isoformat(),
                    "exit_price": ticks[-1].price * (1 - 0.0002),
                    "exit_reason": "DATA_END"}
    gross = exit_row["exit_price"] - entry_price
    net = gross - entry_price * 0.0005 - exit_row["exit_price"] * 0.0005
    dur = (datetime.fromisoformat(exit_row["exit_time"]) - entry_ts).total_seconds()
    return {"entry_time": entry_ts_iso, "entry_price": round(entry_price, 4),
            "exit_time": exit_row["exit_time"],
            "exit_price": round(exit_row["exit_price"], 4),
            "exit_reason": exit_row["exit_reason"],
            "initial_stop": round(initial_stop, 4),
            "final_stop": round(mgr.stop, 4),
            "gross": round(gross, 5), "net": round(net, 5),
            "duration_sec": round(dur, 3),
            "mfe_pct": round(mfe * 100, 4), "mae_pct": round(mae * 100, 4),  # FIX-2
            "mfe_peak": round(mgr.peak, 4)}


def initial_stop_study(entries):
    """§6.2: BST vs BST−ATR(10) vs 0.8% on identical entries (X0 mgmt)."""
    rows = []
    tick_cache = {}
    for mode in ("bst", "bst_atr", "fix08"):
        for e in entries:
            if mode == "bst":                       # FIX-1: BST = the line itself
                stop = e["bst_line"] if e["bst_line"] else None
                if stop is None:
                    stop = round_step_down(e["entry_price"] * 0.992)
            elif mode == "bst_atr":
                base = e["bst_line"] if e["bst_line"] else e["entry_price"]
                stop = base - (e["bst_atr10"] or 0.0)
                stop = round_step_down(stop)
            else:
                stop = round_step_down(e["entry_price"] * (1 - 0.008))
            if stop is None or stop >= e["entry_price"]:
                rows.append({**e, "stop_mode": mode, "error": "invalid_stop"})
                continue
            day = e["date"]
            if day not in tick_cache:
                if len(tick_cache) > 2:
                    tick_cache.clear()
                tick_cache[day] = fast_load_ticks(
                    ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv")
            t = _replay_day(tick_cache[day], e["entry_time"],
                            e["entry_price"], stop, "X0")
            rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                              "fold", "segment")},
                         "stop_mode": mode, "initial_stop_calc": round(stop, 4),
                         **(t or {})})
    d = V61 / "results" / "exit_research"
    with (d / "initial_stop_trades.csv").open("w", newline="",
                                              encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"initial stop study rows: {len(rows)}", flush=True)


def trailing_study(entries):
    d = V61 / "results" / "exit_research"
    tick_cache = {}
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        rows = []
        for e in entries:
            if e["config"] == "F4_n60_x1":
                stop = round_step_down(e["entry_price"] * 0.992)
            else:
                stop = e["bst_line"] if e["bst_line"] else \
                    round_step_down(e["entry_price"] * 0.992)
            if stop is None or stop >= e["entry_price"]:
                rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                                  "fold", "segment")},
                            "trail": kind, "error": "invalid_stop"})
                continue
            if e["date"] not in tick_cache:
                if len(tick_cache) > 2:
                    tick_cache.clear()
                tick_cache[e["date"]] = fast_load_ticks(
                    ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{e['date']}.csv")
            t = _replay_day(tick_cache[e["date"]], e["entry_time"],
                            e["entry_price"], stop, kind)
            rows.append({**{k: e[k] for k in ("entry_id", "config", "date",
                                              "fold", "segment", "bst_atr10")},
                        "trail": kind, **(t or {})})
        with (d / f"trailing_modeA_{kind}.csv").open("w", newline="",
                                                      encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"trailing {kind}: {len(rows)} entries", flush=True)


def sequential_study():
    """§8 mode B: sequential single-position robot per (family, variant)."""
    d = V61 / "results" / "exit_research"
    days = full_session_days()
    folds = make_folds(days)
    seg_of = {}
    for k, fo in enumerate(folds):
        for s in ("val", "test"):
            for dd in fo[s]:
                seg_of[dd] = (k, s)
    for cname, ccfg in ENTRY_CONFIGS.items():
        rows = []
        for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
            for day in sorted(seg_of):
                warm = prior_trading_days(day, k=10)
                ticks = fast_load_ticks(ROOT / "data" / "ticks_tbank" /
                                        f"VKCO_ticks_{day}.csv")
                eng = V61Engine(ccfg["entry"], default_exit(ccfg["exit"]),
                                warm, **FIXED)
                mgr_state = {"mgr": None, "lows": [], "cur_m": None,
                             "cur_l": None, "prev_close": None, "trs": [],
                             "atr10": None}

                def commit_hook(eng=eng, st=mgr_state):
                    st["lows"].append(eng.cur_low)
                    tr = (eng.cur_high - eng.cur_low) if st["prev_close"] is None else max(
                        eng.cur_high - eng.cur_low,
                        abs(eng.cur_high - st["prev_close"]),
                        abs(eng.cur_low - st["prev_close"]))
                    st["trs"].append(tr)
                    if len(st["trs"]) >= 10:
                        st["atr10"] = sum(st["trs"][-10:]) / 10
                    st["prev_close"] = eng.cur_close

                eng._commit_bar_orig = eng._commit_bar

                def commit_bar():
                    eng._commit_bar_orig()
                    commit_hook()

                eng._commit_bar = commit_bar
                orig_enter = eng._maybe_enter

                def enter_hook(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                               mst_dir, bst_dir, macd_bull, bst_flip_up,
                               _eng=eng, _st=mgr_state, _k=kind, _orig=orig_enter,
                               _cfg=ccfg):
                    ok = _orig(ts, loc, b_close, b_high, b_low, ms, bs, mc,
                               mst_dir, bst_dir, macd_bull, bst_flip_up)
                    if ok and _st["mgr"] is None:
                        pos = _eng.position
                        _st["mgr"] = TrailMgr(_k, pos.entry_price,
                                               pos.initial_stop)
                        _st["entry"] = {"entry_time": pos.entry_time,
                                        "entry_price": pos.entry_price}
                        _st["init_stop"] = pos.initial_stop
                        _st["first"] = True
                    return ok

                eng._maybe_enter = enter_hook
                eng._manage_exits = lambda pos, b_close, b_high: None
                orig_stop_block = eng._process_batch

                def _neuter(eng):
                    if eng.position is not None:
                        eng._real_stop = eng.position.stop
                        eng.position.stop = -1e9

                def _restore(eng, pos_before):
                    # FIX-3: restore only if it is the SAME position object
                    if eng.position is not None and eng.position is pos_before \
                            and hasattr(eng, "_real_stop"):
                        eng.position.stop = eng._real_stop

                def run_with_mgr():
                    i, n = 0, len(ticks)
                    out_rows = []
                    while i < n:
                        j = i + 1
                        while j < n and ticks[j].ts == ticks[i].ts:
                            j += 1
                        batch = ticks[i:j]
                        prices = [t.price for t in batch]
                        vols = [t.quantity for t in batch]
                        mgr = mgr_state.get("mgr")
                        last = batch[-1]
                        ts = last.ts
                        loc = ts.astimezone(MSK)
                        b_low, b_high = min(prices), max(prices)
                        b_close = prices[-1]
                        if mgr is not None and not mgr_state.get("first", False):
                            swing_low = min(mgr_state["lows"][-5:]) if len(
                                mgr_state["lows"]) >= 5 else None
                            fill = mgr.on_batch(b_close, b_high, b_low,
                                                atr=mgr_state["atr10"],
                                                structural_low=swing_low)
                            if fill is not None:
                                exit_price = fill * (1 - 0.0002)
                                entry = mgr_state["entry"]
                                gross = exit_price - entry["entry_price"]
                                net = gross - entry["entry_price"] * 0.0005 \
                                    - exit_price * 0.0005
                                out_rows.append({
                                    "config": cname, "trail": kind, "date": day,
                                    "fold": seg_of[day][0],
                                    "segment": seg_of[day][1],
                                    "entry_time": entry["entry_time"],
                                    "entry_price": round(entry["entry_price"], 4),
                                    "exit_time": ts.isoformat(),
                                    "exit_price": round(exit_price, 4),
                                    "exit_reason": mgr.stop_type,
                                    "gross": round(gross, 5),
                                    "net": round(net, 5),
                                    "initial_stop": round(mgr_state["init_stop"], 4),
                                    "final_stop": round(mgr.stop, 4),
                                    "duration_sec": round(
                                        (ts - datetime.fromisoformat(
                                            entry["entry_time"])).total_seconds(), 3)})
                                mgr_state["mgr"] = None
                                _close_engine_pos(eng, ts, fill, mgr.stop_type)
                        elif mgr is not None and mgr_state.get("first", False):
                            mgr_state["first"] = False
                        _pos_before = eng.position
                        _neuter(eng)
                        orig_stop_block(batch, prices, vols)
                        _restore(eng, _pos_before)
                        if eng.position is not None and mgr_state.get("mgr") is None:
                            mgr_state["mgr"] = TrailMgr(kind, eng.position.entry_price,
                                                        eng.position.initial_stop)
                            mgr_state["entry"] = {
                                "entry_time": eng.position.entry_time,
                                "entry_price": eng.position.entry_price}
                            mgr_state["init_stop"] = eng.position.initial_stop
                            mgr_state["first"] = True
                        if mgr_state.get("mgr") and eng.position is None and \
                                mgr_state["mgr"].stop_type != "INITIAL_SL":
                            m = mgr_state["mgr"]
                            exit_row = eng.trades[-1]
                            entry = mgr_state["entry"]
                            out_rows.append({
                                "config": cname, "trail": kind, "date": day,
                                "fold": seg_of[day][0],
                                "segment": seg_of[day][1],
                                "entry_time": entry["entry_time"],
                                "entry_price": round(entry["entry_price"], 4),
                                "exit_time": exit_row.exit_time,
                                "exit_price": round(exit_row.exit_price, 4),
                                "exit_reason": "SESSION_END",
                                "gross": round(exit_row.gross, 5),
                                "net": round(exit_row.net, 5),
                                "initial_stop": round(mgr_state["init_stop"], 4),
                                "final_stop": round(m.stop, 4),
                                "duration_sec": None})
                            mgr_state["mgr"] = None
                        i = j
                    return out_rows

                rows.extend(run_with_mgr())
        with (d / f"sequential_modeB_{cname}.csv").open("w", newline="",
                                                        encoding="utf-8-sig") as f:
            if rows:
                keep = [r for r in rows if r.get("config") == cname]
                w = csv.DictWriter(f, fieldnames=list(keep[0].keys()))
                w.writeheader()
                w.writerows(keep)
            else:
                f.write("no_trades\n")
        print(f"sequential mode B {cname}: done", flush=True)


def _close_engine_pos(eng, ts, fill, reason):
    pos = eng.position
    if pos is None:
        return
    pos.exit_price = fill * (1 - 0.0002)
    pos.exit_time = ts.isoformat()
    pos.exit_reason = reason
    pos.exit_commission = pos.exit_price * eng.commission
    eng.trades.append(pos)
    eng.position = None
    eng.last_exit_ts = ts


def big_moves():
    """§7: future-potential table (diagnostic only)."""
    d = V61 / "results" / "exit_research"
    rows = []
    with open(d / "frozen_entries.csv", newline="", encoding="utf-8-sig") as f:
        ent = list(csv.DictReader(f))
    for e in ent:
        ticks = fast_load_ticks(ROOT / "data" / "ticks_tbank" /
                                f"VKCO_ticks_{e['date']}.csv")
        entry_ts = datetime.fromisoformat(e["entry_time"])
        prices = [(t.ts, t.price) for t in ticks if t.ts >= entry_ts]
        if not prices:
            continue
        entry_price = float(e["entry_price"])
        first_batch_ts = None
        mx = entry_price
        for ts, p in prices:
            if first_batch_ts is None:
                first_batch_ts = ts
                continue
            if ts == first_batch_ts:
                continue
            mx = max(mx, p)
        runup = (mx - entry_price) / entry_price
        rows.append({"entry_id": e["entry_id"], "config": e["config"],
                     "date": e["date"], "fold": e["fold"],
                     "segment": e["segment"],
                     "future_runup_pct": round(runup * 100, 4)})
    import pandas as pd
    pd.DataFrame(rows).to_csv(d / "future_runup.csv", index=False)
    for kind in ("X0", "C1", "C2", "A1", "A2", "A3", "S1"):
        try:
            tr = pd.read_csv(d / f"trailing_modeA_{kind}.csv")
        except FileNotFoundError:
            continue
        ru = pd.DataFrame(rows)
        m = tr.merge(ru, on="entry_id", suffixes=("", "_r"))
        m["captured_pct"] = ((m["exit_price"] - m["entry_price"]) /
                             m["entry_price"] * 100).round(4)
        m["capture_frac"] = (m["captured_pct"] /
                             m["future_runup_pct"]).round(4)
        m.to_csv(d / f"capture_{kind}.csv", index=False)
    print(f"big moves: {len(rows)} entries with future runup", flush=True)


def main():
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    entries = None
    if step in ("all", "freeze"):
        entries = freeze_entries()
    if step in ("all", "stop"):
        if entries is None:
            import pandas as pd
            entries = pd.read_csv(V61 / "results" / "exit_research" /
                                  "frozen_entries.csv").to_dict("records")
        initial_stop_study(entries)
    if step in ("all", "trail"):
        if entries is None:
            import pandas as pd
            entries = pd.read_csv(V61 / "results" / "exit_research" /
                                  "frozen_entries.csv").to_dict("records")
        trailing_study(entries)
    if step in ("all", "seq"):
        sequential_study()
    if step in ("all", "moves"):
        big_moves()


if __name__ == "__main__":
    main()

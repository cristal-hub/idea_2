"""V9 s10 — early-entry experimental arms (ТЗ §16 M1..M5, balance §17).

Arms run on W tick data, family F4_n60_x1 as the base reference:
  M1 reference      — engine-exact F4_BST (parity asserted vs s02)
  M2 MST-event      — entry on MST flip UP, permission MACD bull;
                      stop = BST line if defined else FIX08 (causal)
  M3 MACD-event     — entry on MACD bull flip, permission MST up;
                      stop = FIX08 (BST not required, never retroactive)
  M4 two-of-three   — entry when any 2 of {MST up, MACD bull, BST up} hold
                      (pair logged); stop = FIX08
  M5 M2 + BST later — entry per M2; later BST flip up may RAISE the stop
                      (never lower, never cancels the entry)
All arms: single position, cooldown 60s, session-end close, same costs.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CSV_DIR, W_DAYS, log, read_csv, write_csv)
from v9_journal import JournalSim
from sim import ENTRY_FAMILIES, trades_to_dicts
from exit_manager import Position

FIX08 = 0.008


class M5Manager:
    """Wraps ExitManager: X1 (no management) + causal BST-raise on bst_up."""

    def __init__(self, sim):
        self.sim = sim
        self.inner = sim.mgr

    def on_batch(self, pos, ts_us, ts_iso, b_close, b_high, b_low,
                 atr10=None, swing_low=None):
        ctx = self.sim._ctx_now
        if any(e[1] == "bst_up" for e in self.sim._ev_now) \
                and ctx.get("bs_line") is not None \
                and ctx["bs_line"] > pos.stop:
            self.inner._raise(pos, ts_us, ts_iso, float(ctx["bs_line"]),
                              "BST_CONFIRM_RAISE")


class ArmSim(JournalSim):
    def __init__(self, fam_cfg, arm, **kw):
        super().__init__(fam_cfg, "BST", "X1", **kw)
        self.arm = arm
        self._prev_count = 0
        self.arm_events: list = []
        if arm == "M5":
            self.mgr = M5Manager(self)

    def _maybe_enter_j(self, batch_idx, ts_us, ts, ts_iso, b_close, b_high,
                       b_low, bs, mst_dir, bst_dir, macd_bull, bst_flip_up,
                       warmed, in_session):
        ctx = self._ctx_now
        kinds = {e[1] for e in self._ev_now}
        sig = False
        stop = None
        note = ""
        if self.arm == "M1":
            sig = self._signal(ts, b_close, b_high, b_low, bs, mst_dir,
                               bst_dir, macd_bull, bst_flip_up)
            stop = bs["line"]
            note = "family_signal"
        elif self.arm == "M2":
            sig = "mst_up" in kinds and bool(macd_bull)
            stop = bs["line"] if bs["line"] is not None else \
                round_step_down_fill(b_close * (1 - FIX08))
            note = "mst_flip+macd_perm"
        elif self.arm == "M3":
            sig = "macd_bull_on" in kinds and mst_dir == 1
            stop = round_step_down_fill(b_close * (1 - FIX08))
            note = "macd_flip+mst_perm"
        elif self.arm == "M4":
            cnt = int(mst_dir == 1) + int(bool(macd_bull)) + int(bst_dir == 1)
            sig = cnt >= 2 and self._prev_count < 2
            self._prev_count = cnt
            stop = round_step_down_fill(b_close * (1 - FIX08))
            note = f"pair:{('MST' if mst_dir == 1 else '')}" \
                   f"{('+MACD' if macd_bull else '')}" \
                   f"{('+BST' if bst_dir == 1 else '')}"
        elif self.arm == "M5":
            sig = "mst_up" in kinds and bool(macd_bull)
            stop = bs["line"] if bs["line"] is not None else \
                round_step_down_fill(b_close * (1 - FIX08))
            note = "mst_flip+macd_perm+bst_later"
        if not sig:
            return False
        cd = self.fam.get("cooldown_sec", 60)
        if self.last_exit_ts is not None \
                and (ts - self.last_exit_ts).total_seconds() < cd:
            self.journal.append((ts_us, "blocked_cooldown", round(b_close, 4),
                                 None))
            return False
        fill = b_close * (1 + self.slippage)
        if stop is None or stop >= fill:
            self.arm_events.append((ts_us, "blocked_invalid_stop", note))
            return False
        stop_type = ("INITIAL_BST_SL"
                     if bs["line"] is not None and stop == bs["line"]
                     else "FIXED_SL_ARM")
        pos = Position(signal_ts=ts_iso, signal_batch_idx=batch_idx,
                       entry_ts=ts_iso, entry_batch_idx=batch_idx,
                       entry_price=fill, entry_decision_price=b_close,
                       initial_stop=stop, stop=stop, stop_type=stop_type,
                       entry_commission=fill * self.commission)
        pos.stop_path[0] = (ts_us, stop, stop_type)
        pos.peak = max(pos.entry_price, b_close)
        pos.mfe = max(0.0, (pos.peak - pos.entry_price) / pos.entry_price)
        pos.mae = 0.0
        self.position = pos
        self.journal.append((ts_us, f"entry_{self.arm}", round(fill, 4),
                             round(stop, 4)))
        return True


def round_step_down_fill(p: float) -> float:
    import math
    return math.floor(p / 0.05 + 1e-12) * 0.05


def _run_arm(job):
    arm, day = job
    cp = CHK_DIR / "arms" / arm / f"{day}.json"
    if cp.exists():
        return arm, day, "cached"
    from data_io import DayData
    from v9_common import warmup_v622
    dd = DayData(day)
    sim = ArmSim(ENTRY_FAMILIES["F4_n60_x1"], arm, warmup_days=warmup_v622(day))
    sim.run_day(dd)
    trades = trades_to_dicts(sim.trades)
    cp.parent.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"arm": arm, "day": day,
                               "trades": [{k: v for k, v in t.items()
                                           if k != "stop_path"}
                                          for t in trades]}), encoding="utf-8")
    tmp.rename(cp)
    return arm, day, f"{len(trades)}"


def main() -> int:
    ARMS = ["M1", "M2", "M3", "M4", "M5"]
    jobs = [(a, d) for a in ARMS for d in W_DAYS]
    log(f"s10: {len(jobs)} arm-day tasks")
    with Pool(6) as pool:
        for i, (a, d, st) in enumerate(pool.imap_unordered(_run_arm, jobs, 4)):
            pass
    log("  arms done")

    # parity: M1 == s02 baseline F4_BST (full field compare on all days)
    base = defaultdict(list)
    for t in read_csv(V9_BASE := Path(__file__).resolve().parents[1]
                      / "csv" / "trades_W_F4_BST.csv"):
        base[t["entry_ts"][:10]].append(t)
    m1 = defaultdict(list)
    for d in W_DAYS:
        p = CHK_DIR / "arms" / "M1" / f"{d}.json"
        for t in json.loads(p.read_text(encoding="utf-8"))["trades"]:
            m1[d].append(t)
    parity_bad = 0
    for d in W_DAYS:
        b = base.get(d, [])
        m = m1.get(d, [])
        if len(b) != len(m):
            parity_bad += 1
            continue
        for bt, mt in zip(b, m):
            for k in ("entry_ts", "exit_ts", "exit_reason"):
                if bt[k] != mt[k]:
                    parity_bad += 1
                    break
            else:
                if abs(float(bt["net"]) - float(mt["net"])) > 1e-9:
                    parity_bad += 1
    log(f"  M1 parity vs engine baseline: {'OK' if parity_bad == 0 else parity_bad}")

    # merge arm trades + balance (N)
    all_trades = []
    for a in ARMS:
        for d in W_DAYS:
            p = CHK_DIR / "arms" / a / f"{d}.json"
            for t in json.loads(p.read_text(encoding="utf-8"))["trades"]:
                t["arm"] = a
                t["day"] = d
                all_trades.append(t)
    write_csv(CSV_DIR / "early_entry_trades.csv", all_trades)

    # impulse catch (W, threshold >= 0.8%) — times parsed tz-aware
    from v9_common import MSK
    from datetime import datetime

    def p_us(iso: str) -> int:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MSK)
        return int(dt.timestamp() * 1e6)

    catalog = [r for r in read_csv(CSV_DIR / "impulse_catalog.csv")
               if r["segment"] == "W" and float(r["threshold_pct"]) >= 0.8]
    wins = {}
    for imp in catalog:
        wins[imp["impulse_id"]] = (p_us(imp["base_ts"]), p_us(imp["peak_ts"]))

    def caught_set(trades_list):
        s = set()
        entry_us = {id(t): p_us(t["entry_ts"]) for t in trades_list}
        for imp_id, (b, e) in wins.items():
            for t in trades_list:
                u = entry_us[id(t)]
                if b <= u <= e:
                    s.add(imp_id)
                    break
        return s
    bal_rows = []
    m1_by_arm = {a: [t for t in all_trades if t["arm"] == a] for a in ARMS}
    m1_catch = caught_set(m1_by_arm["M1"])
    for a in ARMS:
        trs = m1_by_arm[a]
        nets = [float(t["net"]) for t in trs]
        gw = sum(x for x in nets if x > 0)
        gl = -sum(x for x in nets if x <= 0)
        m1_keys = {(t["day"], t["entry_ts"]) for t in m1_by_arm["M1"]}
        a_keys = {(t["day"], t["entry_ts"]) for t in trs}
        added = [t for t in trs if (t["day"], t["entry_ts"]) not in m1_keys]
        lost = [t for t in m1_by_arm["M1"]
                if (t["day"], t["entry_ts"]) not in a_keys]
        catch = caught_set(trs)
        eq = __import__("operator").eq
        bal_rows.append({
            "arm": a,
            "n_trades": len(trs), "net": round(sum(nets), 4),
            "pf": round(gw / gl, 4) if gl > 0 else "",
            "winrate": round(sum(1 for x in nets if x > 0) / len(nets), 4)
            if nets else "",
            "max_dd": round(__import__("v9_common").metrics_from_trades(
                [dict(t) for t in trs]).get("max_dd", 0) if trs else 0, 4),
            "n_added_entries": len(added),
            "added_good": sum(1 for t in added if float(t["net"]) > 0),
            "added_bad": sum(1 for t in added if float(t["net"]) <= 0),
            "n_lost_entries": len(lost),
            "lost_good": sum(1 for t in lost if float(t["net"]) > 0),
            "lost_bad": sum(1 for t in lost if float(t["net"]) <= 0),
            "fast_stops": sum(1 for t in trs
                              if float(t["duration_sec"] or 0) < 30
                              and float(t["net"]) <= 0),
            "impulses_caught_ge08": len(catch),
            "impulse_catch_delta_vs_M1": len(catch - m1_catch),
        })
    write_csv(CSV_DIR / "early_entry_comparison.csv", bal_rows)
    for r in bal_rows:
        log(f"  {r['arm']}: n={r['n_trades']} net={r['net']} "
            f"pf={r['pf']} added={r['n_added_entries']}"
            f"(good {r['added_good']}/bad {r['added_bad']}) "
            f"lost={r['n_lost_entries']} catch+={r['impulse_catch_delta_vs_M1']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

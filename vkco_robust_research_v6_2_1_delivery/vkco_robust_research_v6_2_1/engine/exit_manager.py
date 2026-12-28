"""V6.2 exit management — canonical variant set + initial stop policies.

Variant parameters follow vkco_robust_research_v6_1/engine/exit_research.py
(TrailMgr), with ONE documented disambiguation required by ТЗ §11:
breakeven activation uses the batch CLOSE (V6.1 engine X0 semantics),
not the peak, in every variant. X0 replicates v61_engine._manage_exits
bit-exactly (certified by tests); X1 = no management (initial stop only).

Initial stop policies (ТЗ §8):
  BST      — BST line at entry            (causal, from entry-batch preview)
  BST_ATR  — BST line minus ATR(10)       (causal, rounded down to grid)
  FIX08    — 0.8% from fill               (rounded down to grid)
  PROTOCOL — family protocol stop of V6.1: X1-configs -> FIX08, X0 -> BST

Hard invariants (tested):
  * stop NEVER decreases:  new_stop = max(prev_stop, candidate)
  * stops are known at entry; LONG stop strictly below the slipped fill
  * stop execution: fill = min(stop, batch_low) * (1 - slippage)
  * entry batch of a position is never stop-tested (pre-entry extremes
    excluded — V6.1 peak_fix semantics)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

PRICE_STEP = 0.05


def round_step_down(p: float) -> float:
    return math.floor(p / PRICE_STEP + 1e-12) * PRICE_STEP


# ---------------------------------------------------------------- variants
VARIANTS = {
    # X0 — V6.1 control: BE at close>=+0.50% -> stop=entry*(1+0.14%);
    # trail activates at close>=+0.50%, raised in +1.00% steps to peak*(1-0.40%)
    "X0": dict(kind="X0", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, ts_step=0.0100, ts_off=0.0040),
    # C1 — classic (continuous ratchet) trailing, offset 0.40% below peak
    "C1": dict(kind="C1", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, off=0.0040),
    # C2 — wider classic trailing, offset 0.80% below peak
    "C2": dict(kind="C2", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, off=0.0080),
    # A1 — ATR trailing, mult 1.5 (distance = 1.5 * ATR10 below peak)
    "A1": dict(kind="A1", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, atr_mult=1.5),
    # A2 — ATR trailing, mult 2.0
    "A2": dict(kind="A2", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, atr_mult=2.0),
    # A3 — ATR trailing, mult 2.5 (strong-impulse room; criterion = ATR10,
    #        available at decision time, never the future move)
    "A3": dict(kind="A3", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, atr_mult=2.5),
    # S1 — structural: after BE active, stop = swing low (last 5 committed
    #      1m bars) * (1 - 0.10%)
    "S1": dict(kind="S1", be_act=0.0050, be_level=0.0014,
               swing_bars=5, swing_buf=0.0010),
    # X1 — no management: initial stop only (V6.1 X1 protocol)
    "X1": dict(kind="X1"),
}

INITIAL_STOPS = ("BST", "BST_ATR", "FIX08", "PROTOCOL")


@dataclass
class Position:
    """One (virtual or sequential) LONG position, 1 share."""
    signal_ts: str                 # batch ts where the entry signal fired
    signal_batch_idx: int
    entry_ts: str
    entry_batch_idx: int
    entry_price: float             # slipped fill (decision close * (1+slip))
    entry_decision_price: float    # raw batch close (for cost decomposition)
    initial_stop: float
    stop: float
    stop_type: str = "INITIAL_SL"
    entry_commission: float = 0.0
    exit_ts: Optional[str] = None
    exit_ts_raw: Optional[float] = None
    exit_price: Optional[float] = None
    exit_raw_price: Optional[float] = None
    exit_reason: Optional[str] = None
    exit_commission: float = 0.0
    mfe: float = 0.0               # max favorable excursion, fraction of entry
    mae: float = 0.0               # max adverse excursion, fraction
    mfe_ts: Optional[str] = None
    mae_ts: Optional[str] = None
    peak: float = 0.0
    be_active: bool = False
    ts_active: bool = False
    be_ts: Optional[str] = None
    trail_ts: Optional[str] = None
    first_stop_activation_ts: Optional[str] = None
    next_step: Optional[float] = None
    stop_path: list = field(default_factory=list)   # (ts_us, stop, type)

    def __post_init__(self):
        self.peak = self.entry_price
        self.stop_path.append((None, self.initial_stop, "INITIAL_SL"))

    def close_out(self, ts_us: float, ts_iso: str, raw_price: float, reason: str,
                  commission_rate: float, slippage_rate: float):
        self.exit_ts_raw = ts_us
        self.exit_ts = ts_iso
        self.exit_raw_price = raw_price
        self.exit_price = raw_price * (1 - slippage_rate)
        self.exit_reason = reason
        self.exit_commission = self.exit_price * commission_rate

    @property
    def gross(self) -> float:
        return self.exit_price - self.entry_price

    @property
    def net(self) -> float:
        return self.gross - self.entry_commission - self.exit_commission

    @property
    def entry_slip_cost(self) -> float:
        return self.entry_price - self.entry_decision_price

    @property
    def exit_slip_cost(self) -> float:
        return self.exit_raw_price - self.exit_price if self.exit_raw_price else 0.0

    @property
    def duration_sec(self) -> Optional[float]:
        if self.exit_ts is None:
            return None
        from datetime import datetime
        return (datetime.fromisoformat(self.exit_ts) -
                datetime.fromisoformat(self.entry_ts)).total_seconds()


class ExitManager:
    """Per-batch stop management. Mirrors V6.1 X0 semantics exactly;
    variants per canonical table above."""

    def __init__(self, params: dict, commission=0.0005, slippage=0.0002):
        self.p = params
        self.commission = commission
        self.slippage = slippage

    def on_batch(self, pos: Position, ts_us: float, ts_iso: str, b_close: float,
                 b_high: float, b_low: float, atr10=None, swing_low=None):
        """Update stop levels AFTER the position survived this batch.
        Returns None (exit testing is done by the caller via batch low)."""
        p = self.p
        k = p["kind"]
        if k == "X1":
            return
        # --- breakeven (V6.1 X0: activation on batch CLOSE)
        if not pos.be_active and k != "X1":
            if b_close >= pos.entry_price * (1 + p.get("be_act", 0.0050)):
                be = pos.entry_price * (1 + p.get("be_level", 0.0014))
                if be > pos.stop:
                    self._raise(pos, ts_us, ts_iso, be, "BREAKEVEN_STOP")
                pos.be_active = True
                pos.be_ts = ts_iso
                if pos.first_stop_activation_ts is None:
                    pos.first_stop_activation_ts = ts_iso
        if k == "X0":
            if not pos.ts_active and b_close >= pos.entry_price * (1 + p["ts_act"]):
                pos.ts_active = True
                pos.trail_ts = ts_iso
                pos.peak = max(pos.peak, b_close)
                pos.next_step = b_close * (1 + p["ts_step"])
                cand = pos.peak * (1 - p["ts_off"])
                if cand > pos.stop:
                    self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
            elif pos.ts_active:
                pos.peak = max(pos.peak, b_close)
                if b_close >= pos.next_step:
                    cand = pos.peak * (1 - p["ts_off"])
                    if cand > pos.stop:
                        self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
                    pos.next_step = pos.peak * (1 + p["ts_step"])
        elif k in ("C1", "C2"):
            if not pos.ts_active and b_close >= pos.entry_price * (1 + p["ts_act"]):
                pos.ts_active = True
                pos.trail_ts = ts_iso
            if pos.ts_active:
                cand = pos.peak * (1 - p["off"])
                if cand > pos.stop:
                    self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
        elif k in ("A1", "A2", "A3"):
            if not pos.ts_active and b_close >= pos.entry_price * (1 + p["ts_act"]):
                pos.ts_active = True
                pos.trail_ts = ts_iso
            if pos.ts_active and atr10 is not None:
                cand = pos.peak - p["atr_mult"] * atr10
                if cand > pos.stop:
                    self._raise(pos, ts_us, ts_iso, cand, "ATR_TRAILING_STOP")
        elif k == "S1":
            if pos.be_active and swing_low is not None:
                cand = swing_low * (1 - p["swing_buf"])
                if cand > pos.stop:
                    self._raise(pos, ts_us, ts_iso, cand, "STRUCTURAL_STOP")

    def _raise(self, pos: Position, ts_us, ts_iso, new_stop: float, stop_type: str):
        # HARD RULE: a LONG stop never decreases (ТЗ §12)
        assert new_stop > pos.stop, "stop must strictly increase here"
        pos.stop = new_stop
        pos.stop_type = stop_type
        pos.stop_path.append((ts_us, new_stop, stop_type))
        if pos.first_stop_activation_ts is None:
            pos.first_stop_activation_ts = ts_iso


# ------------------------------------------------------- initial stops
def initial_stop(policy: str, fill_price: float, decision_price: float,
                 bst_line=None, bst_atr10=None):
    """Causal initial stop for LONG. Returns (stop, defined) — defined=False
    when the policy needs data that is unavailable at entry."""
    if policy == "FIX08":
        return round_step_down(fill_price * (1 - 0.008)), True
    if policy == "BST":
        if bst_line is None:
            return None, False
        return bst_line, True
    if policy == "BST_ATR":
        if bst_line is None:
            return None, False
        atr = bst_atr10 if bst_atr10 is not None else 0.0
        return round_step_down(bst_line - atr), True
    raise ValueError(f"unknown stop policy {policy}")


def protocol_stop(family_exit_kind: str, fill_price: float, bst_line=None):
    """V6.1 family-protocol stop: X1 -> FIX08, X0 -> BST line."""
    if family_exit_kind == "X1":
        return round_step_down(fill_price * (1 - 0.008)), True
    if bst_line is None:
        return None, False
    return bst_line, True

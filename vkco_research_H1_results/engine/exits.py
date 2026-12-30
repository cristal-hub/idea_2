"""Exit management — verbatim port of V6.1/V6.2 semantics to the TF engine.

Every variant keeps V6.1 batch-level semantics; the "batch" here is the same
equal-timestamp tick group, so management decisions happen per BATCH (tick
granularity), not per TF bar.  ATR/Swing inputs come from CLOSED TF bars.

Initial stop policies (V6.1, ТЗ §13):
  BST     — BST SuperTrend(10,3) line as of the last CLOSED TF bar
  BST_ATR — BST line - ATR(10 TF bars), rounded DOWN to the 0.05 grid
  FIX08   — fill*(1-0.008), rounded DOWN to the grid
Hard invariants (tested in tests/):
  * a LONG stop NEVER decreases;  SHORT mirrors (never increases)
  * stop tested BEFORE management updates on the same batch
  * a NEW stop never applies retroactively within the same batch
  * entry batch is never stop-tested
  * stop fill = min(stop, batch_low) * (1 - slippage) for LONG (gap-through
    is filled at the market price — conservative), mirrored for SHORT
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

PRICE_STEP = 0.05


def round_step_down(p: float) -> float:
    return math.floor(p / PRICE_STEP + 1e-12) * PRICE_STEP


VARIANTS = {
    # X0 — V6.1 protocol: BE on batch close >= +0.50% -> entry*(1+0.14%);
    #      trail activates close >= +0.50%, raised in +1.00% steps to peak*(1-0.40%)
    "X0": dict(kind="X0", be_act=0.0050, be_level=0.0014,
               ts_act=0.0050, ts_step=0.0100, ts_off=0.0040),
    # C1 — continuous ratchet trailing, offset 0.40% below peak
    "C1": dict(kind="C1", be_act=0.0050, be_level=0.0014, ts_act=0.0050, off=0.0040),
    # C2 — wider trailing, offset 0.80%
    "C2": dict(kind="C2", be_act=0.0050, be_level=0.0014, ts_act=0.0050, off=0.0080),
    # A1..A3 — ATR trailing over TF-bar ATR(10)
    "A1": dict(kind="A1", be_act=0.0050, be_level=0.0014, ts_act=0.0050, atr_mult=1.5),
    "A2": dict(kind="A2", be_act=0.0050, be_level=0.0014, ts_act=0.0050, atr_mult=2.0),
    "A3": dict(kind="A3", be_act=0.0050, be_level=0.0014, ts_act=0.0050, atr_mult=2.5),
    # S1 — structural: swing low (last 5 closed TF bars) * (1-0.10%)
    "S1": dict(kind="S1", be_act=0.0050, be_level=0.0014, swing_bars=5, swing_buf=0.0010),
    # X1 — initial stop only
    "X1": dict(kind="X1"),
    # T5 — time exit after N minutes (no management); N set via variant_params
    "T5": dict(kind="T1", minutes=5),
    "T30": dict(kind="T1", minutes=30),
    "T60": dict(kind="T1", minutes=60),
    "T120": dict(kind="T1", minutes=120),
}

INITIAL_STOPS = ("BST", "BST_ATR", "FIX08", "PROTOCOL")


@dataclass
class Position:
    side: int                      # +1 LONG, -1 SHORT
    signal_ts: str
    signal_batch_idx: int
    entry_ts: str
    entry_batch_idx: int
    entry_price: float             # slipped fill
    entry_decision_price: float    # raw fill source price (batch close)
    initial_stop: float
    stop: float
    stop_type: str = "INITIAL_SL"
    entry_commission: float = 0.0
    exit_ts: Optional[str] = None
    exit_ts_us: Optional[int] = None
    exit_price: Optional[float] = None
    exit_raw_price: Optional[float] = None
    exit_reason: Optional[str] = None
    exit_commission: float = 0.0
    mfe: float = 0.0
    mae: float = 0.0
    mfe_ts: Optional[str] = None
    mae_ts: Optional[str] = None
    peak: float = 0.0              # best price since entry (side-aware input)
    be_active: bool = False
    ts_active: bool = False
    be_ts: Optional[str] = None
    trail_ts: Optional[str] = None
    first_stop_activation_ts: Optional[str] = None
    next_step: Optional[float] = None
    stop_path: list = field(default_factory=list)
    mfe_after_tmin: float = 0.0    # MFE at fixed horizons (for impulse capture)
    mae_after_tmin: float = 0.0

    def __post_init__(self):
        self.peak = self.entry_price
        self.stop_path.append((None, self.initial_stop, "INITIAL_SL"))

    def close_out(self, ts_us: int, ts_iso: str, raw_price: float, reason: str,
                  commission_rate: float, slippage_rate: float):
        self.exit_ts_us = ts_us
        self.exit_ts = ts_iso
        self.exit_raw_price = raw_price
        self.exit_price = raw_price * (1 - slippage_rate) if self.side == 1 \
            else raw_price * (1 + slippage_rate)
        self.exit_reason = reason
        self.exit_commission = self.exit_price * commission_rate

    @property
    def gross(self) -> float:
        return self.side * (self.exit_price - self.entry_price)

    @property
    def net(self) -> float:
        return self.gross - self.entry_commission - self.exit_commission

    @property
    def entry_slip_cost(self) -> float:
        return (self.entry_price - self.entry_decision_price) if self.side == 1 \
            else (self.entry_decision_price - self.entry_price)

    @property
    def exit_slip_cost(self) -> float:
        if self.exit_raw_price is None:
            return 0.0
        return (self.exit_raw_price - self.exit_price) if self.side == 1 \
            else (self.exit_price - self.exit_raw_price)


class ExitManager:
    """Per-batch stop management for LONG (+1) and SHORT (-1).

    Call AFTER the position survived the batch's stop test.  `extreme` is the
    batch favorable extreme (high for LONG, low for SHORT) — mirrors V6.1
    `pos.peak = max(pos.peak, b_high)`.
    """

    def __init__(self, params: dict, commission=0.0005, slippage=0.0002):
        self.p = params
        self.commission = commission
        self.slippage = slippage

    def on_batch(self, pos: Position, ts_us: int, ts_iso: str, b_close: float,
                 extreme: float, atr10=None, swing_level=None):
        p = self.p
        k = p["kind"]
        if k == "X1":
            return
        # --- breakeven on batch CLOSE (V6.1 X0 semantics; both sides)
        if not pos.be_active:
            act = pos.entry_price * (1 + p.get("be_act", 0.0050) * pos.side)
            if (pos.side == 1 and b_close >= act) or (pos.side == -1 and b_close <= act):
                be = pos.entry_price * (1 + p.get("be_level", 0.0014) * pos.side)
                self._raise(pos, ts_us, ts_iso, be, "BREAKEVEN_STOP")
                pos.be_active = True
                pos.be_ts = ts_iso
                if pos.first_stop_activation_ts is None:
                    pos.first_stop_activation_ts = ts_iso
        if k == "X0":
            ts_act = pos.entry_price * (1 + p["ts_act"] * pos.side)
            crossed = (b_close >= ts_act) if pos.side == 1 else (b_close <= ts_act)
            if not pos.ts_active and crossed:
                pos.ts_active = True
                pos.trail_ts = ts_iso
                pos.peak = self._best(pos.peak, extreme, pos.side)
                pos.next_step = b_close * (1 + p["ts_step"] * pos.side)
                cand = pos.peak * (1 - p["ts_off"] * pos.side)
                self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
            elif pos.ts_active:
                pos.peak = self._best(pos.peak, extreme, pos.side)
                reached = (b_close >= pos.next_step) if pos.side == 1 \
                    else (b_close <= pos.next_step)
                if reached:
                    cand = pos.peak * (1 - p["ts_off"] * pos.side)
                    self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
                    pos.next_step = pos.peak * (1 + p["ts_step"] * pos.side)
        elif k in ("C1", "C2"):
            ts_act = pos.entry_price * (1 + p["ts_act"] * pos.side)
            crossed = (b_close >= ts_act) if pos.side == 1 else (b_close <= ts_act)
            if not pos.ts_active and crossed:
                pos.ts_active = True
                pos.trail_ts = ts_iso
            if pos.ts_active:
                pos.peak = self._best(pos.peak, extreme, pos.side)
                cand = pos.peak * (1 - p["off"] * pos.side)
                self._raise(pos, ts_us, ts_iso, cand, "TRAILING_STOP")
        elif k in ("A1", "A2", "A3"):
            ts_act = pos.entry_price * (1 + p["ts_act"] * pos.side)
            crossed = (b_close >= ts_act) if pos.side == 1 else (b_close <= ts_act)
            if not pos.ts_active and crossed:
                pos.ts_active = True
                pos.trail_ts = ts_iso
            if pos.ts_active and atr10 is not None:
                pos.peak = self._best(pos.peak, extreme, pos.side)
                cand = pos.peak - p["atr_mult"] * atr10 * pos.side
                self._raise(pos, ts_us, ts_iso, cand, "ATR_TRAILING_STOP")
        elif k == "S1":
            if pos.be_active and swing_level is not None:
                cand = swing_level * (1 - p["swing_buf"] * pos.side)
                self._raise(pos, ts_us, ts_iso, cand, "STRUCTURAL_STOP")
        elif k == "T1":
            return

    @staticmethod
    def _best(a: float, b: float, side: int) -> float:
        """Peak = best favorable extreme since entry (high for LONG, low for SHORT)."""
        return max(a, b) if side == 1 else min(a, b)

    def _raise(self, pos: Position, ts_us, ts_iso, new_stop: float, stop_type: str):
        # HARD RULE (ТЗ §13): LONG stop never decreases; SHORT never increases.
        improved = (new_stop > pos.stop) if pos.side == 1 else (new_stop < pos.stop)
        if not improved:
            return
        pos.stop = new_stop
        pos.stop_type = stop_type
        pos.stop_path.append((ts_us, new_stop, stop_type))
        if pos.first_stop_activation_ts is None:
            pos.first_stop_activation_ts = ts_iso


def initial_stop(policy: str, side: int, fill_price: float,
                 bst_line=None, bst_atr10=None):
    """Causal initial stop.  Returns (stop, defined)."""
    if policy == "FIX08":
        lvl = fill_price * (1 - 0.008 * side)
        return round_step_down(lvl), True
    if policy == "BST":
        if bst_line is None:
            return None, False
        return bst_line, True
    if policy == "BST_ATR":
        if bst_line is None:
            return None, False
        atr = bst_atr10 if bst_atr10 is not None else 0.0
        return round_step_down(bst_line - atr * side), True
    raise ValueError(f"unknown stop policy {policy}")

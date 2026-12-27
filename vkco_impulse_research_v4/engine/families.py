"""V4 family definitions and the replay engine.

Three-layer logic per TZ section 6:
  A. Market Regime (permission) - state conditions, no freshness required;
  B. Setup - preparation states (pullback / compression / touch of line);
  C. Entry Trigger - an EVENT on a tick, separate from the permission.

Execution and exits are IDENTICAL to V3 for every family:
  - a fired trigger creates a WaitState (V3 WaitState, mode "A": entry is
    executed on the first later unambiguous tick - never on the signal tick
    itself, never retroactively at an open price);
  - fill = tick_price * (1 + slippage_buy);
  - initial stop = the BST line preview of the ENTRY tick (V3 stop source);
  - position management = V3 PositionGuard (SL / BE +0.50%->+0.14% /
    TS +0.50% act, 1.00% step, 0.40% offset; the stop is never lowered);
  - session close at 22:59 MSK, commission 0.05% / side, slippage 0.02% / side.

Only historical simulation; no real trading operations.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from vkco_strategy_tester_v3 import (
    WaitState, PositionGuard, EXIT_INITIAL_BST_SL,
)

# ---------------------------------------------------------------------------
# formal reason codes
# ---------------------------------------------------------------------------
R_WARMUP = "WARMUP"
R_AFTER_SESSION = "AFTER_SESSION_END"
R_P_MST = "PERM_MST_NOT_UP"
R_P_BST = "PERM_BST_NOT_UP"
R_P_MACD = "PERM_MACD_NOT_BULL"
R_F_MACD = "FILTER_MACD"
R_F_RSI = "FILTER_RSI"
R_F_ADX = "FILTER_ADX"
R_F_VWAP = "FILTER_VWAP"
R_F_EMA = "FILTER_EMA"
R_SETUP = "SETUP_NOT_MET"
R_BST_DOWN_CANCEL = "CANCEL_BST_DOWN"
R_PERM_LOST_CANCEL = "CANCEL_PERMISSION_LOST"
R_INVALID_STOP = "INVALID_STOP"

PERM_CODES = ("P_NONE", "P_MST_UP", "P_BST_UP", "P_MACD_BULL",
              "P_MST_MACD", "P_MST_BST")

# ---------------------------------------------------------------------------
# family configs
# ---------------------------------------------------------------------------

def base_config(config_id: str, family: str, permissions: Tuple[str, ...],
                trigger: str, params: Dict, indicator_mode: str = "INTRABAR",
                filters: Optional[Dict] = None, setup: Optional[Dict] = None) -> Dict:
    return {
        "config_id": config_id,
        "family": family,
        "permissions": tuple(permissions),
        "trigger": trigger,
        "params": params,
        "setup": setup or {},
        "filters": filters or {},
        "indicator_mode": indicator_mode,
    }


def build_primitive_configs() -> List[Dict]:
    """TZ sections 6-7 (stages 2-3): families A-F primitives.

    Family A - BST reversal: trigger = BST flip UP tick; permissions vary.
    Family B - trend continuation: MST+BST up, pullback, break of local high.
    Family C - range breakout: break of N-candle range top.
    Family D - pullback reclaim: MST up, touch of line, reclaim trigger.
    Family E - early momentum: tick-window momentum + nearest-high break.
    Family F - reversal early: after a decline, higher low / stop of lows,
               break of nearest local high or BST flip.
    """
    cfgs: List[Dict] = []
    # A: BST reversal
    cfgs.append(base_config("A_P0", "A", (), "bst_flip", {}))
    cfgs.append(base_config("A_Pmst", "A", ("P_MST_UP",), "bst_flip", {}))
    cfgs.append(base_config("A_Pmacd", "A", ("P_MACD_BULL",), "bst_flip", {}))
    cfgs.append(base_config("A_Pmst_macd", "A", ("P_MST_UP", "P_MACD_BULL"), "bst_flip", {}))
    # B: trend continuation (MST UP + BST UP), pullback depth x window x break len
    for depth, tag in ((0.001, "d10"), (0.0015, "d15")):
        for K in (3, 5):
            for H in (1, 3):
                cfgs.append(base_config(
                    f"B_{tag}_k{K}_h{H}", "B", ("P_MST_UP", "P_BST_UP"),
                    "break_high", {"depth": depth, "pullback_K": K, "break_H": H}))
    cfgs.append(base_config(
        "B_d10_k3_h1_voldry", "B", ("P_MST_UP", "P_BST_UP"), "break_high",
        {"depth": 0.001, "pullback_K": 3, "break_H": 1},
        setup={"volume_dry": True}))
    # C: range breakout, N candles x permissions
    for N in (3, 5, 10, 15, 20):
        cfgs.append(base_config(f"C_n{N}_P0", "C", (), "break_high",
                                {"range_N": N, "break_H": 0}))
        cfgs.append(base_config(f"C_n{N}_Pmst", "C", ("P_MST_UP",), "break_high",
                                {"range_N": N, "break_H": 0}))
        cfgs.append(base_config(f"C_n{N}_Pmstmacd", "C", ("P_MST_UP", "P_MACD_BULL"),
                                "break_high", {"range_N": N, "break_H": 0}))
    # D: pullback reclaim (MST UP), touch of BST/MST line in last 5 candles
    for trig, tag in (("reclaim_bst", "bst"), ("reclaim_mst", "mst"),
                      ("prev_high", "prevh"), ("pb3_high", "pb3")):
        cfgs.append(base_config(f"D_{tag}", "D", ("P_MST_UP",), trig,
                                {"touch_K": 5, "touch_tol": 0.001}))
    # E: early momentum
    for m0, tag in ((0.0005, "m05"), (0.001, "m10")):
        for vol in (None, 0.5):
            vtag = "v" if vol else "nov"
            for perms, ptag in ((("P_MST_UP",), "Pmst"),
                                (("P_MST_UP", "P_MACD_BULL"), "Pmm")):
                cfgs.append(base_config(
                    f"E_{tag}_{vtag}_{ptag}", "E", perms, "momentum",
                    {"m0": m0, "ticks": 20, "vol_factor": vol, "break_H": 3}))
    # F: reversal early
    for setup_kind, stag in (("hl3", "hl3"), ("nolow", "nolow")):
        for trig, ttag in (("break_high", "brk"), ("bst_flip", "bst")):
            cfgs.append(base_config(
                f"F_{stag}_{ttag}", "F", (), trig,
                {"decline_pct": 0.004, "break_H": 3},
                setup={"kind": setup_kind}))
    cfgs.append(base_config(
        "F_hl3_brk_hist", "F", (), "break_high",
        {"decline_pct": 0.004, "break_H": 3},
        setup={"kind": "hl3"}, filters={"macd": "hist_rising"}))
    return cfgs


# ---------------------------------------------------------------------------
# state evaluators
# ---------------------------------------------------------------------------

def _pick(df_f: Dict, key: str, L: int, mode: str, df):
    """Intrabar vs closed value of a feature at row i (L = last closed idx)."""
    if key.endswith("_c"):
        v = df_f[key][L] if L >= 0 else None
        return v
    return None


class _Eval:
    """Per-row state evaluator bound to a DayFeatures object."""

    def __init__(self, df, mode: str):
        self.df = df
        self.f = df.f
        self.mode = mode
        self.i = -1
        self.L = -1

    def row(self, i: int) -> None:
        self.i = i
        self.L = self.f["last_closed"][i]

    # direction / indicator state in the config's indicator mode
    def mst_dir(self) -> Optional[int]:
        if self.mode == "CLOSED_BAR":
            return self.f["mst_dir_c"][self.i]
        return self.f["mst_dir_i"][self.i]

    def bst_dir(self) -> Optional[int]:
        if self.mode == "CLOSED_BAR":
            return self.f["bst_dir_c"][self.i]
        return self.f["bst_dir_i"][self.i]

    def bst_line(self) -> Optional[float]:
        if self.mode == "CLOSED_BAR":
            return self.f["bst_line_c"][self.i]
        return self.f["bst_line_i"][self.i]

    def mst_line(self) -> Optional[float]:
        if self.mode == "CLOSED_BAR":
            return self.f["mst_line_c"][self.i]
        return self.f["mst_line_i"][self.i]

    def macd(self):
        if self.mode == "CLOSED_BAR":
            return self.f["macd_c"][self.i], self.f["macd_sig_c"][self.i], self.f["hist_c"][self.i]
        return self.f["macd_i"][self.i], self.f["macd_sig_i"][self.i], self.f["hist_i"][self.i]

    def hist_c_at(self, j: int) -> Optional[float]:
        return self.df.c_hist[j] if 0 <= j < self.df.ncandles else None

    def rsi(self) -> Optional[float]:
        if self.mode == "CLOSED_BAR":
            return self.f["rsi_c"][self.i]
        return self.f["rsi_i"][self.i]

    def rsi_c_at(self, j: int) -> Optional[float]:
        return self.df.c_rsi[j] if 0 <= j < self.df.ncandles else None

    def adx(self):
        if self.mode == "CLOSED_BAR":
            return self.f["adx_c"][self.i], self.f["pdi_c"][self.i], self.f["ndi_c"][self.i]
        return self.f["adx_i"][self.i], self.f["pdi_i"][self.i], self.f["ndi_i"][self.i]

    def vwap(self) -> Optional[float]:
        # tick VWAP is the session VWAP; identical definition for both modes
        return self.df.vwap[self.i]

    def vwap_c(self) -> Optional[float]:
        L = self.L
        return self.df.c_vwap_end[L] if L >= 0 else None

    def ema(self, period: int) -> Optional[float]:
        if self.mode == "CLOSED_BAR":
            return self.f[f"ema{period}_c"][self.i]
        return self.f[f"ema{period}_i"][self.i]

    def price(self) -> float:
        return self.df.stream[self.i][1]

    def local_high(self, N: int) -> Optional[float]:
        L = self.L
        return self.df.c_local_high[N][L] if L >= 0 else None

    def local_low(self, N: int) -> Optional[float]:
        L = self.L
        return self.df.c_local_low[N][L] if L >= 0 else None

    def candle_high(self, back: int) -> Optional[float]:
        """High of the candle `back` candles before the last closed one."""
        L = self.L - back
        if L < 0:
            return None
        return self.df.eng.candles[L]["high"]

    def candle_low_range(self, j_from: int, j_to: int) -> Optional[float]:
        """Min low of closed candles j_from..j_to inclusive (closed indices)."""
        lo = self.df.c_local_low
        if j_from < 0 or j_to >= self.df.ncandles or j_from > j_to:
            return None
        N = j_to - j_from + 1
        # min of lows over the window via local_low of window ending at j_to
        # restricted exactly: compute directly (small windows only)
        candles = self.df.eng.candles
        return min(candles[k]["low"] for k in range(j_from, j_to + 1))

    def vol_ma20(self) -> Optional[float]:
        L = self.L
        return self.df.c_vol_ma20[L] if L >= 0 else None

    def vol_ma5(self) -> Optional[float]:
        L = self.L
        return self.df.c_vol_ma5[L] if L >= 0 else None

    def minute_vol(self) -> float:
        return self.df.minute_vol[self.i] or 0.0

    def w20_pct(self) -> Optional[float]:
        L = self.L
        return self.df.c_w20_pct[L] if L >= 0 else None

    def since(self, event: str) -> Optional[float]:
        return self.df.since[event][self.i]


def check_permissions(codes, ev: _Eval) -> Optional[str]:
    """Return None if all permissions hold, else the first failing code."""
    for code in codes:
        if code == "P_NONE":
            continue
        if code == "P_MST_UP" and ev.mst_dir() != 1:
            return R_P_MST
        if code == "P_BST_UP" and ev.bst_dir() != 1:
            return R_P_BST
        if code == "P_MACD_BULL":
            line, sig, _ = ev.macd()
            if line is None or sig is None or line <= sig:
                return R_P_MACD
    return None


def check_filters(filters: Dict, ev: _Eval) -> Optional[str]:
    """Filters evaluated at the trigger tick (TZ stage 4). None = all pass."""
    L = ev.L
    macd_f = filters.get("macd", "none")
    if macd_f != "none":
        line, sig, hist = ev.macd()
        if line is None or sig is None:
            return R_F_MACD
        if macd_f == "bull_state" and not (line > sig):
            return R_F_MACD
        if macd_f == "hist_pos" and not (hist > 0):
            return R_F_MACD
        if macd_f == "hist_rising":
            h0 = ev.hist_c_at(L)
            h1 = ev.hist_c_at(L - 1)
            if h0 is None or h1 is None or not (h0 > h1):
                return R_F_MACD
        if macd_f == "hist_rising2":
            h0 = ev.hist_c_at(L)
            h1 = ev.hist_c_at(L - 1)
            h2 = ev.hist_c_at(L - 2)
            if None in (h0, h1, h2) or not (h0 > h1 > h2):
                return R_F_MACD
        if macd_f == "fresh30" and (ev.since("macd_up") is None or ev.since("macd_up") > 1800):
            return R_F_MACD
        if macd_f == "fresh10" and (ev.since("macd_up") is None or ev.since("macd_up") > 600):
            return R_F_MACD
    rsi_f = filters.get("rsi", "none")
    if rsi_f != "none":
        r = ev.rsi()
        if r is None:
            return R_F_RSI
        if rsi_f.startswith("rsi") and rsi_f[3:].isdigit():
            thr = float(rsi_f[3:])
            if r < thr:
                return R_F_RSI
        if rsi_f == "rsi_rising":
            r3 = ev.rsi_c_at(L - 3)
            if r3 is None or not (r > r3):
                return R_F_RSI
        if rsi_f == "rsi_recovering":
            last5 = [ev.rsi_c_at(L - k) for k in range(5)]
            if any(v is None for v in last5):
                return R_F_RSI
            if r < min(last5) + 3.0:
                return R_F_RSI
    adx_f = filters.get("adx", "none")
    if adx_f != "none":
        a, pdi, ndi = ev.adx()
        if a is None:
            return R_F_ADX
        if adx_f == "adx15" and not (a > 15):
            return R_F_ADX
        if adx_f == "adx20" and not (a > 20):
            return R_F_ADX
        if adx_f == "adx25" and not (a > 25):
            return R_F_ADX
        if adx_f == "adx_rising":
            a3 = ev.df.c_adx[L - 3] if L - 3 >= 0 else None
            if a3 is None or not (a > a3):
                return R_F_ADX
        if adx_f == "adx_falling":
            a3 = ev.df.c_adx[L - 3] if L - 3 >= 0 else None
            if a3 is None or not (a < a3):
                return R_F_ADX
        if adx_f == "di_plus" and (pdi is None or ndi is None or pdi <= ndi):
            return R_F_ADX
    vwap_f = filters.get("vwap", "none")
    if vwap_f != "none":
        p = ev.price()
        vw = ev.vwap()
        if vw is None:
            return R_F_VWAP
        if vwap_f == "above" and not (p > vw):
            return R_F_VWAP
        if vwap_f == "reclaim":
            vw_c = ev.vwap_c()
            vw_c_prev = ev.df.c_vwap_end[L - 1] if L >= 1 else None
            cross_now = p > vw  # intrabar reclaim at this tick
            cross_recent = (vw_c is not None and vw_c_prev is not None
                            and ev.df.eng.candles[L]["close"] > vw_c
                            and ev.df.eng.candles[L - 1]["close"] <= vw_c_prev)
            if not (cross_now or cross_recent):
                return R_F_VWAP
        if vwap_f == "dist05":
            vw_c = ev.vwap_c()
            if vw_c is None or (p - vw_c) / vw_c > 0.005:
                return R_F_VWAP
        if vwap_f == "slope_up":
            vw5 = ev.df.c_vwap_end[L - 5] if L >= 5 else None
            vw_c = ev.vwap_c()
            if vw_c is None or vw5 is None or not (vw_c > vw5):
                return R_F_VWAP
    ema_f = filters.get("ema", "none")
    if ema_f != "none":
        p = ev.price()
        e = ev.ema(int(ema_f.replace("ema", "")))
        if e is None or not (p > e):
            return R_F_EMA
    return None


def check_setup(setup: Dict, cfg: Dict, ev: _Eval) -> Optional[str]:
    """Family setup conditions (TZ stage 2 B). None = setup met."""
    L = ev.L
    fam = cfg["family"]
    params = cfg["params"]
    if fam == "B":
        depth = params["depth"]
        K = params["pullback_K"]
        hi20 = ev.local_high(20)
        loK = ev.local_low(K)
        if hi20 is None or loK is None:
            return R_SETUP
        if (hi20 - loK) < depth * ev.price():
            return R_SETUP
        if setup.get("volume_dry"):
            vma20 = ev.vol_ma20()
            low_candle_vol = None
            # volume of the candle that made the K-window low
            candles = ev.df.eng.candles
            lo_i = max(0, L - K + 1)
            k_low = min(range(lo_i, L + 1), key=lambda k: candles[k]["low"])
            low_candle_vol = ev.df.c_vol[k_low]
            if vma20 is None or low_candle_vol >= 0.7 * vma20:
                return R_SETUP
    elif fam == "D":
        K = params["touch_K"]
        tol = params["touch_tol"]
        line = ev.bst_line() if "bst" in cfg["trigger"] else ev.mst_line()
        if cfg["trigger"] in ("prev_high", "pb3_high"):
            line = ev.mst_line()
        loK = ev.local_low(K)
        if line is None or loK is None:
            return R_SETUP
        if loK > line * (1.0 + tol):
            return R_SETUP  # the pullback never came near the line
    elif fam == "F":
        decline = params["decline_pct"]
        hi20 = ev.local_high(20)
        if hi20 is None or (hi20 - ev.price()) < decline * ev.price():
            return R_SETUP  # not after a local decline
        kind = setup.get("kind")
        if kind == "hl3":
            lo_now = ev.candle_low_range(L - 2, L)
            lo_prev = ev.candle_low_range(L - 5, L - 3)
            if lo_now is None or lo_prev is None or lo_now <= lo_prev:
                return R_SETUP
        elif kind == "nolow":
            lo5_now = ev.local_low(5)
            lo5_prev = ev.df.c_local_low[5][L - 3] if L - 3 >= 0 else None
            if lo5_now is None or lo5_prev is None or lo5_now <= lo5_prev:
                return R_SETUP
    return None


def check_trigger(cfg: Dict, ev: _Eval, closed_flags: Dict) -> Tuple[bool, str]:
    """Entry trigger EVENT (TZ stage 2 C). Returns (fired, description)."""
    fam = cfg["family"]
    trig = cfg["trigger"]
    params = cfg["params"]
    mode = cfg["indicator_mode"]
    i = ev.i
    price = ev.price()
    if trig == "bst_flip":
        if mode == "CLOSED_BAR":
            return bool(closed_flags.get("bst_flip_up")), "bst_flip_up"
        return bool(ev.df.stream[i][6]), "bst_flip_up"
    if trig == "break_high":
        if mode == "CLOSED_BAR":
            if fam == "C":
                key = f"break_N{params['range_N']}"
            else:
                key = f"break_N{params['break_H']}"
            return bool(closed_flags.get(key)), key
        if fam == "C":
            level = ev.local_high(params["range_N"])
            return (level is not None and price > level), f"break_N{params['range_N']}"
        H = params["break_H"]
        level = ev.local_high(H)
        return (level is not None and price > level), f"break_N{H}"
    if trig == "reclaim_bst":
        line = ev.bst_line()
        if i == 0 or line is None:
            return False, "reclaim_bst"
        prev_p = ev.df.stream[i - 1][1]
        prev_l = ev.f["bst_line_c"][i - 1] if mode == "CLOSED_BAR" else ev.f["bst_line_i"][i - 1]
        fired = price > line and (prev_l is None or prev_p <= prev_l)
        return fired, "reclaim_bst"
    if trig == "reclaim_mst":
        line = ev.mst_line()
        if i == 0 or line is None:
            return False, "reclaim_mst"
        prev_p = ev.df.stream[i - 1][1]
        prev_l = ev.f["mst_line_c"][i - 1] if mode == "CLOSED_BAR" else ev.f["mst_line_i"][i - 1]
        fired = price > line and (prev_l is None or prev_p <= prev_l)
        return fired, "reclaim_mst"
    if trig == "prev_high":
        if mode == "CLOSED_BAR":
            return bool(closed_flags.get("break_N1")), "prev_candle_high"
        h = ev.candle_high(1)
        return (h is not None and price > h), "prev_candle_high"
    if trig == "pb3_high":
        if mode == "CLOSED_BAR":
            return bool(closed_flags.get("break_N3")), "pb3_high"
        h = ev.local_high(3)
        return (h is not None and price > h), "pb3_high"
    if trig == "momentum":
        T = params["ticks"]
        i0 = i - T
        if i0 < 0:
            return False, "momentum"
        p0 = ev.df.stream[i0][1]
        fired = (price - p0) / p0 >= params["m0"]
        desc = f"momentum_{params['m0']}_{T}t"
        if fired:
            if mode == "CLOSED_BAR":
                fired = bool(closed_flags.get(f"break_N{params['break_H']}"))
            else:
                level = ev.local_high(params["break_H"])
                fired = level is not None and price > level
        if fired and params.get("vol_factor"):
            vma = ev.vol_ma20()
            fired = vma is not None and ev.minute_vol() >= params["vol_factor"] * vma
        return fired, desc
    return False, trig


def closed_transitions(df, L_prev: int, L_new: int) -> Dict[str, bool]:
    """Closed-bar event flags when the last-closed index advanced.

    Recognized exactly like the engine recognizes intrabar flips, but only
    from CLOSED candle values: a flip/break becomes visible at the first row
    after the commit of the candle that produced it."""
    out = {"bst_flip_up": False, "mst_flip_up": False}
    for N in (1, 3, 5, 10, 15, 20):
        out[f"break_N{N}"] = False
    if L_new <= L_prev:
        return out
    bd = df.c_bst_dir
    md = df.c_mst_dir
    lh = df.c_local_high
    for k in range(max(1, L_prev + 1), L_new + 1):
        if bd[k] == 1 and bd[k - 1] is not None and bd[k - 1] != 1:
            out["bst_flip_up"] = True
        if md[k] == 1 and md[k - 1] is not None and md[k - 1] != 1:
            out["mst_flip_up"] = True
        for N in (1, 3, 5, 10, 15, 20):
            # candle k's high broke the N-window level formed before candle k
            prev_level = lh[N][k - 1] if k - 1 >= 0 else None
            if prev_level is not None and df.eng.candles[k]["high"] > prev_level:
                out[f"break_N{N}"] = True
    return out


# ---------------------------------------------------------------------------
# replay engine
# ---------------------------------------------------------------------------

def snapshot_entry_context(ev: _Eval, cfg: Dict, trigger_desc: str) -> Dict:
    L = ev.L
    line, sig, hist = ev.macd()
    a, pdi, ndi = ev.adx()
    p = ev.price()
    vw = ev.vwap()
    vw_c = ev.vwap_c()

    def _r(v, n=6):
        return round(v, n) if isinstance(v, (int, float)) else v

    return {
        "trigger": trigger_desc,
        "mst_dir": ev.mst_dir(), "bst_dir": ev.bst_dir(),
        "bst_line": _r(ev.bst_line()), "mst_line": _r(ev.mst_line()),
        "macd_line": _r(line), "macd_signal": _r(sig), "macd_hist": _r(hist),
        "macd_hist_c": _r(ev.hist_c_at(L)),
        "macd_up_ago_sec": ev.since("macd_up"),
        "bst_up_ago_sec": ev.since("bst_up"),
        "mst_up_ago_sec": ev.since("mst_up"),
        "rsi": _r(ev.rsi()),
        "adx": _r(a), "pdi": _r(pdi), "ndi": _r(ndi),
        "vwap": _r(vw), "vwap_dist_pct": _r((p - vw) / vw if vw else None),
        "above_vwap_c": (vw_c is not None and p > vw_c),
        "ema20": _r(ev.ema(20)), "ema50": _r(ev.ema(50)), "ema200": _r(ev.ema(200)),
        "local_high3": _r(ev.local_high(3)), "local_high20": _r(ev.local_high(20)),
        "local_low3": _r(ev.local_low(3)), "local_low10": _r(ev.local_low(10)),
        "local_low20": _r(ev.local_low(20)),
        "w20_pct": _r(ev.w20_pct()),
        "minute_vol": ev.minute_vol(),
        "vol_ma20": _r(ev.vol_ma20()),
        "closed_candle_idx": L,
        "closed_candle_close": _r(ev.df.eng.candles[L]["close"] if L >= 0 else None),
    }


def run_family(cfg: Dict, df, ctx, day: str, sample: str = "",
               costs_mult: float = 1.0) -> Dict:
    """Replay one family config over one day's causal features.

    costs_mult scales commission AND slippage (for cost-sensitivity runs).
    Returns {signals, trades, rejects, events, armed}.
    """
    f = df.f
    stream = df.stream
    n = len(stream)
    guard = PositionGuard(ctx)
    comm_b = ctx.commission_buy * costs_mult
    slip_b = ctx.slippage_buy * costs_mult
    comm_s = ctx.commission_sell * costs_mult
    slip_s = ctx.slippage_sell * costs_mult
    session_end = ctx.session_end
    mode = cfg["indicator_mode"]
    ev = _Eval(df, mode)

    trades: List[Dict] = []
    rejects: List[Dict] = []
    events: List[Dict] = []
    armed_log: List[Tuple] = []
    signals = 0

    wait: Optional[WaitState] = None
    wait_trig: Optional[str] = None
    position: Optional[Dict] = None
    last_local = None
    prev_L = -1
    closed_flags: Dict[str, bool] = {}

    # permission-aware wait invalidation: BST up for every family (V3
    # protective rule; a DOWN BST line cannot be a valid stop anyway),
    # MST/MACD only when they are actual permissions of this config
    perms = set(cfg["permissions"])
    need_mst = "P_MST_UP" in perms
    need_macd = "P_MACD_BULL" in perms

    def reject(ts, price, reasons, extra=None):
        row = {"day": day, "config_id": cfg["config_id"], "time": ts.isoformat(),
               "price": price, "reasons": reasons}
        if extra:
            row.update(extra)
        rejects.append(row)

    for i in range(n):
        rec = stream[i]
        ts, price = rec[0], rec[1]
        local_naive = rec[13]
        last_local = local_naive
        ev.row(i)
        L = ev.L

        # closed-bar transitions (when the last closed candle advanced)
        if L > prev_L:
            closed_flags = closed_transitions(df, prev_L, L)
            prev_L = L
        else:
            closed_flags = {}

        entered_this_tick = False

        # 1. session-end close (identical to V3 order)
        if position is not None and local_naive.time() >= session_end:
            guard.close_session_end(position, ts, price)
            position["exit_commission"] = position["exit_price"] * comm_s
            position["net_pnl_per_share"] = (position["gross_pnl_per_share"]
                                             - position["entry_commission"]
                                             - position["exit_commission"])
            _finalize_trade(position, cfg)
            position = None

        # 2. wait processing (entry on the first later tick)
        if wait is not None and ts > wait.ts:
            cancel = None
            if local_naive.time() >= session_end:
                cancel = R_AFTER_SESSION
            elif ev.bst_dir() != 1:
                cancel = R_BST_DOWN_CANCEL
            elif need_mst and ev.mst_dir() != 1:
                cancel = R_PERM_LOST_CANCEL
            elif need_macd:
                line, sig, _ = ev.macd()
                if line is None or sig is None or line <= sig:
                    cancel = R_PERM_LOST_CANCEL
            if cancel:
                reject(ts, price, [cancel], {"trigger_ts": wait.ts.isoformat()})
                events.append({"time": ts, "event": "WAIT_" + cancel})
                wait = None
                wait_trig = None
            else:
                fill = price * (1.0 + slip_b)
                stop, stop_reason = _stop_for_entry(ev, fill)
                if stop is None:
                    reject(ts, price, [stop_reason or R_INVALID_STOP],
                           {"trigger_ts": wait.ts.isoformat()})
                    wait = None
                    wait_trig = None
                elif stop >= fill:
                    reject(ts, price, [R_INVALID_STOP],
                           {"trigger_ts": wait.ts.isoformat(),
                            "entry_would": fill, "stop_would": stop})
                    wait = None
                    wait_trig = None
                else:
                    position = _open_position(cfg, df, day, sample, wait, ts, price,
                                              fill, stop, ev, trigger_desc=wait_trig,
                                              comm_b=comm_b)
                    trades.append(position)
                    wait = None
                    wait_trig = None
                    entered_this_tick = True
                    events.append({"time": ts, "event": "ENTRY", "price": fill,
                                   "stop": stop})

        # 3. arming (no position, no wait): permission + setup + filters + trigger
        warmed = bool(rec[11])
        before_se = bool(rec[12])
        if position is None and wait is None and warmed and before_se:
            fired, trig_desc = check_trigger(cfg, ev, closed_flags)
            if fired:
                signals += 1
                reason = check_permissions(cfg["permissions"], ev)
                if reason is None:
                    reason = check_setup(cfg.get("setup") or {}, cfg, ev)
                if reason is None:
                    reason = check_filters(cfg.get("filters") or {}, ev)
                if reason is None:
                    wait = WaitState(ts, price,
                                     rec[9] if mode == "INTRABAR" else None, rec[10])
                    wait_trig = trig_desc
                    armed_log.append((ts, trig_desc, price))
                    events.append({"time": ts, "event": "ENTRY_ARMED",
                                   "trigger": trig_desc})
                else:
                    reject(ts, price, [reason], {"trigger": trig_desc})

        # 4. position management (identical to V3; MAE/MFE tracked)
        if position is not None and not entered_this_tick:
            if price < position["_mae"]:
                position["_mae"] = price
            if price > position["_mfe"]:
                position["_mfe"] = price
            reason = guard.manage(position, ts, price)
            if reason is not None:
                position["exit_commission"] = position["exit_price"] * comm_s
                position["net_pnl_per_share"] = (position["gross_pnl_per_share"]
                                                 - position["entry_commission"]
                                                 - position["exit_commission"])
                _finalize_trade(position, cfg)
                events.append({"time": ts, "event": "EXIT_" + reason,
                               "price": position["exit_price"]})
                position = None

    # data-end handling (identical semantics to V3)
    if position is not None:
        if last_local is not None and last_local.time() >= session_end:
            from vkco_strategy_tester_v3 import EXIT_SESSION_END_UNFILLED
            from datetime import datetime
            guard.mark_unfilled(position, datetime.combine(
                last_local.date(), session_end).isoformat(),
                "NO_UNAMBIGUOUS_TICK_BEFORE_DATA_END")
        else:
            from vkco_strategy_tester_v3 import EXIT_OPEN_AT_DATA_END
            position["exit_reason"] = EXIT_OPEN_AT_DATA_END
        position = None

    return {"signals": signals, "trades": trades, "rejects": rejects,
            "events": events, "armed": armed_log}




def _stop_for_entry(ev: _Eval, fill: float) -> Tuple[Optional[float], Optional[str]]:
    """Initial stop = BST line preview of the ENTRY tick (V3 stop source)."""
    stop = ev.f["bst_line_i"][ev.i] if ev.mode == "INTRABAR" else ev.f["bst_line_c"][ev.i]
    if stop is None:
        return None, "INVALID_STOP_UNKNOWN"
    return stop, None


def _open_position(cfg, df, day, sample, wait, ts, price, fill, stop, ev,
                   trigger_desc, comm_b) -> Dict:
    ctx_entry = snapshot_entry_context(ev, cfg, trigger_desc)
    risk_pct = (fill - stop) / fill * 100.0 if fill else None
    return {
        "config_id": cfg["config_id"], "family": cfg["family"],
        "indicator_mode": cfg["indicator_mode"],
        "sample": sample, "day": day,
        "signal_time": wait.ts.isoformat(), "entry_time": ts.isoformat(),
        "entry_tick_price": price, "entry_price": fill,
        "initial_stop_bst": stop, "stop_price": stop,
        "stop_type": EXIT_INITIAL_BST_SL,
        "entry_commission": fill * comm_b,
        "risk_pct": risk_pct,
        "be_active": False, "be_stop_price": None,
        "ts_active": False, "trail_peak_price": None,
        "_mae": price, "_mfe": price,
        "entry_context": ctx_entry,
    }


def _finalize_trade(position: Dict, cfg: Dict) -> None:
    entry = position["entry_price"]
    position["mae_price"] = position.pop("_mae")
    position["mfe_price"] = position.pop("_mfe")
    position["mae_pct"] = round((position["mae_price"] - entry) / entry, 6)
    position["mfe_pct"] = round((position["mfe_price"] - entry) / entry, 6)

"""V9 common: paths, sample definitions, engine wiring, helpers.

All paths are derived from THIS file's location (repo-root relative),
no hardcoded user paths -> works on Windows and Linux (ТЗ §29).

Simulation domain disclosure (LIMITATIONS.md):
  ticks (npz/csv) exist ONLY for 2026-08-24..2026-12-25 (+8 DIAG days),
  therefore exact tick-level runs are possible only on window W.
  Candles exist for the full 509-day span (restored from the repo),
  so market-level impulse research and candle-resolution diagnostics
  cover the full evaluated sample.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

V9_DIR = Path(__file__).resolve().parents[1]     # .../vkco_causal_impulse_research_v9
REPO = V9_DIR.parent                              # repository checkout root
ENGINE_DIR = REPO / "vkco_baseline_restore" / "engine"

if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import data_io as eng_io                          # noqa: E402  (engine, read-only)
from metrics import metrics_from_trades           # noqa: E402

try:                                              # deterministic data root
    eng_io.set_data_root(REPO)
except Exception as _e:                           # pragma: no cover
    eng_io.ROOT = REPO
    eng_io.NPZ_DIR = REPO / "data" / "ticks_npz"

CSV_DIR = V9_DIR / "csv"
CHARTS_DIR = V9_DIR / "charts"
CASES_DIR = V9_DIR / "cases"
VERIF_DIR = V9_DIR / "verification"
LOGS_DIR = V9_DIR / "logs"
MANIFEST_DIR = V9_DIR / "manifest"
CHK_DIR = V9_DIR / "checkpoints"
CONFIGS_DIR = V9_DIR / "configs"
for _d in (CSV_DIR, CHARTS_DIR, CASES_DIR, VERIF_DIR, LOGS_DIR,
           MANIFEST_DIR, CHK_DIR, CONFIGS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- sample
SIM_START, SIM_END = "2024-12-26", "2026-12-25"
FIRST_10 = ["2024-12-26", "2024-12-27", "2024-12-30", "2025-01-03",
            "2025-01-06", "2025-01-08", "2025-01-09", "2025-01-10",
            "2025-01-13", "2025-01-14"]
DIAG_DAYS = set(eng_io.DIAG_DAYS)                 # 2026-12-01..2026-12-10
EVAL_START = "2025-01-15"
W_START, W_END = "2026-08-24", "2026-12-25"
WARM_FLOOR = "2024-11-01"
V71_ENGINE_EARLIEST = "2026-08-01"

CONFIGS = [("F4_n60_x1", "BST"), ("F4_n60_x1", "BST_ATR"),
           ("F5_a_x1", "FIX08")]
CONFIG_LABEL = {("F4_n60_x1", "BST"): "F4_BST",
                ("F4_n60_x1", "BST_ATR"): "F4_BST_ATR",
                ("F5_a_x1", "FIX08"): "F5_FIX08"}

# Reference numbers (delivery 2026-12-30, arm v622 X1, evaluated sample)
REFERENCE = {
    "F4_BST":     dict(eval_trades=1859, eval_net=-1094.92, eval_pf=0.527,
                       w_trades=274, w_net=21.7732, w_pf=1.096,
                       r_trades=1585, r_net=-1116.6932, r_pf=0.466),
    "F4_BST_ATR": dict(eval_trades=1589, eval_net=-960.45, eval_pf=0.565,
                       w_trades=237, w_net=22.3869, w_pf=1.098,
                       r_trades=1352, r_net=-982.8403, r_pf=0.503),
    "F5_FIX08":   dict(eval_trades=177, eval_net=-42.5078, eval_pf=0.823,
                       w_trades=42, w_net=12.7826, w_pf=1.302,
                       r_trades=135, r_net=-55.2905, r_pf=0.721),
}

# Pre-registered research parameters (ТЗ §5.1/§5.2/§11/§18; see configs/)
IMPULSE_THRESHOLDS_PCT = [0.3, 0.5, 0.8, 1.0, 1.5, 2.0, 3.0, 4.0]
M2_TARGETS_PCT = [0.5, 1.0, 2.0, 3.0, 4.0]
M2_ADVERSE_PCT = 0.3
M2_HORIZONS_MIN = [1, 3, 5, 10, 15, 30, 60, 0]    # 0 = до конца сессии
SCALE_CLASS = [(0.5, "small"), (1.0, "medium"), (2.0, "large"),
               (3.0, "very_large"), (float("inf"), "extreme")]
CATCH_EARLY_FRAC = 1.0 / 3.0
CATCH_LATE_FRAC = 2.0 / 3.0
HELD_CAPTURE_FRAC = 0.5
EARLY_EXIT_CONT_FRAC = 0.3


def scale_class(amp_pct: float) -> str:
    for hi, name in SCALE_CLASS:
        if amp_pct < hi:
            return name
    return "extreme"


# ------------------------------------------------------------ calendar
def candle_calendar() -> "list[str]":
    """Trading days = candle files with data (runner protocol)."""
    cal = []
    for p in sorted((REPO / "data" / "candles").glob("VKCO_1m_*.csv")):
        day = p.stem.replace("VKCO_1m_", "")
        try:
            with p.open(encoding="utf-8-sig") as f:
                if f.readline().strip() and f.readline().strip():
                    cal.append(day)
        except Exception:
            continue
    return cal


CALENDAR = candle_calendar()
CAL_SET = set(CALENDAR)


def warmup_v622(day: str, k: int = 10) -> "list[str]":
    d = datetime.fromisoformat(day).date()
    floor = datetime.fromisoformat(WARM_FLOOR).date()
    out = []
    while len(out) < k and d > floor:
        d -= timedelta(days=1)
        if d.isoformat() in CAL_SET:
            out.append(d.isoformat())
    out.reverse()
    return out


def warmup_v71_engine(day: str, k: int = 10) -> "list[str]":
    d = datetime.fromisoformat(day).date()
    earliest = datetime.fromisoformat(V71_ENGINE_EARLIEST).date()
    out = []
    while len(out) < k and d > earliest:
        d -= timedelta(days=1)
        if (REPO / "data" / "candles" / f"VKCO_1m_{d.isoformat()}.csv").exists():
            out.append(d.isoformat())
    out.reverse()
    return out


def segment_of(day: str) -> str:
    """W / R / excluded, on the EVALUATED sample."""
    if day in DIAG_DAYS or day in FIRST_10:
        return "excluded"
    if day < EVAL_START or day > SIM_END:
        return "excluded"
    return "W" if W_START <= day <= W_END else "R"


EVAL_DAYS = [d for d in CALENDAR if EVAL_START <= d <= SIM_END]          # 499
EVAL_SIM_DAYS = [d for d in EVAL_DAYS if d not in DIAG_DAYS]              # 491
W_DAYS = [d for d in EVAL_SIM_DAYS if W_START <= d <= W_END]              # 81
R_DAYS = [d for d in EVAL_SIM_DAYS if d not in W_DAYS]                    # 410
SIM_DAYS = [d for d in CALENDAR if d not in DIAG_DAYS]                    # 501


def tick_days() -> "list[str]":
    return sorted(p.stem.replace("VKCO_ticks_", "")
                  for p in (REPO / "data" / "ticks_npz").glob("VKCO_ticks_*.npz"))


# ------------------------------------------------- candle "batch" adapter
class CandleDayData:
    """A DayData-compatible object built from 1m candles (no ticks).

    Each candle row becomes one 'batch' (b_low/b_high/b_close from OHLC).
    Used ONLY for candle-resolution diagnostics on days without ticks.
    This is NOT a tick audit and never feeds baseline reconciliation.
    """
    __slots__ = ("day", "ts_us", "price", "qty", "bstart", "bend",
                 "b_low", "b_high", "b_close", "b_close_min", "b_ts")

    def __init__(self, day: str, rows: "list[dict] | None" = None):
        self.day = day
        rows = eng_io.load_candles(day) if rows is None else rows
        if not rows:
            raise FileNotFoundError(f"no candles for {day}")
        n = len(rows)
        self.ts_us = np.array(
            [int(datetime.fromisoformat(r["begin"]).replace(
                tzinfo=timezone(timedelta(hours=3))).timestamp() * 1e6)
             for r in rows], dtype=np.int64)
        self.price = np.array([r["close"] for r in rows], dtype=np.float64)
        self.qty = np.array([r["volume"] for r in rows], dtype=np.int32)
        self.bstart = np.arange(n)
        self.bend = np.arange(1, n + 1)
        self.b_low = np.array([r["low"] for r in rows])
        self.b_high = np.array([r["high"] for r in rows])
        self.b_close = np.array([r["close"] for r in rows])
        self.b_close_min = self.b_low.copy()
        self.b_ts = self.ts_us.copy()

    @property
    def n_batches(self) -> int:
        return len(self.bstart)


# ----------------------------------------------------------------- utils
def iso_to_us(ts_iso: str) -> int:
    return int(datetime.fromisoformat(ts_iso).timestamp() * 1e6)


MSK = timezone(timedelta(hours=3))


def msk_ts_us(begin: str) -> int:
    """Candle 'begin' labels are MSK wall-clock WITHOUT timezone info.
    Engine timestamps are UTC ISO strings. Never mix the two parsers."""
    dt = datetime.fromisoformat(begin)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MSK)
    return int(dt.timestamp() * 1e6)


def utc_ts_us(iso: str) -> int:
    """Engine ISO stamps carry +00:00 (UTC)."""
    return int(datetime.fromisoformat(iso).timestamp() * 1e6)


def us_to_msk_minute(ts_us: int) -> str:
    dt = datetime.fromtimestamp(ts_us / 1e6, tz=timezone.utc)
    return dt.astimezone(timezone(timedelta(hours=3))).strftime("%Y-%m-%d %H:%M")


def us_hhmmss(ts_us: int) -> str:
    dt = datetime.fromtimestamp(ts_us / 1e6, tz=timezone.utc)
    return dt.astimezone(timezone(timedelta(hours=3))).strftime("%H:%M:%S")


def write_csv(path: Path, rows: "list[dict]") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def read_csv(path: Path) -> "list[dict]":
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def dump_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with (LOGS_DIR / "v9_run.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def mfe_mae_from_trades(trades: "list[dict]") -> dict:
    m = metrics_from_trades(trades)
    return m


def pf_of(nets: "list[float]") -> "float | None":
    gw = sum(x for x in nets if x > 0)
    gl = -sum(x for x in nets if x <= 0)
    return None if gl == 0 else gw / gl


def day_block_bootstrap_diff(values_a: "dict[str, list]",
                             values_b: "dict[str, list]",
                             n_boot: int = 5000, seed: int = 7):
    """Difference of means with trading-day cluster bootstrap.

    values_a / values_b: day -> list of per-trade values (e.g. net).
    Returns (diff, ci_low, ci_high). Day-clustered per ТЗ §12.
    """
    rng = np.random.default_rng(seed)
    days_a = sorted(values_a)
    days_b = sorted(values_b)
    pool = sorted(set(days_a) | set(days_b))
    stats_a = {d: float(np.mean(values_a[d])) if values_a[d] else 0.0
               for d in days_a}
    stats_b = {d: float(np.mean(values_b[d])) if values_b[d] else 0.0
               for d in days_b}
    # weight each day equally within its segment (day-level bootstrap)
    diffs = []
    for _ in range(n_boot):
        da = [stats_a[d] for d in days_a]
        db = [stats_b[d] for d in days_b]
        sa = float(np.mean(rng.choice(da, size=len(da), replace=True))) if da else 0.0
        sb = float(np.mean(rng.choice(db, size=len(db), replace=True))) if db else 0.0
        diffs.append(sa - sb)
    diffs = np.array(diffs)
    point = (float(np.mean([stats_a[d] for d in days_a])) if days_a else 0.0) - \
            (float(np.mean([stats_b[d] for d in days_b])) if days_b else 0.0)
    return point, float(np.quantile(diffs, 0.025)), float(np.quantile(diffs, 0.975))

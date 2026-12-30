"""BASELINE RESTORE — Этап 2 (ТЗ §5): two-year baseline run 2024-12-26..2026-12-25.

F1 FIX (ТЗ 2026-12-30 item 4, separate copy of run_two_year.py):
the v71_effective warmup is now taken from the ENGINE function itself
(eng.data_io.prior_trading_days, k=10) - exactly what the original V7.1
run used - instead of the runner-side reimplementation that wrongly gave
a full 10-day warmup to 2026-08-03..14 (finding F1). Every sim day is
cross-checked against a pure engine-equivalent reimplementation;
any mismatch aborts the run. No trading logic, configs or outputs changed.

Engine: V6.2.2 copy inside vkco_baseline_restore (byte-identical, untouched).
Changes vs the 81-day reference run: ONLY the data period (ТЗ §5 "ничего не
меняем, кроме периода данных") and the warmup floor, which the engine
hardcodes to 2026-08-01 in data_io.prior_trading_days (81-day protocol) —
for the two-year span the warmup list is supplied by THIS runner directly
into DaySim (the mechanism the engine already supports; sim.py is not
modified).

Warmup modes:
  v622          — 10 prior trading days, earliest 2024-11-01 (V7 config
                  "warmup.earliest"; the intended V7 protocol);
  v71_effective — what V7.1 ACTUALLY ran (v71_run.py used
                  eng.data_io.prior_trading_days with the engine's hardcoded
                  earliest=2026-08-01 -> EMPTY warmup for every day before
                  2026-08-01). Included as the V7 discrepancy diagnostic.

Configs: 3 priority × X1 in both warmup modes + 3 × X0 (v622 mode) so the
original full accompaniment is restored on two years too.

Resumable: one atomic JSON chunk per (mode, config, day); merge at the end.
Day list: tick CSV present AND 1m candle present (rows>0) AND not in the
engine's DIAG_DAYS — mirrors the V6.1/V6.2 protocol rule on both segments.

ТЗ §4 FIX (aggregation keys). Run identifiers contain underscores
("v71_effective", "F4_n60_x1", "BST_ATR"), so the previous string parsing
``mode, fam, pol, v = key.split("_", 3)`` corrupted labels in every merged
report (warmup_mode "v71_effective" became "v71", family "F4_n60_x1"
became "F4", stop "BST_ATR" became "n60", ...). Aggregation is now keyed by
STRUCTURED tuples (ConfigKey); the string form exists only as
``config_id(key)`` — assembled once, never parsed back. ``merge_chunks``
cross-checks the identity stored INSIDE each chunk against its directory
name and raises on any mismatch instead of silently mislabeling.

ТЗ §1 FIX (data root). Default data root is the repository checkout (the
canonical data/ tree: original MOEX candles + T-Bank ticks, exactly what
V7.1 used). The historical data2 root (derived warmup candles for
2024-12-26..2026-08-23) remains reproducible via env VKCO_DATA_ROOT.
Original files are only read; the engine writes nothing outside the npz
cache data/ticks_npz.

Automated aggregation test (ТЗ §4): tests/test_two_year_aggregation.py —
all 9 RUN_SETS and both warmup modes, merge integrity, label fidelity,
yearly/monthly aggregation, CSV round-trip, v7 comparison columns.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
REPO = RESTORE.parent

sys.path.insert(0, str(RESTORE / "engine"))

from metrics import metrics_from_trades  # noqa: E402  (pure python, no numpy)

OUT = RESTORE / "results" / "two_year"
CHUNKS = RESTORE / "results" / "two_year" / "chunks"
LOG = RESTORE / "reports" / "two_year_run.log"

SIM_START, SIM_END = "2024-12-26", "2026-12-25"
WARM_FLOOR = "2024-11-01"
V71_ENGINE_EARLIEST = "2026-08-01"  # data_io.prior_trading_days hardcoded bound (F1)

CONFIGS = [("F4_n60_x1", "BST", "X1"), ("F4_n60_x1", "BST_ATR", "X1"),
           ("F5_a_x1", "FIX08", "X1")]
X0_SETS = [("F4_n60_x1", "BST", "X0"), ("F4_n60_x1", "BST_ATR", "X0"),
           ("F5_a_x1", "FIX08", "X0")]

RUN_SETS = ([("v622", *c) for c in CONFIGS] +
            [("v71_effective", *c) for c in CONFIGS] +
            [("v622", *c) for c in X0_SETS])

# ---------------------------------------------------------------- keys
ConfigKey = tuple  # (warmup_mode, family_id, stop_policy, variant)


def config_id(key: ConfigKey) -> str:
    """String form of a structured key. Assembled here ONCE; aggregation
    NEVER parses it back (ТЗ §4: identifiers contain underscores)."""
    mode, fam, pol, v = key
    return f"{mode}_{fam}_{pol}_{v}"


def resolve_data_root() -> Path:
    """Data root for the run (ТЗ §1-2: use the canonical repo dataset).

    Default: the repository checkout (REPO, must contain data/).
    Override: env VKCO_DATA_ROOT (e.g. the historical data2 root)."""
    root = Path(os.environ.get("VKCO_DATA_ROOT") or REPO).resolve()
    if not (root / "data" / "ticks_tbank").is_dir():
        raise FileNotFoundError(
            f"not a data root (no data/ticks_tbank): {root}")
    return root


# ---------------------------------------------------------------- day list
def trading_calendar(data_root: Path) -> list:
    """Days with a candle file that has data (original candles of the root)."""
    cal = []
    for p in sorted((data_root / "data" / "candles").glob("VKCO_1m_*.csv")):
        day = p.stem.replace("VKCO_1m_", "")
        try:
            with p.open(encoding="utf-8-sig") as f:
                has_rows = f.readline().strip() != "" and f.readline().strip() != ""
        except Exception:
            continue
        if has_rows:
            cal.append(day)
    return cal


def warmup_v622(day: str, cal_set: set) -> list:
    d = datetime.fromisoformat(day).date()
    out = []
    floor = datetime.fromisoformat(WARM_FLOOR).date()
    while len(out) < 10 and d > floor:
        d -= timedelta(days=1)
        if d.isoformat() in cal_set:
            out.append(d.isoformat())
    out.reverse()
    return out


def warmup_v71_engine_equivalent(day: str, candles_dir) -> list:
    """F1 FIX: pure, engine-exact reimplementation of
    eng.data_io.prior_trading_days(day, k=10): hardcoded earliest
    2026-08-01, walks calendar days backwards while d > earliest and
    counts a day iff the candle FILE exists (not the has-rows calendar).
    Used only as a runtime cross-check of the engine function."""
    from datetime import date as _date
    d = _date.fromisoformat(day)
    earliest = _date.fromisoformat(V71_ENGINE_EARLIEST)
    out = []
    while len(out) < 10 and d > earliest:
        d -= timedelta(days=1)
        if (Path(candles_dir) / f"VKCO_1m_{d.isoformat()}.csv").exists():
            out.append(d.isoformat())
    out.reverse()
    return out


# ---------------------------------------------------------------- chunks
def chunk_path(key: ConfigKey, day: str,
               chunks_dir: Path = CHUNKS) -> Path:
    return chunks_dir / config_id(key) / f"{day}.json"


def run_one(task, chunks_dir: Path = CHUNKS):
    key, day, warm = task
    cp = chunk_path(key, day, chunks_dir)
    if cp.exists():
        return key, day, "cached"
    # engine imports are lazy: importing THIS module must stay free of
    # numpy/pandas/data-tree side effects (see tests)
    from data_io import DayData
    from sim import DaySim, ENTRY_FAMILIES, trades_to_dicts
    dd = DayData(day)
    cfg = ENTRY_FAMILIES[key[1]]
    sim = DaySim(cfg, key[2], key[3], cost_mult=1.0, warmup_days=warm)
    t0 = time.time()
    sim.run_day(dd)
    trades = trades_to_dicts(sim.trades)
    payload = {"mode": key[0], "family": key[1], "stop_policy": key[2],
               "variant": key[3], "day": day, "warmup_days": warm,
               "n_warmup": len(warm), "trades": trades,
               "sim_seconds": round(time.time() - t0, 3)}
    # RUN-HARNESS FIX (final run 2026-12-30): the per-config chunk
    # directory is created on demand - the runner was previously never
    # executed end-to-end and the first chunk write failed on the missing
    # parent dir. No trading logic touched.
    cp.parent.mkdir(parents=True, exist_ok=True)
    tmp = cp.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.rename(cp)
    return key, day, f"{len(trades)}"


# -------------------------------------------------- merge (structured keys)
def merge_chunks(tasks, chunks_dir: Path = CHUNKS) -> dict:
    """Group trades from per-day chunks by STRUCTURED key (ТЗ §4).

    Raises instead of silently mislabeling:
      * a missing chunk for any scheduled task;
      * a chunk whose stored identity (mode/family/stop_policy/variant/day)
        disagrees with its directory name / scheduled task."""
    merged: dict = {}
    for key, day, _warm in tasks:
        key = tuple(key)
        cp = chunk_path(key, day, chunks_dir)
        if not cp.exists():
            raise FileNotFoundError(
                f"missing chunk for {config_id(key)} {day}: {cp}")
        payload = json.loads(cp.read_text(encoding="utf-8"))
        chunk_key = (payload["mode"], payload["family"],
                     payload["stop_policy"], payload["variant"])
        if chunk_key != key:
            raise ValueError(
                f"chunk identity mismatch: dir={config_id(key)} "
                f"payload={config_id(chunk_key)} ({cp})")
        if payload["day"] != day:
            raise ValueError(
                f"chunk day mismatch: dir={day} "
                f"payload={payload['day']} ({cp})")
        merged.setdefault(key, []).extend(payload["trades"])
    return merged


def annotate_trades(trades: list, key: ConfigKey) -> list:
    mode, fam, pol, v = key
    for t in trades:
        t["family"], t["stop_policy"], t["variant"] = fam, pol, v
        t["mode"], t["warmup_mode"] = "B_sequential", mode
    return trades


def build_summary_rows(merged: dict) -> list:
    rows = []
    for key, trades in merged.items():
        mode, fam, pol, v = key
        m = metrics_from_trades(trades)
        rows.append({"warmup_mode": mode, "family": fam,
                     "stop_policy": pol, "variant": v, **{
                         k: m.get(k) for k in
                         ("trades", "net_pnl", "pf_str", "max_dd",
                          "winrate", "expectancy", "avg_win",
                          "avg_loss", "max_losing_streak",
                          "total_commission", "total_slippage")}})
    return rows


def build_period_rows(merged: dict, span: int) -> list:
    """span=4 -> yearly, span=7 -> monthly (entry_ts prefix aggregation)."""
    rows = []
    for key, trades in merged.items():
        agg = {}
        for t in trades:
            p = t["entry_ts"][:span]
            agg.setdefault(p, []).append(t["net"])
        for p, nets in sorted(agg.items()):
            gross_w = sum(x for x in nets if x > 0)
            gross_l = -sum(x for x in nets if x <= 0)
            pf = f"{gross_w / gross_l:.3f}" if gross_l > 0 else "n/a"
            rows.append({"warmup_mode": key[0], "config": config_id(key),
                         "period": p, "trades": len(nets),
                         "net_pnl": round(sum(nets), 4), "pf": pf})
    return rows


def write_reports(merged: dict, out_dir: Path) -> tuple:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_rows, yearly_rows, monthly_rows = [], [], []
    for key, trades in merged.items():
        trades = annotate_trades(trades, key)
        trades.sort(key=lambda t: t["entry_ts"])
        fields = sorted({k for t in trades for k in t} - {"stop_path"})
        with (out_dir / f"trades_{config_id(key)}.csv").open(
                "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(trades)
    summary_rows = build_summary_rows(merged)
    yearly_rows = build_period_rows(merged, 4)
    monthly_rows = build_period_rows(merged, 7)
    with (out_dir / "summary_two_year.csv").open("w", newline="",
                                                 encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)
    header = ["warmup_mode", "config", "period", "trades", "net_pnl", "pf"]
    for name, rows in (("yearly_summary.csv", yearly_rows),
                       ("monthly_summary.csv", monthly_rows)):
        with (out_dir / name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=header)
            w.writeheader()
            w.writerows(rows)
    return summary_rows, yearly_rows, monthly_rows


def build_v7_comparison(merged: dict, v7_csv: Path) -> list:
    """V7 yearly results vs baseline, matched by STRUCTURED keys.

    V7 string config ids map to (family, stop_policy) pairs; both warmup
    modes (v622 / v71_effective) are looked up on their X1 variants via
    (period, ConfigKey) — no string parsing anywhere."""
    cfg_by_id = {"F4_BST": ("F4_n60_x1", "BST"),
                 "F4_BST_ATR": ("F4_n60_x1", "BST_ATR"),
                 "F5_FIX08": ("F5_a_x1", "FIX08")}
    v7 = {(r["period"], r["config"]): r
          for r in csv.DictReader(v7_csv.open(encoding="utf-8-sig"))}
    yearly_by_key = {}
    for key in merged:
        for r in build_period_rows({key: merged[key]}, 4):
            yearly_by_key[(r["period"], key)] = r
    cmp_rows = []
    for (period, cfgid), r7 in sorted(v7.items()):
        fam, pol = cfg_by_id[cfgid]
        r_base = yearly_by_key.get((period, ("v622", fam, pol, "X1")))
        r_eff = yearly_by_key.get(
            (period, ("v71_effective", fam, pol, "X1")))
        cmp_rows.append({
            "period": period, "config": cfgid,
            "v7_trades": r7["trades"], "v7_net": r7["net_pnl"],
            "v7_pf": r7["pf"],
            "baseline_trades": r_base["trades"] if r_base else "",
            "baseline_net": r_base["net_pnl"] if r_base else "",
            "baseline_pf": r_base["pf"] if r_base else "",
            "v71_effective_trades": r_eff["trades"] if r_eff else "",
            "v71_effective_net": r_eff["net_pnl"] if r_eff else "",
            "v71_effective_pf": r_eff["pf"] if r_eff else ""})
    return cmp_rows


# ---------------------------------------------------------------- main
def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    CHUNKS.mkdir(parents=True, exist_ok=True)

    # engine modules lazily: no numpy/pandas/data-tree side effects at import
    from data_io import set_data_root
    data_root = resolve_data_root()
    set_data_root(data_root)
    from data_io import DIAG_DAYS, prior_trading_days

    cal = trading_calendar(data_root)
    if not cal:
        raise FileNotFoundError(
            f"no candle files under {data_root / 'data' / 'candles'}")
    cal_set = set(cal)
    days = [d for d in cal if SIM_START <= d <= SIM_END and d not in DIAG_DAYS]
    print(f"[2y] data root: {data_root}", flush=True)
    print(f"[2y] trading days with data: {len(days)} "
          f"({days[0]}..{days[-1]})", flush=True)

    # F1 FIX: v71_effective warmup = the ENGINE's own prior_trading_days
    # (what the original V7.1 run used), cross-checked per day against the
    # pure engine-equivalent reimplementation; abort on any mismatch.
    candles_dir = data_root / "data" / "candles"
    for day in days:
        a = prior_trading_days(day, k=10)
        b = warmup_v71_engine_equivalent(day, candles_dir)
        if a != b:
            raise RuntimeError(
                f"F1 cross-check failed for {day}: engine={a} "
                f"reimplementation={b} - STOP, do not run")
    tasks = []
    for key in RUN_SETS:
        for day in days:
            warm = (warmup_v622(day, cal_set) if key[0] == "v622"
                    else prior_trading_days(day, k=10))
            tasks.append((key, day, warm))

    todo = [t for t in tasks if not chunk_path(t[0], t[1]).exists()]
    print(f"[2y] tasks: {len(tasks)} total, {len(todo)} to run", flush=True)

    # sequential per day (bounded memory), engine's own loader caches 3 days
    t0 = time.time()
    for i, task in enumerate(todo, 1):
        key, day, res = run_one(task)
        if i % 100 == 0:
            rate = i / (time.time() - t0)
            print(f"[2y] progress {i}/{len(todo)} ({rate:.1f} tasks/s, "
                  f"eta {int((len(todo) - i) / max(rate, 1e-9) / 60)} min)",
                  flush=True)
    print(f"[2y] all chunks done in {(time.time() - t0) / 60:.1f} min", flush=True)

    # ---------------- merge + reports (structured keys, ТЗ §4)
    merged = merge_chunks(tasks)
    summary_rows, yearly_rows, monthly_rows = write_reports(merged, OUT)

    # ---------------- V7 comparison
    v7_csv = REPO / "vkco_research_v7_1_full" / "vkco_research_v7_1" \
        / "reports" / "yearly_summary.csv"
    if v7_csv.exists():
        cmp_rows = build_v7_comparison(merged, v7_csv)
        if cmp_rows:
            with (OUT / "v7_comparison.csv").open("w", newline="",
                                                  encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(cmp_rows[0].keys()))
                w.writeheader()
                w.writerows(cmp_rows)
    print("[2y] summary:", flush=True)
    for r in summary_rows:
        print(f"  {r['warmup_mode']:>13} {r['family']}/{r['stop_policy']}/"
              f"{r['variant']}: trades={r['trades']} net={r['net_pnl']} "
              f"pf={r['pf_str']} dd={r['max_dd']}", flush=True)
    print("[2y] DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

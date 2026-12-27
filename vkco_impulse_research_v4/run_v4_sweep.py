"""V4 main sweep: staged backtest with per-stage checkpointing.

Stages:
  dev_primitives  - 45 family configs on the dev sample
  dev_filters     - shortlist x single-filter variants + curated combos (dev)
  dev_modes       - shortlist x CLOSED_BAR mode comparison (dev)
  validation      - top candidates on the validation sample
  oos             - final shortlist + V3 baseline on OOS (+ costs 1.25/1.5)
  v3_baseline     - V3 IntrabarEngine baseline on all samples

Every stage appends JSONL rows per day and stores a checkpoint; a rerun
resumes instead of recomputing. OOS is touched only by the 'oos' stage.

Usage: python3 run_v4_sweep.py <stage> [--rebuild]
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from common import (REPO_ROOT, REPORTS, LOGS, load_v4_config, full_days_in_target,
                    split_60_20_20, strong_moves_for_day, write_csv, msk)
from features import build_day_features
from families import build_primitive_configs, run_family, check_filters
from metrics import config_metrics, trade_rows_for_csv, impulse_metrics_for_config
from vkco_strategy_tester_v3 import load_config, IntrabarEngine
from vkco_engine import load_ticks
from vkco_accum_core import make_context

CKPT_DIR = HERE / "logs" / "checkpoints"
CKPT_DIR.mkdir(parents=True, exist_ok=True)

FILTER_VARIANTS = [
    {},
    {"macd": "bull_state"}, {"macd": "hist_pos"}, {"macd": "hist_rising"},
    {"macd": "hist_rising2"}, {"macd": "fresh30"}, {"macd": "fresh10"},
    {"rsi": "rsi40"}, {"rsi": "rsi45"}, {"rsi": "rsi50"}, {"rsi": "rsi55"},
    {"rsi": "rsi_rising"}, {"rsi": "rsi_recovering"},
    {"adx": "adx15"}, {"adx": "adx20"}, {"adx": "adx25"},
    {"adx": "adx_rising"}, {"adx": "adx_falling"}, {"adx": "di_plus"},
    {"vwap": "above"}, {"vwap": "reclaim"}, {"vwap": "dist05"}, {"vwap": "slope_up"},
    {"ema": "ema20"}, {"ema": "ema50"}, {"ema": "ema200"},
]
CURATED_COMBOS = [
    {"macd": "bull_state", "vwap": "above"},
    {"macd": "hist_rising", "rsi": "rsi45"},
    {"rsi": "rsi45", "adx": "adx_rising"},
    {"vwap": "above", "adx": "adx_rising"},
    {"macd": "bull_state", "rsi": "rsi40", "vwap": "above"},
]


def _ckpt_path(stage: str) -> Path:
    return CKPT_DIR / f"{stage}.json"


def _load_ckpt(stage: str):
    p = _ckpt_path(stage)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def _save_ckpt(stage: str, state: dict) -> None:
    state["updated"] = datetime.now().isoformat()
    _ckpt_path(stage).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _append_jsonl(name: str, rows) -> None:
    if not rows:
        return
    with (LOGS / f"{name}.jsonl").open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def _read_jsonl(name: str):
    p = LOGS / f"{name}.jsonl"
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def impulses_for_days(days):
    """Impulse map per day (from committed candles; fixed a-priori definition)."""
    from vkco_strategy_tester_v3 import load_config as _lc
    cfg = _lc(REPO_ROOT / "vkco_tester_v3_config.json")
    out = {}
    for d in days:
        ticks = load_ticks([REPO_ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{d}.csv"])
        # candles only (no features needed): quick pass via recorder
        from features import V4Recorder
        eng = V4Recorder(warmup_bars=int(cfg["warmup_bars"]),
                         commission_rate=float(cfg["commission_sell"]),
                         slippage_rate=float(cfg["slippage_sell"]),
                         session_end=cfg["_session_end_time"])
        eng.run(ticks)
        out[d] = strong_moves_for_day(eng.candles)
    return out


def run_stage(stage: str, days, configs, impulses, tag: str, rebuild=False,
              costs_mult: float = 1.0) -> None:
    """Run configs over days, append rows, checkpoint per day."""
    cfg_v3 = load_config(REPO_ROOT / "vkco_tester_v3_config.json")
    ctx = make_context("vkco_tester_v3_config.json")
    ck = _load_ckpt(stage)
    if rebuild or ck is None or ck.get("tag") != tag:
        ck = {"tag": tag, "completed": [], "last_day": None}
    done = set(ck["completed"])
    todo = [d for d in days if d not in done]
    print(f"[{stage}] tag={tag} days={len(days)} done={len(done)} todo={len(todo)} "
          f"configs={len(configs)} costs_mult={costs_mult}")
    t_start = time.time()
    for k, day in enumerate(todo):
        t0 = time.time()
        feats = build_day_features(day, cfg_v3)
        t_feat = time.time() - t0
        metric_rows, trade_rows, impulse_rows = [], [], []
        for c in configs:
            res = run_family(c, feats, ctx, day, sample=stage_sample(stage),
                             costs_mult=costs_mult)
            cid = c["config_id"] + (f"_{tag}" if tag else "")
            m = config_metrics(cid, c["family"], c["indicator_mode"],
                               stage_sample(stage), res["trades"])
            m["day"] = day
            m["signals"] = res["signals"]
            metric_rows.append(m)
            for tr in trade_rows_for_csv(res["trades"]):
                tr["config_id"] = cid
                trade_rows.append(tr)
            impulse_rows.extend(impulse_metrics_for_config(
                cid, stage_sample(stage), res["trades"], {day: impulses[day]}))
        _append_jsonl(f"{stage}_daily", metric_rows)
        _append_jsonl(f"{stage}_trades", trade_rows)
        _append_jsonl(f"{stage}_impulses", impulse_rows)
        ck["completed"].append(day)
        ck["last_day"] = day
        _save_ckpt(stage, ck)
        if (k + 1) % 10 == 0 or k == len(todo) - 1:
            el = time.time() - t_start
            print(f"  [{k+1}/{len(todo)}] {day} feat={t_feat:.1f}s elapsed={el:.0f}s",
                  flush=True)


def stage_sample(stage: str) -> str:
    if stage.startswith("dev"):
        return "development"
    if stage.startswith("val"):
        return "validation"
    if stage.startswith("oos"):
        return "oos"
    return stage


# ---------------------------------------------------------------------------
# V3 baseline (unchanged V3 engine, entry_mode='baseline')
# ---------------------------------------------------------------------------

def run_v3_baseline(days, sample: str, tag: str, rebuild=False, costs_mult=1.0):
    stage = f"v3base_{sample}_{tag}"
    out_suffix = "" if tag == "all" else f"_{tag}"
    cfg_v3 = load_config(REPO_ROOT / "vkco_tester_v3_config.json")
    ctx = make_context("vkco_tester_v3_config.json")
    ck = _load_ckpt(stage)
    if rebuild or ck is None or ck.get("tag") != tag:
        ck = {"tag": tag, "completed": []}
    done = set(ck["completed"])
    todo = [d for d in days if d not in done]
    print(f"[v3base] sample={sample} days={len(days)} done={len(done)} todo={len(todo)}")
    for k, day in enumerate(todo):
        ticks = load_ticks([REPO_ROOT / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"])
        eng = IntrabarEngine(warmup_bars=int(cfg_v3["warmup_bars"]),
                             commission_rate=float(cfg_v3["commission_buy"]) * costs_mult,
                             slippage_rate=float(cfg_v3["slippage_buy"]) * costs_mult,
                             session_end=cfg_v3["_session_end_time"],
                             be_activation_pct=float(cfg_v3["be_activation_pct"]),
                             be_stop_level_pct=float(cfg_v3["be_stop_level_pct"]),
                             trail_activation_pct=float(cfg_v3["trail_activation_pct"]),
                             trail_step_pct=float(cfg_v3["trail_step_pct"]),
                             trail_offset_pct=float(cfg_v3["trail_offset_pct"]),
                             entry_mode="baseline")
        eng.run(ticks)
        # normalize V3 trades into V4 trade shape (no entry_context)
        trades = []
        for t in eng.trades:
            t2 = dict(t)
            t2.setdefault("config_id", f"V3_baseline_{tag}")
            t2.setdefault("family", "V3")
            t2.setdefault("indicator_mode", "INTRABAR")
            t2.setdefault("sample", sample)
            t2.setdefault("day", day)
            t2.setdefault("mae_pct", None)
            t2.setdefault("mfe_pct", None)
            t2["entry_tick_price"] = t2.get("entry_price", 0) / (1 + cfg_v3["slippage_buy"] * costs_mult) \
                if t2.get("entry_price") else None
            trades.append(t2)
        m = config_metrics("V3_baseline", "V3", "INTRABAR", sample, trades)
        m["day"] = day
        m["signals"] = sum(1 for e in eng.events if e.get("event") == "ENTRY_ARMED")
        _append_jsonl(f"v3base_{sample}{out_suffix}_daily", [m])
        _append_jsonl(f"v3base_{sample}{out_suffix}_trades", trade_rows_for_csv(trades))
        ck["completed"].append(day)
        _save_ckpt(stage, ck)


def main() -> int:
    stage = sys.argv[1]
    rebuild = "--rebuild" in sys.argv
    cfg = load_v4_config()
    days = full_days_in_target()
    dev, val, oos = split_60_20_20(days)
    print(f"days total={len(days)} dev={len(dev)} val={len(val)} oos={len(oos)}")
    print(f"dev: {dev[0]}..{dev[-1]}  val: {val[0]}..{val[-1]}  oos: {oos[0]}..{oos[-1]}")

    if stage == "dev_primitives":
        impulses = impulses_for_days(dev)
        configs = build_primitive_configs()
        run_stage("dev_primitives", dev, configs, impulses, tag="")
    elif stage == "dev_filters":
        shortlist = [r["config_id"] for r in json.loads(
            (REPORTS / "dev_shortlist.json").read_text(encoding="utf-8"))]
        base = {c["config_id"]: c for c in build_primitive_configs()}
        configs = []
        for cid in shortlist:
            b = base[cid]
            for f in FILTER_VARIANTS:
                c2 = dict(b)
                c2["filters"] = dict(b.get("filters") or {})
                c2["filters"].update(f)
                suffix = "_base" if not f else "_" + "_".join(
                    f"{k}-{v}" for k, v in f.items())
                c2["config_id"] = cid + suffix
                configs.append(c2)
            for f in CURATED_COMBOS:
                c2 = dict(b)
                c2["filters"] = dict(b.get("filters") or {})
                c2["filters"].update(f)
                c2["config_id"] = cid + "_combo_" + "_".join(
                    f"{k}-{v}" for k, v in f.items())
                configs.append(c2)
        impulses = impulses_for_days(dev)
        run_stage("dev_filters", dev, configs, impulses, tag="filt")
    elif stage == "dev_modes":
        # shortlist2 entries carry full config specs (family/params/filters)
        specs = json.loads((REPORTS / "dev_shortlist2.json").read_text(encoding="utf-8"))
        configs = []
        for sp in specs:
            c2 = dict(sp)
            c2["config_id"] = sp["config_id"] + "_CLOSED"
            c2["indicator_mode"] = "CLOSED_BAR"
            c2["permissions"] = tuple(c2.get("permissions") or ())
            configs.append(c2)
        impulses = impulses_for_days(dev)
        run_stage("dev_modes", dev, configs, impulses, tag="mode")
    elif stage == "validation":
        specs = json.loads((REPORTS / "validation_configs.json").read_text(encoding="utf-8"))
        configs = []
        for sp in specs:
            c2 = dict(sp)
            c2["permissions"] = tuple(c2.get("permissions") or ())
            c2["config_id"] = sp["ranked_id"]
            configs.append(c2)
        impulses = impulses_for_days(val)
        run_stage("validation", val, configs, impulses, tag="val")
    elif stage == "oos":
        final = [r["config_id"] for r in json.loads(
            (REPORTS / "final_configs.json").read_text(encoding="utf-8"))]
        spec_reg = {sp["ranked_id"]: sp for sp in json.loads(
            (REPORTS / "validation_configs.json").read_text(encoding="utf-8"))}
        from run_v4_sweep import all_configs_with_filters as _acwf
        reg = {c["config_id"]: c for c in _acwf()}
        configs = []
        for cid in final:
            sp = spec_reg.get(cid) or reg.get(cid)
            if sp is None:
                base_cid = cid[:-5] if cid.endswith("_filt") else cid
                sp = reg[base_cid]
            sp = dict(sp)
            sp["permissions"] = tuple(sp.get("permissions") or ())
            sp["config_id"] = cid
            configs.append(sp)
        impulses = impulses_for_days(oos)
        run_stage("oos", oos, configs, impulses, tag="oos")
        run_stage("oos_costs125", oos, configs, impulses, tag="oos", costs_mult=1.25)
        run_stage("oos_costs150", oos, configs, impulses, tag="oos", costs_mult=1.5)
    elif stage == "v3_baseline":
        run_v3_baseline(dev, "development", "all", rebuild)
        run_v3_baseline(val, "validation", "all", rebuild)
        run_v3_baseline(oos, "oos", "all", rebuild)
    elif stage == "v3_baseline_costs":
        run_v3_baseline(oos, "oos", "c125", rebuild, costs_mult=1.25)
        run_v3_baseline(oos, "oos", "c150", rebuild, costs_mult=1.5)
    else:
        print("unknown stage")
        return 1
    return 0


def all_configs_with_filters():
    """Rebuild every config id used in dev_filters/dev_modes (deterministic)."""
    configs = list(build_primitive_configs())
    base = {c["config_id"]: c for c in configs}
    out = []
    for cid, b in base.items():
        for f in FILTER_VARIANTS:
            c2 = dict(b)
            c2["filters"] = dict(b.get("filters") or {})
            c2["filters"].update(f)
            suffix = "_base" if not f else "_" + "_".join(
                f"{k}-{v}" for k, v in f.items())
            c2["config_id"] = cid + suffix
            out.append(c2)
        for f in CURATED_COMBOS:
            c2 = dict(b)
            c2["filters"] = dict(b.get("filters") or {})
            c2["filters"].update(f)
            c2["config_id"] = cid + "_combo_" + "_".join(
                f"{k}-{v}" for k, v in f.items())
            out.append(c2)
    # closed-bar variants of primitives (no filters)
    for cid, b in base.items():
        c2 = dict(b)
        c2["config_id"] = cid + "_CLOSED"
        c2["indicator_mode"] = "CLOSED_BAR"
        out.append(c2)
    out.extend(configs)
    return out


if __name__ == "__main__":
    sys.exit(main())

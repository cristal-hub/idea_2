"""V7 path resolution: locate the V6.2.2 engine (or the delivered V6.2.1
layout as fallback) and the repository data root, at ANY nesting depth.

Reuses the V6.2.2 data_io robust root detection once the engine dir is
found; for the delivered V6.2.1 copy (whose data_io still uses parents[2])
the adapter sets the detected root explicitly on the imported module.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

V7 = Path(__file__).resolve().parent.parent       # vkco_research_v7/
REPO_CANDIDATES = [V7.parent] + list(V7.parent.parents)

ENGINE_SEARCH = [
    "vkco_robust_research_v6_2_2/engine",
    "vkco_robust_research_v6_2_1_delivery/vkco_robust_research_v6_2_1/engine",
    "vkco_robust_research_v6_2_1/engine",
]


def _looks_like_repo_root(p: Path) -> bool:
    t = p / "data" / "ticks_tbank"
    return t.is_dir() and any(t.glob("VKCO_ticks_*.csv"))


def find_repo_root(explicit: "str | None" = None) -> Path:
    """Data root: explicit arg > env VKCO_REPO_ROOT > walk-up from V7 dir."""
    if explicit:
        p = Path(explicit).resolve()
        if not _looks_like_repo_root(p):
            raise ValueError(f"not a data root (no data/ticks_tbank): {p}")
        return p
    env = os.environ.get("VKCO_REPO_ROOT") or os.environ.get("VKCO_DATA_ROOT")
    if env:
        p = Path(env).resolve()
        if not _looks_like_repo_root(p):
            raise ValueError(f"VKCO_REPO_ROOT is not a data root: {p}")
        return p
    for cand in REPO_CANDIDATES:
        if _looks_like_repo_root(cand):
            return cand
    raise FileNotFoundError(
        "data root with data/ticks_tbank not found near "
        f"{V7}; pass --data-root or set VKCO_REPO_ROOT")


def find_engine_dir(repo_root: Path) -> Path:
    for rel in ENGINE_SEARCH:
        p = repo_root / rel
        if (p / "sim.py").exists() and (p / "data_io.py").exists():
            return p
    raise FileNotFoundError(
        "V6.2.2 engine not found; searched:\n  " +
        "\n  ".join(str(repo_root / r) for r in ENGINE_SEARCH))


def import_engine(repo_root: Path):
    """Import the V6.2.2 engine modules (or the delivered fallback) and
    make sure its data_io points at the detected repo root.  Returns the
    imported modules namespace.

    V7.0.1 FIX (F5_REPRO root cause #1): the delivered V6.2.1 engine's
    sim.py imports SuperTrend/MACD/EMA from v61_engine via
    parents[2]/vkco_robust_research_v6_1/engine, which does NOT exist in
    the delivery layout -> ModuleNotFoundError before any day-run.  The
    repo-root vkco_robust_research_v6_1/engine is now added to sys.path
    first; if it is absent entirely, the sim module is patched to use the
    engine-local v61_indicators copy (numerically identical, shipped with
    vkco_robust_research_v6_2_2/engine/v61_indicators.py)."""
    eng = find_engine_dir(repo_root)
    # V7.0.2: the v61 engine path goes FIRST so the located engine dir is
    # inserted AFTER it and therefore WINS for any module name that exists
    # in both trees (defence in depth; v6_1/engine currently shares no
    # module names with the V6.2.x engines).
    v61_dir = repo_root / "vkco_robust_research_v6_1" / "engine"
    if v61_dir.is_dir() and str(v61_dir) not in sys.path:
        sys.path.insert(0, str(v61_dir))
    if str(eng) not in sys.path:
        sys.path.insert(0, str(eng))
    import data_io as eng_data_io        # from the located engine dir
    import sim as eng_sim
    import exit_manager as eng_exit_manager
    import metrics as eng_metrics
    assert_module_identity(eng, {"data_io": eng_data_io, "sim": eng_sim,
                                 "exit_manager": eng_exit_manager,
                                 "metrics": eng_metrics})
    # ensure the engine sees the correct data root at ANY layout depth
    if not _looks_like_repo_root(Path(eng_data_io.ROOT)):
        if hasattr(eng_data_io, "set_data_root"):
            eng_data_io.set_data_root(repo_root)
        else:                             # delivered V6.2.1 fallback
            eng_data_io.ROOT = repo_root
            eng_data_io.NPZ_DIR = repo_root / "data" / "ticks_npz"
    if not _v61_importable():
        _patch_sim_indicators(eng_sim)
    from types import SimpleNamespace
    return SimpleNamespace(engine_dir=eng, data_io=eng_data_io, sim=eng_sim,
                           exit_manager=eng_exit_manager,
                           metrics=eng_metrics,
                           v61_source=getattr(eng_sim, "V61_INDICATORS_SOURCE",
                                              "v61_engine"))


def assert_module_identity(eng_dir: Path, modules: dict) -> None:
    """ТЗ §5: 'импортируется ли правильная версия движка; совпадают ли
    фактические пути импортированных модулей'.  Every engine module MUST
    come from the located engine directory — a hard, automatic check that
    turns silent shadowing into an explicit failure with the real paths."""
    eng_dir = Path(eng_dir).resolve()
    foreign = {}
    for name, mod in modules.items():
        f = getattr(mod, "__file__", None)
        if f is None or not Path(f).resolve().is_relative_to(eng_dir):
            foreign[name] = f
    if foreign:
        raise RuntimeError(
            "ENGINE MODULE IDENTITY MISMATCH — imported modules do not all "
            f"come from {eng_dir}:\n  " +
            "\n  ".join(f"{n}: {f}" for n, f in foreign.items()) +
            "\nRemove stale vkco_* engine copies or fix sys.path and retry")


def _v61_importable() -> bool:
    try:
        import importlib.util as _u
        return _u.find_spec("v61_engine") is not None
    except Exception:
        return False


def _patch_sim_indicators(eng_sim) -> None:
    """Delivered V6.2.1 layout without vkco_robust_research_v6_1: patch the
    engine's sim module to use the local verbatim indicator copy (V6.2.2
    ships engine/v61_indicators.py for exactly this case)."""
    cand = Path(eng_sim.__file__).resolve().parent / "v61_indicators.py"
    if cand.exists():
        if str(cand.parent) not in sys.path:
            sys.path.insert(0, str(cand.parent))
        import v61_indicators as ind
        eng_sim.SuperTrend = ind.SuperTrend
        eng_sim.MACD = ind.MACD
        eng_sim.EMA = ind.EMA
        eng_sim.V61_INDICATORS_SOURCE = "v61_indicators"
    else:
        raise RuntimeError(
            "v61_engine is not importable and no v61_indicators.py copy "
            f"found next to {eng_sim.__file__} — cannot build the engine")

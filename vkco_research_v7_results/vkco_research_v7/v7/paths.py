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
    imported modules namespace."""
    eng = find_engine_dir(repo_root)
    if str(eng) not in sys.path:
        sys.path.insert(0, str(eng))
    import data_io as eng_data_io        # from the located engine dir
    import sim as eng_sim
    import exit_manager as eng_exit_manager
    import metrics as eng_metrics
    # ensure the engine sees the correct data root at ANY layout depth
    if not _looks_like_repo_root(Path(eng_data_io.ROOT)):
        if hasattr(eng_data_io, "set_data_root"):
            eng_data_io.set_data_root(repo_root)
        else:                             # delivered V6.2.1 fallback
            eng_data_io.ROOT = repo_root
            eng_data_io.NPZ_DIR = repo_root / "data" / "ticks_npz"
    from types import SimpleNamespace
    return SimpleNamespace(engine_dir=eng, data_io=eng_data_io, sim=eng_sim,
                           exit_manager=eng_exit_manager,
                           metrics=eng_metrics)

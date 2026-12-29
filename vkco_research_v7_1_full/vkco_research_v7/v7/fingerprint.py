"""V7.0.3 §5: protection against stale results.

Every reusable artifact (stage chunks, QA cache) now carries a FINGERPRINT
binding it to the exact inputs that produced it:

  * sha256 of config.json content;
  * sha256 of every engine .py file actually imported (engine identity);
  * engine module paths (data_io/sim/exit_manager/metrics);
  * data root path;
  * per-day source fingerprint: (size, mtime_ns) of the tick CSV and the
    candle CSV — cheap, robust change detection without re-hashing 2 GB.

On mismatch the stale artifact is NOT silently reused: stage chunks are
renamed to *.stale-<utc> and recomputed; the QA cache is rebuilt.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def engine_fingerprint(eng) -> dict:
    """Identity of the ACTUALLY imported engine (paths + code hashes)."""
    mods = {"data_io": eng.data_io, "sim": eng.sim,
            "exit_manager": eng.exit_manager, "metrics": eng.metrics}
    files = {}
    for name, m in mods.items():
        f = getattr(m, "__file__", None)
        if f:
            files[name] = {"path": str(Path(f).resolve()),
                           "sha256": _sha_file(Path(f))}
    v61 = getattr(eng, "v61_source", None)
    return {"engine_dir": str(eng.engine_dir), "modules": files,
            "indicator_source": v61}


def data_day_fingerprint(data_root: Path, day: str) -> dict:
    """V7.0.3 fix (§2.2): SHA256 of ACTUAL FILE CONTENT (size/mtime can be
    spoofed and miss same-size edits).  Includes the derived npz array
    content so results are bound to the loaded arrays, not just sources."""
    out = {}
    tick = data_root / "data" / "ticks_tbank" / f"VKCO_ticks_{day}.csv"
    candle = data_root / "data" / "candles" / f"VKCO_1m_{day}.csv"
    npz = data_root / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz"
    if tick.exists():
        out["tick_sha256"] = _sha_file(tick)
    if candle.exists():
        out["candle_sha256"] = _sha_file(candle)
    if npz.exists():
        import numpy as np
        try:
            h = hashlib.sha256()
            with np.load(npz) as z:
                for k in ("ts_us", "price", "qty"):
                    h.update(np.ascontiguousarray(z[k]).tobytes())
            out["npz_arrays_sha256"] = h.hexdigest()
        except Exception as e:
            out["npz_error"] = f"{type(e).__name__}: {e}"
    return out


def build(repo_root: Path, cfg: dict, eng, days: "list | None" = None) -> dict:
    from v7.engine_adapter import init_engine
    eng = eng or init_engine(Path(repo_root))
    import numpy as np
    fp = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "config_sha256": _sha_bytes(
            json.dumps(cfg, sort_keys=True).encode("utf-8")),
        "engine": engine_fingerprint(eng),
        "indicator_code_sha256": _sha_file(
            Path(eng.sim.__file__).resolve().parent / "v61_indicators.py")
        if (Path(eng.sim.__file__).resolve().parent / "v61_indicators.py").exists()
        else None,
        "data_root": str(Path(repo_root).resolve()),
    }
    if days:
        fp["days"] = {d: data_day_fingerprint(Path(repo_root), d)
                      for d in days}
    return fp


def days_fingerprint(repo_root: Path, days: list) -> dict:
    return {d: data_day_fingerprint(Path(repo_root), d) for d in days}


def _days_equal(a: dict, b: dict) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def check_stage_chunks(out_dir: Path, stage: str, cfg: dict, repo_root: Path,
                       eng, days: list, log=print) -> dict:
    """Validate the per-config chunk files of a stage against the current
    fingerprint.  Stale files are renamed *.stale-<utc> (never deleted) and
    the stage recomputes from scratch.  Returns the fingerprint written."""
    out_dir = Path(out_dir)
    chunks = out_dir / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    days_fp = days_fingerprint(Path(repo_root), days)
    cur = build(repo_root, cfg, eng)
    cur["days"] = days_fp
    cur["kind"] = f"stage::{stage}"
    for cfg_chunk in sorted(chunks.glob(f"{stage}__*.jsonl")):
        stale_reason = None
        try:
            first = json.loads(cfg_chunk.read_text(encoding="utf-8")
                               .splitlines()[0])
        except Exception:
            first = None
        if first is None or "fingerprint" not in first:
            stale_reason = "no fingerprint (pre-V7.0.3 chunk)"
        else:
            old = first["fingerprint"]
            if old.get("config_sha256") != cur["config_sha256"]:
                stale_reason = "config changed"
            elif old.get("engine", {}).get("modules") != \
                    cur["engine"].get("modules"):
                stale_reason = "engine code changed"
            elif old.get("engine", {}).get("engine_dir") != \
                    cur["engine"].get("engine_dir"):
                stale_reason = "engine dir changed"
            elif not _days_equal(old.get("days", {}),
                                 cur.get("days", {})):
                stale_reason = "input data changed (size/mtime)"
        if stale_reason:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            target = cfg_chunk.with_suffix(f".jsonl.stale-{stamp}")
            cfg_chunk.rename(target)
            log(f"[stale-guard] {cfg_chunk.name} -> {target.name} "
                f"({stale_reason})")
    return cur


def write_chunk_fingerprint(chunk_path: Path, fingerprint: dict):
    """Prepend/refresh the fingerprint line of a chunk file.  V7.0.3 chunks
    store the fingerprint as their FIRST line."""
    p = Path(chunk_path)
    lines = []
    if p.exists():
        lines = p.read_text(encoding="utf-8").splitlines()
        if lines and lines[0].startswith('{"fingerprint"'):
            lines = lines[1:]
    body = json.dumps({"fingerprint": fingerprint, "kind": "header"},
                      ensure_ascii=False)
    p.write_text(body + "\n" + "\n".join(lines) + ("\n" if lines else ""),
                 encoding="utf-8")

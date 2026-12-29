"""V6.2.2 §3 tests — root/data path resolution at ANY layout depth.

Scenarios (ТЗ §3):
  1. run from the repository root;
  2. run from the research directory;
  3. run from an arbitrary working directory;
  4. nested (delivery-like) layout: <root>/<delivery>/<research>/engine —
     the V6.2.1 defect: parents[2] pointed inside the delivery dir;
  5. explicit override: set_data_root() and env VKCO_REPO_ROOT;
  6. indicator fallback parity: v61_indicators copy == v61_engine classes
     (numerically identical feed-by-feed).

Run: python3 -m pytest vkco_robust_research_v6_2_2/tests/test_v622.py -q
"""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
V622 = HERE.parent
ENGINE = V622 / "engine"
REPO = V622.parent

DATA_SNIPPET = textwrap.dedent("""
    import sys
    sys.path.insert(0, {engine!r})
    import data_io
    print(data_io.ROOT)
""")


def _run_py(code: str, cwd: str, env_extra=None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("VKCO_REPO_ROOT", None)
    env.pop("VKCO_DATA_ROOT", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=120)


def test_root_detection_repo_layout():
    """(1) repo-root layout: ROOT == repository root."""
    r = _run_py(DATA_SNIPPET.format(engine=str(ENGINE)), cwd=str(REPO))
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == REPO.resolve()


def test_root_detection_from_research_dir():
    """(2) run from the research directory itself."""
    r = _run_py(DATA_SNIPPET.format(engine=str(ENGINE)), cwd=str(V622))
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == REPO.resolve()


def test_root_detection_from_arbitrary_cwd():
    """(3) arbitrary working directory (path derives from __file__, not cwd)."""
    r = _run_py(DATA_SNIPPET.format(engine=str(ENGINE)), cwd="/")
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == REPO.resolve()


def test_root_detection_nested_delivery_layout(tmp_path):
    """(4) delivery-like nesting: data lives ABOVE the research dir.
    The V6.2.1 parents[2] logic resolved inside the delivery dir and found
    no data; the V6.2.2 walk-up must find the data root."""
    (tmp_path / "data" / "ticks_tbank").mkdir(parents=True)
    (tmp_path / "data" / "ticks_tbank" / "VKCO_ticks_2026-01-01.csv") \
        .write_text("TRADE_TS\n2026-01-01T00:00:00Z\n")
    nested_engine = (tmp_path / "some_delivery" / "my_research" / "engine")
    nested_engine.mkdir(parents=True)
    # a COPY of data_io.py must still locate the data two levels up
    import shutil
    shutil.copy(ENGINE / "data_io.py", nested_engine / "data_io.py")
    code = DATA_SNIPPET.format(engine=str(nested_engine))
    r = _run_py(code, cwd="/")
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == tmp_path.resolve()


def test_env_override(tmp_path):
    """(5a) env VKCO_REPO_ROOT points at a directory containing data/."""
    (tmp_path / "data" / "ticks_tbank").mkdir(parents=True)
    (tmp_path / "data" / "ticks_tbank" / "VKCO_ticks_2026-01-01.csv") \
        .write_text("TRADE_TS\n2026-01-01T00:00:00Z\n")
    r = _run_py(DATA_SNIPPET.format(engine=str(ENGINE)), cwd="/",
                env_extra={"VKCO_REPO_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == tmp_path.resolve()


def test_set_data_root_api(tmp_path):
    """(5b) explicit set_data_root() override + validation error."""
    (tmp_path / "data" / "ticks_tbank").mkdir(parents=True)
    (tmp_path / "data" / "ticks_tbank" / "VKCO_ticks_2026-01-01.csv") \
        .write_text("x\n")
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ENGINE)!r})
        import data_io
        p = data_io.set_data_root({str(tmp_path)!r})
        assert p == data_io.ROOT
        assert str(data_io.NPZ_DIR).endswith('ticks_npz')
        try:
            data_io.set_data_root('/nonexistent-root-xyz')
            raise SystemExit('expected ValueError')
        except ValueError:
            pass
        print('OK')
    """)
    r = _run_py(code, cwd="/")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "OK"


def test_indicator_fallback_parity():
    """(6) the verbatim v61_indicators copy matches v61_engine exactly."""
    sys.path.insert(0, str(ENGINE))
    sys.path.insert(0, str(REPO / "vkco_robust_research_v6_1" / "engine"))
    import v61_engine as ref_mod
    import v61_indicators as new_mod
    # deterministic pseudo-series
    vals = []
    x = 100.0
    for i in range(600):
        x += (i % 7 - 3) * 0.03
        vals.append((x + 0.05, x - 0.05, x))          # (high, low, close)
    for cls_ref, cls_new, args in (
            (ref_mod.SuperTrend, new_mod.SuperTrend, (20, 4.0)),
            (ref_mod.SuperTrend, new_mod.SuperTrend, (10, 3.0)),
            (ref_mod.MACD, new_mod.MACD, (12, 26, 9)),
            (ref_mod.EMA, new_mod.EMA, (50,))):
        a, b = cls_ref(*args), cls_new(*args)
        is_st = cls_ref.__name__ == "SuperTrend"
        is_macd = cls_ref.__name__ == "MACD"
        for h, l, c in vals:
            if is_st:
                pa = a.preview(h, l, c); pb = b.preview(h, l, c)
                a.commit(c, pa); b.commit(c, pb)
            elif is_macd:
                pa = a.preview(c); pb = b.preview(c)
                a.commit(c); b.commit(c)
            else:  # EMA
                a.update(c); b.update(c)
        sa = repr(a.__dict__)
        sb = repr(b.__dict__)
        assert sa == sb, f"state divergence for {cls_ref.__name__}{args}"


def test_sim_indicator_source():
    """sim.py records which indicator source it used and imports cleanly
    in BOTH layouts (original v61_engine preferred, fallback available)."""
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(ENGINE)!r})
        import sim
        print(sim.V61_INDICATORS_SOURCE)
        print(sim.SuperTrend is not None)
    """)
    r = _run_py(code, cwd="/")
    assert r.returncode == 0, r.stderr
    src, ok = r.stdout.strip().splitlines()
    assert src in ("v61_engine", "v61_indicators")
    assert ok == "True"

"""ТЗ §4: автоматический тест агрегации run_two_year.py.

Покрывает ВСЕ 9 конфигураций RUN_SETS (3 приоритетных X1 в режиме v622,
3 приоритетных X1 в режиме v71_effective, 3 X0 в режиме v622) и ОБОИХ
режимов прогрева на синтетических чанках — без реальных данных и без
numpy/pandas (движок импортируется лениво, импорт руннера чистый).

Проверяется:
  1. полнота RUN_SETS: оба режима прогрева, одни и те же 3 конфигурации X1,
     тот же набор X0;
  2. config_id: 9 уникальных строк, разбор строк отсутствует
     (регресс-охрана: в исходнике нет split("_"));
  3. merge_chunks: агрегация всех 9 наборов, счётчики сделок сходятся;
     отсутствующий чанк и рассинхрон идентичности чанка -> жёсткая ошибка
     (раньше расхождение меток проходило молча);
  4. метки в summary/period rows в точности равны структурным компонентам
     (регресс: раньше "v71_effective" превращался в "v71", "F4_n60_x1" в
     "F4", "BST_ATR" в "n60");
  5. агрегация по годам/месяцам сходится с суммами сделок;
  6. CSV round-trip: trades_<id>.csv для всех 9 наборов с правильными
     метками; summary/yearly/monthly пишутся полностью;
  7. v7_comparison: столбцы v71_effective заполняются (раньше были всегда
     пустыми из-за split-бага);
  8. warmup-режимы: v622 — до 10 предыдущих торговых дней,
     хронологический порядок, пол 2024-11-01 соблюдается;
     v71_effective — пусто до 2026-08-01, равен v622 после.

Run: python3 -m pytest vkco_baseline_restore/tests/test_two_year_aggregation.py -q
     python3 vkco_baseline_restore/tests/test_two_year_aggregation.py
"""
import ast
import csv
import inspect
import json
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"

sys.path.insert(0, str(SCRIPTS))

import run_two_year as rty  # noqa: E402

DAYS = ["2025-01-10", "2025-06-16"]


def expected_counts() -> dict:
    """Deterministic per-key per-day trade count: 3 + index%4."""
    return {key: 3 + i % 4 for i, key in enumerate(rty.RUN_SETS)}


def make_trades(day: str, n: int, base: int = 0) -> list:
    trades = []
    for i in range(n):
        net = 1.25 if (i + base) % 2 == 0 else -0.75
        trades.append({
            "signal_ts": f"{day}T10:{i:02d}:00+03:00",
            "entry_ts": f"{day}T10:{i:02d}:00+03:00",
            "exit_ts": f"{day}T11:{i:02d}:00+03:00",
            "entry_price": 100.0, "entry_decision_price": 100.0,
            "initial_stop": 99.0, "final_stop": 99.0,
            "exit_price": 100.0 + net, "exit_raw_price": 100.0 + net,
            "exit_reason": "STOP",
            "gross": net, "net": net,
            "commission": 0.01, "entry_commission": 0.01,
            "exit_commission": 0.0, "entry_slip": 0.0, "exit_slip": 0.0,
            "mfe_pct": 1.0, "mae_pct": 0.5, "duration_sec": 3600,
        })
    return trades


def make_tasks() -> list:
    return [(key, day, []) for key in rty.RUN_SETS for day in DAYS]


def make_chunks(tmp: Path) -> Path:
    """Synthetic chunk tree for every RUN_SETS key on both DAYS."""
    d = tmp / "chunks"
    d.mkdir(parents=True, exist_ok=True)
    for i, key in enumerate(rty.RUN_SETS):
        for day in DAYS:
            payload = {
                "mode": key[0], "family": key[1], "stop_policy": key[2],
                "variant": key[3], "day": day,
                "warmup_days": ["2025-01-09"], "n_warmup": 1,
                "trades": make_trades(day, 3 + i % 4, base=i),
                "sim_seconds": 0.0,
            }
            cp = rty.chunk_path(key, day, d)
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(payload), encoding="utf-8")
    return d


def _year_nets(key) -> tuple:
    i = list(rty.RUN_SETS).index(key)
    cnt = 3 + i % 4
    nets = [(1.25 if (j + i) % 2 == 0 else -0.75)
            for j in range(cnt)] * len(DAYS)
    gw = sum(x for x in nets if x > 0)
    gl = -sum(x for x in nets if x <= 0)
    return nets, gw, gl


def _has_string_split(src: str) -> bool:
    """AST-guard: any call .split("_") in CODE (docstrings excluded)."""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "split" and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "_"):
            return True
    return False


# --------------------------------------------------------------- tests
def test_run_sets_coverage_all_configs_both_warmup_modes():
    assert len(rty.RUN_SETS) == 9
    assert {k[0] for k in rty.RUN_SETS} == {"v622", "v71_effective"}
    x1 = {("F4_n60_x1", "BST", "X1"), ("F4_n60_x1", "BST_ATR", "X1"),
          ("F5_a_x1", "FIX08", "X1")}
    assert {k[1:] for k in rty.RUN_SETS
            if k[0] == "v622" and k[3] == "X1"} == x1
    assert {k[1:] for k in rty.RUN_SETS if k[0] == "v71_effective"} == x1
    x0 = {("F4_n60_x1", "BST", "X0"), ("F4_n60_x1", "BST_ATR", "X0"),
          ("F5_a_x1", "FIX08", "X0")}
    assert {k[1:] for k in rty.RUN_SETS if k[3] == "X0"} == x0


def test_config_id_unique_and_no_string_parsing():
    ids = [rty.config_id(k) for k in rty.RUN_SETS]
    assert len(set(ids)) == 9
    assert "v71_effective_F4_n60_x1_BST_ATR_X1" in ids
    src = (SCRIPTS / "run_two_year.py").read_text(encoding="utf-8")
    assert not _has_string_split(src), "string key parsing must not return"


def test_merge_chunks_all_configs_both_modes(chunks_dir):
    merged = rty.merge_chunks(make_tasks(), chunks_dir)
    assert set(merged) == set(rty.RUN_SETS)
    for key in rty.RUN_SETS:
        assert len(merged[key]) == 2 * expected_counts()[key]


def test_merge_chunks_missing_chunk_raises(chunks_dir):
    victim = rty.RUN_SETS[0]
    (chunks_dir / rty.config_id(victim) / f"{DAYS[0]}.json").unlink()
    try:
        rty.merge_chunks(make_tasks(), chunks_dir)
    except FileNotFoundError as e:
        assert rty.config_id(victim) in str(e)
    else:
        raise AssertionError("missing chunk must raise FileNotFoundError")


def test_merge_chunks_identity_mismatch_raises(chunks_dir):
    bad = rty.RUN_SETS[1]                      # ("v622", "F4_n60_x1", "BST_ATR", "X1")
    cp = rty.chunk_path(bad, DAYS[0], chunks_dir)
    payload = json.loads(cp.read_text(encoding="utf-8"))
    payload["family"] = "F1_a"                 # label disagrees with dir name
    cp.write_text(json.dumps(payload), encoding="utf-8")
    try:
        rty.merge_chunks(make_tasks(), chunks_dir)
    except ValueError as e:
        assert "identity mismatch" in str(e)
    else:
        raise AssertionError("identity mismatch must raise ValueError")


def test_summary_labels_exact(chunks_dir):
    merged = rty.merge_chunks(make_tasks(), chunks_dir)
    rows = rty.build_summary_rows(merged)
    assert len(rows) == 9
    for row, key in zip(rows, rty.RUN_SETS):
        assert row["warmup_mode"] == key[0]          # раньше "v71" для effective
        assert row["family"] == key[1]               # раньше "F4"
        assert row["stop_policy"] == key[2]          # раньше "n60"
        assert row["variant"] == key[3]
        nets, gw, gl = _year_nets(key)
        assert row["trades"] == len(nets)
        assert abs(row["net_pnl"] - round(sum(nets), 4)) < 1e-9
        assert row["pf_str"] == f"{gw / gl:.3f}"


def test_period_rows_year_and_month(chunks_dir):
    merged = rty.merge_chunks(make_tasks(), chunks_dir)
    yearly = rty.build_period_rows(merged, 4)
    monthly = rty.build_period_rows(merged, 7)
    assert {r["period"] for r in yearly} == {"2025"}
    assert len(yearly) == 9
    assert {r["period"] for r in monthly} == {"2025-01", "2025-06"}
    assert len(monthly) == 18
    for r in yearly:
        key = next(k for k in rty.RUN_SETS
                   if rty.config_id(k) == r["config"])
        assert r["warmup_mode"] == key[0]
        nets, _, _ = _year_nets(key)
        assert r["trades"] == len(nets)
        assert abs(r["net_pnl"] - round(sum(nets), 4)) < 1e-9
    for r in monthly:
        key = next(k for k in rty.RUN_SETS
                   if rty.config_id(k) == r["config"])
        day = DAYS[0] if r["period"] == "2025-01" else DAYS[1]
        n = expected_counts()[key]
        nets = make_trades(day, n, base=rty.RUN_SETS.index(key))
        assert r["trades"] == n
        assert abs(r["net_pnl"] - round(sum(t["net"] for t in nets), 4)) < 1e-9


def test_write_reports_csv_roundtrip(chunks_dir, tmp_path):
    merged = rty.merge_chunks(make_tasks(), chunks_dir)
    out = tmp_path / "two_year"
    summary, yearly, monthly = rty.write_reports(merged, out)
    assert len(summary) == 9 and len(yearly) == 9 and len(monthly) == 18
    for key in rty.RUN_SETS:
        p = out / f"trades_{rty.config_id(key)}.csv"
        assert p.exists()
        with p.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 2 * expected_counts()[key]
        for r in rows:
            assert r["family"] == key[1]
            assert r["stop_policy"] == key[2]
            assert r["variant"] == key[3]
            assert r["mode"] == "B_sequential"
            assert r["warmup_mode"] == key[0]
    for name, rows in (("summary_two_year.csv", summary),
                       ("yearly_summary.csv", yearly),
                       ("monthly_summary.csv", monthly)):
        with (out / name).open(encoding="utf-8") as f:
            back = list(csv.DictReader(f))
        assert len(back) == len(rows), name


def test_v7_comparison_fills_both_warmup_columns(chunks_dir, tmp_path):
    merged = rty.merge_chunks(make_tasks(), chunks_dir)
    v7_csv = tmp_path / "v7_yearly.csv"
    with v7_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["period", "config", "trades",
                                          "net_pnl", "pf"])
        w.writeheader()
        for cfgid in ("F4_BST", "F4_BST_ATR", "F5_FIX08"):
            w.writerow({"period": "2025", "config": cfgid, "trades": 7,
                        "net_pnl": "0.1", "pf": "1.0"})
    rows = rty.build_v7_comparison(merged, v7_csv)
    assert len(rows) == 3
    for r in rows:
        assert r["baseline_trades"] != ""          # v622-режим
        assert r["v71_effective_trades"] != ""     # раньше столбец был всегда пуст


def test_warmup_v622_chronological_max10_floor():
    cal_set = {"2024-11-27", "2024-11-28", "2024-11-29",
               "2024-12-02", "2024-12-03", "2024-12-04", "2024-12-05",
               "2024-12-06", "2024-12-09", "2024-12-10", "2024-12-11"}
    got = rty.warmup_v622("2024-12-12", cal_set)
    assert got == ["2024-11-28", "2024-11-29", "2024-12-02", "2024-12-03",
                   "2024-12-04", "2024-12-05", "2024-12-06", "2024-12-09",
                   "2024-12-10", "2024-12-11"]
    assert len(got) == 10 and got == sorted(got)
    # floor: дни до 2024-11-01 не собираются никогда
    got2 = rty.warmup_v622("2024-11-04", {"2024-10-30", "2024-10-31"})
    assert got2 == []


def test_warmup_v71_effective_replicates_engine_bound():
    cal_set = {f"2026-08-{d:02d}" for d in (18, 19, 20, 21, 24, 25, 26, 27,
                                            28, 31)} | {"2026-09-01"}
    # до отсечки 2026-08-01 прогрев пуст (то, что реально сделала V7.1)
    assert rty.warmup_v71_effective("2026-07-31", cal_set) == []
    # после отсечки — то же, что v622 (10 дней, хронологический порядок)
    got = rty.warmup_v71_effective("2026-09-01", cal_set)
    assert got == sorted(got) and len(got) == 10
    assert got == rty.warmup_v622("2026-09-01", cal_set)


def test_resolve_data_root_default_and_validation():
    if (rty.REPO / "data" / "ticks_tbank").is_dir():
        assert rty.resolve_data_root() == rty.REPO
    else:
        try:
            rty.resolve_data_root()
        except FileNotFoundError as e:
            assert "data/ticks_tbank" in str(e)
        else:
            raise AssertionError("invalid root must raise FileNotFoundError")


# ------------------------------------------------------- runners
@pytest.fixture()
def chunks_dir(tmp_path):
    """Fresh synthetic chunk tree per test (pytest tmp_path is unique)."""
    return make_chunks(tmp_path)


if __name__ == "__main__":
    ok = True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        tests = {n: fn for n, fn in list(globals().items())
                 if n.startswith("test_") and callable(fn)}
        for name in sorted(tests):
            fn = tests[name]
            # fresh chunk tree per test: tests may mutate/delete chunks
            cd = make_chunks(tmp / name) if "chunks_dir" in \
                inspect.signature(fn).parameters else None
            kwargs = {}
            if cd is not None:
                kwargs["chunks_dir"] = cd
            if "tmp_path" in inspect.signature(fn).parameters:
                kwargs["tmp_path"] = tmp / name
            try:
                fn(**kwargs)
                print(f"PASS {name}")
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    print("ALL PASS" if ok else "FAILURES PRESENT")
    sys.exit(0 if ok else 1)

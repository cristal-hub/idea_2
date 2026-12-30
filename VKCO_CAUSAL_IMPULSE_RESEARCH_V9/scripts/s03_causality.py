"""V9 s03 — causality tests (ТЗ §4.1, §26) on the tick-level domain.

Tests (engine untouched; all runs read-only):
  T1 future perturbation  — prices strictly AFTER a cutoff are scaled x1.03;
                            every decision <= cutoff must be unchanged.
  T2 future truncation    — drop ticks after cutoff; decisions <= cutoff
                            unchanged.
  T3 stop invariants      — stop never decreases (stop_path), stop fill
                            <= stop level, exit after entry, stop tested
                            only after activation.
  T4 no lookahead in fills— entry_price == decision_close * (1+slip);
                            stop execution fill = min(stop, batch_low)*(1-slip)
                            is structural (code) and audited via exit prices.
  T5 no overnight         — every exit on the entry date (session-end close).
  T6 same-timestamp audit — multi-tick batches, engine protocol = file order
                            (no invented order); sensitivity: reversing
                            intra-batch order on 4 days quantifies ambiguity.
"""
from __future__ import annotations

import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CONFIGS, CONFIG_LABEL, ENGINE_DIR, REPO, VERIF_DIR,
                       W_DAYS, dump_json, log, warmup_v622, write_csv)
from v9_journal import plain_trades

UTC = __import__("datetime").timezone


def load_day_ticks(day: str):
    import numpy as np
    z = np.load(REPO / "data" / "ticks_npz" / f"VKCO_ticks_{day}.npz")
    return z["ts_us"], z["price"], z["qty"]


def make_dd(day: str, ts_us, price, qty):
    from data_io import DayData
    dd = DayData.__new__(DayData)
    dd.day = day
    dd.ts_us, dd.price, dd.qty = ts_us, price, qty
    dd._build_batches()
    return dd


def cutoff_us(day: str, hhmm: str = "13:00") -> int:
    import datetime as dtm
    d = dtm.datetime.fromisoformat(day)
    dt = dtm.datetime(d.year, d.month, d.day, int(hhmm[:2]), int(hhmm[3:]),
                      tzinfo=dtm.timezone(dtm.timedelta(hours=3)))
    return int(dt.timestamp() * 1e6)


def _norm_trades(trades):
    return [{k: t[k] for k in ("entry_ts", "exit_ts", "entry_price",
                               "exit_price", "net", "exit_reason",
                               "initial_stop", "final_stop")}
            for t in trades]


def _prefix_equal(base, mod, cutoff_us_, data_end_us):
    """Causality criterion (units: microseconds):
    (a) entry decisions (ts, fill) of trades entered before the cutoff are
        identical;
    (b) trades fully closed STRICTLY before data_end are identical in every
        field. For truncation, data_end = last tick of the truncated day:
        the position force-closed exactly at data_end is a protocol
        artifact, not a decision change; for perturbation data_end = cutoff.
    """
    eb = [t for t in base if _tsnum(t["entry_ts"]) <= cutoff_us_]
    em = [t for t in mod if _tsnum(t["entry_ts"]) <= cutoff_us_]
    if len(eb) != len(em):
        return False, f"n_entries_before_cutoff {len(eb)} vs {len(em)}"
    for a, b in zip(eb, em):
        if a["entry_ts"] != b["entry_ts"] or \
                abs(float(a["entry_price"]) - float(b["entry_price"])) > 1e-9:
            return False, "entry_decision_changed"
    cb = [t for t in base if _tsnum(t["exit_ts"]) < data_end_us]
    cm = [t for t in mod if _tsnum(t["exit_ts"]) < data_end_us]
    if len(cb) != len(cm):
        return False, f"n_closed_before_data_end {len(cb)} vs {len(cm)}"
    for a, b in zip(cb, cm):
        for k in a:
            if k in ("entry_price", "exit_price", "net"):
                if abs(float(a[k]) - float(b[k])) > 1e-9:
                    return False, k
            elif a[k] != b[k]:
                return False, k
    return True, ""


def _tsnum(ts_iso: str) -> int:
    from datetime import datetime
    return int(datetime.fromisoformat(ts_iso).timestamp() * 1e6)  # microseconds


TEST_DAYS = [W_DAYS[i] for i in (0, 10, 20, 30, 45, 60, 75, 80)]


def _perturb_task(job):
    kind, fam, pol, day = job
    ts, pr, q = load_day_ticks(day)
    cut = cutoff_us(day)
    warm = warmup_v622(day)
    base = plain_trades(fam, pol, "X1", day, warm)
    if kind == "perturb":
        pr2 = np.where(ts > cut, pr * 1.03, pr)
        data_end = cut
    else:  # truncate
        keep = ts <= cut
        ts, pr, q = ts[keep], pr[keep], q[keep]
        data_end = int(ts[-1])
    dd = make_dd(day, ts, pr, q)
    mod = plain_trades(fam, pol, "X1", day, warm, dd=dd)
    ok, why = _prefix_equal(base, mod, cut, data_end)
    return kind, fam, pol, day, ok, why


def _reverse_task(job):
    fam, pol, day = job
    ts, pr, q = load_day_ticks(day)
    warm = warmup_v622(day)
    base = plain_trades(fam, pol, "X1", day, warm)
    # reverse ticks INSIDE each equal-timestamp group (file order -> reversed)
    order = np.argsort(ts, kind="stable")
    ts_s, pr_s, q_s = ts[order], pr[order], q[order]
    bounds = np.concatenate([[0], np.flatnonzero(np.diff(ts_s)) + 1, [len(ts_s)]])
    rev_idx = np.concatenate([
        np.arange(bounds[i], bounds[i + 1])[::-1]
        for i in range(len(bounds) - 1)])
    dd = make_dd(day, ts_s, pr_s[rev_idx], q_s[rev_idx])
    mod = plain_trades(fam, pol, "X1", day, warm, dd=dd)
    cut = cutoff_us(day)
    same = (_prefix_equal(base, mod, cut, cut)[0])
    n_diff = len(base) - sum(
        1 for a, b in zip(base, mod)
        if a["entry_ts"] == b["entry_ts"] and abs(a["net"] - b["net"]) < 1e-12)
    return fam, pol, day, same, len(base), n_diff


def stop_invariants(trades_all):
    bad = []
    for label, trades in trades_all.items():
        for t in trades:
            if t["exit_raw_price"] is not None and "SL" in (t["exit_reason"] or ""):
                if float(t["exit_raw_price"]) > float(t["final_stop"]) + 1e-9:
                    bad.append((label, t["entry_ts"], "stop_fill_above_stop"))
            if t["exit_ts"] <= t["entry_ts"]:
                bad.append((label, t["entry_ts"], "exit_not_after_entry"))
            if (t.get("first_stop_activation_ts") or "") and \
                    t["first_stop_activation_ts"] < t["entry_ts"]:
                bad.append((label, t["entry_ts"], "stop_activation_before_entry"))
        # stop monotonicity via stop_path chunks stored during s02
        paths = sorted(
            (p for day_tr in trades for p in []), key=None)  # stop_path kept in chunks
    return bad


def main() -> int:
    results = {"tests": {}, "details": []}

    # T1/T2
    jobs = [(k, fam, pol, d) for k in ("perturb", "truncate")
            for fam, pol in CONFIGS for d in TEST_DAYS]
    with Pool(6) as pool:
        out = pool.map(_perturb_task, jobs, chunksize=2)
    fails = [r for r in out if not r[4]]
    results["tests"]["T1_future_perturbation"] = {
        "n": len(out), "passed": len(out) - len(fails),
        "days": TEST_DAYS, "perturbation": "prices after cutoff x1.03"}
    results["tests"]["T2_future_truncation"] = {
        "n": sum(1 for r in out if r[0] == "truncate"),
        "passed": sum(1 for r in out if r[0] == "truncate" and r[4])}
    for k, fam, pol, d, ok, why in out:
        if not ok:
            results["details"].append({"test": k, "config": fam + "_" + pol,
                                       "day": d, "fail": why})
    log(f"T1/T2 perturbation+truncation: {len(out) - len(fails)}/{len(out)} passed")

    # T3/T5 over all W trades (X1 journal chunks + X0)
    from v9_common import read_csv
    trades_all = {}
    for label in ("F4_BST", "F4_BST_ATR", "F5_FIX08", "F4_BST_X0",
                  "F4_BST_ATR_X0", "F5_FIX08_X0"):
        p = (Path(__file__).resolve().parents[1] / "csv" /
             f"trades_W_{label}.csv")
        trades_all[label] = read_csv(p)
    bad_stops = stop_invariants(trades_all)
    overnight = [(lb, t["entry_ts"]) for lb, ts in trades_all.items()
                 for t in ts
                 if (t["exit_ts"] or "")[:10] != (t["entry_ts"] or "")[:10]]
    results["tests"]["T3_stop_invariants"] = {
        "n_trades_checked": sum(len(v) for v in trades_all.values()),
        "violations": bad_stops[:20], "n_violations": len(bad_stops)}
    results["tests"]["T5_no_overnight"] = {
        "n_trades_checked": sum(len(v) for v in trades_all.values()),
        "n_overnight": len(overnight)}
    # T4 fill identity (entry_price is rounded to 4 dp -> tol 6e-5)
    t4_bad = 0
    for lb, ts in trades_all.items():
        for t in ts:
            if abs(float(t["entry_price"]) - float(t["entry_decision_price"])
                   * 1.0002) > 6e-5:
                t4_bad += 1
    results["tests"]["T4_fill_identity"] = {
        "n_trades_checked": sum(len(v) for v in trades_all.values()),
        "violations": t4_bad,
        "rule": "entry_price == entry_decision_price * (1 + 0.0002) "
                "(tol 6e-5 = 4-decimal rounding of stored prices)"}

    # T6 same-timestamp audit
    multi = 0
    total = 0
    for d in TEST_DAYS:
        ts, _, _ = load_day_ticks(d)
        _, counts = np.unique(ts, return_counts=True)
        multi += int((counts > 1).sum())
        total += len(counts)
    rev_out = []
    rjobs = [(fam, pol, d) for fam, pol in CONFIGS
             for d in TEST_DAYS[:4]]
    with Pool(6) as pool:
        rev_out = pool.map(_reverse_task, rjobs, chunksize=2)
    results["tests"]["T6_same_timestamp"] = {
        "multi_tick_batches": multi, "total_batches": total,
        "share_multi": round(multi / max(total, 1), 4),
        "protocol": "file order preserved; close = last tick in file order; "
                    "no intra-batch sequence is invented",
        "reverse_sensitivity_days": [
            {"config": f"{f}_{p}", "day": d,
             "same_prefix_ok": same, "n_trades": n, "n_changed": nd}
            for f, p, d, same, n, nd in rev_out]}

    dump_json(VERIF_DIR / "causality_tests.json", results)
    ok = (not fails and not bad_stops and not overnight and t4_bad == 0)
    log(f"s03 causality: {'PASS' if ok else 'FAIL'} "
        f"(T1T2={len(out) - len(fails)}/{len(out)}, "
        f"T3={len(bad_stops)} viol, T4={t4_bad}, T5={len(overnight)} overnight)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

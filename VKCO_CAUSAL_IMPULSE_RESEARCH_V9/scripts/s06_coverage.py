"""V9 s06 — impulse coverage audit (C1..C7) + missed-impulse reasons.

Pre-registered classification (ТЗ §6), applied per impulse x config:
  C1 caught early   : first in-window entry with <=1/3 of amplitude passed
  C2 caught delayed : >1/3 .. <=2/3 passed
  C3 caught too late: >2/3 passed
  C4 missed fully   : no signal in window at all
  C5 seen, blocked  : signal in window, no entry (cooldown / invalid stop /
                      position open)
  C6 caught, exited early: first entry exited before the peak and >=30% of
                      the remaining move happened after the exit
  C7 caught and held     : some in-window entry captured >=50% of its
                      remaining available move
Priority: C7 > C6 > C1/C2/C3 > C5 > C4.  W = exact tick resolution;
R = candle-resolution proxy (labeled, diagnostic only).
"""
from __future__ import annotations

import json
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v9_common import (CHK_DIR, CONFIGS, CONFIG_LABEL, CSV_DIR, V9_DIR,
                       dump_json, log, read_csv, segment_of, write_csv)

ISO = "%Y-%m-%dT%H:%M:%S"


def ts_us(iso: str) -> int:
    """Universal parser: engine stamps carry +00:00 (UTC); candle 'begin'
    labels are naive MSK wall-clock. Both are normalized to epoch us."""
    from datetime import datetime
    from v9_common import MSK
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MSK)
    return int(dt.timestamp() * 1e6)


def hh(iso: str) -> str:
    return iso[11:13]


def month(iso: str) -> str:
    return iso[:7]


def load_per_day(path: Path, ts_field: str) -> "dict[str, list]":
    per = defaultdict(list)
    for r in read_csv(path):
        per[r.get("day") or r[ts_field][:10]].append(r)
    for d in per:
        per[d].sort(key=lambda r: ts_us(r[ts_field]))
    return per


def state_before(events: "list[tuple]", t: int, kind_up: str, kind_dn: str):
    """Indicator direction just before time t from journal events."""
    dir_now = None
    for e in events:
        if e[0] >= t:
            break
        if e[1] == kind_up:
            dir_now = 1
        elif e[1] == kind_dn:
            dir_now = -1
    return dir_now


def reason_for(family: str, fam_id: str, window, evs, sigs) -> str:
    """Primary reason for a C4 (no signal) impulse window."""
    a_us, b_us = window
    evs_w = [e for e in evs if a_us <= e[0] <= b_us]
    if fam_id == "F4_n60_x1":
        st = state_before(evs, a_us, "mst_up", "mst_down")
        if st != 1 and not any(e[1] == "mst_up" for e in evs_w):
            return "MST_not_up"
        return "no_60bar_breakout"
    # F5
    st = state_before(evs, a_us, "mst_up", "mst_down")
    if st != 1 and not any(e[1] == "mst_up" for e in evs_w):
        return "MST_not_up"
    bst = state_before(evs, a_us, "bst_up", "bst_down")
    if bst != 1 and not any(e[1] == "bst_up" for e in evs_w):
        return "BST_not_up"
    return "no_pullback_reclaim"


def main() -> int:
    catalog = read_csv(CSV_DIR / "impulse_catalog.csv")
    for imp in catalog:
        imp["threshold_pct"] = float(imp["threshold_pct"])
        imp["amplitude_pct"] = float(imp["amplitude_pct"])
        imp["duration_min"] = int(float(imp["duration_min"]))
        imp["base_price"] = float(imp["base_price"])
        imp["peak_price"] = float(imp["peak_price"])
    log(f"catalog rows: {len(catalog)}")

    trades_w = {CONFIG_LABEL[(fam, pol)]: load_per_day(
        V9_DIR / "csv" / f"trades_W_{CONFIG_LABEL[(fam, pol)]}.csv", "entry_ts")
        for fam, pol in CONFIGS}
    trades_r = {CONFIG_LABEL[(fam, pol)]: load_per_day(
        CSV_DIR / "proxy_trades_R.csv", "entry_ts") for _, _ in []}
    # proxy trades carry config column
    per_proxy = defaultdict(list)
    for r in read_csv(CSV_DIR / "proxy_trades_R.csv"):
        r["day"] = r["entry_ts"][:10]
        per_proxy[r["config"]].append(r)
    for cfg in per_proxy:
        per_day = defaultdict(list)
        for r in per_proxy[cfg]:
            per_day[r["day"]].append(r)
        for d in per_day:
            per_day[d].sort(key=lambda r: ts_us(r["entry_ts"]))
        trades_r[cfg] = per_day

    sig_w = {CONFIG_LABEL[(fam, pol)]: load_per_day(
        CSV_DIR / "w_signal_events.csv", "ts_us_iso") for _, _ in []}
    # build per-day journal maps (ALL event kinds: indicator flips, signals,
    # blockers) for coverage and reason analysis
    def jr_per_day(kind: str) -> "dict[str, dict[str, list]]":
        out = defaultdict(lambda: defaultdict(list))
        for cfg_dir in sorted((CHK_DIR / kind).glob("*")):
            for cp in cfg_dir.glob("*.json"):
                p = json.loads(cp.read_text(encoding="utf-8"))
                cfg = p["config"]
                for e in p["journal"]:
                    out[cfg][p["day"]].append(e)
        for cfg in out:
            for d in out[cfg]:
                out[cfg][d].sort(key=lambda e: e[0])
        return out

    sig_w = jr_per_day("w_record")
    sig_r = jr_per_day("r_record")
    jr_w = jr_per_day("w_journal")
    jr_r = jr_per_day("r_proxy")
    SIG_KINDS = ("signal", "signal_in_position")

    cov_rows, missed_rows, reason_rows = [], [], []
    n = len(catalog)
    for i, imp in enumerate(catalog):
        day = imp["day"]
        seg = imp["segment"]
        a_us, b_us = ts_us(imp["base_ts"]), ts_us(imp["peak_ts"])
        window = (a_us, b_us)
        base_p, peak_p = float(imp["base_price"]), float(imp["peak_price"])
        amp = peak_p - base_p
        for fam, pol in CONFIGS:
            cfg = CONFIG_LABEL[(fam, pol)]
            fam_id = fam
            resolution = "tick" if seg == "W" else "candle"
            tr_src = trades_w if seg == "W" else trades_r
            trs = [t for t in tr_src[cfg].get(day, [])
                   if a_us <= ts_us(t["entry_ts"]) <= b_us]
            sigs = sig_w if seg == "W" else sig_r
            day_sigs = [e for e in sigs[cfg].get(day, [])
                        if a_us <= e[0] <= b_us and e[1] in SIG_KINDS]
            cls = None
            first = None
            realized = 0.0
            price_frac = None
            delay_sec = None
            blocker = ""
            if trs:
                first = trs[0]
                entry_p = float(first.get("entry_decision_price")
                                or first["entry_price"])
                price_frac = ((entry_p - base_p) / amp) if amp > 0 else 1.0
                price_frac = max(0.0, min(price_frac, 1.5))
                delay_sec = ts_us(first["entry_ts"]) - a_us
                realized = sum(float(t["net"]) for t in trs)
                # C7: held >= 50% of remaining move
                held = any(
                    (float(t["exit_price"]) - float(t["entry_price"])) >=
                    0.5 * (peak_p - float(t["entry_price"])) for t in trs)
                # C6: first entry exited before peak, >=30% continuation
                exit_us = ts_us(first["exit_ts"])
                cont = False
                if exit_us < b_us:
                    cont = (peak_p - float(first["exit_price"])) >= \
                        0.3 * (peak_p - float(first["entry_price"]))
                if held:
                    cls = "C7_held"
                elif cont:
                    cls = "C6_early_exit"
                elif price_frac <= 1 / 3:
                    cls = "C1_early"
                elif price_frac <= 2 / 3:
                    cls = "C2_delayed"
                else:
                    cls = "C3_late"
            elif day_sigs:
                cls = "C5_blocked"
                bl = [e for e in jr_w[cfg].get(day, []) if a_us <= e[0] <= b_us
                      and e[1].startswith("blocked")]
                inpos = any(e[1] == "signal_in_position" for e in day_sigs)
                blocker = ("position_open" if inpos else
                           (bl[0][1] if bl else "cooldown_or_stop"))
            else:
                cls = "C4_missed"
            row = {
                "impulse_id": imp["impulse_id"], "config": cfg,
                "day": day, "segment": seg, "threshold_pct":
                    imp["threshold_pct"], "scale_class": imp["scale_class"],
                "amplitude_pct": imp["amplitude_pct"],
                "duration_min": imp["duration_min"],
                "base_ts": imp["base_ts"], "peak_ts": imp["peak_ts"],
                "class": cls, "resolution": resolution,
                "n_entries_in_window": len(trs),
                "first_entry_ts": (first["entry_ts"] if first else ""),
                "price_frac_elapsed": (round(price_frac, 4)
                                       if price_frac is not None else ""),
                "delay_sec": delay_sec,
                "realized_net_sum": round(realized, 5),
                "missed_potential_pct": (
                    round(imp["amplitude_pct"] * (1 - price_frac), 4)
                    if price_frac is not None else imp["amplitude_pct"]),
                "blocker": blocker,
            }
            cov_rows.append(row)
            if cls in ("C4_missed", "C5_blocked"):
                missed_rows.append(row)
                evs = (jr_w if seg == "W" else jr_r)[cfg].get(day, [])
                if seg == "W":
                    evs = evs + [(e[0], "signal" if e[1] == "signal" else e[1],
                                  e[2], e[3]) for e in sigs[cfg].get(day, [])]
                    evs.sort(key=lambda e: e[0])
                reason = reason_for(None, fam_id, window, evs, day_sigs)
                st_mst = state_before(evs, b_us, "mst_up", "mst_down")
                st_bst = state_before(evs, b_us, "bst_up", "bst_down")
                reason_rows.append({
                    "impulse_id": imp["impulse_id"], "config": cfg,
                    "day": day, "segment": seg, "class": cls,
                    "amplitude_pct": imp["amplitude_pct"],
                    "threshold_pct": imp["threshold_pct"],
                    "primary_reason": reason,
                    "mst_state_at_peak": st_mst,
                    "bst_state_at_peak": st_bst,
                    "n_signals_in_window": len(day_sigs),
                    "blocker": blocker,
                    "resolution": resolution,
                    "chain": "; ".join(
                        f"{e[1]}@{e[0]}" for e in evs
                        if a_us <= e[0] <= b_us)[:400],
                })
        if (i + 1) % 2000 == 0:
            log(f"  coverage {i + 1}/{n}")

    write_csv(CSV_DIR / "impulse_coverage.csv", cov_rows)
    write_csv(CSV_DIR / "missed_impulses.csv",
              sorted(missed_rows, key=lambda r: -float(r["amplitude_pct"])))
    write_csv(CSV_DIR / "missed_impulse_reasons.csv", reason_rows)

    # summaries: class x segment x config (all scales + bands)
    def band(t):
        return f"from_{t:g}%"

    sum_rows = []
    cnt = defaultdict(lambda: defaultdict(int))
    for r in cov_rows:
        key = (r["segment"], r["config"], r["class"],
               band(float(r["threshold_pct"])))
        cnt[key]["n"] += 1
    for (seg, cfg, cls, b), v in sorted(cnt.items()):
        sum_rows.append({"segment": seg, "config": cfg, "class": cls,
                         "threshold_band": b, "n_impulses": v["n"]})
    write_csv(CSV_DIR / "coverage_summary.csv", sum_rows)

    # monthly + hourly distribution of classes (W only, tick resolution)
    mo_rows = []
    cm = defaultdict(lambda: defaultdict(int))
    for r in cov_rows:
        if r["segment"] != "W":
            continue
        cm[(r["config"], month(r["base_ts"]), r["class"])]["n"] += 1
    for (cfg, m, cls), v in sorted(cm.items()):
        mo_rows.append({"config": cfg, "month": m, "class": cls,
                        "n_impulses": v["n"]})
    write_csv(CSV_DIR / "coverage_by_month_W.csv", mo_rows)
    hr_rows = []
    ch = defaultdict(lambda: defaultdict(int))
    for r in cov_rows:
        if r["segment"] != "W":
            continue
        ch[(r["config"], hh(r["base_ts"]), r["class"])]["n"] += 1
    for (cfg, h, cls), v in sorted(ch.items()):
        hr_rows.append({"config": cfg, "hour_msk": h, "class": cls,
                        "n_impulses": v["n"]})
    write_csv(CSV_DIR / "coverage_by_hour_W.csv", hr_rows)

    dump_json(V9_DIR / "verification" / "coverage_meta.json", {
        "n_impulse_rows": len(cov_rows),
        "class_counts": dict(defaultdict(int, {
            k: sum(1 for r in cov_rows if r["class"] == k)
            for k in {r["class"] for r in cov_rows}})),
        "classification": "C7>C6>C1(<=1/3)>C2(<=2/3)>C3>C5>C4; W=tick, "
                          "R=candle proxy",
    })
    log(f"s06 coverage: {len(cov_rows)} rows, {len(missed_rows)} missed, "
        f"{len(reason_rows)} reason rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())

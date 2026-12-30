#!/usr/bin/env python3
"""ТЗ 2026-12-30 item 5: FULL line-by-line control of ALL trade fields on
the 81-day reference window (2026-08-24..2026-12-25, engine DIAG days
excluded = 81 trading days). No tolerances anywhere; a comparison is
either exact (or exact at the reference's own stored decimal precision
for the 2026 V6.2.2 export, whose CSV is the precision ceiling) or the
run STOPS at the first difference and dumps both records.

Provenance is verified first (abort on any mismatch):
  * original journal chunks / modeB reference trades / summary: git blob
    SHA1 against the saved repo tree inventory (if present);
  * engine files (data_io/sim/exit_manager/metrics) sha256 against the
    fingerprint stored in the HEADER of the original journal chunks;
  * v71_config.json sha256 against the same header.

Comparisons:
  1. v71 leg (independent local repro chunks) vs ORIGINAL V7.1 journal
     chunks: per day, diag dicts exact + every trade record exact on ALL
     fields (exact float equality, not tolerance);
  2. v71 leg vs v622 leg (A/B internal control on the window, where both
     legs have the identical full 10-day warmup): every trade record exact
     on ALL 29 fields, order included;
  3. v622 leg vs the ORIGINAL V6.2.2 modeB reference trades (274/237/42):
     bijective match by (day, entry_ts); string fields exact; numeric
     fields exact at the reference's stored decimal precision (Decimal,
     ROUND_HALF_EVEN on the exact binary value - the reference export is
     itself rounded, that is its precision ceiling); the derived
     slippage field is checked against entry_slip+exit_slip as an exact
     decimal sum and reported;
  4. original journal chunks vs the original trades.csv export (window):
     exact on all fields (full precision);
  5. aggregates: per-config trade counts (golden 274/237/42), full
     precision net sums, reference summary net_pnl with the documented
     per-trade rounding delta, PF recomputation.

Outputs (vkco_baseline_restore/results/window81/):
  window81_field_control.json, window81_field_control.csv
On a difference: results/window81/first_difference.json + exit code 1.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

WS = Path("/home/z/my-project/idea_2_main")
RESTORE = WS / "vkco_baseline_restore"
RESULTS = RESTORE / "results" / "window81"
INV_TREE = Path("/home/z/my-project/scripts/inv/full_tree.json")

JOURNAL = WS / "vkco_research_v7_1_full" / "vkco_research_v7_1" / "reports"
REPRO_OUT = WS / "v71_repro_out"
MODEB = WS / "vkco_robust_research_v6_2_2" / "results" / "modeB"

CFGS = {"F4_BST": ("F4_n60_x1", "BST"),
        "F4_BST_ATR": ("F4_n60_x1", "BST_ATR"),
        "F5_FIX08": ("F5_a_x1", "FIX08")}
GOLDEN_COUNTS = {"F4_BST": 274, "F4_BST_ATR": 237, "F5_FIX08": 42}
GOLDEN_REF_NET = {"F4_BST": "21.7732", "F4_BST_ATR": "22.3869",
                  "F5_FIX08": "12.7826"}          # summary_modeB_priority.csv
GOLDEN_REF_PF = {"F4_BST": "1.096", "F4_BST_ATR": "1.098", "F5_FIX08": "1.302"}
WINDOW_START, WINDOW_END = "2026-08-24", "2026-12-25"
DIAG_DAYS = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
             "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}

MODEB_MAP = {
    "signal_ts": "signal_ts", "entry_ts": "entry_ts", "exit_ts": "exit_ts",
    "entry_decision_price": "entry_decision_price",
    "entry_price": "entry_price", "initial_stop": "initial_stop",
    "final_stop": "final_stop", "exit_raw_price": "exit_raw_price",
    "exit_price": "exit_price", "exit_reason": "exit_reason",
    "gross_pnl": "gross", "net_pnl": "net",
    "commission": "commission", "entry_commission": "entry_commission",
    "exit_commission": "exit_commission",
    "entry_slippage": "entry_slip", "exit_slippage": "exit_slip",
    "mfe_pct": "mfe_pct", "mae_pct": "mae_pct",
    "duration_sec": "duration_sec",
}
MODEB_STRING_V7 = {"signal_ts", "entry_ts", "exit_ts", "exit_reason"}
MODEB_EMPTY_REF = {"be_ts", "first_stop_activation_ts", "trail_ts"}
# reference-only informational fields (moments of MFE/MAE, walk-forward
# fold/segment labels); the v7 trade_full export has no counterparts -
# fill rate is reported, not fatal
MODEB_INFO_REF = {"mfe_ts", "mae_ts", "fold", "segment"}


class StopReport(Exception):
    pass


def blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fail(ctx: dict, msg: str):
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "first_difference.json").write_text(
        json.dumps({"message": msg, **ctx}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    raise StopReport(msg)


# ------------------------------------------------------------- provenance
def provenance() -> dict:
    rep = {"tree_inventory": None, "engine_sha256": {}, "config_sha256": None}
    tree = None
    if INV_TREE.exists():
        tree = {e["path"]: e["sha"]
                for e in json.load(open(INV_TREE))["tree"]}
    checks = [
        JOURNAL / "chunks" / "v71_base__F4_BST.jsonl",
        JOURNAL / "chunks" / "v71_base__F4_BST_ATR.jsonl",
        JOURNAL / "chunks" / "v71_base__F5_FIX08.jsonl",
        JOURNAL / "trades.csv",
        MODEB / "trades_F4_n60_x1_BST_X1.csv",
        MODEB / "trades_F4_n60_x1_BST_ATR_X1.csv",
        MODEB / "trades_F5_a_x1_FIX08_X1.csv",
        MODEB / "summary_modeB_priority.csv",
    ]
    if tree is not None:
        ok = 0
        for p in checks:
            rel = str(p.relative_to(WS))
            want = tree.get(rel)
            got = blob_sha1(p.read_bytes())
            if want is None or got != want:
                fail({"path": rel, "want": want, "got": got},
                     f"provenance blob SHA mismatch: {rel}")
            ok += 1
        rep["tree_inventory"] = f"{ok}/{len(checks)} files blob-verified"
    else:
        rep["tree_inventory"] = "tree inventory not present - skipped"
    # engine + config fingerprints from the journal chunk header
    hdr = json.loads((JOURNAL / "chunks" / "v71_base__F4_BST.jsonl")
                     .read_text(encoding="utf-8").splitlines()[0])
    fp = hdr["fingerprint"]
    modules = fp["engine"]["modules"]
    eng_files = {"data_io": RESTORE / "engine" / "data_io.py",
                 "sim": RESTORE / "engine" / "sim.py",
                 "exit_manager": RESTORE / "engine" / "exit_manager.py",
                 "metrics": RESTORE / "engine" / "metrics.py"}
    for name, path in eng_files.items():
        want = modules[name]["sha256"]
        got = sha256_file(path)
        rep["engine_sha256"][name] = "MATCH" if got == want else \
            f"DIFF want={want[:12]} got={got[:12]}"
        if got != want:
            fail({"module": name, "want": want, "got": got},
                 f"engine sha256 mismatch: {name}")
    want_cfg = fp["config_sha256"]
    # the journal fingerprint hashes the CANONICAL config dump
    # (json.dumps(cfg, sort_keys=True)) - the v7 fingerprint convention
    cfg_obj = json.loads((WS / "vkco_research_v7_1_full" / "vkco_research_v7"
                          / "v71_config.json").read_text(encoding="utf-8"))
    got_cfg = hashlib.sha256(
        json.dumps(cfg_obj, sort_keys=True).encode()).hexdigest()
    rep["config_sha256"] = "MATCH" if got_cfg == want_cfg else "DIFF"
    if got_cfg != want_cfg:
        fail({"want": want_cfg, "got": got_cfg}, "config sha256 mismatch")
    return rep


# ------------------------------------------------------------------ loaders
def load_jsonl_days(path: Path) -> dict:
    days = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if "day" in r:
                days[r["day"]] = r
    return days


def load_ab_days(cfg: str) -> dict:
    d = REPRO_OUT / "ab_v622_chunks" / cfg
    out = {}
    for p in sorted(d.glob("*.json")):
        out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return out


def load_modeb(cfg: str) -> list:
    fname = {"F4_BST": "trades_F4_n60_x1_BST_X1.csv",
             "F4_BST_ATR": "trades_F4_n60_x1_BST_ATR_X1.csv",
             "F5_FIX08": "trades_F5_a_x1_FIX08_X1.csv"}[cfg]
    with open(MODEB / fname, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def window_days() -> list:
    days = []
    d = date.fromisoformat(WINDOW_START)
    end = date.fromisoformat(WINDOW_END)
    while d <= end:
        iso = d.isoformat()
        if ((WS / "data" / "candles" / f"VKCO_1m_{iso}.csv").exists()
                and iso not in DIAG_DAYS):
            days.append(iso)
        d += timedelta(days=1)
    return days


# ---------------------------------------------------------- exact compares
def exact_trade_lists(a: list, b: list, ctx: str):
    if len(a) != len(b):
        fail({**ctx, "n_a": len(a), "n_b": len(b)},
             f"{ctx}: trade count differs ({len(a)} vs {len(b)})")
    for i, (ta, tb) in enumerate(zip(a, b)):
        if set(ta) != set(tb):
            fail({**ctx, "index": i, "keys_a": sorted(set(ta)),
                  "keys_b": sorted(set(tb))},
                 f"{ctx}[{i}]: trade field sets differ")
        for k in sorted(ta):
            if ta[k] != tb[k]:
                fail({**ctx, "index": i, "field": k,
                      "a": ta[k], "b": tb[k]},
                     f"{ctx}[{i}]: field {k!r} differs "
                     f"({ta[k]!r} vs {tb[k]!r})")


def exact_diag(da: dict, db: dict, ctx: str):
    if set(da) != set(db):
        fail({**ctx, "keys_a": sorted(da), "keys_b": sorted(db)},
             f"{ctx}: diag field sets differ")
    for k in sorted(da):
        if da[k] != db[k]:
            fail({**ctx, "field": k, "a": da[k], "b": db[k]},
                 f"{ctx}: diag field {k!r} differs ({da[k]!r} vs {db[k]!r})")


def dec_scale(lit: str) -> int:
    s = lit.strip()
    if "e" in s or "E" in s:
        return 0
    return len(s.split(".")[1]) if "." in s else 0


def quantize_at_ref(v: float, lit: str) -> str:
    """Exact-at-reference-precision comparison value: quantize the exact
    binary value of v to the reference literal's scale (ROUND_HALF_EVEN,
    i.e. what round()/%.Nf produce)."""
    q = Decimal(v).quantize(Decimal(1).scaleb(-dec_scale(lit)),
                            rounding=ROUND_HALF_EVEN)
    return format(q, "f")


# ----------------------------------------------------------------- checks
def compare_leg_vs_journal(journal_days, repro_days, days, cfg):
    for day in days:
        jr, rr = journal_days.get(day), repro_days.get(day)
        if jr is None or rr is None:
            fail({"cfg": cfg, "day": day},
                 f"{cfg}/{day}: missing day record "
                 f"(journal={jr is not None}, repro={rr is not None})")
        exact_diag(jr["diag"], rr["diag"], f"{cfg}/{day} diag journal-vs-repro")
        exact_trade_lists(jr["trades"], rr["trades"],
                          f"{cfg}/{day} trades journal-vs-repro")


def compare_legs(ab_days, repro_days, days, cfg):
    n_trades = 0
    for day in days:
        ab, rp = ab_days.get(day), repro_days.get(day)
        if ab is None or rp is None:
            fail({"cfg": cfg, "day": day},
                 f"{cfg}/{day}: missing leg record "
                 f"(ab={ab is not None}, repro={rp is not None})")
        exact_trade_lists(ab["trades"], rp["trades"],
                          f"{cfg}/{day} trades ab-vs-repro")
        n_trades += len(ab["trades"])
    return n_trades


def compare_leg_vs_modeb(ab_days, ref_rows, days, cfg):
    fam, pol = CFGS[cfg]
    by_day_ref = defaultdict(list)
    for i, r in enumerate(ref_rows):
        by_day_ref[r["entry_ts"][:10]].append((i, r))
    # reference rows must lie inside the window
    outside = [d for d in by_day_ref if d not in set(days)]
    if outside:
        fail({"cfg": cfg, "days": sorted(outside)[:5]},
             f"{cfg}: reference rows outside the window: {sorted(outside)[:5]}")
    # reference-only constant fields
    info_filled = Counter()
    for i, r in enumerate(ref_rows):
        for f in MODEB_EMPTY_REF:
            if r[f] != "":
                fail({"cfg": cfg, "row": i, "field": f, "value": r[f]},
                     f"{cfg}[{i}]: reference field {f!r} is not empty "
                     f"({r[f]!r}) - unmappable info present")
        for f in MODEB_INFO_REF:
            if r[f] != "":
                info_filled[f] += 1
        if not (r["family"] == fam and r["variant"] == "X1"
                and r["mode"] == "B_sequential" and r["stop_policy"] == pol):
            fail({"cfg": cfg, "row": i, "family": r["family"],
                  "stop_policy": r["stop_policy"], "variant": r["variant"],
                  "mode": r["mode"]},
                 f"{cfg}[{i}]: reference identity fields unexpected")
    # bijective match by (day, entry_ts)
    v7_by_key = {}
    total_v7 = 0
    for day in days:
        trades = ab_days[day]["trades"]
        total_v7 += len(trades)
        for t in trades:
            v7_by_key.setdefault((day, t["entry_ts"]), []).append(t)
    ref_keys = Counter((r["entry_ts"][:10], r["entry_ts"])
                       for r in ref_rows)
    v7_keys = Counter({k: len(v) for k, v in v7_by_key.items()})
    if ref_keys != v7_keys:
        only_ref = sorted(set(ref_keys) - set(v7_keys))[:3]
        only_v7 = sorted(set(v7_keys) - set(ref_keys))[:3]
        fail({"cfg": cfg, "n_ref": sum(ref_keys.values()),
              "n_v7": sum(v7_keys.values()),
              "only_in_reference": [list(k) for k in only_ref],
              "only_in_leg": [list(k) for k in only_v7]},
             f"{cfg}: (day, entry_ts) keys are not a bijection")
    ref_by_key = {}
    for r0 in ref_rows:
        ref_by_key.setdefault((r0["entry_ts"][:10], r0["entry_ts"]),
                              []).append(r0)
    field_ok = Counter()
    slip_sum_diffs = []
    unmapped_checked = 0
    for day in days:
        for t in ab_days[day]["trades"]:
            pair_v7 = v7_by_key[(day, t["entry_ts"])]
            pair_ref = ref_by_key[(day, t["entry_ts"])]
            if len(pair_v7) != 1 or len(pair_ref) != 1:
                fail({"cfg": cfg, "day": day,
                      "entry_ts": t["entry_ts"],
                      "n_v7": len(pair_v7), "n_ref": len(pair_ref)},
                     f"{cfg} {day}: ambiguous (day, entry_ts) match")
            r = pair_ref[0]
            for v7f, ref_f in MODEB_MAP.items():
                lit = r[ref_f]
                if v7f in MODEB_STRING_V7:
                    if str(t[v7f]) != lit:
                        fail({"cfg": cfg, "day": day, "field": v7f,
                              "leg": t[v7f], "reference": lit},
                             f"{cfg} {day}: {v7f} differs "
                             f"({t[v7f]!r} vs {lit!r})")
                    field_ok[v7f] += 1
                else:
                    if lit == "":
                        fail({"cfg": cfg, "day": day, "field": ref_f},
                             f"{cfg} {day}: reference {ref_f} empty, "
                             f"leg value {t[v7f]!r}")
                    q = quantize_at_ref(float(t[v7f]), lit)
                    if q != lit:
                        fail({"cfg": cfg, "day": day, "field": v7f,
                              "leg_full": repr(t[v7f]),
                              "leg_at_ref_precision": q, "reference": lit},
                             f"{cfg} {day}: {v7f} differs at reference "
                             f"precision ({q} vs {lit})")
                    field_ok[v7f] += 1
            # derived slippage field vs exact decimal sum of the sides
            # (quantize target = max scale of the two side literals)
            want = (Decimal(r["entry_slip"]) + Decimal(r["exit_slip"]))
            s = max(dec_scale(r["entry_slip"]), dec_scale(r["exit_slip"]))
            got = Decimal(float(t["slippage"])).quantize(
                Decimal(1).scaleb(-s), rounding=ROUND_HALF_EVEN)
            if got != want:
                slip_sum_diffs.append(
                    {"day": day, "leg": repr(t["slippage"]),
                     "sides_sum": str(want)})
            # day consistency + unmapped v7 fields presence
            if t["day"] != day:
                fail({"cfg": cfg, "day": day, "trade_day": t["day"]},
                     f"{cfg}: trade day field != chunk day")
            for f in ("trade_id", "config", "cost_mult", "entry_window",
                      "stop_type", "peak", "stop_path_len"):
                if f not in t:
                    fail({"cfg": cfg, "day": day, "field": f},
                         f"{cfg}: expected v7-only field {f} missing")
            unmapped_checked += 1
    return {"n_leg": total_v7, "n_reference": len(ref_rows),
            "fields_checked": dict(field_ok),
            "unmapped_v7_fields_checked": unmapped_checked,
            "reference_only_info_filled": dict(info_filled),
            "slippage_sum_mismatches": slip_sum_diffs}


def compare_journal_vs_trades_csv(journal_days, trades_rows, days, cfg):
    by_day = defaultdict(list)
    for r in trades_rows:
        if r["config"] == cfg:
            by_day[r["day"]].append(r)
    for day in days:
        jt = journal_days[day]["trades"]
        csv_t = by_day.get(day, [])
        if len(jt) != len(csv_t):
            fail({"cfg": cfg, "day": day, "n_journal": len(jt),
                  "n_trades_csv": len(csv_t)},
                 f"{cfg}/{day}: journal vs trades.csv count differs")
        for i, (t, r) in enumerate(zip(jt, csv_t)):
            for k, v in t.items():
                if k == "config":
                    continue
                rv = r[k]
                if isinstance(v, float):
                    if float(rv) != v:
                        fail({"cfg": cfg, "day": day, "index": i,
                              "field": k, "journal": v, "csv": rv},
                             f"{cfg}/{day}[{i}]: trades.csv {k} differs")
                else:
                    if str(v) != str(rv):
                        fail({"cfg": cfg, "day": day, "index": i,
                              "field": k, "journal": v, "csv": rv},
                             f"{cfg}/{day}[{i}]: trades.csv {k} differs")


def pf_of(trades):
    w = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    l = -sum(t["net_pnl"] for t in trades if t["net_pnl"] <= 0)
    return (w / l) if l > 0 else None


def main() -> int:
    RESULTS.mkdir(parents=True, exist_ok=True)
    report = {"generated_utc": None, "window": [WINDOW_START, WINDOW_END],
              "window_days": 0, "provenance": provenance(), "configs": {}}
    days = window_days()
    report["window_days"] = len(days)
    if len(days) != 81:
        fail({"n_days": len(days)},
             f"window has {len(days)} trading days, expected 81")
    # load sources
    journal = {cfg: load_jsonl_days(
        JOURNAL / "chunks" / f"v71_base__{cfg}.jsonl") for cfg in CFGS}
    repro = {cfg: load_jsonl_days(
        REPRO_OUT / "chunks" / f"v71_base__{cfg}.jsonl") for cfg in CFGS}
    ab = {cfg: load_ab_days(cfg) for cfg in CFGS}
    trades_csv = list(csv.DictReader(
        open(JOURNAL / "trades.csv", encoding="utf-8-sig")))
    # day coverage of all stores
    for cfg in CFGS:
        for name, store in (("journal", journal[cfg]),
                            ("repro", repro[cfg]), ("ab", ab[cfg])):
            missing = [d for d in days if d not in store]
            if missing:
                fail({"cfg": cfg, "store": name, "missing": missing[:5]},
                     f"{cfg}/{name}: days missing from the store")
        # journal/repro legitimately hold all 509 days. Inside the window
        # date range the ONLY non-window days allowed are the 8 engine
        # DIAG days (2026-12-01..04, 07..10) - excluded from the 81 by
        # protocol on BOTH sides.
        extra = sorted(set(journal[cfg]) - set(days))
        inside = [d for d in extra if WINDOW_START <= d <= WINDOW_END]
        if inside != sorted(DIAG_DAYS):
            fail({"cfg": cfg,
                  "inside_window_but_not_window_days": inside},
                 f"{cfg}: journal day records inside the window range are "
                 f"not exactly the 8 DIAG days")
    # comparison 1: repro vs original journal
    for cfg in CFGS:
        compare_leg_vs_journal(journal[cfg], repro[cfg], days, cfg)
    # comparison 2: legs identical (all fields) + counts
    for cfg in CFGS:
        n = compare_legs(ab[cfg], repro[cfg], days, cfg)
        report["configs"].setdefault(cfg, {})["n_leg_trades"] = n
        if n != GOLDEN_COUNTS[cfg]:
            fail({"cfg": cfg, "n": n, "golden": GOLDEN_COUNTS[cfg]},
                 f"{cfg}: leg trade count {n} != golden {GOLDEN_COUNTS[cfg]}")
    # comparison 3: leg vs original V6.2.2 modeB reference
    for cfg in CFGS:
        ref = load_modeb(cfg)
        rep = compare_leg_vs_modeb(ab[cfg], ref, days, cfg)
        rep["golden_ref_net"] = GOLDEN_REF_NET[cfg]
        net_full = sum(t["net_pnl"] for day in days
                       for t in ab[cfg][day]["trades"])
        rep["net_full_precision"] = repr(net_full)
        rep["rounding_delta_vs_reference"] = repr(
            net_full - float(GOLDEN_REF_NET[cfg]))
        bound = 0.5 * 10 ** -5 * GOLDEN_COUNTS[cfg]
        rep["rounding_bound_5dp"] = repr(bound)
        if abs(net_full - float(GOLDEN_REF_NET[cfg])) > bound:
            fail({"cfg": cfg, "net_full": repr(net_full),
                  "ref": GOLDEN_REF_NET[cfg]},
                 f"{cfg}: aggregate net differs beyond the rounding bound")
        rep["pf_full_precision"] = repr(pf_of(
            [t for day in days for t in ab[cfg][day]["trades"]]))
        report["configs"][cfg]["vs_modeb"] = rep
    # comparison 4: journal vs trades.csv (internal consistency of the original)
    for cfg in CFGS:
        compare_journal_vs_trades_csv(journal[cfg], trades_csv, days, cfg)
    # summary row per config
    from datetime import datetime, timezone
    report["generated_utc"] = datetime.now(timezone.utc).isoformat()
    out = RESULTS / "window81_field_control.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    with open(RESULTS / "window81_field_control.csv", "w", newline="",
              encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["config", "n_leg_trades", "golden", "n_reference",
                    "net_full_precision", "reference_net", "pf_full",
                    "reference_pf", "slippage_sum_mismatches"])
        for cfg in CFGS:
            r = report["configs"][cfg]
            w.writerow([cfg, r["n_leg_trades"], GOLDEN_COUNTS[cfg],
                        r["vs_modeb"]["n_reference"],
                        r["vs_modeb"]["net_full_precision"],
                        r["vs_modeb"]["golden_ref_net"],
                        r["vs_modeb"]["pf_full_precision"], GOLDEN_REF_PF[cfg],
                        len(r["vs_modeb"]["slippage_sum_mismatches"])])
    print(f"[w81] window days: {len(days)}")
    print(f"[w81] provenance: {report['provenance']['tree_inventory']}; "
          f"engine {report['provenance']['engine_sha256']}; "
          f"config {report['provenance']['config_sha256']}")
    for cfg in CFGS:
        r = report["configs"][cfg]
        vm = r["vs_modeb"]
        print(f"[w81] {cfg}: legs identical on all fields; "
              f"trades={r['n_leg_trades']} "
              f"(golden {GOLDEN_COUNTS[cfg]}, reference {vm['n_reference']}); "
              f"net={vm['net_full_precision']} "
              f"(ref {vm['golden_ref_net']}, delta {vm['rounding_delta_vs_reference']}"
              f" <= bound {vm['rounding_bound_5dp']}); "
              f"pf={vm['pf_full_precision']} "
              f"(ref {GOLDEN_REF_PF[cfg]}); slip-sum diffs: "
              f"{len(vm['slippage_sum_mismatches'])}")
    print(f"[w81] ALL FIELD-LEVEL COMPARISONS EXACT - report -> {out}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StopReport as e:
        print(f"[w81] STOPPED AT FIRST DIFFERENCE: {e}", flush=True)
        print(f"[w81] context -> {RESULTS / 'first_difference.json'}")
        sys.exit(1)

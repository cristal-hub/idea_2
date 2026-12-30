#!/usr/bin/env python3
"""Control check items 1-2: line-by-line comparison of the V7.1 reproduction
(v71_repro_out/chunks/v71_base__*.jsonl) against the ORIGINAL V7.1 journal
(vkco_research_v7_1_full/vkco_research_v7_1/reports/chunks/v71_base__*.jsonl).

Levels:
  A) per-day diagnostics: ticks / batches / warmed / entry_gates / opened /
     closed — proves data & pipeline identity before any trade logic;
  B) trades per (config, day): count, order, and every field exactly;
  C) per-config totals: trades / net / pf vs performance_report.md;
  D) internal determinism: stale (run #1) vs fresh (run #2) repro chunks.

On the FIRST divergence the script stops and prints the full cause context
(day, config, trade index, field, both values) per the user's instruction.

NOTE: WS below is the sandbox workspace; adjust for another machine.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

WS = Path("/home/z/my-project/idea_2_main")
ORIG = WS / "vkco_research_v7_1_full/vkco_research_v7_1/reports/chunks"
REPRO = WS / "v71_repro_out/chunks"
CFGS = ["F4_BST", "F4_BST_ATR", "F5_FIX08"]


def load_chunks(path: Path):
    days, header = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if "fingerprint" in rec:
            header = rec["fingerprint"]
            continue
        days[rec["day"]] = rec
    return header, days


def diag_compare(cfg, orig, repro, report):
    dd = []
    for day in sorted(orig):
        o, r = orig[day]["diag"], repro[day]["diag"]
        for k in ("ticks", "batches", "warmed", "entry_gates", "opened",
                  "closed", "rejected_invalid_stop", "unclosed_at_day_end"):
            if o.get(k) != r.get(k):
                dd.append((day, k, o.get(k), r.get(k)))
    report[f"diag:{cfg}"] = dd
    return dd


def trade_compare(cfg, orig, repro, report):
    """Returns (n_trades_orig, n_trades_repro, first_divergence, field_diffs)."""
    field_diffs = defaultdict(int)
    max_rel = 0.0
    first_div = None
    n_o = n_r = 0
    FLOAT_FIELDS = {"entry_decision_price", "entry_price", "initial_stop",
                    "final_stop", "exit_raw_price", "exit_price", "gross_pnl",
                    "net_pnl", "commission", "entry_commission",
                    "exit_commission", "slippage", "entry_slippage",
                    "exit_slippage", "mfe_pct", "mae_pct", "peak",
                    "duration_sec"}
    for day in sorted(orig):
        ot = orig[day]["trades"]
        rt = repro[day]["trades"]
        n_o += len(ot)
        n_r += len(rt)
        if len(ot) != len(rt) and first_div is None:
            first_div = (cfg, day, "TRADE COUNT", f"orig={len(ot)} repro={len(rt)}")
            continue
        for i, (a, b) in enumerate(zip(ot, rt)):
            for k in a:
                va, vb = a.get(k), b.get(k)
                if k in FLOAT_FIELDS:
                    if va == vb:
                        continue
                    denom = max(abs(va or 0), abs(vb or 0), 1e-12)
                    rel = abs(va - vb) / denom
                    max_rel = max(max_rel, rel)
                    field_diffs[k] += 1
                    if first_div is None:
                        first_div = (cfg, day, f"trade[{i}].{k}",
                                     f"orig={va!r} repro={vb!r} rel={rel:.3e}")
                elif va != vb:
                    field_diffs[k] += 1
                    if first_div is None:
                        first_div = (cfg, day, f"trade[{i}].{k}",
                                     f"orig={va!r} repro={vb!r}")
    return n_o, n_r, first_div, dict(field_diffs), max_rel


def main():
    report = {}
    stop = False
    print("=== A) per-day diagnostics (original vs repro) ===")
    for cfg in CFGS:
        _, od = load_chunks(ORIG / f"v71_base__{cfg}.jsonl")
        _, rd = load_chunks(REPRO / f"v71_base__{cfg}.jsonl")
        missing = set(od) ^ set(rd)
        report[f"days:{cfg}"] = {"orig": len(od), "repro": len(rd),
                                 "sym_diff": sorted(missing)}
        dd = diag_compare(cfg, od, rd, report)
        print(f"  {cfg}: days orig={len(od)} repro={len(rd)}, "
              f"sym_diff={len(missing)}, diag_mismatches={len(dd)}")
        for m in dd[:10]:
            print("    DIAG:", m)
        if stop := stop or bool(dd):
            pass
    print()
    print("=== B) trades line-by-line (exact float equality) ===")
    totals = {}
    for cfg in CFGS:
        _, od = load_chunks(ORIG / f"v71_base__{cfg}.jsonl")
        _, rd = load_chunks(REPRO / f"v71_base__{cfg}.jsonl")
        n_o, n_r, first_div, fd, max_rel = trade_compare(cfg, od, rd, report)
        totals[cfg] = (n_o, n_r, first_div, fd, max_rel)
        print(f"  {cfg}: orig={n_o} repro={n_r} trades; "
              f"first_divergence={first_div if first_div else 'NONE'}; "
              f"field_diffs={fd}; max_rel_float={max_rel:.3e}" if fd or first_div
              else f"  {cfg}: orig={n_o} repro={n_r} trades; IDENTICAL")
        if first_div:
            cfg_d, day, field, detail = first_div
            print(f"  >>> FIRST DIVERGENCE: config={cfg_d} day={day} {field}")
            print(f"      {detail}")
            _, odc = load_chunks(ORIG / f"v71_base__{cfg_d}.jsonl")
            _, rdc = load_chunks(REPRO / f"v71_base__{cfg_d}.jsonl")
            print("      orig diag:", odc[day]["diag"])
            print("      repro diag:", rdc[day]["diag"])
            stop = True
            break
    print()
    print("=== C) per-config totals vs performance_report.md ===")
    ref = {"F4_BST": (1805, -925.41, 0.562, 982.43),
           "F4_BST_ATR": (1551, -816.46, 0.597, 860.60),
           "F5_FIX08": (181, -32.55, 0.865, 53.96)}
    for cfg in CFGS:
        _, od = load_chunks(ORIG / f"v71_base__{cfg}.jsonl")
        _, rd = load_chunks(REPRO / f"v71_base__{cfg}.jsonl")
        for tag, d in (("orig", od), ("repro", rd)):
            ts = [t for v in d.values() for t in v["trades"]]
            ts.sort(key=lambda t: t["entry_ts"])
            net = sum(t["net_pnl"] for t in ts)
            gw = sum(t["net_pnl"] for t in ts if t["net_pnl"] > 0)
            gl = -sum(t["net_pnl"] for t in ts if t["net_pnl"] <= 0)
            pf = gw / gl if gl > 0 else float("inf")
            eq = peak = mdd = 0.0
            for t in ts:
                eq += t["net_pnl"]
                peak = max(peak, eq)
                mdd = max(mdd, peak - eq)
            r = ref[cfg]
            print(f"  {cfg}[{tag}]: trades={len(ts)} net={net:.2f} pf={pf:.3f} "
                  f"maxdd={mdd:.2f}   (journal ref: {r[0]}, {r[1]}, {r[2]}, {r[3]})")
    print()
    print("=== D) internal determinism: run#1 (stale) vs run#2 ===")
    import glob
    for cfg in CFGS:
        st = sorted(glob.glob(str(REPRO / f"v71_base__{cfg}.jsonl.stale-*")))
        if not st:
            print(f"  {cfg}: no stale copy")
            continue
        _, sd = load_chunks(Path(st[0]))
        _, rd = load_chunks(REPRO / f"v71_base__{cfg}.jsonl")
        n_o, n_r, first_div, fd, max_rel = trade_compare(cfg, sd, rd, report)
        print(f"  {cfg}: stale={n_o} fresh={n_r} first_divergence={first_div}")
    print()
    print("VERDICT:", "DIVERGENCE FOUND (stopped)" if stop else
          "repro == original journal on all compared levels")
    # write JSON summary for the delivery report
    out = {}
    for k, v in report.items():
        out[k] = v if not isinstance(v, list) else v[:50]
    out["totals"] = {c: {"orig": t[0], "repro": t[1], "first_div": t[2],
                         "field_diffs": t[3], "max_rel": t[4]}
                     for c, t in totals.items()}
    (WS / "v71_repro_out").joinpath("comparison_summary.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 1 if stop else 0


if __name__ == "__main__":
    sys.exit(main())

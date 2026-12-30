#!/usr/bin/env python3
"""Верификация НОВОГО двухлетнего прогона (results/two_year/chunks) на
81-дневном эталонном окне и по всем дням — по правилам поставки 2
(без допусков; стоп на первом различии с дампом обеих записей).

Стили экспорта:
  * новый прогон (run_two_year_f1fix) — СЫРОЙ ДВИЖОК, trades_to_dicts:
    округление 4dp (цены, mfe/mae) / 5dp (деньги), 25 полей, ключи
    net/gross/entry_slip/exit_slip;
  * оригинальный журнал V7.1 и репро-чанки (v71_repro_out/chunks) и
    A/B-чанки плеча v622 (ab_v622_chunks) — v7-адаптер, ПОЛНАЯ точность,
    29 полей, ключи net_pnl/gross_pnl/entry_slippage/...;
  * эталон V6.2.2 modeB — CSV, округлён до 4-6 знаков (потолок точности).

Правила сверок (прецизионная политика поставки 2):
  A. окно: плечо v622 == плечо v71_effective (новый прогон) — полное
     float-равенство всех 25 полей, порядок включительно;
  B. все 501 день: плечо v71_effective (новый прогон) == репро-чанки
     V7.1 (полная точность) — сравнение НА ТОЧНОСТИ НОВОГО ЭКСПОРТА:
     значение полной точности квантуется (Decimal, ROUND_HALF_EVEN) к
     масштабу литерала нового прогона и обязано совпасть с ним точно;
  C. все 501 день: плечо v622 (новый прогон) == A/B-чанки плеча v622
     (поставка 1, полная точность) — то же правило;
  D. окно: плечо v622 (новый прогон) == эталон modeB — биекция по
     (день, entry_ts), сравнение на точности эталона; при пограничном
     двойном округлении (новый экспорт 5dp -> эталон 4dp) проверка
     повторно выполняется по ПОЛНОТОЧНОМУ значению плеча поставки 1
     (единственный разрешённый fallback, он фиксируется в отчёте);
  E. число сделок окна == 274/237/42;
  F. покрытие дней нового прогона == ровно 501 ожидаемый день
     (календарь свечей минус 8 DIAG-дней), поконфигурно и поипонно.

Выход: results/final_run/newrun_window_field_control.{json,csv};
при различии — results/final_run/first_difference.json + код 1.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parents[1]
REPO = RESTORE.parent

TWO_YEAR = RESTORE / "results" / "two_year" / "chunks"
AB = REPO / "v71_repro_out" / "ab_v622_chunks"
REPRO = REPO / "v71_repro_out" / "chunks"
JOURNAL = (REPO / "vkco_research_v7_1_full" / "vkco_research_v7_1"
           / "reports" / "chunks")
MODEB = REPO / "vkco_robust_research_v6_2_2" / "results" / "modeB"
OUT = RESTORE / "results" / "final_run"

CANDLES = REPO / "data" / "candles"
DIAG = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}
SIM_START, SIM_END = "2024-12-26", "2026-12-25"
WINDOW_START, WINDOW_END = "2026-08-24", "2026-12-25"

CFGS = {"F4_BST": ("F4_n60_x1", "BST"),
        "F4_BST_ATR": ("F4_n60_x1", "BST_ATR"),
        "F5_FIX08": ("F5_a_x1", "FIX08")}
GOLDEN_COUNTS = {"F4_BST": 274, "F4_BST_ATR": 237, "F5_FIX08": 42}
MODEB_FILE = {"F4_BST": "trades_F4_n60_x1_BST_X1.csv",
              "F4_BST_ATR": "trades_F4_n60_x1_BST_ATR_X1.csv",
              "F5_FIX08": "trades_F5_a_x1_FIX08_X1.csv"}

# engine-style field -> v7-style field, with export scale (None = raw)
FIELD_MAP = {
    "signal_ts": ("signal_ts", None),
    "entry_ts": ("entry_ts", None),
    "exit_ts": ("exit_ts", None),
    "entry_decision_price": ("entry_decision_price", 4),
    "entry_price": ("entry_price", 4),
    "initial_stop": ("initial_stop", 4),
    "final_stop": ("final_stop", 4),
    "exit_raw_price": ("exit_raw_price", 4),
    "exit_price": ("exit_price", 4),
    "exit_reason": ("exit_reason", None),
    "mfe_pct": ("mfe_pct", 4),
    "mae_pct": ("mae_pct", 4),
    "duration_sec": ("duration_sec", None),
    "gross": ("gross_pnl", 5),
    "net": ("net_pnl", 5),
    "commission": ("commission", 5),
    "entry_commission": ("entry_commission", 5),
    "exit_commission": ("exit_commission", 5),
    "entry_slip": ("entry_slippage", 5),
    "exit_slip": ("exit_slippage", 5),
}
STRING_FIELDS = {"signal_ts", "entry_ts", "exit_ts", "exit_reason"}
# modeB reference column names differ from the v7-journal names for the
# pnl/slip family (modeB: gross/net/entry_slip/exit_slip)
MODEB_FK = {"gross_pnl": "gross", "net_pnl": "net",
            "entry_slippage": "entry_slip", "exit_slippage": "exit_slip"}


class StopReport(Exception):
    pass


def fail(ctx: dict, msg: str):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "first_difference.json").write_text(
        json.dumps({"check": "newrun_window_and_legs", "message": msg, **ctx},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    raise StopReport(msg)


def dec_scale(lit: str) -> int:
    s = lit.strip()
    if "e" in s or "E" in s:
        return 0
    return len(s.split(".")[1]) if "." in s else 0


def quantize(v: float, scale: int) -> str:
    q = Decimal(v).quantize(Decimal(1).scaleb(-scale),
                            rounding=ROUND_HALF_EVEN)
    return format(q, "f")


# ------------------------------------------------------------- loaders
def load_newrun(mode: str, fam: str, pol: str, v: str) -> dict:
    d = TWO_YEAR / f"{mode}_{fam}_{pol}_{v}"
    if not d.is_dir():
        fail({"dir": str(d)}, f"directory of the new run missing: {d}")
    out = {}
    for p in sorted(d.glob("*.json")):
        out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return out


def load_ab(cfg_id: str) -> dict:
    out = {}
    for p in sorted((AB / cfg_id).glob("*.json")):
        out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
    return out


def load_jsonl(path: Path) -> dict:
    days = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if "day" in r:
                days[r["day"]] = r
    return days


def load_modeb(cfg: str) -> list:
    with open(MODEB / MODEB_FILE[cfg], encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def expected_days() -> list:
    days = []
    d = date.fromisoformat(SIM_START)
    end = date.fromisoformat(SIM_END)
    while d <= end:
        iso = d.isoformat()
        p = CANDLES / f"VKCO_1m_{iso}.csv"
        if p.exists():
            try:
                with p.open(encoding="utf-8-sig") as f:
                    has = f.readline().strip() != "" and \
                        f.readline().strip() != ""
            except Exception:
                has = False
            if has and iso not in DIAG:
                days.append(iso)
        d += timedelta(days=1)
    return days


def window_days() -> list:
    return [d for d in expected_days()
            if WINDOW_START <= d <= WINDOW_END]


# ------------------------------------------------------------ comparisons
def cmp_trade_lists_exact(a: list, b: list, ctx: str):
    """Both lists in the SAME (engine) export style: exact equality."""
    if len(a) != len(b):
        fail({**ctx, "n_a": len(a), "n_b": len(b)},
             f"{ctx}: trade count differs ({len(a)} vs {len(b)})")
    for i, (ta, tb) in enumerate(zip(a, b)):
        if set(ta) != set(tb):
            fail({**ctx, "index": i, "keys_a": sorted(set(ta)),
                  "keys_b": sorted(set(tb))},
                 f"{ctx}[{i}]: field sets differ")
        for k in sorted(ta):
            if ta[k] != tb[k]:
                fail({**ctx, "index": i, "field": k, "a": ta[k], "b": tb[k]},
                     f"{ctx}[{i}]: field {k!r} differs "
                     f"({ta[k]!r} vs {tb[k]!r})")


def cmp_newrun_vs_fullprec(new_trades: list, full_trades: list, ctx: str,
                           stats: dict):
    """New-run (rounded export) vs full-precision v7 export.

    Rule: the full-precision value quantized to the NEW export's scale
    must EQUAL the new export's stored literal, exactly; timestamps and
    exit_reason as exact strings; order included."""
    if len(new_trades) != len(full_trades):
        fail({**ctx, "n_new": len(new_trades), "n_full": len(full_trades)},
             f"{ctx}: trade count differs ({len(new_trades)} vs "
             f"{len(full_trades)})")
    for i, (tn, tf) in enumerate(zip(new_trades, full_trades)):
        if tn["entry_ts"] != tf["entry_ts"]:
            fail({**ctx, "index": i, "new": tn["entry_ts"],
                  "full": tf["entry_ts"]},
                 f"{ctx}[{i}]: entry_ts differs (order broken)")
        for nk, (fk, scale) in FIELD_MAP.items():
            if nk in STRING_FIELDS:
                if str(tn[nk]) != str(tf[fk]):
                    fail({**ctx, "index": i, "field": nk,
                          "new": tn[nk], "full": tf[fk]},
                         f"{ctx}[{i}]: {nk} differs "
                         f"({tn[nk]!r} vs {tf[fk]!r})")
                stats[f"{nk}:string"] = stats.get(f"{nk}:string", 0) + 1
                continue
            if scale is None:
                # raw field (duration_sec): exact equality required
                if float(tn[nk]) != float(tf[fk]):
                    fail({**ctx, "index": i, "field": nk,
                          "new": repr(tn[nk]), "full": repr(tf[fk])},
                         f"{ctx}[{i}]: {nk} differs (exact)")
                stats[nk] = stats.get(nk, 0) + 1
                continue
            got = quantize(float(tn[nk]), scale)
            want = quantize(float(tf[fk]), scale)
            if got != want:
                fail({**ctx, "index": i, "field": nk,
                      "new_literal": repr(tn[nk]),
                      "full_value": repr(tf[fk]),
                      "quantized_new": got, "quantized_full": want},
                     f"{ctx}[{i}]: {nk} differs at new-export precision")
            stats[nk] = stats.get(nk, 0) + 1
        # derived slippage of the v7 style == exact sum of the sides
        # (checked on the quantized values, both sides from the same run)
        s = max(dec_scale(repr(tn["entry_slip"])),
                dec_scale(repr(tn["exit_slip"])))
        want_sum = (Decimal(repr(float(tf["entry_slippage"]))) +
                    Decimal(repr(float(tf["exit_slippage"]))))
        got_sum = Decimal(repr(float(tn["entry_slip"]))) + \
            Decimal(repr(float(tn["exit_slip"])))
        if quantize(float(got_sum), s) != quantize(float(want_sum), s):
            fail({**ctx, "index": i, "field": "slippage(sum)",
                  "new": str(got_sum), "full": str(want_sum)},
                 f"{ctx}[{i}]: derived slippage sum differs")


def cmp_newrun_vs_modeb(new_days: dict, days: list, ref_rows: list,
                        cfg: str, full_days: dict | None):
    """Bijection by (day, entry_ts); strings exact; numerics at the
    reference's own decimal precision. A borderline double-rounding
    mismatch is re-checked against the delivery-1 FULL-precision leg
    (documented fallback)."""
    fam, pol = CFGS[cfg]
    by_day_ref = defaultdict(list)
    for i, r in enumerate(ref_rows):
        by_day_ref[r["entry_ts"][:10]].append((i, r))
    outside = [d for d in by_day_ref if d not in set(days)]
    if outside:
        fail({"cfg": cfg, "days": sorted(outside)[:5]},
             f"{cfg}: reference rows outside the window: "
             f"{sorted(outside)[:5]}")
    for i, r in enumerate(ref_rows):
        if not (r["family"] == fam and r["variant"] == "X1"
                and r["mode"] == "B_sequential" and r["stop_policy"] == pol):
            fail({"cfg": cfg, "row": i}, f"{cfg}[{i}]: identity mismatch")
    new_by_key = {}
    total_new = 0
    for day in days:
        for t in new_days[day]["trades"]:
            if t["entry_ts"][:10] != day:
                fail({"cfg": cfg, "day": day, "entry_ts": t["entry_ts"]},
                     f"{cfg}: trade entry day != chunk day")
            new_by_key.setdefault((day, t["entry_ts"]), []).append(t)
            total_new += 1
    ref_keys = Counter((r["entry_ts"][:10], r["entry_ts"])
                       for r in ref_rows)
    new_keys = Counter({k: len(v) for k, v in new_by_key.items()})
    if ref_keys != new_keys:
        fail({"cfg": cfg, "n_ref": sum(ref_keys.values()),
              "n_new": sum(new_keys.values()),
              "only_ref": [list(k) for k in
                           sorted(set(ref_keys) - set(new_keys))[:3]],
              "only_new": [list(k) for k in
                           sorted(set(new_keys) - set(ref_keys))[:3]]},
             f"{cfg}: (day, entry_ts) keys are not a bijection")
    ref_by_key = {}
    for r0 in ref_rows:
        ref_by_key.setdefault((r0["entry_ts"][:10], r0["entry_ts"]),
                              []).append(r0)
    stats = {}
    fallbacks = []
    for day in days:
        for t in new_days[day]["trades"]:
            ref = ref_by_key[(day, t["entry_ts"])][0]
            full = None
            if full_days is not None:
                cand = [x for x in full_days.get(day, {}).get("trades", [])
                        if x["entry_ts"] == t["entry_ts"]]
                full = cand[0] if len(cand) == 1 else None
            for nk, (fk, _scale) in FIELD_MAP.items():
                ref_fk = MODEB_FK.get(fk, fk)
                lit = ref[ref_fk]
                if lit == "":
                    fail({"cfg": cfg, "day": day, "field": ref_fk},
                         f"{cfg} {day}: reference {ref_fk} empty")
                if nk in STRING_FIELDS:
                    if str(t[nk]) != lit:
                        fail({"cfg": cfg, "day": day, "field": nk,
                              "new": t[nk], "ref": lit},
                             f"{cfg} {day}: {nk} differs "
                             f"({t[nk]!r} vs {lit!r})")
                    stats[nk] = stats.get(nk, 0) + 1
                    continue
                scale = dec_scale(lit)
                got = quantize(float(t[nk]), scale)
                if got != lit:
                    ok_full = False
                    if full is not None and fk in full:
                        ok_full = quantize(float(full[fk]), scale) == lit
                    if ok_full:
                        fallbacks.append({"cfg": cfg, "day": day,
                                          "field": nk,
                                          "new_literal": repr(t[nk]),
                                          "ref": lit,
                                          "resolved_by": "delivery-1 "
                                          "full-precision leg"})
                    else:
                        fail({"cfg": cfg, "day": day, "field": nk,
                              "new_literal": repr(t[nk]), "ref": lit,
                              "full_value": (repr(full[fk]) if full is not
                                             None and fk in full
                                             else None)},
                             f"{cfg} {day}: {nk} differs at reference "
                             f"precision ({got} vs {lit})")
                stats[nk] = stats.get(nk, 0) + 1
    return {"n_new": total_new, "n_reference": len(ref_rows),
            "fields_checked": dict(stats),
            "double_rounding_fallbacks": fallbacks}


def main() -> int:
    rep = {"window": [WINDOW_START, WINDOW_END], "configs": {}}
    days_all = expected_days()
    days_win = window_days()
    rep["expected_sim_days"] = len(days_all)
    rep["window_days"] = len(days_win)
    if len(days_win) != 81:
        fail({"n": len(days_win)}, f"window has {len(days_win)} days, "
                                   f"expected 81")
    print(f"[newrun] expected sim days: {len(days_all)}, window: "
          f"{len(days_win)}", flush=True)
    for cfg, (fam, pol) in CFGS.items():
        cfg_rep = {}
        new_v622 = load_newrun("v622", fam, pol, "X1")
        new_v71 = load_newrun("v71_effective", fam, pol, "X1")
        # F: day coverage == exactly the expected day set
        if set(new_v622) != set(days_all):
            fail({"cfg": cfg,
                  "missing": sorted(set(days_all) - set(new_v622))[:5],
                  "extra": sorted(set(new_v622) - set(days_all))[:5]},
                 f"{cfg}: v622 leg day coverage != expected 501 days")
        if set(new_v71) != set(days_all):
            fail({"cfg": cfg}, f"{cfg}: v71 leg day coverage != expected")
        # warmup lists stored in chunks: v622 must be 10 for every
        # EVALUATED day (>= 2025-01-15) and match the stored list
        bad_warm = [d for d, c in new_v622.items()
                    if d >= "2025-01-15" and len(c["warmup_days"]) != 10]
        if bad_warm:
            fail({"cfg": cfg, "days": bad_warm[:5]},
                 f"{cfg}: evaluated days with warmup != 10 in the new run")
        # A: window legs identical (exact, same style)
        ctx_a = {"cfg": cfg, "cmp": "A legs-identical-on-window"}
        a_stats = {}
        for day in days_win:
            cmp_trade_lists_exact(new_v622[day]["trades"],
                                  new_v71[day]["trades"],
                                  f"{ctx_a}/{day}")
            a_stats["trades_checked"] = a_stats.get(
                "trades_checked", 0) + len(new_v622[day]["trades"])
        cfg_rep["A_legs_identical_window"] = {
            "result": "EXACT (all fields, order)", **a_stats}
        # E: golden counts on the window (v622 leg)
        n_win = sum(len(new_v622[d]["trades"]) for d in days_win)
        cfg_rep["E_window_trades"] = {"n": n_win,
                                      "golden": GOLDEN_COUNTS[cfg]}
        if n_win != GOLDEN_COUNTS[cfg]:
            fail({"cfg": cfg, "n": n_win, "golden": GOLDEN_COUNTS[cfg]},
                 f"{cfg}: window trade count {n_win} != golden "
                 f"{GOLDEN_COUNTS[cfg]}")
        # B: new v71 leg vs full-precision repro chunks (all 501 days)
        repro = load_jsonl(REPRO / f"v71_base__{cfg}.jsonl")
        b_stats = {}
        for day in days_all:
            cmp_newrun_vs_fullprec(new_v71[day]["trades"],
                                   repro[day]["trades"],
                                   f"{cfg}/{day} B new-vs-repro", b_stats)
        cfg_rep["B_new_v71_vs_repro_all_days"] = {
            "days": len(days_all), "result": "EXACT at new-export precision",
            "fields_checked_total": sum(b_stats.values())}
        # C: new v622 leg vs delivery-1 A/B chunks (all 501 days)
        ab = load_ab(cfg)
        if set(ab) != set(days_all):
            fail({"cfg": cfg}, f"{cfg}: A/B chunk day coverage unexpected")
        c_stats = {}
        for day in days_all:
            cmp_newrun_vs_fullprec(new_v622[day]["trades"],
                                   ab[day]["trades"],
                                   f"{cfg}/{day} C new-vs-AB", c_stats)
        cfg_rep["C_new_v622_vs_AB_all_days"] = {
            "days": len(days_all), "result": "EXACT at new-export precision",
            "fields_checked_total": sum(c_stats.values())}
        # D: window vs modeB reference
        ref = load_modeb(cfg)
        d_rep = cmp_newrun_vs_modeb(new_v622, days_win, ref, cfg, ab)
        d_rep["golden_ref_net"] = {"F4_BST": "21.7732",
                                   "F4_BST_ATR": "22.3869",
                                   "F5_FIX08": "12.7826"}[cfg]
        net_full = sum(t["net"] for d in days_win
                       for t in new_v622[d]["trades"])
        d_rep["net_full_precision"] = repr(net_full)
        d_rep["rounding_delta_vs_reference"] = repr(
            net_full - float(d_rep["golden_ref_net"]))
        bound = 0.5 * 10 ** -5 * GOLDEN_COUNTS[cfg]
        d_rep["rounding_bound_5dp"] = repr(bound)
        if abs(net_full - float(d_rep["golden_ref_net"])) > bound:
            fail({"cfg": cfg, "net": repr(net_full)},
                 f"{cfg}: window net differs beyond the rounding bound")
        cfg_rep["D_window_vs_modeB"] = d_rep
        rep["configs"][cfg] = cfg_rep
        print(f"[newrun] {cfg}: window trades={n_win} "
              f"(golden {GOLDEN_COUNTS[cfg]}); legs identical; "
              f"B/C exact on {len(days_all)} days; D vs modeB exact "
              f"({len(d_rep['double_rounding_fallbacks'])} fallbacks)",
              flush=True)
    rep["status"] = "PASS"
    (OUT / "newrun_window_field_control.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(OUT / "newrun_window_field_control.csv", "w", newline="",
              encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["config", "window_trades", "golden", "n_reference",
                    "net_full_precision", "reference_net",
                    "double_rounding_fallbacks"])
        for cfg in CFGS:
            r = rep["configs"][cfg]
            w.writerow([cfg, r["E_window_trades"]["n"],
                        r["E_window_trades"]["golden"],
                        r["D_window_vs_modeB"]["n_reference"],
                        r["D_window_vs_modeB"]["net_full_precision"],
                        r["D_window_vs_modeB"]["golden_ref_net"],
                        len(r["D_window_vs_modeB"]
                            ["double_rounding_fallbacks"])])
    print(f"[newrun] ALL CHECKS EXACT -> {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StopReport as e:
        print(f"[newrun] STOPPED AT FIRST DIFFERENCE: {e}", flush=True)
        print("[newrun] context -> results/final_run/first_difference.json")
        sys.exit(1)

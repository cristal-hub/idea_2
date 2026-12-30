#!/usr/bin/env python3
"""Control 3 + A/B analysis (control 4-5).

Sources:
  V71 = verbatim V7.1 repro chunks (509 days, engine prior_trading_days,
        earliest=2026-08-01) — v71_repro_out/chunks/v71_base__*.jsonl
  AB622 = v622-leg chunks (501 days, warmup floor 2024-11-01) —
        v71_repro_out/ab_v622_chunks/<cfg>/<day>.json (full-precision
        trade_full records via the same v7 engine adapter)

Outputs:
  1) Control 3: V7.1 on 509 days vs V7.1 restricted to the common 501-day
     subset — the influence of the 8 excluded DIAG days, reported SEPARATELY
     from the warmup effect.
  2) A/B: v622 vs v71_effective on the same 501 days: trades / net / PF /
     maxDD / monthly, per config; plus the >=2025-01-15 sub-period where the
     v622 warmup is already full (isolates the missing pre-history effect);
     plus the zero-difference internal control on the 81-day window
     2026-08-24..2026-12-25 where both warmup modes coincide.

NOTE: WS below is the sandbox workspace; adjust for another machine.
"""
import json
from collections import defaultdict
from pathlib import Path

WS = Path("/home/z/my-project/idea_2_main")
OUT = WS / "v71_repro_out"
DIAG = {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}
CFGS = ["F4_BST", "F4_BST_ATR", "F5_FIX08"]


def load_v71_leg():
    out = {}
    for cfg in CFGS:
        p = OUT / "chunks" / f"v71_base__{cfg}.jsonl"
        days = {}
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if "day" in rec:
                days[rec["day"]] = rec["trades"]
        out[cfg] = days
    return out


def load_ab_leg():
    out = {}
    for cfg in CFGS:
        days = {}
        for p in sorted((OUT / "ab_v622_chunks" / cfg).glob("*.json")):
            rec = json.loads(p.read_text(encoding="utf-8"))
            days[rec["day"]] = rec["trades"]
        out[cfg] = days
    return out


def metrics(trades):
    ts = sorted(trades, key=lambda t: t["entry_ts"])
    n = len(ts)
    net = sum(t["net_pnl"] for t in ts)
    gw = sum(t["net_pnl"] for t in ts if t["net_pnl"] > 0)
    gl = -sum(t["net_pnl"] for t in ts if t["net_pnl"] <= 0)
    pf = gw / gl if gl > 0 else None
    wins = sum(1 for t in ts if t["net_pnl"] > 0)
    eq = peak = mdd = 0.0
    for t in ts:
        eq += t["net_pnl"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return {"trades": n, "net": round(net, 4), "pf": round(pf, 4) if pf else None,
            "winrate": round(wins / n, 4) if n else None, "max_dd": round(mdd, 4)}


def monthly(trades):
    agg = defaultdict(list)
    for t in trades:
        agg[t["entry_ts"][:7]].append(t["net_pnl"])
    res = {}
    for m, nets in sorted(agg.items()):
        gw = sum(x for x in nets if x > 0)
        gl = -sum(x for x in nets if x <= 0)
        res[m] = {"trades": len(nets), "net": round(sum(nets), 4),
                  "pf": round(gw / gl, 3) if gl > 0 else None}
    return res


def main():
    v71 = load_v71_leg()
    ab = load_ab_leg()

    all_days = sorted(v71["F4_BST"])
    days501 = [d for d in all_days if d not in DIAG]
    print(f"V7.1 leg days: {len(all_days)}; common subset: {len(days501)}; "
          f"excluded DIAG: {len(all_days) - len(days501)}")
    ab_days = sorted(ab["F4_BST"])
    print(f"v622 leg days: {len(ab_days)}; same set as 501 subset: "
          f"{ab_days == days501}")

    res = {"control3": {}, "ab501": {}, "ab_from20250115": {},
           "ab_81day_window": {}, "monthly": {}, "early_days": {}}

    print("\n=== Контроль 3: V7.1 на 509 днях vs на общем подмножестве 501 ===")
    print(f"{'config':<12} {'leg':<16} {'trades':>7} {'net':>10} {'pf':>7} {'maxDD':>8}")
    for cfg in CFGS:
        t509 = [t for d in all_days for t in v71[cfg][d]]
        t501 = [t for d in days501 for t in v71[cfg][d]]
        m509, m501 = metrics(t509), metrics(t501)
        res["control3"][cfg] = {"509": m509, "501": m501}
        print(f"{cfg:<12} {'V7.1 509':<16} {m509['trades']:>7} {m509['net']:>10} "
              f"{m509['pf']:>7} {m509['max_dd']:>8}")
        print(f"{cfg:<12} {'V7.1 501':<16} {m501['trades']:>7} {m501['net']:>10} "
              f"{m501['pf']:>7} {m501['max_dd']:>8}")

    print("\n=== Контроль 4-5: A/B прогрева на одних и тех же 501 днях ===")
    print(f"{'config':<12} {'leg':<16} {'trades':>7} {'net':>10} {'pf':>7} {'maxDD':>8}")
    for cfg in CFGS:
        t_eff = [t for d in days501 for t in v71[cfg][d]]
        t_622 = [t for d in days501 for t in ab[cfg][d]]
        m_eff, m_622 = metrics(t_eff), metrics(t_622)
        res["ab501"][cfg] = {"v71_effective": m_eff, "v622": m_622}
        print(f"{cfg:<12} {'v71_effective':<16} {m_eff['trades']:>7} {m_eff['net']:>10} "
              f"{m_eff['pf']:>7} {m_eff['max_dd']:>8}")
        print(f"{cfg:<12} {'v622':<16} {m_622['trades']:>7} {m_622['net']:>10} "
              f"{m_622['pf']:>7} {m_622['max_dd']:>8}")
        res["monthly"][cfg] = {"v71_effective": monthly(t_eff), "v622": monthly(t_622)}

    # sub-period: from 2025-01-15 the v622 warmup is already full 10 days
    cut = "2025-01-15"
    print(f"\n=== A/B на подмножестве дней >= {cut} (прогрев v622 уже полный) ===")
    print(f"{'config':<12} {'leg':<16} {'trades':>7} {'net':>10} {'pf':>7} {'maxDD':>8}")
    for cfg in CFGS:
        sub = [d for d in days501 if d >= cut]
        t_eff = [t for d in sub for t in v71[cfg][d]]
        t_622 = [t for d in sub for t in ab[cfg][d]]
        m_eff, m_622 = metrics(t_eff), metrics(t_622)
        res["ab_from20250115"][cfg] = {"days": len(sub),
                                       "v71_effective": m_eff, "v622": m_622}
        print(f"{cfg:<12} {'v71_effective':<16} {m_eff['trades']:>7} {m_eff['net']:>10} "
              f"{m_eff['pf']:>7} {m_eff['max_dd']:>8}")
        print(f"{cfg:<12} {'v622':<16} {m_622['trades']:>7} {m_622['net']:>10} "
              f"{m_622['pf']:>7} {m_622['max_dd']:>8}")

    # internal zero-difference control: on 2026-08-24..2026-12-25 both warmup
    # modes produce the same (full, 10-day) warmup -> identical trades expected
    w0, w1 = "2026-08-24", "2026-12-25"
    win = [d for d in days501 if w0 <= d <= w1]
    print(f"\n=== Внутренний контроль: окно {w0}..{w1} ({len(win)} дней) — "
          f"оба плеча должны совпасть ===")
    for cfg in CFGS:
        t_eff = [t for d in win for t in v71[cfg][d]]
        t_622 = [t for d in win for t in ab[cfg][d]]
        m_eff, m_622 = metrics(t_eff), metrics(t_622)
        ident = (len(t_eff) == len(t_622)
                 and all(a["entry_ts"] == b["entry_ts"]
                         and abs(a["net_pnl"] - b["net_pnl"]) < 1e-9
                         for a, b in zip(sorted(t_eff, key=lambda x: x["entry_ts"]),
                                         sorted(t_622, key=lambda x: x["entry_ts"]))))
        res["ab_81day_window"][cfg] = {"days": len(win),
                                       "v71_effective": m_eff, "v622": m_622,
                                       "identical": ident}
        print(f"  {cfg}: eff={m_eff['trades']}/{m_eff['net']} "
              f"v622={m_622['trades']}/{m_622['net']} identical={ident}")

    # early-days warmup lengths (pre-history gap documentation)
    early = {d: len(json.loads((OUT / "ab_v622_chunks" / "F5_FIX08" / f"{d}.json")
                               .read_text(encoding="utf-8"))["warmup_days"])
             for d in days501[:12]}
    res["early_days"] = early
    print("\n=== Первые 12 sim-дней плеча v622: длина прогрева "
          f"(предыстория 2024-12-12..25 отсутствует) ===")
    for d, n in early.items():
        print(f"  {d}: warmup={n}")

    (OUT / "ab_analysis.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1))
    print("\nsaved -> v71_repro_out/ab_analysis.json")


if __name__ == "__main__":
    main()

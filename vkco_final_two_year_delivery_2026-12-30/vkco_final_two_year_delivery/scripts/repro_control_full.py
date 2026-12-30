#!/usr/bin/env python3
"""ПОЛНЫЙ контроль воспроизводимости на ВСЕХ 509 торговых днях:
независимый локальный репро V7.1 (v71_repro_out/chunks/v71_base__*.jsonl,
вычисленный в этой же песочнице из npz-кэша тиков) против оригинального
журнала V7.1 (vkco_research_v7_1_full/.../chunks/v71_base__*.jsonl).

Зачем: сырые tick-CSV в песочнице отсутствуют (ТЗ запрещает обращение к
MOEX ISS / T-Bank), симуляция идёт по npz-кэшу. Этот контроль доказывает
корректность npz для КАЖДОГО из 509 дней: diag (ticks/batches/...) и
каждое поле каждой сделки сравниваются точно (exact float), при первом
различии — дамп обеих записей и код возврата 1.

Роль в цепочке целостности данных:
  1) этот скрипт: npz -> результаты == оригинальный журнал (509 дней);
  2) новый прогон (run_two_year_f1fix.py): плечо v71_effective на каждом
     дне обязано совпасть с этими же чанками (поле-в-поле);
  3) на 81-дневном окне плечи v622 и v71_effective совпадают между собой
     и с эталоном V6.2.2 (274/237/42) — см. verify_window81_newrun.py.

Все пути — от расположения файла (Windows-совместимо). Выход:
results/final_run/repro_control_full.json (+ first_difference.json при сбое).
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parents[1]
REPO = RESTORE.parent

JOURNAL = (REPO / "vkco_research_v7_1_full" / "vkco_research_v7_1"
           / "reports" / "chunks")
REPRO = REPO / "v71_repro_out" / "chunks"
OUT = RESTORE / "results" / "final_run"

CFGS = ["F4_BST", "F4_BST_ATR", "F5_FIX08"]


class StopReport(Exception):
    pass


def load_jsonl_days(path: Path) -> dict:
    days = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if "day" in r:
                days[r["day"]] = r
    return days


def fail(ctx: dict, msg: str):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "first_difference.json").write_text(
        json.dumps({"check": "repro_control_full", "message": msg, **ctx},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    raise StopReport(msg)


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


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    rep = {"generated_utc": datetime.now(timezone.utc).isoformat(),
           "purpose": "npz-cache integrity proof via full V7.1 journal "
                      "reproduction (all 509 days)",
           "configs": {}}
    t0 = time.time()
    for cfg in CFGS:
        jr = load_jsonl_days(JOURNAL / f"v71_base__{cfg}.jsonl")
        rp = load_jsonl_days(REPRO / f"v71_base__{cfg}.jsonl")
        if set(jr) != set(rp):
            fail({"cfg": cfg,
                  "only_journal": sorted(set(jr) - set(rp))[:10],
                  "only_repro": sorted(set(rp) - set(jr))[:10]},
                 f"{cfg}: day sets differ journal vs repro")
        n_trades = 0
        for day in sorted(jr):
            exact_diag(jr[day]["diag"], rp[day]["diag"],
                       f"{cfg}/{day} diag")
            exact_trade_lists(jr[day]["trades"], rp[day]["trades"],
                              f"{cfg}/{day} trades")
            n_trades += len(jr[day]["trades"])
        rep["configs"][cfg] = {"days_compared": len(jr),
                               "trades_compared": n_trades,
                               "result": "EXACT (diag + all trade fields)"}
        print(f"[repro] {cfg}: {len(jr)} days, {n_trades} trades - EXACT",
              flush=True)
    rep["elapsed_seconds"] = round(time.time() - t0, 1)
    rep["status"] = "PASS"
    out = OUT / "repro_control_full.json"
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"[repro] ALL 509 DAYS x 3 CONFIGS EXACT -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except StopReport as e:
        print(f"[repro] STOPPED AT FIRST DIFFERENCE: {e}", flush=True)
        sys.exit(1)

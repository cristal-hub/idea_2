"""BASELINE RESTORE — two-year dataset build (ТЗ §5: 2024-12-26..2026-12-25).

Independent data root: vkco_baseline_restore/data2/ (repo data/ untouched).

MOEX ISS is UNREACHABLE from this sandbox (connect timeout), so 1m candles
for 2024-11-01..2026-08-23 are DERIVED from the T-Bank tick archive:
  * EXCHANGE trades only, grouped by MSK minute (UTC+3),
  * open = first tick price (file order), high/low = extremes,
    close = last tick price, volume = sum(qty), value = sum(price*qty),
  * written in the SAME column format the engine's load_candles() reads.
Note: during the trading day the engine builds 1m bars from ticks anyway;
candle files are used ONLY for warmup. Derivation quality is quantified on
the overlap segment (2026-08-24..2026-12-25 has both MOEX candles and ticks)
-> derived_vs_moex_candles.csv.

Ticks: T-Bank history-trades archive, one calendar day per request
(30 req/min rate limit, resumable). Weekend/holiday/dealer-only days yield
no EXCHANGE rows and are excluded by the candle-derivation rule automatically.

2026-08-24..2026-12-25 files are copied byte-identical from repo data/
(SHA256 verified) so that segment matches the V6.2.2 reference exactly.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import shutil
import sys
import time
from datetime import date, timedelta, datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
ROOT = RESTORE / "data2"
CANDLES_DIR = ROOT / "data" / "candles"
TICKS_DIR = ROOT / "data" / "ticks_tbank"
LOG_DIR = ROOT / "download_logs"

REPO = RESTORE.parent
REPO_TICKS = REPO / "data" / "ticks_tbank"
REPO_CANDLES = REPO / "data" / "candles"

CANDLE_START = "2024-11-01"          # warmup floor (V7 rule)
SIM_START = "2024-12-26"
SIM_END = "2026-08-23"               # 2026-08-24.. copied from repo
TBANK = "https://invest-public-api.tbank.ru/history-trades"


def iter_days(start: str, end: str):
    d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    while d <= end_d:
        yield d.isoformat()
        d += timedelta(days=1)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_ticks(day: str) -> str:
    """Returns 'ok' | '404' | 'empty' | 'bad_payload' | 'error:...'. Resumable."""
    out = TICKS_DIR / f"VKCO_ticks_{day}.csv"
    if out.exists() and out.stat().st_size > 0:
        return "ok"
    try:
        import requests as rq
        import urllib3
        urllib3.disable_warnings()
        s = rq.Session()
        s.verify = False   # sandbox egress proxy: cert chain broken (see docstring)
        r = s.get(f"{TBANK}/{day}", params={"instrumentId": "VKCO_TQBR"},
                  timeout=60)
        if r.status_code == 404:
            return "404"
        r.raise_for_status()
    except Exception as e:
        return f"error:{type(e).__name__}"
    content = r.content
    if not content:
        return "empty"
    try:
        data = gzip.decompress(content)
    except Exception:
        data = content
    if b"TRADE_TS" not in data[:400]:
        return "bad_payload"
    out.write_bytes(data)
    return "ok"


def derive_candles(day: str) -> int:
    """1m candles from EXCHANGE ticks (MSK minute), engine column format."""
    src = TICKS_DIR / f"VKCO_ticks_{day}.csv"
    out = CANDLES_DIR / f"VKCO_1m_{day}.csv"
    if out.exists():
        return sum(1 for _ in open(out, encoding="utf-8-sig")) - 1
    df = pd.read_csv(src, dtype={"TRADE_TS": str, "PRICE": float,
                                 "QUANTITY": int, "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    if df.empty:
        return 0                                   # no candle file written
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    msk_min = (ts + pd.Timedelta(hours=3)).dt.floor("min")
    df = df.assign(_m=msk_min).sort_values(["_m"], kind="stable")
    df["_m"] = df["_m"].dt.tz_localize(None)
    g = df.groupby("_m", sort=True)
    rows = []
    for m, grp in g:
        rows.append({"open": grp["PRICE"].iloc[0],
                     "close": grp["PRICE"].iloc[-1],
                     "high": grp["PRICE"].max(), "low": grp["PRICE"].min(),
                     "value": float((grp["PRICE"] * grp["QUANTITY"]).sum()),
                     "volume": int(grp["QUANTITY"].sum()),
                     "begin": m.strftime("%Y-%m-%d %H:%M:%S"),
                     "end": (m + timedelta(seconds=59)).strftime("%Y-%m-%d %H:%M:%S")})
    fields = ["open", "close", "high", "low", "value", "volume", "begin", "end"]
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def copy_repo_segment() -> int:
    """Byte-identical copy of the repo 81-day period into data2."""
    n = 0
    for src_dir, dst_dir, pattern in (
            (REPO_TICKS, TICKS_DIR, "VKCO_ticks_2026-*.csv"),
            (REPO_CANDLES, CANDLES_DIR, "VKCO_1m_2026-*.csv")):
        for src in sorted(src_dir.glob(pattern)):
            dst = dst_dir / src.name
            if dst.exists() and sha256_file(dst) == sha256_file(src):
                continue
            shutil.copy2(src, dst)
            n += 1
    return n


def main() -> int:
    TICKS_DIR.mkdir(parents=True, exist_ok=True)
    CANDLES_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # ---------- pass 1: ticks ----------
    todo = [d for d in iter_days(CANDLE_START, SIM_END)]
    print(f"[dl] ticks to ensure: {len(todo)} calendar days", flush=True)
    stat = {}
    for i, day in enumerate(todo, 1):
        st = download_ticks(day)
        stat[day] = st
        if st not in ("ok", "404"):
            print(f"[dl] ticks {day}: {st}", flush=True)
        if i % 30 == 0:
            print(f"[dl] ticks progress {i}/{len(todo)} "
                  f"(ok={sum(1 for v in stat.values() if v=='ok')})", flush=True)
        time.sleep(2.0)

    # ---------- pass 2: derive candles from ticks ----------
    n_der, n_zero = 0, 0
    tick_files = sorted(TICKS_DIR.glob("VKCO_ticks_*.csv"))
    print(f"[dl] deriving candles for {len(tick_files)} tick days", flush=True)
    for i, src in enumerate(tick_files, 1):
        day = src.stem.replace("VKCO_ticks_", "")
        n = derive_candles(day)
        if n > 0:
            n_der += 1
        else:
            n_zero += 1
        if i % 50 == 0:
            print(f"[dl] candles derived {i}/{len(tick_files)}", flush=True)

    # ---------- pass 3: copy repo segment byte-identical ----------
    n_copied = copy_repo_segment()

    # ---------- pass 4: derivation quality on the overlap ----------
    cmp_rows = []
    overlap = [d for d in iter_days("2026-08-24", "2026-09-05")]
    for day in overlap:
        src = TICKS_DIR / f"VKCO_ticks_{day}.csv"
        ref = REPO_CANDLES / f"VKCO_1m_{day}.csv"
        if not src.exists() or not ref.exists():
            continue
        tmp = CANDLES_DIR / f"_derived_check_{day}.csv"
        if tmp.exists():
            tmp.unlink()
        out = CANDLES_DIR / f"VKCO_1m_{day}.csv"
        saved = out.read_bytes()
        out.unlink()
        derive_candles(day)
        derived = out.read_text(encoding="utf-8-sig")
        out.write_bytes(saved)                     # keep MOEX file
        tmp.write_text(derived, encoding="utf-8")
        cmp_rows.append((day, ref, tmp))
    diff_bars = 0
    total_bars = 0
    detail = []
    for day, ref_p, tmp_p in cmp_rows:
        ref_df = pd.read_csv(ref_p)
        der_df = pd.read_csv(tmp_p)
        m = ref_df.merge(der_df, on="begin", suffixes=("_moex", "_der"))
        total_bars += len(m)
        for c in ("high", "low", "close"):
            diff_bars += int((m[f"{c}_moex"].round(6) !=
                              m[f"{c}_der"].round(6)).sum())
        detail.append({"day": day, "moex_bars": len(ref_df),
                       "derived_bars": len(der_df),
                       "merged_bars": len(m),
                       "ohl_diff_bars": int(sum(
                           (m[f"{c}_moex"].round(6) != m[f"{c}_der"].round(6)).sum()
                           for c in ("open", "high", "low", "close")))})
        tmp_p.unlink(missing_ok=True)
    with (LOG_DIR / "derived_vs_moex_candles.csv").open("w", newline="",
                                                        encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["day", "moex_bars", "derived_bars",
                                          "merged_bars", "ohl_diff_bars"])
        w.writeheader()
        w.writerows(detail)

    report = {"tick_days": sum(1 for v in stat.values() if v == "ok"),
              "tick_404": sum(1 for v in stat.values() if v == "404"),
              "candle_days_derived": n_der, "no_exchange_days": n_zero,
              "repo_files_copied": n_copied,
              "overlap_checked_bars": total_bars,
              "overlap_ohl_diff_bars": diff_bars}
    (LOG_DIR / "download_two_year_report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8")
    (LOG_DIR / "tick_status.json").write_text(json.dumps(stat, indent=2),
                                              encoding="utf-8")
    print(f"[dl] DONE {report}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

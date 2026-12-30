#!/usr/bin/env python3
"""Prepare the missing WARM-UP pre-history candles: 2024-12-12..2024-12-25
(10 trading days: 12, 13, 16, 17, 18, 19, 20, 23, 24, 25 December 2024).

Instruction (2026-12-30): ONLY original MOEX ISS candles for this run.
The T-Bank ticks fallback (variant A) is kept behind the explicit
--source tbank flag but must NOT be used until separately approved.
The existing two-year dataset is NOT re-downloaded; only these 10 days.

BYTE FORMAT - verified against the two-year dataset candle files in this
repository (509 files, data/candles/VKCO_1m_*.csv):
  header  : open,close,high,low,value,volume,begin,end  (lowercase, ISS order)
  encoding: utf-8 WITHOUT BOM  (dominant style, 506/509 files; the three
            top-up files 2026-12-21..23 have a BOM and are a documented
            exception; data_io.load_candles reads both via utf-8-sig)
  EOL     : CRLF everywhere (csv excel dialect, newline="")
  values  : written AS PARSED from the ISS JSON (no float()/int() coercion)
            - identical to the canonical download_vkco_data.py semantics,
              which explains literals such as value=1600201.5999999999.

REPO ROOT: derived from this file's location (scripts/ -> restore dir ->
repo checkout that contains data/). Validated: data/candles must already
contain VKCO_1m_*.csv files and data/ticks_tbank must exist. Any cwd and
any drive letter work; no hardcoded absolute paths.

Usage (any OS incl. Windows):
    python download_warmup_2024_12.py --selftest      # dry checks, no writes
    python download_warmup_2024_12.py --source moex   # THE run (10 days)

Writes: data/candles/VKCO_1m_<day>.csv (an existing file is NEVER
overwritten) + reports/warmup_prehistory_manifest.json (sha256 of every
written file + format signature). A day is rejected (not written) if the
ISS minute count is outside the plausible band for a full trading session,
so a truncated download can never silently enter the warm-up window.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
REPO = RESTORE.parent
CANDLES = REPO / "data" / "candles"
REPORTS = RESTORE / "reports"

MOEX_ISS = ("https://iss.moex.com/iss/engines/stock/markets/shares"
            "/boards/TQBR/securities/VKCO/candles.json")
TBANK = "https://invest-public-api.tbank.ru/history-trades"

DAYS = ["2024-12-12", "2024-12-13", "2024-12-16", "2024-12-17",
        "2024-12-18", "2024-12-19", "2024-12-20", "2024-12-23",
        "2024-12-24", "2024-12-25"]

# ISS column order == repo header order, lowercased
ISS_COLUMNS = ["OPEN", "CLOSE", "HIGH", "LOW", "VALUE", "VOLUME", "BEGIN", "END"]
HEADER = ",".join(c.lower() for c in ISS_COLUMNS)

MIN_MINUTES, WARN_MINUTES, MAX_MINUTES = 500, 900, 1440

BEGIN_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ root
def validate_repo_root() -> dict:
    """Check the repo-root detection and the dataset layout. Returns info
    for the manifest; raises with a clear message on any mismatch."""
    info = {"repo_root": str(REPO), "candles_dir": str(CANDLES)}
    if not (REPO / "data" / "ticks_tbank").is_dir():
        raise FileNotFoundError(
            f"repo root detection failed: {REPO} has no data/ticks_tbank "
            f"(script location: {HERE})")
    if not CANDLES.is_dir():
        raise FileNotFoundError(f"candles dir not found: {CANDLES}")
    existing = sorted(CANDLES.glob("VKCO_1m_*.csv"))
    if len(existing) < 100:
        raise FileNotFoundError(
            f"expected the two-year candle dataset under {CANDLES}, "
            f"found {len(existing)} VKCO_1m_*.csv files")
    info["existing_candle_files"] = len(existing)
    return info


# ---------------------------------------------------------- candle writer
def candle_signature(b: bytes) -> dict:
    """Structural signature of a candle CSV file (byte format only)."""
    lines = b.split(b"\r\n")
    return {
        "has_bom": b[:3] == b"\xef\xbb\xbf",
        "eol": "CRLF" if b.count(b"\r\n") == b.count(b"\n") and b.count(b"\n") > 0
               else ("LF" if b.count(b"\n") > 0 else "none"),
        "header": lines[0].decode("utf-8-sig" if b[:3] == b"\xef\xbb\xbf"
                                  else "utf-8"),
        "n_header_cols": len(lines[0].rstrip(b"\r").split(b",")),
        "ends_with_newline": b.endswith(b"\n"),
    }


def write_candle_csv(out_dir: Path, day: str, rows: list) -> Path:
    """Write one candle file in the DATASET byte format:
    utf-8 (no BOM), CRLF, values as parsed (no coercion)."""
    out = out_dir / f"VKCO_1m_{day}.csv"
    if out.exists():
        print(f"  [skip] {out.name} exists (never overwritten)")
        return out
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)                    # excel dialect -> CRLF
        w.writerow(HEADER.split(","))
        for r in rows:
            w.writerow([r[c] for c in ("open", "close", "high", "low",
                                       "value", "volume", "begin", "end")])
    os.replace(tmp, out)
    return out


def check_day_rows(day: str, rows: list) -> None:
    """Plausibility gate: reject a truncated or malformed day BEFORE it can
    enter the warm-up window."""
    if not (MIN_MINUTES <= len(rows) <= MAX_MINUTES):
        raise ValueError(f"{day}: {len(rows)} minutes outside "
                         f"[{MIN_MINUTES}, {MAX_MINUTES}] - refusing to write")
    for r in rows:
        for c in ("open", "close", "high", "low", "value"):
            float(r[c])
        int(r["volume"])
        if not BEGIN_RE.match(str(r["begin"])):
            raise ValueError(f"{day}: bad begin format {r['begin']!r}")
    if rows[-1]["begin"] <= rows[0]["begin"]:
        raise ValueError(f"{day}: minutes not monotonic")


# ------------------------------------------------------------------ MOEX
def _get(session, url, params, attempts=3):
    last = None
    for i in range(attempts):
        try:
            r = session.get(url, params=params, timeout=60)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise last


def fetch_moex_day(day: str) -> list:
    """Original MOEX 1m candles via ISS; values kept AS PARSED from JSON
    (same as the canonical downloader that produced the dataset)."""
    import requests as rq
    rows, start = [], 0
    s = rq.Session()
    s.headers.update({"User-Agent": "VKCO-Warmup-Prehistory/2.0"})
    while True:
        payload = _get(s, MOEX_ISS, {
            "from": day, "till": day, "interval": 1,
            "iss.meta": "off", "iss.only": "candles",
            "candles.columns": ",".join(ISS_COLUMNS),
            "start": start, "limit": 500})
        blk = payload.get("candles") or {}
        cols, data = blk.get("columns", []), blk.get("data", [])
        if not data:
            break
        idx = {c: i for i, c in enumerate(cols)}
        for row in data:
            rows.append({c.lower(): row[idx[c]] for c in ISS_COLUMNS})
        start += len(data)
        if len(data) < 500:
            break
        time.sleep(0.15)
    return rows


def fetch_tbank_day(day: str) -> list:
    """NOT FOR THIS RUN (instruction 2026-12-30). T-Bank EXCHANGE ticks ->
    canonical derive_candles; kept for a separately approved use only."""
    import pandas as pd
    import requests as rq
    import urllib3
    urllib3.disable_warnings()
    r = rq.Session()
    r.verify = False
    resp = r.get(f"{TBANK}/{day}", params={"instrumentId": "VKCO_TQBR"},
                 timeout=120)
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    import gzip
    content = resp.content
    try:
        content = gzip.decompress(content)
    except Exception:
        pass
    if b"TRADE_TS" not in content[:400]:
        raise RuntimeError(f"{day}: unexpected payload head")
    (CANDLES.parent / "ticks_warmup_tmp").mkdir(exist_ok=True)
    tmp_tick = CANDLES.parent / "ticks_warmup_tmp" / f"VKCO_ticks_{day}.csv"
    tmp_tick.write_bytes(content)
    df = pd.read_csv(tmp_tick, dtype={"TRADE_TS": str, "PRICE": float,
                                      "QUANTITY": int, "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY", "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    if df.empty:
        return []
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    msk_min = (ts + pd.Timedelta(hours=3)).dt.floor("min")
    df = df.assign(_m=msk_min).sort_values(["_m"], kind="stable")
    df["_m"] = df["_m"].dt.tz_localize(None)
    out = []
    for m, grp in df.groupby("_m", sort=True):
        out.append({"open": grp["PRICE"].iloc[0], "close": grp["PRICE"].iloc[-1],
                    "high": grp["PRICE"].max(), "low": grp["PRICE"].min(),
                    "value": float((grp["PRICE"] * grp["QUANTITY"]).sum()),
                    "volume": int(grp["QUANTITY"].sum()),
                    "begin": m.strftime("%Y-%m-%d %H:%M:%S"),
                    "end": (m + timedelta(seconds=59)).strftime(
                        "%Y-%m-%d %H:%M:%S")})
    return out


# ---------------------------------------------------------------- selftest
def selftest() -> int:
    print("[selftest] repo root detection")
    info = validate_repo_root()
    print(f"  REPO     = {info['repo_root']}")
    print(f"  CANDLES  = {info['candles_dir']} "
          f"({info['existing_candle_files']} existing VKCO_1m_*.csv)")
    print("[selftest] dataset byte-format census (first 2KB of each file)")
    files = sorted(CANDLES.glob("VKCO_1m_*.csv"))
    n_bom, n_crlf = 0, 0
    for p in files:
        head = p.open("rb").read(2048)
        if head[:3] == b"\xef\xbb\xbf":
            n_bom += 1
        if b"\r\n" in head:
            n_crlf += 1
    print(f"  files={len(files)} with_BOM={n_bom} with_CRLF={n_crlf}")
    if n_bom:
        print(f"  note: {n_bom} top-up file(s) carry a BOM (documented "
              f"exception); new files follow the dominant no-BOM style")
    ref = CANDLES / "VKCO_1m_2024-12-26.csv"
    if not ref.exists():
        print(f"  [FAIL] reference file missing: {ref}")
        return 1
    ref_bytes = ref.open("rb").read()
    sig_ref = candle_signature(ref_bytes)
    print(f"  reference {ref.name}: {sig_ref}")
    print("[selftest] writer round-trip vs reference format")
    sample_rows = [
        {"open": 298, "close": 298, "high": 298, "low": 298,
         "value": 1600201.5999999999, "volume": 12352,
         "begin": "2024-12-12 10:00:00", "end": "2024-12-12 10:00:59"},
        {"open": 298.5, "close": 298.45, "high": 298.9, "low": 298.1,
         "value": 983745.15, "volume": 6588,
         "begin": "2024-12-12 10:01:00", "end": "2024-12-12 10:01:59"},
    ]
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        out = write_candle_csv(tmp_dir, "2024-12-12", sample_rows)
        got = out.open("rb").read()
        sig = candle_signature(got)
        print(f"  written sample: {sig}")
        ok = (sig["has_bom"] == sig_ref["has_bom"] == False  # noqa: E712
              and sig["eol"] == sig_ref["eol"] == "CRLF"
              and sig["header"] == sig_ref["header"]
              and sig["n_header_cols"] == 8
              and sig["ends_with_newline"])
        val_ok = b"1600201.5999999999" in got
        int_ok = b"298,298,298" in got
        print(f"  header match: {sig['header'] == sig_ref['header']}; "
              f"float passthrough: {val_ok}; int passthrough: {int_ok}")
        if not (ok and val_ok and int_ok):
            print("  [FAIL] writer does not reproduce the dataset format")
            return 1
    print("[selftest] PASS - root, format census and writer all consistent")
    return 0


# ------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(
        description="Warm-up prehistory 2024-12-12..2024-12-25 (MOEX ISS only)")
    ap.add_argument("--source", choices=["moex", "tbank"], default="moex")
    ap.add_argument("--selftest", action="store_true",
                    help="validate root detection and byte format, write nothing")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.source != "moex":
        print("NOTE: the T-Bank variant is NOT approved for this run "
              "(instruction 2026-12-30); use --source moex.")
        return 2
    info = validate_repo_root()
    CANDLES.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    manifest = {"prepared_utc": datetime.now(timezone.utc).isoformat(),
                "source": args.source,
                "note": "MOEX ISS original candles; dataset byte format "
                        "(utf-8 no BOM, CRLF, values as parsed from ISS JSON); "
                        "existing files never overwritten",
                "repo_root": info["repo_root"],
                "existing_candle_files": info["existing_candle_files"],
                "days": {}}
    ok = True
    for day in DAYS:
        try:
            rows = fetch_moex_day(day)
            check_day_rows(day, rows)
        except Exception as e:  # noqa: BLE001
            print(f"  [FAIL] {day}: {type(e).__name__}: {e}")
            ok = False
            continue
        p = write_candle_csv(CANDLES, day, rows)
        if p.exists() and sha256_file(p) and p.name not in manifest["days"]:
            manifest["days"][day] = {
                "file": p.name, "minutes": len(rows),
                "sha256": sha256_file(p),
                "first": rows[0]["begin"], "last": rows[-1]["begin"],
                "written_now": True}
        print(f"  [ok] {day}: {len(rows)} minutes "
              f"({rows[0]['begin']} .. {rows[-1]['begin']})")
    (REPORTS / "warmup_prehistory_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("manifest ->", REPORTS / "warmup_prehistory_manifest.json")
    if not ok:
        print("NOT all days prepared - see messages above; "
              "stale cache days must NOT be recomputed until all 10 days exist")
        return 1
    print("Done: 10 pre-history candle files are ready; "
          "NOW run the cache invalidation before any resume "
          "(vkco_baseline_restore/scripts/control2/invalidate_warmup_caches.py)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

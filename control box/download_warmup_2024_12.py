#!/usr/bin/env python3
"""Prepare the missing WARM-UP pre-history candles: 2024-12-12..2024-12-25
(10 trading days: 12, 13, 16, 17, 18, 19, 20, 23, 24, 25 December 2024).

Permission: user-approved (первая контрольная поставка request). The existing
two-year dataset is NOT re-downloaded; only these 10 days are fetched.

Priority (user's instruction): ORIGINAL MOEX 1m candles (variant Б, MOEX ISS).
Fallback (variant А): T-Bank EXCHANGE ticks -> canonical derive_candles.

Usage (on the user's machine — the sandbox has no direct access to either
source; both endpoints were re-tested from the sandbox on 2026-12-30):
    python3 download_warmup_2024_12.py --source moex    # variant Б (priority)
    python3 download_warmup_2024_12.py --source tbank   # variant А (fallback)

Writes: data/candles/VKCO_1m_2024-12-<DD>.csv (repo byte format, utf-8-sig,
columns open,close,high,low,value,volume,begin,end — identical to the
original MOEX candle files) + reports/warmup_prehistory_manifest.json with
sha256 of every written file. Existing files are never overwritten.

DAYS (trading): 2024-12-12, 13, 16, 17, 18, 19, 20, 23, 24, 25.
NOTE: 2024-12-30 exists in MOEX (trading day), but is NOT needed: the engine
warm-up window starts at the first sim day 2024-12-26 and needs exactly 10
prior trading days, which end at 2024-12-25.
"""
import argparse
import csv
import gzip
import hashlib
import json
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

FIELDS = ["open", "close", "high", "low", "value", "volume", "begin", "end"]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_candle_csv(day: str, rows: list) -> Path:
    out = CANDLES / f"VKCO_1m_{day}.csv"
    if out.exists():
        print(f"  [skip] {out.name} exists (never overwritten)")
        return out
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.rename(out)
    return out


def fetch_moex_day(day: str) -> list:
    """Original MOEX 1m candles via ISS (MSK timestamps)."""
    import requests as rq
    rows, start = [], 0
    s = rq.Session()
    while True:
        r = s.get(MOEX_ISS, params={
            "from": day, "till": day, "interval": 1,
            "iss.meta": "off", "iss.only": "candles",
            "candles.columns": "OPEN,CLOSE,HIGH,LOW,VALUE,VOLUME,BEGIN,END",
            "start": start}, timeout=60)
        r.raise_for_status()
        blk = r.json().get("candles", {})
        cols, data = blk.get("columns", []), blk.get("data", [])
        if not data:
            break
        for row in data:
            d = dict(zip(cols, row))
            rows.append({"open": d["OPEN"], "close": d["CLOSE"],
                         "high": d["HIGH"], "low": d["LOW"],
                         "value": float(d["VALUE"] or 0),
                         "volume": int(d["VOLUME"] or 0),
                         "begin": d["BEGIN"], "end": d["END"]})
        start += len(data)
        if len(data) < 500:            # ISS page size for interval=1
            break
        time.sleep(0.2)
    return rows


def fetch_tbank_day(day: str) -> list:
    """T-Bank EXCHANGE ticks -> canonical derive_candles (MSK minute)."""
    import pandas as pd
    import requests as rq
    import urllib3
    urllib3.disable_warnings()
    r = rq.Session()
    r.verify = False          # sandbox egress proxy breaks the chain (see docstring)
    resp = r.get(f"{TBANK}/{day}", params={"instrumentId": "VKCO_TQBR"},
                 timeout=120)  # same URL shape the two-year download used
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["moex", "tbank"], default="moex")
    args = ap.parse_args()
    CANDLES.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    manifest = {"prepared_utc": datetime.now(timezone.utc).isoformat(),
                "source": args.source, "days": {}}
    ok = True
    for day in DAYS:
        try:
            rows = (fetch_moex_day(day) if args.source == "moex"
                    else fetch_tbank_day(day))
        except Exception as e:  # noqa: BLE001
            print(f"  [FAIL] {day}: {type(e).__name__}: {e}")
            ok = False
            continue
        if not rows:
            print(f"  [EMPTY] {day}: no candles from source (check calendar)")
            ok = False
            continue
        p = write_candle_csv(day, rows)
        manifest["days"][day] = {"file": p.name, "minutes": len(rows),
                                 "sha256": sha256_file(p),
                                 "first": rows[0]["begin"], "last": rows[-1]["begin"]}
        print(f"  [ok] {day}: {len(rows)} minutes "
              f"({rows[0]['begin']} .. {rows[-1]['begin']})")
    (REPORTS / "warmup_prehistory_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1))
    print("manifest ->", REPORTS / "warmup_prehistory_manifest.json")
    if not ok:
        print("NOT all days prepared — see messages above")
        return 1
    print("Done: 10 pre-history candle files are ready for the v622 warm-up leg.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

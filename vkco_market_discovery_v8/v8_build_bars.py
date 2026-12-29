"""V8 stage 1: build per-day 1-second bars from tick CSVs (EXCHANGE only).

Columns per second: open, high, low, close (last trade in file order),
vol (sum qty), n_trades, buy_vol, sell_vol, buy_n, sell_n, max_trade.
DIRECTION (BUY/SELL) is taken as reported by the source export (aggressor
side, documented caveat).  Nothing is deduplicated or reordered beyond the
documented stable sort by timestamp (file order kept within equal ts).
Checkpoint per day; resume-safe.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
V8 = REPO / "vkco_market_discovery_v8"
CACHE = V8 / "cache"
CACHE.mkdir(parents=True, exist_ok=True)

FIELDS = ["open", "high", "low", "close", "vol", "n_trades",
          "buy_vol", "sell_vol", "buy_n", "sell_n", "max_trade"]


def build_day(csv_path: Path, out_path: Path) -> str:
    df = pd.read_csv(csv_path, usecols=["TRADE_TS", "PRICE", "QUANTITY",
                                        "TRADE_SOURCE", "DIRECTION"],
                     dtype={"TRADE_TS": str, "PRICE": np.float64,
                            "QUANTITY": np.int64,
                            "TRADE_SOURCE": str, "DIRECTION": str})
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    if df.empty:
        out_path.write_text("{}")
        return "empty"
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    order = np.argsort(ts.values.astype("int64"), kind="stable")
    df = df.iloc[order]
    ts = ts.iloc[order]
    sec = (ts.astype("int64") // 1_000_000_000).to_numpy()
    price = df["PRICE"].to_numpy()
    qty = df["QUANTITY"].to_numpy().astype(np.float64)
    is_buy = (df["DIRECTION"].to_numpy() == "BUY")
    first_sec, sec_index = np.unique(sec, return_inverse=True)
    n = len(first_sec)
    out = {k: np.zeros(n) for k in FIELDS if k not in ("open", "high", "low", "close")}
    out["open"] = price[np.searchsorted(sec, first_sec, side="left")]
    out["close"] = price[np.searchsorted(sec, first_sec, side="right") - 1]
    # highs/lows via np.maximum.reduceat / minimum.reduceat on segment starts
    starts = np.searchsorted(sec, first_sec, side="left")
    ends = np.searchsorted(sec, first_sec, side="right")
    out["high"] = np.maximum.reduceat(price, starts)
    out["low"] = np.minimum.reduceat(price, starts)
    out["vol"] = np.bincount(sec_index, weights=qty, minlength=n)
    out["n_trades"] = np.bincount(sec_index, minlength=n).astype(np.float64)
    out["buy_vol"] = np.bincount(sec_index, weights=qty * is_buy, minlength=n)
    out["sell_vol"] = np.bincount(sec_index, weights=qty * (~is_buy), minlength=n)
    out["buy_n"] = np.bincount(sec_index, weights=is_buy.astype(float), minlength=n)
    out["sell_n"] = np.bincount(sec_index, weights=(~is_buy).astype(float), minlength=n)
    out["max_trade"] = np.maximum.reduceat(qty, starts)
    np.savez_compressed(out_path, ts_sec=first_sec.astype(np.int64),
                        **{k: v.astype(np.float64) for k, v in out.items()})
    return f"ok:{n}"


def main():
    files = sorted((REPO / "data" / "ticks_tbank").glob("VKCO_ticks_*.csv"))
    files = [f for f in files if not f.name.endswith(".partial.csv")]
    t0 = time.time()
    done = 0
    status = {}
    for i, f in enumerate(files):
        day = f.name.replace("VKCO_ticks_", "").replace(".csv", "")
        out = CACHE / f"bars_{day}.npz"
        if out.exists():
            done += 1
            continue
        try:
            st = build_day(f, out)
            status[day] = st
        except Exception as e:
            status[day] = f"ERROR {type(e).__name__}: {e}"
        done += 1
        if done % 50 == 0:
            print(f"[bars] {done}/{len(files)} ({time.time()-t0:.0f}s)",
                  flush=True)
    print(f"[bars] done {done} files in {time.time()-t0:.0f}s")
    (V8 / "cache" / "build_status.json").write_text(
        json.dumps(status, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

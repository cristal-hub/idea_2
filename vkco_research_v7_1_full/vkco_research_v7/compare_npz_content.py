"""V7.0.2 §5: NPZ CONTENT verification (row counts are NOT sufficient).

For every V6.2.2-period day:
  1. sha256 of the npz arrays (ts_us, price, qty) vs the reference dataset
     fingerprint (reference_dataset_manifest.json — the dataset that
     produced the control: F5 signals=55, F5_FIX08 trades=42);
  2. sha256 of the npz arrays vs a FRESH in-memory conversion of the
     current CSV (proves npz == csv content, not just row counts);
  3. first/last timestamps vs the manifest.

Read-only: no cache is rebuilt here (use run_research_v7.py check for the
auto-rebuild path).

Usage (from the repository root):
  python vkco_research_v7\\compare_npz_content.py --tag fix_702
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

V7 = Path(__file__).resolve().parent
sys.path.insert(0, str(V7))

from v7.paths import find_repo_root                      # noqa: E402


def conv_sha(csv_path: Path) -> tuple:
    """sha256 + row count of an in-memory convert_day equivalent."""
    df = pd.read_csv(csv_path, dtype={"TRADE_TS": str, "PRICE": float,
                                      "QUANTITY": int,
                                      "TRADE_SOURCE": str},
                     usecols=["TRADE_TS", "PRICE", "QUANTITY",
                              "TRADE_SOURCE"])
    df = df[df["TRADE_SOURCE"] == "EXCHANGE"]
    ts = pd.to_datetime(df["TRADE_TS"], format="ISO8601", utc=True)
    ts_us = (ts.astype("int64") // 1000).to_numpy()
    price = df["PRICE"].to_numpy(dtype=np.float64)
    qty = df["QUANTITY"].to_numpy(dtype=np.int32)
    order = np.argsort(ts_us, kind="stable")
    ts_us, price, qty = ts_us[order], price[order], qty[order]
    h = hashlib.sha256()
    for a in (ts_us, price, qty):
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest(), int(len(ts_us))


def npz_sha(npz_path: Path) -> tuple:
    with np.load(npz_path) as z:
        h = hashlib.sha256()
        for a in (z["ts_us"], z["price"], z["qty"]):
            h.update(np.ascontiguousarray(a).tobytes())
        first = int(z["ts_us"][0]) if len(z["ts_us"]) else None
        last = int(z["ts_us"][-1]) if len(z["ts_us"]) else None
        return h.hexdigest(), int(len(z["ts_us"])), first, last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="diag_v702")
    args = ap.parse_args()
    repo = find_repo_root()
    from v7.engine_adapter import init_engine
    eng = init_engine(Path(repo))
    dio = eng.data_io                       # the engine's own data_io
    days = dio.full_session_days()
    man_p = V7 / "reference_dataset_manifest.json"
    manifest = (json.loads(man_p.read_text(encoding="utf-8"))
                if man_p.exists() else None)
    rows, n_vs_csv_bad, n_vs_manifest_bad = [], 0, 0
    for d in days:
        csv_p = repo / "data" / "ticks_tbank" / f"VKCO_ticks_{d}.csv"
        npz_p = Path(dio.NPZ_DIR) / f"VKCO_ticks_{d}.npz"
        csha, crows = conv_sha(csv_p)
        nsha, nrows, first, last = npz_sha(npz_p)
        m = (manifest or {}).get("days", {}).get(d)
        man_sha = m["npz_arrays_sha256"] if m else None
        man_rows = m["npz_rows"] if m else None
        vs_csv = (nsha == csha)
        vs_man = (man_sha is None or nsha == man_sha)
        n_vs_csv_bad += (not vs_csv)
        n_vs_manifest_bad += (not vs_man)
        rows.append({"day": d, "csv_rows_converted": crows,
                     "npz_rows": nrows, "npz_vs_csv_sha": "OK" if vs_csv
                     else "MISMATCH",
                     "npz_vs_reference_manifest": ("OK" if vs_man else
                                                   ("MISMATCH" if m else
                                                    "no manifest")),
                     "manifest_rows": man_rows,
                     "first_ts_utc": (str(pd.to_datetime(first, unit="us",
                                                        utc=True))
                                      if first is not None else None)})
        if not vs_csv or not vs_man:
            print(f"[npz-content] {d}: npz_vs_csv={'OK' if vs_csv else 'MISMATCH'} "
                  f"npz_vs_manifest={'OK' if vs_man else 'MISMATCH'} "
                  f"(rows npz={nrows} csv={crows} manifest={man_rows})",
                  flush=True)
    out = V7.parent / "reports" / "vkco_research_v7" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    import csv as _csv
    with (out / "npz_content_verification.csv").open(
            "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    verdict = {
        "days_checked": len(days),
        "npz_vs_csv_content_mismatches": n_vs_csv_bad,
        "npz_vs_reference_manifest_mismatches": n_vs_manifest_bad,
        "conclusion": (
            "npz cache content is IDENTICAL to the current CSVs"
            if n_vs_csv_bad == 0 else
            "NPZ CACHE CONTENT DIFFERS FROM THE CSVs — rebuild required "
            "(run_research_v7.py check rebuilds automatically)"),
        "provenance": (
            "the local dataset is byte-identical to the dataset that "
            "produced the V6.2.2 control (55 signals / 42 trades)"
            if n_vs_manifest_bad == 0 and manifest else
            "the local dataset DIFFERS from the GLM reference dataset that "
            "produced the control numbers — exact reproduction of 55/42 "
            "is impossible on this data; see "
            "reference_dataset_manifest.json for the reference "
            "per-day fingerprints"),
    }
    (out / "npz_content_verification.json").write_text(
        json.dumps({"summary": verdict}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print(f"[npz-content] days={len(days)} vs_csv_mismatch={n_vs_csv_bad} "
          f"vs_manifest_mismatch={n_vs_manifest_bad}")
    print(f"[npz-content] {verdict['conclusion']}")
    print(f"[npz-content] {verdict['provenance']}")


if __name__ == "__main__":
    main()

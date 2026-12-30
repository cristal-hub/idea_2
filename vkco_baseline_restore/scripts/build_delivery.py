"""BASELINE RESTORE — delivery builder (ТЗ §10).

Builds vkco_baseline_restore_delivery.zip from vkco_baseline_restore/,
excluding data roots (data2/), caches and chunk dirs. Writes
manifests/delivery_sha256.csv (SHA256 of every delivered file) first, then
zips everything including the manifest.
"""
from __future__ import annotations

import csv
import hashlib
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent

EXCLUDE_DIRS = {"__pycache__", "data2", "chunks", ".pytest_cache"}
ZIP_PATH = RESTORE.parent / "vkco_baseline_restore_delivery.zip"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    files = []
    for p in sorted(RESTORE.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(RESTORE).parts
        if any(part in EXCLUDE_DIRS for part in rel_parts[:-1] or ()):
            continue
        if p.suffix == ".pyc":
            continue
        files.append(p)

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    manifest = RESTORE / "manifests" / "delivery_sha256.csv"
    with manifest.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["generated", stamp])
        w.writerow(["path", "sha256", "size_bytes"])
        for p in files:
            w.writerow([p.relative_to(RESTORE).as_posix(),
                        sha256_file(p), p.stat().st_size])

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, f"vkco_baseline_restore/{p.relative_to(RESTORE).as_posix()}")
        z.write(manifest, f"vkco_baseline_restore/{manifest.relative_to(RESTORE).as_posix()}")

    # integrity check
    with zipfile.ZipFile(ZIP_PATH) as z:
        bad = z.testzip()
        n = len(z.namelist())
    print(f"delivery: {ZIP_PATH}")
    print(f"files: {len(files) + 1}; zip entries: {n}; testzip: "
          f"{'OK' if bad is None else f'CORRUPT {bad}'}")
    print(f"zip sha256: {sha256_file(ZIP_PATH)}")
    return 0 if bad is None else 1


if __name__ == "__main__":
    main()

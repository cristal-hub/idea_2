"""BASELINE RESTORE — verify that the working copy of the V6.2.2 reference
is BYTE-IDENTICAL to vkco_robust_research_v6_2_2 (engine/, cfg/, tests/).

Writes reference_snapshot/copy_vs_reference_sha256.csv and fails loudly on
any difference. Trading mechanics are never rewritten: byte identity is the
proof.
"""
from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parent
REF = RESTORE.parent / "vkco_robust_research_v6_2_2"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    rows, missing_ref, missing_copy = [], [], []
    for sub in ("engine", "cfg", "tests"):
        ref_files = {p.relative_to(REF): p for p in (REF / sub).rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts}
        copy_files = {p.relative_to(RESTORE): p for p in (RESTORE / sub).rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts}
        for rel in sorted(set(ref_files) | set(copy_files)):
            if rel not in ref_files:
                missing_ref.append(rel)
                continue
            if rel not in copy_files:
                missing_copy.append(rel)
                continue
            s1, s2 = sha256_file(ref_files[rel]), sha256_file(copy_files[rel])
            rows.append({"path": str(rel), "sha256_reference": s1,
                         "sha256_copy": s2,
                         "match": "IDENTICAL" if s1 == s2 else "MISMATCH"})
    out = RESTORE / "reference_snapshot" / "copy_vs_reference_sha256.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["path", "sha256_reference",
                                          "sha256_copy", "match"])
        w.writeheader()
        w.writerows(rows)
    mism = [r for r in rows if r["match"] != "IDENTICAL"]
    print(f"files compared: {len(rows)}; identical: {len(rows) - len(mism)}; "
          f"MISMATCH: {len(mism)}; missing in copy: {len(missing_copy)}; "
          f"missing in reference: {len(missing_ref)}")
    for r in mism[:10]:
        print("  MISMATCH:", r["path"])
    return 0 if not mism and not missing_copy and not missing_ref else 1


if __name__ == "__main__":
    sys.exit(main())

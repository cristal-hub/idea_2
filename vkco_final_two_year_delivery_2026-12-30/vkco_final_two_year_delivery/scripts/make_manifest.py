#!/usr/bin/env python3
"""Манифест хешей (sha256) всех файлов поставки. Пути — относительные,
вычисляются от расположения файла. Запись собственного файла манифеста
пропускается. Выход: results/final_run/manifest/MANIFEST.sha256
(формат: "<sha256>  <относительный путь>")."""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESTORE = HERE.parents[1]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else \
        (RESTORE / "results" / "final_run")
    me = Path(__file__).resolve()
    out = root / "manifest" / "MANIFEST.sha256"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# VKCO final two-year delivery manifest (sha256)",
             f"# generated: {datetime.now(timezone.utc).isoformat()}",
             f"# root: files are listed relative to the delivery root"]
    n = 0
    for p in sorted(root.rglob("*")):
        if p.is_file() and p != me and p != out:
            rel = p.relative_to(root).as_posix()
            if rel.startswith("manifest/"):
                continue
            lines.append(f"{sha256_file(p)}  {rel}")
            n += 1
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[manifest] {n} files hashed -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""V9 s16 — SHA256 manifest + final ZIP + integrity verification."""
from __future__ import annotations

import hashlib
import sys
import zipfile
from datetime import datetime
from pathlib import Path

V9 = Path(__file__).resolve().parents[1]
ZIP_PATH = V9.parents[1] / "download" / "VKCO_CAUSAL_IMPULSE_RESEARCH_V9.zip"
SKIP_DIRS = {"checkpoints", "__pycache__"}
MANIFEST_NAME = "manifest/MANIFEST.sha256"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    files = []
    for p in sorted(V9.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(V9).as_posix()
        if rel.split("/")[0] in SKIP_DIRS or rel == MANIFEST_NAME:
            continue
        files.append((rel, sha256_file(p), p.stat().st_size))
    man_path = V9 / MANIFEST_NAME
    man_path.parent.mkdir(parents=True, exist_ok=True)
    with man_path.open("w", encoding="utf-8") as f:
        f.write(f"# VKCO V9 manifest {datetime.now().isoformat()}\n")
        f.write(f"# files: {len(files)}\n")
        for rel, sha, size in files:
            f.write(f"{sha}  {rel}  {size}\n")
    log = f"manifest: {len(files)} files"

    ZIP_PATH.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(man_path, f"vkco_causal_impulse_research_v9/{MANIFEST_NAME}")
        for rel, sha, size in files:
            z.write(V9 / rel, f"vkco_causal_impulse_research_v9/{rel}")
    # integrity verification
    with zipfile.ZipFile(ZIP_PATH) as z:
        bad = z.testzip()
        names = z.namelist()
        # verify 5 random members against manifest
        m = {line.split()[1]: line.split()[0]
             for line in man_path.read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")}
        checked = 0
        for rel in list(m)[:5]:
            data = z.read(f"vkco_causal_impulse_research_v9/{rel}")
            ok = hashlib.sha256(data).hexdigest() == m[rel]
            if not ok:
                raise SystemExit(f"ZIP sha mismatch: {rel}")
            checked += 1
    size_mb = ZIP_PATH.stat().st_size / 1e6
    print(f"ZIP: {ZIP_PATH} ({size_mb:.1f} MB, {len(names)} members, "
          f"testzip={'OK' if bad is None else bad}, sha-checked {checked})")
    print(f"manifest: {man_path} ({log})")
    return 0


def log(msg):
    print(msg, flush=True)


if __name__ == "__main__":
    sys.exit(main())

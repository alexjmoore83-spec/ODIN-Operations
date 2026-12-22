#!/usr/bin/env python3
"""
Pre-publication scan of a directory tree (read-only). Prints counts and file names, never secret values.

    python3 scripts/release_scan.py <directory> [--env /path/to/.env]

Checks: personal identifiers (home paths, hostnames), forbidden file types, secret-shaped strings, and (with --env) whether any
sensitive value of a real .env file occurs anywhere in the tree. Exit 0 = nothing to report, 1 = findings.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}
SELF_FILES = {"scripts/release_scan.py", "tests/test_release_scan.py"}
FORBIDDEN = re.compile(r"(\.db$|\.db-(wal|shm)$|\.sqlite3?$|(^|/)\.env$|\.pem$|\.key$|\.log$|\.DS_Store$|real_public_01|NEW_CREDENTIALS|__pycache__)")
PERSONAL = re.compile(rb"(/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|[A-Za-z0-9._-]+@[A-Za-z0-9-]+\.local\b|\.gemini/antigravity)")
SECRET_SHAPES = [
    ("full scrypt hash", re.compile(rb"scrypt\$[0-9]+\$[0-9]+\$[0-9]+\$[0-9a-f]{16,}\$[0-9a-f]{32,}")),
    ("private key block", re.compile(rb"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----\s*[A-Za-z0-9+/=\r\n]{40,}")),
    ("GitHub token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    ("AWS access key id", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
]


def files(root: Path):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            yield Path(dp) / f


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root")
    ap.add_argument("--env", default=None, help="a real .env whose sensitive values must not appear in the tree")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    sensitive = []
    if a.env:
        for line in Path(a.env).expanduser().read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if re.search(r"(SECRET|PASSWORD|HASH|KEY|TOKEN)", k) and len(v) >= 8:
                    sensitive.append(v.encode())
    findings = {"forbidden file": [], "personal identifier": [], "env value": []}
    shapes = {name: [] for name, _ in SECRET_SHAPES}
    n = 0
    for p in files(root):
        rel = str(p.relative_to(root))
        n += 1
        if rel in SELF_FILES:
            continue  # this scanner and its tests necessarily contain the patterns they search for
        if FORBIDDEN.search(rel):
            findings["forbidden file"].append(rel)
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:4096]:
            continue
        if PERSONAL.search(data):
            findings["personal identifier"].append(rel)
        for name, rx in SECRET_SHAPES:
            if rx.search(data):
                shapes[name].append(rel)
        for v in sensitive:
            if v in data:
                findings["env value"].append(rel)
                break
    findings.update({f"secret-shaped: {k}": v for k, v in shapes.items()})
    print(f"scanned {n} files under {root}; sensitive .env values checked: {len(sensitive)}")
    bad = 0
    for k, v in findings.items():
        print(f"  {k:<34} {len(v)}" + ("" if not v else "  -> " + ", ".join(sorted(v)[:8])))
        bad += len(v)
    print("RESULT:", "CLEAN" if not bad else f"{bad} finding(s)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())

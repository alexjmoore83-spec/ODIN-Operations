"""The pre-publication scanner must find what it claims to find (planted synthetic data) and stay quiet on clean trees."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_scan.py"
FAKE_SECRET = "planted-value-for-scanner-test-0123456789"


def _scan(tree: Path, env: Path | None = None):
    args = [sys.executable, str(SCRIPT), str(tree)] + (["--env", str(env)] if env else [])
    return subprocess.run(args, capture_output=True, text=True, timeout=60)


def test_clean_tree_passes(tmp_path):
    (tmp_path / "a.py").write_text("print('hello')\n")
    r = _scan(tmp_path)
    assert r.returncode == 0 and "CLEAN" in r.stdout


def test_planted_problems_are_each_reported_and_never_printed(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "notes.md").write_text("see /Users/someone/project/file for details\n")
    (tree / "data.db").write_bytes(b"SQLite format 3\x00 fake")
    (tree / ".env").write_text("X=1\n")
    (tree / "h.txt").write_text("hash scrypt$16384$8$1$" + "a" * 32 + "$" + "b" * 64 + "\n")
    (tree / "k.txt").write_text("-----BEGIN PRIVATE KEY-----\n" + "A" * 80 + "\n-----END PRIVATE KEY-----\n")
    (tree / "t.txt").write_text("token ghp_" + "x" * 36 + "\n")
    (tree / "leak.txt").write_text(f"oops {FAKE_SECRET} oops\n")
    envfile = tmp_path / "real.env"
    envfile.write_text(f"AUTH_SECRET_KEY={FAKE_SECRET}\nOTHER=short\n")
    r = _scan(tree, envfile)
    assert r.returncode == 1
    out = r.stdout
    assert "personal identifier                1" in out and "notes.md" in out
    assert "forbidden file" in out and "data.db" in out and ".env" in out
    assert "full scrypt hash" in out and "h.txt" in out
    assert "private key block" in out and "k.txt" in out
    assert "GitHub token" in out and "t.txt" in out
    assert "env value                          1" in out and "leak.txt" in out
    assert FAKE_SECRET not in r.stdout + r.stderr, "the scanner must never print a secret value"


def test_placeholder_hash_formats_in_docs_are_not_flagged(tmp_path):
    (tmp_path / "doc.md").write_text("Format: scrypt$<N>$<r>$<p>$<salt_hex>$<hash_hex>\n")
    assert _scan(tmp_path).returncode == 0


def test_git_directory_and_caches_are_skipped(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("email = me@host.local\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"/Users/someone/")
    assert _scan(tmp_path).returncode == 0

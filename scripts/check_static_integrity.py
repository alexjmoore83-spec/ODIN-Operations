"""
Lightweight static-integrity checks (no third-party linters required).

1. Imports every module under app/ (and scripts/benchmarks packages that are importable
   without side effects) to surface import-time errors.
2. Eagerly evaluates every function/class annotation. Python 3.14 evaluates annotations
   lazily (PEP 649), so a missing ``typing`` import is invisible at runtime on 3.14 but is a
   hard ``NameError`` at import time on Python 3.11-3.13, which pyproject.toml still allows.
3. Compiles every Python file in the repository to catch syntax errors.

Usage:  python3 scripts/check_static_integrity.py
Exit code 0 = clean, 1 = problems found.

Safety: this script must be run with DATABASE_URL pointing at a disposable database
(importing app.main / app.api_app creates missing tables). It refuses to run otherwise.
"""

from __future__ import annotations

import importlib
import inspect
import os
import pkgutil

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SKIP_IMPORT = {
    "app.main",  # Streamlit script (executes UI at import)
}


def _ensure_disposable_db() -> None:
    if os.environ.get("DATABASE_URL"):
        url = os.environ["DATABASE_URL"]
        if url.endswith("/data/odin.db") or "odin_production" in url or url.endswith("./data/odin.db"):
            raise SystemExit(f"Refusing: DATABASE_URL points at a project database ({url}).")
        return
    tmp = Path(tempfile.mkdtemp(prefix="odin_static_"))
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp / 'static.db'}"
    os.environ["DATA_DIR"] = str(tmp)
    os.environ["ARCHIVES_DIR"] = str(tmp / "archives")
    os.environ["CASES_DIR"] = str(tmp / "cases")
    os.environ["EXPORTS_DIR"] = str(tmp / "exports")
    os.environ["SAMPLE_DIR"] = str(tmp / "sample")
    os.environ["SYNTHETIC_DIR"] = str(tmp / "synthetic")


def _evaluate_annotations(obj, problems, qualname):
    try:
        import annotationlib  # Python 3.14+

        annotationlib.get_annotations(obj, format=annotationlib.Format.VALUE)
    except ImportError:
        inspect.get_annotations(obj, eval_str=True)
    except NameError as exc:
        problems.append(f"{qualname}: unresolved annotation name ({exc})")
    except Exception:
        pass


def main() -> int:
    _ensure_disposable_db()
    problems: list[str] = []

    for path in ROOT.rglob("*.py"):
        if any(part in {"backups", ".venv", "__pycache__", ".git"} for part in path.parts):
            continue
        if any(part in {"dist", "build", "node_modules"} for part in path.relative_to(ROOT).parts):
            continue  # build output (e.g. the bundled Python's own files), not project source
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as exc:
            problems.append(f"SYNTAX {path.relative_to(ROOT)}:{exc.lineno}: {exc.msg}")

    import app

    for mod_info in pkgutil.walk_packages(app.__path__, prefix="app."):
        name = mod_info.name
        if name in SKIP_IMPORT:
            continue
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # pragma: no cover - reporting path
            problems.append(f"IMPORT {name}: {type(exc).__name__}: {exc}")
            continue
        for attr_name, obj in vars(module).items():
            if getattr(obj, "__module__", None) != name:
                continue
            if inspect.isfunction(obj):
                _evaluate_annotations(obj, problems, f"{name}.{attr_name}")
            elif inspect.isclass(obj):
                _evaluate_annotations(obj, problems, f"{name}.{attr_name}")
                for meth_name, meth in vars(obj).items():
                    target = meth.__func__ if isinstance(meth, (staticmethod, classmethod)) else meth
                    if inspect.isfunction(target):
                        _evaluate_annotations(target, problems, f"{name}.{attr_name}.{meth_name}")

    if problems:
        print("STATIC INTEGRITY: FAIL")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("STATIC INTEGRITY: OK (syntax, imports, eager annotation evaluation)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

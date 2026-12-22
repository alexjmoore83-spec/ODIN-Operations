#!/usr/bin/env python3
"""
STRICTLY READ-ONLY SQLite integrity audit for the ODIN Operations / OSINT platform databases.

Usage:
    python3 scripts/db_integrity_audit.py [--db PATH ...] [--baseline PATH] [--json-out PATH]

Safety model
------------
* Every database is opened ONLY through ``connect_immutable()``, which builds a
  ``file:<abs path>?mode=ro&immutable=1`` URI and additionally sets
  ``PRAGMA query_only=ON`` on the connection. Any caller-supplied ``file:`` URI
  that does not carry ``immutable=1`` is refused (``ReadOnlyViolation``).
* A database that has a non-empty ``-wal`` sidecar is refused, because immutable
  mode would silently ignore un-checkpointed WAL frames and produce wrong results.
* No SQLAlchemy engine / app session is ever created. ``app.database.models`` is
  imported (engine-free declarative metadata) only to derive the expected schema.
* SHA-256 of every audited file (and the presence of -wal/-shm/-journal sidecars)
  is recorded before and after the audit and reported in the JSON output.

The script never writes anything except the JSON report file (default:
``docs/db_audit/audit_<UTC timestamp>.json``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, quote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DBS = [
    REPO_ROOT / "data" / "odin.db",
    REPO_ROOT / "data" / "odin_production.db",
    REPO_ROOT / "data" / "odin.db.bak",
]
DEFAULT_PRIMARY = REPO_ROOT / "data" / "odin.db"
DEFAULT_BASELINE = REPO_ROOT / "data" / "odin.db.bak"
DEFAULT_PRODUCTION = REPO_ROOT / "data" / "odin_production.db"
DEFAULT_JSON_DIR = REPO_ROOT / "docs" / "db_audit"

TOKEN_RE = re.compile(r"^EVID-(\d{6})$")
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_EXAMPLES = 60

# Historical claims made in earlier reports. They are treated as LEADS and are
# verified against the data; nothing here is assumed to be true.
HISTORICAL_RUN_CLAIMS: Dict[str, Dict[str, Any]] = {
    "RUN-20261010002147-355120": {
        "collection_run_pk": 3,
        "investigation_id": 3,
        "status": "PARTIAL_SUCCESS",
        "items_discovered": 100,
        "new_canonical_documents": 10,
        "duplicates_reconciled": 36,
        "rejected": 0,
        "unprocessed_due_to_limit": 54,
        "limit_reached": True,
        "new_items_snippet_only": True,
        "no_evidence_or_findings_auto_created": True,
    }
}
DOC_TITLE_CLAIMS: Dict[int, str] = {
    11405: "The long way to China: What chip smuggling reveals about trade today - I by IMD",
}


class ReadOnlyViolation(RuntimeError):
    """Raised when a connection would not be guaranteed read-only/immutable."""


# --------------------------------------------------------------------------------------
# Read-only connection handling
# --------------------------------------------------------------------------------------

def build_immutable_uri(path: os.PathLike | str) -> str:
    abs_path = Path(path).expanduser().resolve()
    return f"file:{quote(str(abs_path))}?mode=ro&immutable=1"


def _sidecar_state(path: Path) -> Dict[str, Optional[int]]:
    state = {}
    for suf in SIDE_SUFFIXES:
        p = Path(str(path) + suf)
        state[suf] = p.stat().st_size if p.exists() else None
    return state


def connect_immutable(target: os.PathLike | str) -> sqlite3.Connection:
    """Open a SQLite database strictly read-only via immutable URI mode.

    Accepts a filesystem path or a ``file:`` URI. URIs without ``immutable=1`` are refused.
    """
    target_str = str(target)
    if target_str.startswith("file:"):
        parts = urlsplit(target_str)
        params = parse_qs(parts.query)
        if params.get("immutable") != ["1"]:
            raise ReadOnlyViolation(
                f"Refusing non-immutable SQLite URI: {target_str!r} (immutable=1 is mandatory)"
            )
        path = Path(parts.path)
    else:
        path = Path(target_str)
    path = path.expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Database file not found: {path}")
    wal = Path(str(path) + "-wal")
    if wal.exists() and wal.stat().st_size > 0:
        raise ReadOnlyViolation(
            f"{path} has a non-empty WAL sidecar; immutable mode would ignore un-checkpointed "
            "frames. Audit a verified copy instead."
        )
    conn = sqlite3.connect(build_immutable_uri(path), uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: Optional[str]) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------

def tables(conn: sqlite3.Connection) -> List[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]


def columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def has(conn: sqlite3.Connection, table: str, *cols: str) -> bool:
    if table not in tables(conn):
        return False
    present = set(columns(conn, table))
    return all(c in present for c in cols)


def parse_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_json(raw: Any) -> Tuple[Any, bool]:
    if raw is None or raw == "":
        return None, True
    try:
        return json.loads(raw), True
    except (TypeError, ValueError):
        return None, False


def token_number(token: Any) -> Optional[int]:
    m = TOKEN_RE.match(str(token or ""))
    return int(m.group(1)) if m else None


def truncate(s: Any, n: int = 120) -> Optional[str]:
    if s is None:
        return None
    s = str(s).replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


class Issues:
    ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def add(self, severity: str, code: str, message: str, count: int = 1,
            examples: Optional[Iterable[Any]] = None) -> None:
        ex = list(examples or [])
        self.items.append({
            "severity": severity, "code": code, "count": count, "message": message,
            "examples": ex[:MAX_EXAMPLES],
        })

    def sorted(self) -> List[Dict[str, Any]]:
        return sorted(self.items, key=lambda i: (self.ORDER.get(i["severity"], 9), -i["count"]))


# --------------------------------------------------------------------------------------
# Expected schema (engine-free)
# --------------------------------------------------------------------------------------

def load_expected_schema() -> Optional[Dict[str, Any]]:
    """Derive expected tables/columns/indexes from app.database.models without any engine."""
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from sqlalchemy import UniqueConstraint  # noqa: WPS433
        from app.database.models import Base  # noqa: WPS433
    except Exception as exc:  # pragma: no cover - depends on environment
        return {"error": f"could not import models: {exc}"}
    schema: Dict[str, Any] = {}
    for name, table in Base.metadata.tables.items():
        idx = {}
        for i in table.indexes:
            idx[str(i.name)] = {"columns": [c.name for c in i.columns], "unique": bool(i.unique)}
        uniques = [sorted(c.name for c in con.columns) for con in table.constraints
                   if isinstance(con, UniqueConstraint)]
        for col in table.columns:
            if col.unique and not col.index:
                uniques.append([col.name])
        schema[name] = {"columns": [c.name for c in table.columns], "indexes": idx, "unique_sets": uniques}
    return schema


def expected_alembic_heads() -> List[str]:
    revs, downs = set(), set()
    for f in (REPO_ROOT / "alembic" / "versions").glob("*.py"):
        text = f.read_text(encoding="utf-8")
        m = re.search(r"^revision[^=]*=\s*['\"]([0-9a-zA-Z_]+)['\"]", text, re.M)
        if m:
            revs.add(m.group(1))
        d = re.search(r"^down_revision[^=]*=\s*(.+)$", text, re.M)
        if d:
            downs.update(re.findall(r"['\"]([0-9a-zA-Z_]+)['\"]", d.group(1)))
    return sorted(revs - downs)


def schema_diff(conn: sqlite3.Connection, expected: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not expected or "error" in expected:
        return {"available": False, "reason": (expected or {}).get("error", "no expected schema")}
    actual_tables = set(tables(conn)) - {"alembic_version"}
    out: Dict[str, Any] = {
        "available": True,
        "missing_tables": sorted(set(expected) - actual_tables),
        "extra_tables": sorted(actual_tables - set(expected)),
        "tables": {},
    }
    for t in sorted(set(expected) & actual_tables):
        exp = expected[t]
        act_cols = columns(conn, t)
        act_idx = {}
        act_unique_sets = []
        for row in conn.execute(f'PRAGMA index_list("{t}")'):
            iname, unique, origin = row[1], bool(row[2]), row[3]
            cols = [r[2] for r in conn.execute(f'PRAGMA index_info("{iname}")')]
            if unique and origin != "pk":
                act_unique_sets.append(sorted(cols))
            if not iname.startswith("sqlite_autoindex"):
                act_idx[iname] = {"columns": cols, "unique": unique}
        missing_idx = sorted(set(exp["indexes"]) - set(act_idx))
        extra_idx = sorted(set(act_idx) - set(exp["indexes"]))
        mismatched_idx = sorted(
            n for n in set(exp["indexes"]) & set(act_idx)
            if exp["indexes"][n]["columns"] != act_idx[n]["columns"]
            or exp["indexes"][n]["unique"] != act_idx[n]["unique"]
        )
        missing_unique = [u for u in exp["unique_sets"] if sorted(u) not in act_unique_sets]
        entry = {
            "missing_columns": [c for c in exp["columns"] if c not in act_cols],
            "extra_columns": [c for c in act_cols if c not in exp["columns"]],
            "missing_indexes": missing_idx,
            "extra_indexes": extra_idx,
            "mismatched_indexes": mismatched_idx,
            "missing_unique_constraints": missing_unique,
        }
        if any(entry.values()):
            out["tables"][t] = entry
    out["clean"] = not (out["missing_tables"] or out["extra_tables"] or out["tables"])
    return out


# --------------------------------------------------------------------------------------
# Section 1: file + engine level
# --------------------------------------------------------------------------------------

def file_metadata(path: Path) -> Dict[str, Any]:
    st = path.stat()
    with open(path, "rb") as fh:
        header = fh.read(100)
    write_ver, read_ver = header[18], header[19]
    page_size = int.from_bytes(header[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    mode = {(1, 1): "rollback (legacy/DELETE-family)", (2, 2): "WAL"}.get((write_ver, read_ver), "unknown")
    return {
        "path": str(path),
        "size_bytes": st.st_size,
        "mtime_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        "sha256": sha256_file(path),
        "header_magic_ok": header[:16] == b"SQLite format 3\x00",
        "header_write_read_version": [write_ver, read_ver],
        "header_journal_mode": mode,
        "header_page_size": page_size,
        "header_page_count": int.from_bytes(header[28:32], "big"),
        "header_schema_format": int.from_bytes(header[44:48], "big"),
        "header_text_encoding": {1: "UTF-8", 2: "UTF-16le", 3: "UTF-16be"}.get(
            int.from_bytes(header[56:60], "big"), "unknown"),
        "sidecars": _sidecar_state(path),
    }


def engine_checks(conn: sqlite3.Connection) -> Dict[str, Any]:
    integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")]
    fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    fk_summary = Counter((r[0], r[2]) for r in fk_rows)
    return {
        "integrity_check": integrity if integrity != ["ok"] else "ok",
        "foreign_key_check_violations": len(fk_rows),
        "foreign_key_check_by_table_parent": [
            {"table": t, "parent": p, "count": c} for (t, p), c in sorted(fk_summary.items())
        ],
        "foreign_key_check_examples": [list(r) for r in fk_rows[:MAX_EXAMPLES]],
        "pragma_foreign_keys_on_this_connection": conn.execute("PRAGMA foreign_keys").fetchone()[0],
        "pragma_foreign_keys_note": (
            "PRAGMA foreign_keys is per-connection (default OFF) and is not persisted in the file; "
            "foreign_key_check runs regardless of that setting."
        ),
        "page_count": conn.execute("PRAGMA page_count").fetchone()[0],
        "page_size": conn.execute("PRAGMA page_size").fetchone()[0],
        "freelist_count": conn.execute("PRAGMA freelist_count").fetchone()[0],
        "pragma_journal_mode_reported": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "pragma_journal_mode_note": (
            "Under immutable=1 SQLite reports 'delete' regardless of the on-disk mode; use header_journal_mode."
        ),
    }


def alembic_state(conn: sqlite3.Connection) -> Dict[str, Any]:
    heads = expected_alembic_heads()
    if "alembic_version" not in tables(conn):
        return {"present": False, "version_num": None, "repo_heads": heads, "at_head": False}
    versions = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]
    return {"present": True, "version_num": versions, "repo_heads": heads,
            "at_head": sorted(versions) == heads}


def row_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables(conn)}


# --------------------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------------------

class Snapshot:
    """In-memory, read-only view of the analytical tables needed by the checks."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.tables = set(tables(conn))
        self.sources: Dict[int, Dict[str, Any]] = {}
        if has(conn, "sources", "id"):
            cols = columns(conn, "sources")
            sel = ["id"] + [c for c in ("name", "platform", "source_type") if c in cols]
            for r in conn.execute(f"SELECT {', '.join(sel)} FROM sources"):
                self.sources[r[0]] = dict(zip(sel, r))
        self.docs: Dict[int, Dict[str, Any]] = {}
        if has(conn, "documents", "id", "text", "content_hash"):
            cols = columns(conn, "documents")
            want = ["id", "source_id", "title", "text", "author", "platform", "url",
                    "publication_timestamp", "collection_timestamp", "content_hash"]
            sel = [c for c in want if c in cols]
            for r in conn.execute(f"SELECT {', '.join(sel)} FROM documents"):
                d = dict(zip(sel, r))
                self.docs[d["id"]] = d
        self.investigations: Dict[int, Dict[str, Any]] = {}
        if has(conn, "investigations", "id"):
            cols = columns(conn, "investigations")
            sel = ["id"] + [c for c in ("title", "research_question", "status", "created_at") if c in cols]
            for r in conn.execute(f"SELECT {', '.join(sel)} FROM investigations"):
                self.investigations[r[0]] = dict(zip(sel, r))
        self.evidence: List[Dict[str, Any]] = []
        if has(conn, "evidence", "id", "evidence_id"):
            cols = columns(conn, "evidence")
            want = ["id", "evidence_id", "investigation_id", "source_id", "document_id",
                    "collected_at", "analyst_notes", "excerpt"]
            sel = [c for c in want if c in cols]
            for r in conn.execute(f"SELECT {', '.join(sel)} FROM evidence ORDER BY id"):
                self.evidence.append(dict(zip(sel, r)))
        self.ev_by_token: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for e in self.evidence:
            self.ev_by_token[e["evidence_id"]].append(e)
        self.findings: List[Dict[str, Any]] = []
        if has(conn, "analytic_findings", "id", "investigation_id"):
            cols = columns(conn, "analytic_findings")
            want = ["id", "investigation_id", "evidence_ids_json", "analyst_validated", "created_at", "finding"]
            sel = [c for c in want if c in cols]
            for r in conn.execute(f"SELECT {', '.join(sel)} FROM analytic_findings ORDER BY id"):
                self.findings.append(dict(zip(sel, r)))
        self.appearances: List[Dict[str, Any]] = []
        self.bad_appearance_json: List[int] = []
        if has(conn, "document_appearances", "id", "document_id", "metadata"):
            for r in conn.execute(
                "SELECT id, document_id, source_id, collection_timestamp, metadata FROM document_appearances ORDER BY id"
            ):
                meta, ok = load_json(r[4])
                if not ok or (meta is not None and not isinstance(meta, dict)):
                    self.bad_appearance_json.append(r[0])
                    meta = {}
                self.appearances.append({
                    "id": r[0], "document_id": r[1], "source_id": r[2],
                    "collection_timestamp": r[3], "raw": r[4], "meta": meta or {},
                })

    # --- classification helpers -------------------------------------------------------
    def is_synthetic_doc(self, d: Dict[str, Any]) -> bool:
        """Mirror of app.investigations.scoping.is_synthetic_document."""
        src = self.sources.get(d.get("source_id")) if d.get("source_id") is not None else None
        if src:
            if src.get("source_type") == "synthetic_social":
                return True
            if "SYNTHETIC" in (src.get("name") or "").upper():
                return True
        if (d.get("platform") or "").lower().startswith("synth_"):
            return True
        if ".synth" in (d.get("url") or "").lower():
            return True
        text = d.get("text") or ""
        return "[SYNTHETIC" in text or "[DEMO" in text

    def is_synthetic_inv(self, inv: Optional[Dict[str, Any]]) -> bool:
        """Mirror of app.investigations.scoping.is_synthetic_investigation."""
        if not inv:
            return False
        title = (inv.get("title") or "").upper()
        rq = (inv.get("research_question") or "").upper()
        return "[SYNTHETIC" in title or "SYNTHETIC TEST FIXTURE" in rq or "[DEMO" in title

    def appearance_inv_ids(self, a: Dict[str, Any]) -> Set[Any]:
        m = a["meta"]
        ids: Set[Any] = set()
        if m.get("investigation_id") is not None:
            ids.add(m.get("investigation_id"))
        lst = m.get("investigation_ids")
        if isinstance(lst, list):
            ids.update(lst)
        return ids

    def appearance_run_ids(self, a: Dict[str, Any]) -> Set[str]:
        m = a["meta"]
        ids: Set[str] = set()
        if m.get("run_id"):
            ids.add(m["run_id"])
        lst = m.get("run_ids")
        if isinstance(lst, list):
            ids.update(x for x in lst if x)
        return ids

    def scope_doc_ids(self, inv_id: int) -> Tuple[Set[int], Set[int]]:
        """(evidence-linked doc ids, appearance-metadata doc ids) — mirrors scoping.get_investigation_document_ids."""
        ev = {e["document_id"] for e in self.evidence
              if e.get("investigation_id") == inv_id and e.get("document_id")}
        ap = set()
        for a in self.appearances:
            m = a["meta"]
            if m.get("investigation_id") == inv_id or (
                isinstance(m.get("investigation_ids"), list) and inv_id in m["investigation_ids"]
            ):
                ap.add(a["document_id"])
        return ev, ap


# --------------------------------------------------------------------------------------
# Section 2: referential / token checks
# --------------------------------------------------------------------------------------

def resolve_tokens(snap: Snapshot, tokens: Sequence[Any], owner_inv: Optional[int]) -> Dict[str, List[Any]]:
    res = {"valid": [], "malformed": [], "missing": [], "cross_investigation": [], "unattached": []}
    for t in tokens:
        if token_number(t) is None:
            res["malformed"].append(t)
            continue
        evs = snap.ev_by_token.get(t)
        if not evs:
            res["missing"].append(t)
            continue
        ev = evs[0]
        if ev.get("investigation_id") is None:
            res["unattached"].append(t)
        elif owner_inv is not None and ev.get("investigation_id") != owner_inv:
            res["cross_investigation"].append({"token": t, "evidence_investigation_id": ev["investigation_id"]})
        else:
            res["valid"].append(t)
    return res


def referential_checks(snap: Snapshot, issues: Issues) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    doc_ids, src_ids, inv_ids = set(snap.docs), set(snap.sources), set(snap.investigations)
    conn = snap.conn

    # Evidence dangling references
    dang = {"document": [], "source": [], "investigation": []}
    for e in snap.evidence:
        if e.get("document_id") is not None and e["document_id"] not in doc_ids:
            dang["document"].append(e["evidence_id"])
        if e.get("source_id") is not None and e["source_id"] not in src_ids:
            dang["source"].append(e["evidence_id"])
        if e.get("investigation_id") is not None and e["investigation_id"] not in inv_ids:
            dang["investigation"].append(e["evidence_id"])
    out["evidence_dangling"] = {k: {"count": len(v), "tokens": v[:MAX_EXAMPLES]} for k, v in dang.items()}
    for k, v in dang.items():
        if v:
            issues.add("HIGH", f"EVIDENCE_DANGLING_{k.upper()}",
                       f"{len(v)} evidence rows reference a non-existent {k}", len(v), v)
    null_doc = [e["evidence_id"] for e in snap.evidence if e.get("document_id") is None]
    out["evidence_without_document"] = {"count": len(null_doc), "tokens": null_doc[:MAX_EXAMPLES]}

    # Token format / uniqueness / minting scheme
    malformed = [e["evidence_id"] for e in snap.evidence if token_number(e["evidence_id"]) is None]
    dupes = {t: len(v) for t, v in snap.ev_by_token.items() if len(v) > 1}
    cited_tokens: Dict[str, List[int]] = defaultdict(list)
    for f in snap.findings:
        toks, _ = load_json(f.get("evidence_ids_json"))
        for t in toks if isinstance(toks, list) else []:
            cited_tokens[t].append(f["id"])
    relation = Counter()
    origin = Counter()
    rows = []
    collisions = []
    for e in snap.evidence:
        n = token_number(e["evidence_id"])
        if n is None:
            continue
        d = e.get("document_id")
        auto = (e.get("analyst_notes") or "").startswith("Auto-registered")
        if n == e["id"] and n == d:
            rel = "number==evidence.id==document_id"
        elif n == e["id"]:
            rel = "number==evidence.id"
        elif n == d:
            rel = "number==document_id"
        elif n > e["id"] and not auto:
            rel = "number>evidence.id (sequential, collision-skipped)"
        else:
            rel = "number unrelated"
        relation[rel] += 1
        scheme = ("context_builder_auto_register (EVID-{document_id})" if auto
                  else "provenance/seeded sequential (EVID-{max(evidence.id)+1, skip collisions})")
        origin[scheme] += 1
        rows.append({"token": e["evidence_id"], "evidence_pk": e["id"], "document_id": d,
                     "investigation_id": e.get("investigation_id"), "relation": rel, "scheme": scheme})
        if n in doc_ids and n != d:
            collisions.append({
                "token": e["evidence_id"], "evidence_pk": e["id"], "linked_document_id": d,
                "document_id_equal_to_token_number": n,
                "investigation_id": e.get("investigation_id"),
                "cited_by_findings": cited_tokens.get(e["evidence_id"], []),
                "linked_doc_synthetic": snap.is_synthetic_doc(snap.docs[d]) if d in snap.docs else None,
                "token_number_doc_synthetic": snap.is_synthetic_doc(snap.docs[n]),
            })
    out["token_format"] = {"malformed_count": len(malformed), "malformed": malformed[:MAX_EXAMPLES]}
    out["token_uniqueness"] = {"duplicate_tokens": dupes}
    out["token_number_relation_counts"] = dict(relation)
    out["token_minting_scheme_counts"] = dict(origin)
    out["token_table"] = rows[:500]
    out["token_number_collides_with_other_document"] = {"count": len(collisions), "rows": collisions}
    if malformed:
        issues.add("MEDIUM", "EVIDENCE_TOKEN_MALFORMED", "evidence_id tokens not matching EVID-dddddd",
                   len(malformed), malformed)
    if dupes:
        issues.add("CRITICAL", "EVIDENCE_TOKEN_DUPLICATE", "duplicate evidence_id tokens", len(dupes), list(dupes))
    if collisions:
        cited = [c for c in collisions if c["cited_by_findings"] or c["investigation_id"] is not None]
        issues.add(
            "HIGH" if cited else "MEDIUM", "EVIDENCE_TOKEN_DOCUMENT_ID_COLLISION",
            "evidence tokens whose number equals a DIFFERENT existing document id; any code path that "
            "derives tokens as EVID-{document_id} (context builder, analyst agent, mock/prompts) will "
            f"resolve such a token to the wrong document ({len(cited)} attached to a case or cited by a finding)",
            len(collisions), [c["token"] for c in collisions])

    # Findings
    frows = []
    bad_json = []
    for f in snap.findings:
        toks, ok = load_json(f.get("evidence_ids_json"))
        if not ok or (toks is not None and not isinstance(toks, list)):
            bad_json.append(f["id"])
            toks = []
        toks = toks or []
        r = resolve_tokens(snap, toks, f["investigation_id"])
        frows.append({
            "finding_id": f["id"], "investigation_id": f["investigation_id"],
            "investigation_exists": f["investigation_id"] in inv_ids,
            "analyst_validated": bool(f.get("analyst_validated")), "tokens": toks,
            "missing": r["missing"], "malformed": r["malformed"],
            "cross_investigation": r["cross_investigation"], "unattached": r["unattached"],
            "token_collisions": [t for t in toks if any(c["token"] == t for c in collisions)],
            "empty_citations": not toks,
        })
    out["findings"] = frows
    out["findings_bad_json"] = bad_json
    missing = [x for x in frows if x["missing"] or x["malformed"]]
    cross = [x for x in frows if x["cross_investigation"]]
    unatt = [x for x in frows if x["unattached"]]
    orphan_f = [x for x in frows if not x["investigation_exists"]]
    invalid_validated = [x for x in frows if x["analyst_validated"] and (
        x["missing"] or x["malformed"] or x["cross_investigation"] or x["unattached"] or x["empty_citations"])]
    if bad_json:
        issues.add("HIGH", "FINDING_EVIDENCE_JSON_INVALID", "findings with unparseable evidence_ids_json",
                   len(bad_json), bad_json)
    if missing:
        issues.add("HIGH", "FINDING_CITES_MISSING_TOKEN", "findings citing tokens absent from evidence",
                   len(missing), [x["finding_id"] for x in missing])
    if cross:
        issues.add("HIGH", "FINDING_CITES_OTHER_INVESTIGATION_EVIDENCE",
                   "findings citing evidence attached to a different investigation", len(cross),
                   [x["finding_id"] for x in cross])
    if unatt:
        issues.add("MEDIUM", "FINDING_CITES_UNATTACHED_EVIDENCE",
                   "findings citing evidence with investigation_id NULL", len(unatt), [x["finding_id"] for x in unatt])
    if orphan_f:
        issues.add("HIGH", "FINDING_ORPHAN_INVESTIGATION", "findings whose investigation is missing",
                   len(orphan_f), [x["finding_id"] for x in orphan_f])
    if invalid_validated:
        issues.add("CRITICAL", "VALIDATED_FINDING_INVALID_CITATIONS",
                   "analyst-validated findings with missing/foreign/unattached/empty citations",
                   len(invalid_validated), [x["finding_id"] for x in invalid_validated])
    out["validated_findings_with_invalid_tokens"] = [x["finding_id"] for x in invalid_validated]

    # Generic orphan checks for the remaining relationship tables
    def orphan(sql: str, label: str, severity: str = "MEDIUM") -> int:
        try:
            ids = [r[0] for r in conn.execute(sql)]
        except sqlite3.OperationalError:
            out.setdefault("orphans", {})[label] = "table/column not present"
            return 0
        out.setdefault("orphans", {})[label] = {"count": len(ids), "examples": ids[:MAX_EXAMPLES]}
        if ids:
            issues.add(severity, f"ORPHAN_{label.upper()}", f"orphan rows: {label}", len(ids), ids)
        return len(ids)

    orphan("SELECT a.id FROM document_appearances a LEFT JOIN documents d ON d.id=a.document_id WHERE d.id IS NULL",
           "appearance_missing_document", "HIGH")
    orphan("SELECT a.id FROM document_appearances a LEFT JOIN sources s ON s.id=a.source_id "
           "WHERE a.source_id IS NOT NULL AND s.id IS NULL", "appearance_missing_source")
    orphan("SELECT nd.narrative_id||':'||nd.document_id FROM narrative_documents nd LEFT JOIN documents d "
           "ON d.id=nd.document_id WHERE d.id IS NULL", "narrative_document_missing_document")
    orphan("SELECT nd.narrative_id||':'||nd.document_id FROM narrative_documents nd LEFT JOIN narratives n "
           "ON n.id=nd.narrative_id WHERE n.id IS NULL", "narrative_document_missing_narrative")
    orphan("SELECT t.id FROM document_translations t LEFT JOIN documents d ON d.id=t.document_id WHERE d.id IS NULL",
           "translation_missing_document")
    orphan("SELECT h.id FROM hypotheses h LEFT JOIN investigations i ON i.id=h.investigation_id WHERE i.id IS NULL",
           "hypothesis_missing_investigation")
    orphan("SELECT e.id FROM evidence_hypothesis_evaluations e LEFT JOIN hypotheses h ON h.id=e.hypothesis_id "
           "WHERE h.id IS NULL", "evaluation_missing_hypothesis")
    orphan("SELECT e.id FROM evidence_hypothesis_evaluations e LEFT JOIN evidence v ON v.evidence_id=e.evidence_id "
           "WHERE v.id IS NULL", "evaluation_missing_evidence_token", "HIGH")
    orphan("SELECT e.id FROM evidence_hypothesis_evaluations e JOIN hypotheses h ON h.id=e.hypothesis_id "
           "JOIN evidence v ON v.evidence_id=e.evidence_id WHERE v.investigation_id IS NOT h.investigation_id",
           "evaluation_evidence_from_other_investigation", "HIGH")
    orphan("SELECT m.id FROM watchlist_matches m LEFT JOIN watchlists w ON w.id=m.watchlist_id WHERE w.id IS NULL",
           "watchlist_match_missing_watchlist")
    orphan("SELECT m.id FROM watchlist_matches m LEFT JOIN documents d ON d.id=m.document_id WHERE d.id IS NULL",
           "watchlist_match_missing_document", "HIGH")
    orphan("SELECT m.id FROM watchlist_matches m LEFT JOIN document_appearances a ON a.id=m.appearance_id "
           "WHERE m.appearance_id IS NOT NULL AND a.id IS NULL", "watchlist_match_missing_appearance")
    orphan("SELECT m.id FROM watchlist_matches m JOIN documents d ON d.id=m.document_id "
           "WHERE m.content_hash != d.content_hash", "watchlist_match_hash_differs_from_document", "LOW")
    orphan("SELECT r.id FROM watchlist_runs r LEFT JOIN watchlists w ON w.id=r.watchlist_id WHERE w.id IS NULL",
           "watchlist_run_missing_watchlist")
    orphan("SELECT d.id FROM detections d LEFT JOIN watchlists w ON w.id=d.watchlist_id WHERE w.id IS NULL",
           "detection_missing_watchlist")
    orphan("SELECT m.id FROM entity_mentions m LEFT JOIN documents d ON d.id=m.document_id WHERE d.id IS NULL",
           "entity_mention_missing_document")
    orphan("SELECT r.id FROM collection_runs r LEFT JOIN collection_jobs j ON j.id=r.job_id "
           "WHERE r.job_id IS NOT NULL AND j.id IS NULL", "collection_run_missing_job")

    # Detections' evidence tokens
    det = []
    if has(conn, "detections", "id", "evidence_ids_json", "investigation_id"):
        for did, raw, inv in conn.execute("SELECT id, evidence_ids_json, investigation_id FROM detections"):
            toks, ok = load_json(raw)
            toks = toks if isinstance(toks, list) else []
            r = resolve_tokens(snap, toks, inv)
            det.append({"detection_id": did, "investigation_id": inv, "json_ok": ok, "tokens": toks,
                        "missing": r["missing"], "malformed": r["malformed"],
                        "cross_investigation": r["cross_investigation"], "unattached": r["unattached"]})
        badd = [d for d in det if d["missing"] or d["malformed"] or d["cross_investigation"] or not d["json_ok"]]
        if badd:
            issues.add("MEDIUM", "DETECTION_INVALID_EVIDENCE_TOKENS", "detections citing invalid/foreign tokens",
                       len(badd), [d["detection_id"] for d in badd])
    out["detections"] = det

    # Translation provenance hashes
    if has(conn, "document_translations", "document_id", "original_text_hash"):
        mism = []
        for tid, did, oh in conn.execute("SELECT id, document_id, original_text_hash FROM document_translations"):
            d = snap.docs.get(did)
            if d is not None and oh != sha256_text(d["text"]):
                mism.append(tid)
        out["translation_original_hash_mismatch"] = {"count": len(mism), "examples": mism[:MAX_EXAMPLES]}
        if mism:
            issues.add("LOW", "TRANSLATION_ORIGINAL_HASH_MISMATCH",
                       "translations whose original_text_hash != sha256(document.text)", len(mism), mism)

    if snap.bad_appearance_json:
        issues.add("MEDIUM", "APPEARANCE_METADATA_JSON_INVALID", "appearances with unparseable metadata JSON",
                   len(snap.bad_appearance_json), snap.bad_appearance_json)
    out["appearance_metadata_invalid_json"] = snap.bad_appearance_json[:MAX_EXAMPLES]
    return out


# --------------------------------------------------------------------------------------
# Section 3: content hashes
# --------------------------------------------------------------------------------------

_BRIEFING_RE = re.compile(r"#(\d+)\s*$")
_COORD_RE = re.compile(r"\[DEMO #(\d+)\]")
_NOISE_RE = re.compile(r"\[SYNTHETIC / DEMO DATA #(\d+)\]")


def synthetic_hash_candidates(d: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Reproduce scripts/seed_demo_data.py hashing schemes for a synthetic document."""
    ts = parse_ts(d.get("publication_timestamp"))
    if ts is None:
        return []
    isos = [ts.isoformat(), ts.replace(tzinfo=None).isoformat()]
    text, out = d.get("text") or "", []
    for iso in isos:
        m = _BRIEFING_RE.search(d.get("title") or "")
        if m:
            out.append(("narrative: sha256(f'{text}_{counter}_{pub_ts.isoformat()}')", f"{text}_{m.group(1)}_{iso}"))
        m = _COORD_RE.search(text)
        if m:
            out.append(("coordinated: sha256(f'coord_{i}_{author}_{pub_ts.isoformat()}')",
                        f"coord_{m.group(1)}_{d.get('author')}_{iso}"))
        m = _NOISE_RE.search(text)
        if m:
            out.append(("noise: sha256(f'noise_{counter}_{pub_ts.isoformat()}')", f"noise_{m.group(1)}_{iso}"))
    return out


def content_hash_checks(snap: Snapshot, issues: Issues) -> Dict[str, Any]:
    cats = Counter()
    synthetic_schemes = Counter()
    mismatches, synth_unexplained = [], []
    for d in snap.docs.values():
        stored = d["content_hash"]
        plain = sha256_text(d["text"])
        if snap.is_synthetic_doc(d):
            if plain == stored:
                cats["synthetic: sha256(text) match"] += 1
                continue
            hit = next((label for label, cand in synthetic_hash_candidates(d) if sha256_text(cand) == stored), None)
            if hit:
                cats["synthetic: seeder scheme verified"] += 1
                synthetic_schemes[hit] += 1
            else:
                cats["synthetic: UNEXPLAINED mismatch"] += 1
                synth_unexplained.append(d["id"])
            continue
        if plain == stored:
            cats["non-synthetic: match"] += 1
        elif sha256_text((d["text"] or "").strip()) == stored:
            cats["non-synthetic: mismatch (matches stripped text)"] += 1
            mismatches.append({"id": d["id"], "category": "whitespace", "title": truncate(d.get("title"))})
        elif not re.fullmatch(r"[0-9a-f]{64}", stored or ""):
            cats["non-synthetic: mismatch (stored value not a sha256 hex digest)"] += 1
            mismatches.append({"id": d["id"], "category": "malformed_hash", "title": truncate(d.get("title"))})
        else:
            cats["non-synthetic: MISMATCH"] += 1
            mismatches.append({"id": d["id"], "category": "text_changed_or_foreign_hash",
                               "title": truncate(d.get("title"))})
    if mismatches:
        issues.add("HIGH", "CONTENT_HASH_MISMATCH",
                   "non-synthetic documents whose content_hash != sha256(text)", len(mismatches),
                   [m["id"] for m in mismatches])
    if synth_unexplained:
        issues.add("LOW", "SYNTHETIC_HASH_UNEXPLAINED",
                   "synthetic documents whose hash matches neither sha256(text) nor the seeder schemes",
                   len(synth_unexplained), synth_unexplained)

    by_hash = defaultdict(list)
    by_text = defaultdict(list)
    for d in snap.docs.values():
        by_hash[d["content_hash"]].append(d["id"])
        by_text[d["text"]].append(d["id"])
    hash_collisions = {h: ids for h, ids in by_hash.items() if len(ids) > 1}
    dup_text_groups = [ids for ids in by_text.values() if len(ids) > 1]
    dup_nonsyn = [sorted(ids) for ids in dup_text_groups
                  if not any(snap.is_synthetic_doc(snap.docs[i]) for i in ids)]
    dup_syn = [ids for ids in dup_text_groups if all(snap.is_synthetic_doc(snap.docs[i]) for i in ids)]
    if hash_collisions:
        issues.add("CRITICAL", "CONTENT_HASH_COLLISION", "multiple documents share one content_hash",
                   len(hash_collisions), list(hash_collisions))
    if dup_nonsyn:
        issues.add("MEDIUM", "DUPLICATE_CANONICAL_TEXT_NONSYNTHETIC",
                   "non-synthetic documents with identical text but different hashes (dedup bypassed)",
                   len(dup_nonsyn), dup_nonsyn)
    return {
        "documents_checked": len(snap.docs),
        "categories": dict(cats),
        "synthetic_scheme_breakdown": dict(synthetic_schemes),
        "non_synthetic_mismatches": mismatches[:MAX_EXAMPLES],
        "non_synthetic_mismatch_count": len(mismatches),
        "synthetic_unexplained": synth_unexplained[:MAX_EXAMPLES],
        "same_hash_collisions": hash_collisions,
        "duplicate_text_groups_total": len(dup_text_groups),
        "duplicate_text_groups_synthetic_only": len(dup_syn),
        "duplicate_text_docs_synthetic_only": sum(len(g) for g in dup_syn),
        "duplicate_text_groups_non_synthetic": dup_nonsyn[:MAX_EXAMPLES],
        "duplicate_text_groups_mixed": len(dup_text_groups) - len(dup_syn) - len(dup_nonsyn),
    }


# --------------------------------------------------------------------------------------
# Section 4/5: scoping, contamination, auto-registered evidence
# --------------------------------------------------------------------------------------

def scoping_checks(snap: Snapshot, issues: Issues, findings_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    per = {}
    for inv_id, inv in sorted(snap.investigations.items()):
        ev_docs, ap_docs = snap.scope_doc_ids(inv_id)
        all_docs = ev_docs | ap_docs
        syn = {i for i in all_docs if i in snap.docs and snap.is_synthetic_doc(snap.docs[i])}
        missing = {i for i in all_docs if i not in snap.docs}
        inv_syn = snap.is_synthetic_inv(inv)
        fnd = [f for f in snap.findings if f["investigation_id"] == inv_id]
        evs = [e for e in snap.evidence if e.get("investigation_id") == inv_id]
        ev_syn_docs = sorted({e["evidence_id"] for e in evs if e.get("document_id") in snap.docs
                              and snap.is_synthetic_doc(snap.docs[e["document_id"]])})
        per[inv_id] = {
            "title": truncate(inv.get("title")),
            "is_synthetic_investigation": inv_syn,
            "evidence_count": len(evs),
            "findings_total": len(fnd),
            "findings_validated": sum(1 for f in fnd if f.get("analyst_validated")),
            "findings_unvalidated": sum(1 for f in fnd if not f.get("analyst_validated")),
            "docs_in_scope_total": len(all_docs),
            "docs_via_evidence": len(ev_docs),
            "docs_via_appearance_metadata": len(ap_docs),
            "docs_synthetic": len(syn),
            "docs_non_synthetic": len(all_docs - syn - missing),
            "docs_missing": sorted(missing),
            "evidence_tokens_on_synthetic_docs": ev_syn_docs,
        }
        if not inv_syn and syn:
            issues.add("HIGH", "SYNTHETIC_DOCS_IN_OPERATIONAL_CASE",
                       f"investigation {inv_id} (non-synthetic) has {len(syn)} synthetic documents in scope",
                       len(syn), sorted(syn))
        if inv_syn and (all_docs - syn - missing):
            n = len(all_docs - syn - missing)
            issues.add("MEDIUM", "REAL_DOCS_IN_SYNTHETIC_CASE",
                       f"investigation {inv_id} is a SYNTHETIC test fixture but has {n} non-synthetic "
                       "(publicly collected) documents in scope", n, sorted(all_docs - syn - missing))
    cross = [{"finding_id": f["finding_id"], "finding_investigation_id": f["investigation_id"],
              "cited": f["cross_investigation"]} for f in findings_rows if f["cross_investigation"]]
    unscoped_inv_meta = Counter()
    for a in snap.appearances:
        for i in snap.appearance_inv_ids(a):
            if i not in snap.investigations:
                unscoped_inv_meta[str(i)] += 1
    if unscoped_inv_meta:
        issues.add("MEDIUM", "APPEARANCE_REFERS_TO_MISSING_INVESTIGATION",
                   "appearance metadata references investigation ids that do not exist",
                   sum(unscoped_inv_meta.values()), list(unscoped_inv_meta))
    return {"per_investigation": per, "cross_investigation_citations": cross,
            "appearance_metadata_missing_investigations": dict(unscoped_inv_meta)}


def auto_registered_evidence(snap: Snapshot, issues: Issues) -> Dict[str, Any]:
    cited = defaultdict(list)
    for f in snap.findings:
        toks, _ = load_json(f.get("evidence_ids_json"))
        for t in toks if isinstance(toks, list) else []:
            cited[t].append(f["id"])
    det_cited = defaultdict(list)
    if has(snap.conn, "detections", "evidence_ids_json"):
        for did, raw in snap.conn.execute("SELECT id, evidence_ids_json FROM detections"):
            toks, _ = load_json(raw)
            for t in toks if isinstance(toks, list) else []:
                det_cited[t].append(did)
    rows = []
    for e in snap.evidence:
        if (e.get("analyst_notes") or "").startswith("Auto-registered"):
            d = snap.docs.get(e.get("document_id"))
            rows.append({
                "token": e["evidence_id"], "evidence_pk": e["id"], "document_id": e.get("document_id"),
                "investigation_id": e.get("investigation_id"), "collected_at": e.get("collected_at"),
                "doc_synthetic": snap.is_synthetic_doc(d) if d else None,
                "token_matches_document_id": token_number(e["evidence_id"]) == e.get("document_id"),
                "cited_by_findings": cited.get(e["evidence_id"], []),
                "cited_by_detections": det_cited.get(e["evidence_id"], []),
            })
    if rows:
        issues.add("MEDIUM", "AUTO_REGISTERED_EVIDENCE",
                   "evidence rows implicitly created by the AI context builder (not analyst-curated)",
                   len(rows), [r["token"] for r in rows])
        c = [r for r in rows if r["cited_by_findings"]]
        if c:
            issues.add("HIGH", "FINDING_CITES_AUTO_REGISTERED_EVIDENCE",
                       "findings cite auto-registered (non-curated) evidence", len(c), [r["token"] for r in c])
    return {"count": len(rows), "attached_to_investigation": sum(1 for r in rows if r["investigation_id"]),
            "cited_by_any_finding": sum(1 for r in rows if r["cited_by_findings"]), "rows": rows}


# --------------------------------------------------------------------------------------
# Section 6: collection runs
# --------------------------------------------------------------------------------------

def _neighbor_query(snap: Snapshot, app: Dict[str, Any], tagged_ids: Set[int]) -> Dict[str, Any]:
    ts = parse_ts(app["collection_timestamp"])
    qs = Counter()
    for other in snap.appearances:
        if other["id"] in tagged_ids or abs(other["id"] - app["id"]) > 25:
            continue
        ots = parse_ts(other["collection_timestamp"])
        if ts and ots and abs((ots - ts).total_seconds()) <= 1.0 and not snap.appearance_run_ids(other):
            qs[other["meta"].get("query")] += 1
    if not qs:
        return {"inferred_original_query": None, "batch_support": 0}
    q, n = qs.most_common(1)[0]
    return {"inferred_original_query": q, "batch_support": f"{n}/{sum(qs.values())}"}


def collection_run_checks(snap: Snapshot, issues: Issues, baseline: Optional[Snapshot]) -> Dict[str, Any]:
    conn = snap.conn
    if not has(conn, "collection_runs", "run_id"):
        return {"present": False}
    cols = columns(conn, "collection_runs")
    runs = [dict(zip(cols, r)) for r in conn.execute("SELECT * FROM collection_runs ORDER BY id")]
    jobs = {}
    if has(conn, "collection_jobs", "id"):
        jcols = columns(conn, "collection_jobs")
        jobs = {r[0]: dict(zip(jcols, r)) for r in conn.execute("SELECT * FROM collection_jobs")}
    out_runs = []
    for run in runs:
        rid = run["run_id"]
        raw, ok = load_json(run.get("errors_json"))
        audit = raw.get("audit_metadata", {}) if isinstance(raw, dict) else {}
        errors = raw.get("errors", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        start, end = parse_ts(run.get("started_at")), parse_ts(run.get("completed_at"))
        job = jobs.get(run.get("job_id"))
        inv_id = (job or {}).get("investigation_id") or audit.get("investigation_id")
        identity: Dict[str, Any] = {}
        if audit and "records_discovered" in audit:
            parts = [audit.get("records_ingested_new", 0), audit.get("records_deduplicated", 0),
                     audit.get("records_rejected", 0), audit.get("records_unprocessed_due_to_limit", 0)]
            identity = {
                "formula": "discovered == new + deduplicated + rejected + unprocessed_due_to_limit",
                "lhs": audit["records_discovered"], "rhs": sum(parts), "holds": audit["records_discovered"] == sum(parts),
                "columns_match_audit": {
                    "items_discovered": run["items_discovered"] == audit.get("records_discovered"),
                    "items_new": run["items_new"] == audit.get("records_ingested_new"),
                    "items_duplicate": run["items_duplicate"] == audit.get("records_deduplicated"),
                    "items_failed": run["items_failed"] == audit.get("records_rejected"),
                },
            }
        else:
            identity = {
                "formula": "legacy row (no audit_metadata): discovered vs new + duplicate (+ failed)",
                "lhs": run["items_discovered"],
                "new_plus_duplicate": run["items_new"] + run["items_duplicate"],
                "new_plus_duplicate_plus_failed": run["items_new"] + run["items_duplicate"] + run["items_failed"],
                "holds": run["items_discovered"] in (run["items_new"] + run["items_duplicate"],
                                                     run["items_new"] + run["items_duplicate"] + run["items_failed"]),
                "note": "items_failed semantics ambiguous in legacy rows (request-level errors are also counted)",
                "provider_errors_logged": len(errors),
            }
        if not identity["holds"]:
            issues.add("HIGH", "COLLECTION_RUN_METRIC_IDENTITY_VIOLATED",
                       f"run {rid}: discovered count does not reconcile ({identity})", 1, [rid])
        if identity.get("columns_match_audit") and not all(identity["columns_match_audit"].values()):
            issues.add("MEDIUM", "COLLECTION_RUN_COLUMNS_DISAGREE_WITH_AUDIT",
                       f"run {rid}: collection_runs columns disagree with audit_metadata", 1, [rid])

        tagged = [a for a in snap.appearances if rid in snap.appearance_run_ids(a)]
        tagged_ids = {a["id"] for a in tagged}
        in_window = lambda ts: bool(start and end and ts and start <= ts <= end)  # noqa: E731
        new_apps, pre_apps = [], []
        for a in tagged:
            d = snap.docs.get(a["document_id"])
            doc_ts = parse_ts(d.get("collection_timestamp")) if d else None
            (new_apps if in_window(doc_ts) else pre_apps).append(a)
        window_docs = [d for d in snap.docs.values() if in_window(parse_ts(d.get("collection_timestamp")))]
        window_apps = [a for a in snap.appearances if in_window(parse_ts(a["collection_timestamp"]))]
        new_doc_ids = sorted({a["document_id"] for a in new_apps})
        untagged_window_docs = sorted({d["id"] for d in window_docs} - set(new_doc_ids))
        snippet = Counter(str(a["meta"].get("is_snippet_only")) for a in new_apps)
        window_doc_set = {d["id"] for d in window_docs}
        window_doc_inv = Counter()
        window_doc_query = Counter()
        for a in snap.appearances:
            if a["document_id"] in window_doc_set:
                window_doc_inv[str(sorted(snap.appearance_inv_ids(a)))] += 1
                window_doc_query[str(a["meta"].get("query"))] += 1

        # Evidence / findings related to this run
        run_doc_ids = {a["document_id"] for a in tagged}
        ev_in_window = [e["evidence_id"] for e in snap.evidence if in_window(parse_ts(e.get("collected_at")))]
        ev_on_new_docs = [{"token": e["evidence_id"], "document_id": e["document_id"],
                           "collected_at": e.get("collected_at"), "investigation_id": e.get("investigation_id"),
                           "notes": truncate(e.get("analyst_notes"), 80)}
                          for e in snap.evidence if e.get("document_id") in set(new_doc_ids)]
        ev_on_pre_docs = [e["evidence_id"] for e in snap.evidence
                          if e.get("document_id") in (run_doc_ids - set(new_doc_ids))]
        f_in_window = [f["id"] for f in snap.findings if in_window(parse_ts(f.get("created_at")))]
        tokens_new = {e["token"] for e in ev_on_new_docs}
        f_citing_new = [f["id"] for f in snap.findings
                        if set((load_json(f.get("evidence_ids_json"))[0] or [])) & tokens_new]

        # Pre-existing appearances altered by duplicate reconciliation
        altered = []
        for a in pre_apps:
            keys = list(a["meta"].keys())
            marker = keys.index("investigation_ids") if "investigation_ids" in keys else len(keys)
            added = [k for k in keys[marker:] if k in ("investigation_ids", "run_ids", "run_id", "feed_url",
                                                       "query", "collection_provider", "investigation_id")]
            pre_keys_overwritable = [k for k in keys[:marker] if k in ("query", "feed_url", "collection_provider",
                                                                       "run_id")]
            entry = {
                "appearance_id": a["id"], "document_id": a["document_id"],
                "appearance_collection_timestamp": a["collection_timestamp"],
                "current": {k: a["meta"].get(k) for k in ("query", "run_id", "run_ids", "investigation_id",
                                                          "investigation_ids", "feed_url", "collection_provider")},
                "keys_added_by_reconcile_INFERRED": added,
                "preexisting_keys_possibly_overwritten_INFERRED": pre_keys_overwritable,
                "prior_run_id_present_INFERRED": isinstance(a["meta"].get("run_ids"), list)
                and len(a["meta"]["run_ids"]) > 1,
            }
            entry.update(_neighbor_query(snap, a, tagged_ids))
            entry["query_overwrite_suspected"] = bool(
                entry["inferred_original_query"] and entry["inferred_original_query"] != a["meta"].get("query"))
            if baseline is not None:
                base_app = next((b for b in baseline.appearances if b["id"] == a["id"]), None)
                if base_app is None:
                    entry["baseline_diff"] = "appearance id not present in baseline"
                else:
                    bm, cm = base_app["meta"], a["meta"]
                    entry["baseline_diff"] = {k: {"before": bm.get(k), "after": cm.get(k)}
                                              for k in sorted(set(bm) | set(cm)) if bm.get(k) != cm.get(k)}
            altered.append(entry)
        suspected = [e for e in altered if e["query_overwrite_suspected"]]
        if suspected:
            issues.add("MEDIUM", "DEDUP_RECONCILE_OVERWROTE_APPEARANCE_PROVENANCE",
                       f"run {rid}: {len(pre_apps)} pre-existing appearances were rewritten by duplicate "
                       f"reconciliation; scalar 'query' appears overwritten on {len(suspected)} (original value "
                       "not recoverable from any pre-run snapshot)", len(suspected),
                       [e["appearance_id"] for e in suspected])
        baseline_note = None
        if baseline is None:
            baseline_note = "no baseline supplied"
        elif "document_appearances" not in baseline.tables:
            baseline_note = ("baseline DB has no document_appearances table; a per-appearance metadata diff is "
                             "impossible from that snapshot")
        out_runs.append({
            "pk": run["id"], "run_id": rid, "job_id": run.get("job_id"),
            "job": {k: (job or {}).get(k) for k in ("name", "investigation_id", "queries_json", "status")} if job else None,
            "investigation_id_resolved": inv_id,
            "status": run.get("status"), "started_at": run.get("started_at"), "completed_at": run.get("completed_at"),
            "duration_seconds": run.get("duration_seconds"),
            "providers_attempted": load_json(run.get("providers_attempted_json"))[0],
            "items_discovered": run["items_discovered"], "items_new": run["items_new"],
            "items_duplicate": run["items_duplicate"], "items_failed": run["items_failed"],
            "errors_json_format": "dict{errors,audit_metadata}" if isinstance(raw, dict) else "legacy list",
            "errors_logged": [{k: truncate(v, 100) for k, v in e.items()} for e in errors[:10]]
            if errors and isinstance(errors[0], dict) else errors[:10],
            "audit_metadata": audit,
            "identity": identity,
            "data": {
                "appearances_tagged_with_run": len(tagged),
                "tagged_appearances_new_docs": len(new_apps),
                "tagged_appearances_preexisting_docs": len(pre_apps),
                "new_document_ids": new_doc_ids,
                "documents_created_in_run_window": len(window_docs),
                "documents_created_in_window_without_run_tag": untagged_window_docs,
                "window_documents_appearance_investigation_ids": dict(window_doc_inv),
                "window_documents_appearance_queries": dict(window_doc_query),
                "appearances_created_in_run_window": len(window_apps),
                "new_docs_is_snippet_only": dict(snippet),
                "new_docs_investigation_ids": sorted({str(sorted(snap.appearance_inv_ids(a))) for a in new_apps}),
                "evidence_created_in_run_window": ev_in_window,
                "findings_created_in_run_window": f_in_window,
                "evidence_on_new_docs_any_time": ev_on_new_docs,
                "evidence_on_preexisting_tagged_docs": ev_on_pre_docs,
                "findings_citing_evidence_on_new_docs": f_citing_new,
            },
            "preexisting_appearances_altered": altered,
            "baseline_note": baseline_note,
        })
        if len(new_apps) != run["items_new"] and audit:
            issues.add("HIGH", "COLLECTION_RUN_NEW_COUNT_MISMATCH",
                       f"run {rid}: items_new={run['items_new']} but {len(new_apps)} run-tagged new documents found",
                       1, [rid])
        if audit and len(pre_apps) != run["items_duplicate"]:
            issues.add("MEDIUM", "COLLECTION_RUN_DUP_COUNT_MISMATCH",
                       f"run {rid}: items_duplicate={run['items_duplicate']} but {len(pre_apps)} run-tagged "
                       "pre-existing appearances found", 1, [rid])
    legacy = [r["run_id"] for r in out_runs if r["errors_json_format"] == "legacy list"]
    if legacy:
        issues.add("LOW", "COLLECTION_RUN_LEGACY_NO_AUDIT_METADATA",
                   "collection runs without audit_metadata (no investigation/operator; appearances not run-tagged)",
                   len(legacy), legacy)
    return {"present": True, "runs": out_runs}


def verify_run_claims(run_report: Dict[str, Any], claims: Dict[str, Any]) -> List[Dict[str, Any]]:
    d = run_report["data"]
    a = run_report["audit_metadata"]
    snippet_vals = d["new_docs_is_snippet_only"]
    ev_created = d["evidence_created_in_run_window"]
    later_ev = d["evidence_on_new_docs_any_time"]
    actual = {
        "collection_run_pk": (run_report["pk"], "collection_runs.id"),
        "investigation_id": (run_report["investigation_id_resolved"],
                             "collection_jobs.investigation_id / audit_metadata.investigation_id; new appearances "
                             f"investigation_ids={d['new_docs_investigation_ids']}"),
        "status": (run_report["status"], "collection_runs.status"),
        "items_discovered": (run_report["items_discovered"],
                             f"collection_runs.items_discovered; audit.records_discovered={a.get('records_discovered')}"),
        "new_canonical_documents": (run_report["items_new"],
                                    f"items_new; data: {d['tagged_appearances_new_docs']} run-tagged docs created in "
                                    f"run window, {d['documents_created_in_run_window']} docs total in window"),
        "duplicates_reconciled": (run_report["items_duplicate"],
                                  f"items_duplicate; data: {d['tagged_appearances_preexisting_docs']} pre-existing "
                                  "appearances carry this run_id"),
        "rejected": (a.get("records_rejected"), f"audit.records_rejected; items_failed={run_report['items_failed']}"),
        "unprocessed_due_to_limit": (a.get("records_unprocessed_due_to_limit"),
                                     "audit.records_unprocessed_due_to_limit"),
        "limit_reached": (a.get("limit_reached"), f"audit.limit_reached; max_new_documents={a.get('max_new_documents')}"),
        "new_items_snippet_only": (snippet_vals == {"True": d["tagged_appearances_new_docs"]} and bool(snippet_vals),
                                   f"appearance metadata is_snippet_only distribution {snippet_vals}"),
        "no_evidence_or_findings_auto_created": (
            not ev_created and not d["findings_created_in_run_window"],
            f"evidence in window={ev_created}, findings in window={d['findings_created_in_run_window']}; "
            f"evidence on run docs created later={[(e['token'], e['collected_at']) for e in later_ev]}"),
    }
    rows = []
    for k, claimed in claims.items():
        val, ev = actual.get(k, (None, "not derivable"))
        status = "VERIFIED" if val == claimed else "CONTRADICTED"
        if k == "no_evidence_or_findings_auto_created" and val and later_ev:
            status = "VERIFIED (within run window) — but see later auto-registered evidence"
        rows.append({"claim": k, "claimed": claimed, "verified_value": val, "status": status, "evidence": ev})
    identity = run_report["identity"]
    rows.append({"claim": "identity discovered == new + duplicates + rejected + unprocessed",
                 "claimed": True, "verified_value": identity.get("holds"),
                 "status": "VERIFIED" if identity.get("holds") else "CONTRADICTED",
                 "evidence": f"{identity.get('lhs')} vs {identity.get('rhs')}"})
    return rows


def doc_title_checks(snap: Snapshot, claims: Dict[int, str]) -> List[Dict[str, Any]]:
    rows = []
    for doc_id, claimed in claims.items():
        d = snap.docs.get(doc_id)
        if not d:
            rows.append({"document_id": doc_id, "exists": False, "claimed_title": claimed})
            continue
        src = snap.sources.get(d.get("source_id")) or {}
        apps = [a for a in snap.appearances if a["document_id"] == doc_id]
        rows.append({
            "document_id": doc_id, "exists": True, "claimed_title": claimed, "stored_title": d.get("title"),
            "exact_match": d.get("title") == claimed, "source_id": d.get("source_id"),
            "source_name": src.get("name"), "source_type": src.get("source_type"), "platform": d.get("platform"),
            "author": d.get("author"), "publication_timestamp": d.get("publication_timestamp"),
            "collection_timestamp": d.get("collection_timestamp"), "text_length": len(d.get("text") or ""),
            "text_excerpt": truncate(d.get("text"), 120),
            "appearances": [{"id": a["id"], "feed_url": a["meta"].get("feed_url"), "run_id": a["meta"].get("run_id"),
                             "is_snippet_only": a["meta"].get("is_snippet_only"),
                             "raw_title": a["meta"].get("raw_title")} for a in apps],
        })
    return rows


# --------------------------------------------------------------------------------------
# Section 7: dashboard metric inputs
# --------------------------------------------------------------------------------------

def dashboard_metrics(snap: Snapshot) -> Dict[str, Any]:
    conn = snap.conn
    if not has(conn, "documents", "id"):
        return {"available": False}
    total_docs = len(snap.docs)
    operational = conn.execute(
        """SELECT COUNT(*) FROM documents d LEFT JOIN sources s ON d.source_id = s.id
           WHERE d.platform NOT LIKE 'synth_%'
             AND (s.source_type IS NULL OR s.source_type != 'synthetic_social')
             AND (s.name IS NULL OR s.name NOT LIKE '%SYNTHETIC%')
             AND (d.url IS NULL OR d.url NOT LIKE '%.synth%')
             AND d.text NOT LIKE '%[SYNTHETIC DATA]%'
             AND d.text NOT LIKE '%[SYNTHETIC / DEMO DATA%'"""
    ).fetchone()[0] if has(conn, "sources", "source_type") else None
    python_nonsyn = sum(1 for d in snap.docs.values() if not snap.is_synthetic_doc(d))
    per_inv = {}
    for inv_id, inv in sorted(snap.investigations.items()):
        ev_docs, ap_docs = snap.scope_doc_ids(inv_id)
        ids = [i for i in ev_docs | ap_docs if i in snap.docs]
        inv_syn = snap.is_synthetic_inv(inv)
        docs = [snap.docs[i] for i in ids if inv_syn or not snap.is_synthetic_doc(snap.docs[i])]
        pubs = set()
        for d in docs:
            src = snap.sources.get(d.get("source_id"))
            if src and src.get("name"):
                pubs.add(src["name"])
            elif d.get("author") and d["author"] != "unknown":
                pubs.add(d["author"])
            elif d.get("platform"):
                pubs.add(d["platform"])
        fnd = [f for f in snap.findings if f["investigation_id"] == inv_id]
        val = sum(1 for f in fnd if f.get("analyst_validated"))
        per_inv[inv_id] = {
            "case_evidence": sum(1 for e in snap.evidence if e.get("investigation_id") == inv_id),
            "case_documents": len(docs), "case_publishers": len(pubs),
            "analytic_findings": len(fnd), "human_validated": val, "pending_review": len(fnd) - val,
        }
    runs = {}
    if has(conn, "collection_runs", "items_discovered"):
        r = conn.execute("SELECT COUNT(*), SUM(items_discovered), SUM(items_new), SUM(items_duplicate), "
                         "SUM(items_failed) FROM collection_runs").fetchone()
        runs = {"runs": r[0], "discovered": r[1], "new": r[2], "duplicate": r[3], "failed": r[4],
                "by_status": dict(conn.execute("SELECT status, COUNT(*) FROM collection_runs GROUP BY status").fetchall())}
    total_f = len(snap.findings)
    total_v = sum(1 for f in snap.findings if f.get("analyst_validated"))
    return {
        "available": True,
        "global": {
            "total_documents": total_docs, "operational_documents_dashboard_sql": operational,
            "synthetic_documents_dashboard": (total_docs - operational) if operational is not None else None,
            "non_synthetic_documents_python_classifier": python_nonsyn,
            "dashboard_vs_python_classifier_agree": operational == python_nonsyn,
            "distinct_publishers_all_sources": len(snap.sources),
            "non_synthetic_sources": sum(1 for s in snap.sources.values() if s.get("source_type") != "synthetic_social"),
            "catalog_evidence": len(snap.evidence),
            "analytic_findings": total_f, "human_validated": total_v, "pending_review": total_f - total_v,
        },
        "per_investigation": per_inv,
        "collection_runs": runs,
        "note": "Home 'Distinct Publishers' (no active case) shows the count of ALL sources rows, synthetic included.",
    }


# --------------------------------------------------------------------------------------
# Section 8: comparison against an older snapshot
# --------------------------------------------------------------------------------------

def compare_snapshots(base: Snapshot, cur: Snapshot) -> Dict[str, Any]:
    bc, cc = row_counts(base.conn), row_counts(cur.conn)
    deltas = {t: {"baseline": bc.get(t), "current": cc.get(t),
                  "delta": (cc.get(t) or 0) - (bc.get(t) or 0)} for t in sorted(set(bc) | set(cc))}
    bh = {d["content_hash"]: i for i, d in base.docs.items()}
    ch = {d["content_hash"]: i for i, d in cur.docs.items()}
    same_id_same_hash = sum(1 for i, d in cur.docs.items() if i in base.docs and base.docs[i]["content_hash"] == d["content_hash"])
    btexts, ctexts = {d["text"] for d in base.docs.values()}, {d["text"] for d in cur.docs.values()}
    inv_changes = []
    for i in sorted(set(base.investigations) | set(cur.investigations)):
        b, c = base.investigations.get(i), cur.investigations.get(i)
        inv_changes.append({"id": i, "baseline_title": truncate(b and b.get("title")),
                            "current_title": truncate(c and c.get("title")),
                            "baseline_created_at": b and b.get("created_at"), "current_created_at": c and c.get("created_at"),
                            "same": bool(b and c and b.get("title") == c.get("title") and b.get("created_at") == c.get("created_at"))})
    bt = {e["evidence_id"]: e for e in base.evidence}
    ct = {e["evidence_id"]: e for e in cur.evidence}
    remapped = [{"token": t, "baseline_document_id": bt[t].get("document_id"), "current_document_id": ct[t].get("document_id"),
                 "baseline_investigation_id": bt[t].get("investigation_id"), "current_investigation_id": ct[t].get("investigation_id")}
                for t in sorted(set(bt) & set(ct))
                if (bt[t].get("document_id"), bt[t].get("investigation_id")) != (ct[t].get("document_id"), ct[t].get("investigation_id"))]
    bf = {f["id"]: f for f in base.findings}
    cf = {f["id"]: f for f in cur.findings}
    fchg = [{"id": i, "baseline": {"inv": bf[i]["investigation_id"], "tokens": bf[i].get("evidence_ids_json"),
                                   "validated": bf[i].get("analyst_validated")},
             "current": {"inv": cf[i]["investigation_id"], "tokens": cf[i].get("evidence_ids_json"),
                         "validated": cf[i].get("analyst_validated")}}
            for i in sorted(set(bf) & set(cf))
            if (bf[i]["investigation_id"], bf[i].get("evidence_ids_json"), bf[i].get("analyst_validated"))
            != (cf[i]["investigation_id"], cf[i].get("evidence_ids_json"), cf[i].get("analyst_validated"))]
    bplat = Counter(d.get("platform") for d in base.docs.values())
    cplat = Counter(d.get("platform") for d in cur.docs.values())
    return {
        "row_count_deltas": deltas,
        "tables_only_in_current": sorted(set(cc) - set(bc)),
        "tables_only_in_baseline": sorted(set(bc) - set(cc)),
        "documents": {
            "baseline": len(base.docs), "current": len(cur.docs),
            "content_hashes_in_common": len(set(bh) & set(ch)),
            "hashes_only_in_current": len(set(ch) - set(bh)), "hashes_only_in_baseline": len(set(bh) - set(ch)),
            "same_id_same_hash": same_id_same_hash,
            "distinct_texts_in_common": len(btexts & ctexts),
            "platform_counts_baseline": dict(bplat), "platform_counts_current": dict(cplat),
            "lineage_assessment": (
                "current is NOT an incremental descendant of baseline (no shared content hashes; ids reused for "
                "re-seeded content)" if not (set(bh) & set(ch)) and base.docs and cur.docs else
                "content hashes shared"),
        },
        "investigations": inv_changes,
        "evidence": {"baseline": len(bt), "current": len(ct), "tokens_added": sorted(set(ct) - set(bt)),
                     "tokens_removed": sorted(set(bt) - set(ct)), "tokens_remapped": remapped},
        "findings": {"baseline": len(bf), "current": len(cf), "ids_added": sorted(set(cf) - set(bf)),
                     "ids_removed": sorted(set(bf) - set(cf)), "changed": fchg},
    }


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------

def audit_database(path: Path, expected_schema: Optional[Dict[str, Any]],
                   baseline_snapshot: Optional[Snapshot] = None,
                   run_claims: Optional[Dict[str, Dict[str, Any]]] = None,
                   title_claims: Optional[Dict[int, str]] = None) -> Dict[str, Any]:
    issues = Issues()
    report: Dict[str, Any] = {"file": file_metadata(path)}
    conn = connect_immutable(path)
    try:
        report["engine"] = engine_checks(conn)
        if report["engine"]["integrity_check"] != "ok":
            issues.add("CRITICAL", "INTEGRITY_CHECK_FAILED", "PRAGMA integrity_check reported problems",
                       len(report["engine"]["integrity_check"]), report["engine"]["integrity_check"])
        if report["engine"]["foreign_key_check_violations"]:
            issues.add("HIGH", "FOREIGN_KEY_CHECK_VIOLATIONS", "PRAGMA foreign_key_check violations",
                       report["engine"]["foreign_key_check_violations"],
                       report["engine"]["foreign_key_check_by_table_parent"])
        report["alembic"] = alembic_state(conn)
        if not report["alembic"]["at_head"]:
            issues.add("MEDIUM", "ALEMBIC_NOT_AT_HEAD",
                       f"alembic_version={report['alembic']['version_num']} repo heads={report['alembic']['repo_heads']}")
        report["schema"] = schema_diff(conn, expected_schema)
        if report["schema"].get("available") and not report["schema"]["clean"]:
            issues.add("MEDIUM", "SCHEMA_DRIFT", "schema differs from app/database/models.py",
                       len(report["schema"]["missing_tables"]) + len(report["schema"]["tables"]),
                       report["schema"]["missing_tables"] + list(report["schema"]["tables"]))
        report["row_counts"] = row_counts(conn)
        snap = Snapshot(conn)
        report["referential"] = referential_checks(snap, issues)
        report["content_hash"] = content_hash_checks(snap, issues)
        report["scoping"] = scoping_checks(snap, issues, report["referential"]["findings"])
        report["auto_registered_evidence"] = auto_registered_evidence(snap, issues)
        report["collection_runs"] = collection_run_checks(snap, issues, baseline_snapshot)
        report["run_claim_verification"] = {}
        for run in report["collection_runs"].get("runs", []):
            if run_claims and run["run_id"] in run_claims:
                rows = verify_run_claims(run, run_claims[run["run_id"]])
                report["run_claim_verification"][run["run_id"]] = rows
                bad = [r["claim"] for r in rows if r["status"] == "CONTRADICTED"]
                if bad:
                    issues.add("HIGH", "HISTORICAL_RUN_CLAIM_CONTRADICTED",
                               f"claims about {run['run_id']} contradicted by data", len(bad), bad)
        report["document_title_checks"] = doc_title_checks(snap, title_claims or {}) if snap.docs else []
        report["dashboard_metrics"] = dashboard_metrics(snap)
        report["issues"] = issues.sorted()
        report["issue_counts"] = dict(Counter(i["severity"] for i in issues.items))
    finally:
        conn.close()
    return report


def production_assessment(report: Dict[str, Any]) -> Dict[str, Any]:
    rc = report.get("row_counts", {})
    empties = {t: rc.get(t) for t in ("investigations", "documents", "evidence", "analytic_findings",
                                      "document_appearances", "sources")}
    return {"core_tables_empty": all((v or 0) == 0 for k, v in empties.items()
                                     if k in ("investigations", "documents", "evidence")),
            "core_counts": empties, "nonzero_tables": {t: c for t, c in rc.items() if c},
            "alembic_at_head": report.get("alembic", {}).get("at_head")}


def run_audit(db_paths: Sequence[Path], baseline: Optional[Path], primary: Optional[Path],
              production: Optional[Path]) -> Dict[str, Any]:
    db_paths = [Path(p).resolve() for p in db_paths]
    watch = sorted({*db_paths, *(p.resolve() for p in (baseline, primary) if p and Path(p).exists())})
    before = {str(p): {"sha256": sha256_file(p), "sidecars": _sidecar_state(p)} for p in watch}
    expected = load_expected_schema()
    base_conn = connect_immutable(baseline) if baseline and Path(baseline).exists() else None
    base_snap = Snapshot(base_conn) if base_conn else None
    result: Dict[str, Any] = {
        "tool": "scripts/db_integrity_audit.py",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "sqlite_library_version": sqlite3.sqlite_version,
        "python_version": sys.version.split()[0],
        "connection_mode": "file:<abs>?mode=ro&immutable=1 + PRAGMA query_only=ON",
        "expected_alembic_heads": expected_alembic_heads(),
        "databases": {},
    }
    try:
        for p in db_paths:
            try:
                is_primary = primary is not None and p == Path(primary).resolve()
                result["databases"][str(p)] = audit_database(
                    p, expected,
                    baseline_snapshot=base_snap if is_primary else None,
                    run_claims=HISTORICAL_RUN_CLAIMS if is_primary else None,
                    title_claims=DOC_TITLE_CLAIMS if is_primary else None,
                )
            except (ReadOnlyViolation, FileNotFoundError, sqlite3.DatabaseError) as exc:
                result["databases"][str(p)] = {"error": f"{type(exc).__name__}: {exc}"}
        if base_snap and primary and Path(primary).exists():
            pc = connect_immutable(primary)
            try:
                result["comparison"] = {"baseline": str(Path(baseline).resolve()), "current": str(Path(primary).resolve()),
                                        **compare_snapshots(base_snap, Snapshot(pc))}
            finally:
                pc.close()
        if production and str(Path(production).resolve()) in result["databases"]:
            rep = result["databases"][str(Path(production).resolve())]
            if "error" not in rep:
                result["production_assessment"] = production_assessment(rep)
    finally:
        if base_conn:
            base_conn.close()
    after = {str(p): {"sha256": sha256_file(p), "sidecars": _sidecar_state(p)} for p in watch}
    result["preservation"] = {
        "before": before, "after": after,
        "unchanged": all(before[k] == after[k] for k in before),
    }
    return result


def print_summary(result: Dict[str, Any]) -> None:
    w = print
    w("=" * 88)
    w(f"DB INTEGRITY AUDIT  {result['generated_at_utc']}  (read-only: {result['connection_mode']})")
    w("=" * 88)
    for path, rep in result["databases"].items():
        w(f"\n## {path}")
        if "error" in rep:
            w(f"   ERROR: {rep['error']}")
            continue
        f, e, a = rep["file"], rep["engine"], rep["alembic"]
        w(f"   size={f['size_bytes']} sha256={f['sha256'][:16]}… header_journal={f['header_journal_mode']} "
          f"pages={e['page_count']}x{e['page_size']}")
        w(f"   integrity_check={e['integrity_check']}  foreign_key_check violations={e['foreign_key_check_violations']}")
        w(f"   alembic={a['version_num']} at_head={a['at_head']}  schema_clean={rep['schema'].get('clean')}")
        rc = rep["row_counts"]
        w("   rows: " + ", ".join(f"{t}={c}" for t, c in rc.items()))
        ch = rep["content_hash"]["categories"]
        w(f"   content_hash: {ch}")
        dm = rep["dashboard_metrics"].get("global", {})
        if dm:
            w(f"   dashboard: total_docs={dm['total_documents']} operational={dm['operational_documents_dashboard_sql']} "
              f"evidence={dm['catalog_evidence']} findings={dm['analytic_findings']} validated={dm['human_validated']}")
        for rid, rows in rep.get("run_claim_verification", {}).items():
            w(f"   claims for {rid}:")
            for r in rows:
                w(f"     - {r['claim']}: claimed={r['claimed']} verified={r['verified_value']} -> {r['status']}")
        for t in rep.get("document_title_checks", []):
            w(f"   doc {t['document_id']} title exact_match={t.get('exact_match')} stored={t.get('stored_title')!r} "
              f"source={t.get('source_name')!r}")
        w(f"   issues: {rep['issue_counts']}")
        for i in rep["issues"]:
            w(f"     [{i['severity']}] {i['code']} x{i['count']}: {truncate(i['message'], 150)}")
    if "comparison" in result:
        c = result["comparison"]
        w("\n## comparison baseline -> current")
        w(f"   documents: {c['documents']['baseline']} -> {c['documents']['current']}; shared hashes="
          f"{c['documents']['content_hashes_in_common']}; {c['documents']['lineage_assessment']}")
        w(f"   evidence: {c['evidence']['baseline']} -> {c['evidence']['current']}; findings: "
          f"{c['findings']['baseline']} -> {c['findings']['current']}")
    if "production_assessment" in result:
        w(f"\n## production assessment: {result['production_assessment']}")
    w(f"\n## preservation: unchanged={result['preservation']['unchanged']}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", action="append", type=Path, help="database file to audit (repeatable)")
    ap.add_argument("--baseline", type=Path, default=None,
                    help="older snapshot to diff the primary DB against (default: data/odin.db.bak when auditing defaults)")
    ap.add_argument("--primary", type=Path, default=None,
                    help="DB that receives claim verification and baseline diff (default: data/odin.db, else first --db)")
    ap.add_argument("--json-out", type=Path, default=None, help="JSON output path (default docs/db_audit/audit_<UTC>.json)")
    args = ap.parse_args(argv)

    using_defaults = not args.db
    dbs = args.db or DEFAULT_DBS
    primary = args.primary or (DEFAULT_PRIMARY if using_defaults else dbs[0])
    baseline = args.baseline or (DEFAULT_BASELINE if using_defaults else None)
    production = DEFAULT_PRODUCTION if using_defaults else None

    out = args.json_out or (DEFAULT_JSON_DIR / f"audit_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json")
    protected = {Path(p).resolve() for p in [*dbs, *(x for x in (baseline, primary) if x)]}
    if out.resolve() in protected or any(str(out.resolve()).startswith(str(p) + "-") for p in protected):
        ap.error(f"--json-out {out} would overwrite an audited database or its sidecar")

    result = run_audit(dbs, baseline, primary, production)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    print_summary(result)
    print(f"\nJSON written to {out}")
    return 0 if result["preservation"]["unchanged"] else 2


if __name__ == "__main__":
    sys.exit(main())

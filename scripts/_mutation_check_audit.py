"""
Throw-away mutation harness for the audit-trail tests (kept in the repo so the check is reproducible).

Each mutation breaks ONE safeguard in a source file; the audit tests must then FAIL. The original file is restored from a
byte copy in a ``finally`` block, and its SHA-256 is verified afterwards.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"

MUTATIONS = [
    ("verify ignores prev_hash linkage", "app/core/audit.py",
     "            if prev_hash != prev:\n", "            if False:\n"),
    ("verify ignores entry content", "app/core/audit.py",
     "            if _hash(prev, seq, ts, actor, action, target, outcome, details) != entry_hash:\n", "            if False:\n"),
    ("verify ignores sequence gaps", "app/core/audit.py",
     "            if seq != expected_seq:\n", "            if False:\n"),
    ("details are not redacted", "app/core/audit.py",
     "clean[str(k)] = redact_text(str(v))[:MAX_DETAIL_CHARS]", "clean[str(k)] = str(v)"),
    ("audit failures are swallowed even when strict", "app/core/audit.py",
     "        if strict:\n            raise\n", "        if False:\n            raise\n"),
    ("authorization denial not audited", "app/investigations/access.py",
     "        audit.record_default(\n            \"authz.denied\"", "        (lambda *a, **k: None)(\n            \"authz.denied\""),
    ("successful login not audited", "app/auth/service.py",
     "        audit.record_default(\"auth.login\", actor=clean_user, outcome=\"ok\"", "        (lambda *a, **k: None)(\"auth.login\", actor=clean_user, outcome=\"ok\""),
    ("logout not audited", "app/auth/service.py",
     "        audit.record_default(\"auth.logout\"", "        (lambda *a, **k: None)(\"auth.logout\""),
    ("lockout not audited", "app/auth/service.py",
     "        audit.record_default(\"auth.login\", actor=actor, outcome=outcome, details={\"remaining_s\": remaining})",
     "        (lambda *a, **k: None)(\"auth.login\", actor=actor, outcome=outcome, details={\"remaining_s\": remaining})"),
    ("evidence mint not audited", "app/evidence/provenance.py",
     "        _audit.record(\n            session, \"evidence.mint\"", "        (lambda *a, **k: None)(\n            session, \"evidence.mint\""),
    ("finding validation not audited", "app/investigations/workflow.py",
     "    _audit(session, \"finding.validate\", user, system_context, f\"finding:{finding_id}\",\n           details", "    (lambda *a, **k: None)(session, \"finding.validate\", user, system_context, f\"finding:{finding_id}\",\n           details"),
    ("report not audited", "app/reporting/analyst_report.py",
     "    audit.record(\n        session, \"report.generate\"", "    (lambda *a, **k: None)(\n        session, \"report.generate\""),
]

THROTTLE_TESTS = "tests/test_auth_idle_and_ip_throttle.py"
MUTATIONS += [
    ("idle timeout never fires", "app/auth/service.py",
     "idle_expired = seen is not None and (now_c - seen) > self.idle_timeout_seconds", "idle_expired = False", THROTTLE_TESTS),
    ("activity does not refresh the idle clock", "app/auth/service.py",
     "                if not idle_expired:\n                    self._last_seen[session_id] = now_c\n", "                pass\n", THROTTLE_TESTS),
    ("idle expiry is not persisted as a revocation", "app/auth/service.py",
     "                    self._revoked_sessions[session_id] = float(exp_ts)\n                self._persist_revoked_sessions()\n",
     "                    pass\n", THROTTLE_TESTS),
    ("IP failures are never recorded", "app/auth/service.py",
     "                ip_locked_now, ip_sec = self._record_failed_attempt(ip_key, limit=self.ip_max_failed_attempts)\n",
     "                ip_locked_now, ip_sec = False, 0\n", THROTTLE_TESTS),
    ("IP lockout is never enforced", "app/auth/service.py",
     "            if ip_locked:\n                self._audit_locked(", "            if False:\n                self._audit_locked(", THROTTLE_TESTS),
    ("success resets the IP counter", "app/auth/service.py",
     "        self._clear_failed_attempts(clean_user)\n        session = self.create_session(user)",
     "        self._clear_failed_attempts(clean_user)\n        self._clear_failed_attempts(ip_key) if ip_key else None\n        session = self.create_session(user)", THROTTLE_TESTS),
    ("API trusts X-Forwarded-For", "app/api/routes.py",
     "client_ip = request.client.host if request.client else None",
     "client_ip = request.headers.get('x-forwarded-for') or (request.client.host if request.client else None)", THROTTLE_TESTS),
    ("locked-attempt audit not rate limited", "app/auth/service.py",
     "            if now - self._locked_audit_at.get(key, 0.0) < 60:\n                return\n", "            pass\n", THROTTLE_TESTS),
]

ERASE_TESTS = "tests/test_erasure.py"
MUTATIONS += [
    ("erasure keeps the document text", "app/core/erasure.py",
     "update(Document).where(Document.id.in_(todo_docs)).values(text=ERASED_TEXT, title=None, url=None, author=ERASED_AUTHOR)",
     "update(Document).where(Document.id.in_(todo_docs)).values(title=None, url=None, author=ERASED_AUTHOR)", ERASE_TESTS),
    ("erasure forgets to erase evidence excerpts", "app/core/erasure.py",
     "update(Evidence).where(Evidence.document_id.in_(todo_docs), Evidence.excerpt != ERASED_EXCERPT).values(excerpt=ERASED_EXCERPT)",
     "update(Evidence).where(Evidence.document_id == -1).values(excerpt=ERASED_EXCERPT)", ERASE_TESTS),
    ("appearance metadata keeps everything", "app/core/erasure.py",
     "                new_meta = _scrub_metadata(ap.raw_metadata)\n", "                new_meta = ap.raw_metadata\n", ERASE_TESTS),
    ("erasure destroys case-scoping metadata", "app/core/erasure.py",
     'return json.dumps({k: meta[k] for k in _KEEP_META_KEYS if k in meta})', 'return "{}"', ERASE_TESTS),
    ("dry run commits", "app/core/erasure.py",
     "        if apply:\n            session.commit()\n        else:\n            session.rollback()", "        session.commit()", ERASE_TESTS),
    ("'unknown' author placeholder is accepted", "app/core/erasure.py",
     'if handle is not None and handle == "unknown":', "if False:", ERASE_TESTS),
    ("erasure also overwrites analyst findings text", "app/core/erasure.py",
     "        session.flush()\n\n        report.update(counts)",
     "        session.execute(text(\"UPDATE analytic_findings SET finding='x'\"))\n        session.flush()\n\n        report.update(counts)", ERASE_TESTS),
    ("integrity check reports erased as mismatch", "app/evidence/provenance.py",
     "    if is_erased_text(doc.text):", "    if False:", ERASE_TESTS),
    ("vector index indexes tombstones", "app/evidence/retrieval.py",
     "        if is_erased_text(doc.text):\n            return []", "        if False:\n            return []", ERASE_TESTS),
    ("coordination counts tombstones", "app/network/coordination.py",
     "documents = [d for d in documents if not (isinstance(d, dict)", "documents = [d for d in documents if (True or isinstance(d, dict)", ERASE_TESTS),
    ("CLI ignores a database that is open elsewhere", "scripts/erase_personal_data.py",
     "    if users:\n        raise SystemExit(", "    if False:\n        raise SystemExit(", ERASE_TESTS),
    ("CLI does not require --confirm", "scripts/erase_personal_data.py",
     "    if a.apply and a.confirm != path.name:", "    if False:", ERASE_TESTS),
    ("CLI does not require a reason", "scripts/erase_personal_data.py",
     "    if a.apply and not a.reason.strip():", "    if False:", ERASE_TESTS),
    ("handle reaches the audit trail", "scripts/erase_personal_data.py",
     '"selector": json.dumps(rep["selector"], sort_keys=True),', '"selector": json.dumps(rep["selector"], sort_keys=True), "handle": a.author,', ERASE_TESTS),
    ("CLI skips VACUUM (text stays in free pages)", "scripts/erase_personal_data.py",
     '            c.execute("VACUUM")\n', "            pass\n", ERASE_TESTS),
]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    survived = []
    for m in MUTATIONS:
        name, rel, old, new = m[:4]
        test_file = m[4] if len(m) > 4 else "tests/test_audit_trail.py"
        target = ROOT / rel
        before = sha(target)
        src = target.read_text(encoding="utf-8")
        if src.count(old) != 1:
            print(f"SKIP (pattern found {src.count(old)}x, expected 1): {name}")
            survived.append(f"{name} [pattern mismatch]")
            continue
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            backup = Path(tf.name)
        shutil.copyfile(target, backup)
        try:
            target.write_text(src.replace(old, new), encoding="utf-8")
            r = subprocess.run([str(PY), "-m", "pytest", test_file, "-q", "-x", "-p", "no:cacheprovider"],
                               cwd=ROOT, capture_output=True, text=True, timeout=300)
        finally:
            shutil.copyfile(backup, target)
            backup.unlink()
        assert sha(target) == before, f"RESTORE FAILED for {rel}"
        killed = r.returncode != 0
        print(f"{'KILLED ' if killed else 'SURVIVED'}  {name}")
        if not killed:
            survived.append(name)
    print(f"\n{len(MUTATIONS) - len(survived)}/{len(MUTATIONS)} mutations killed")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())

"""
End-to-end evidence provenance and exported-report integrity (mission Phase G).

On a disposable database this builds a small case, then exports the analyst report, the executive brief,
and the Markdown/HTML/JSON/CSV renderings, and verifies that:

  * every ``EVID-`` token that appears anywhere in an export resolves to exactly one evidence record,
    and that record belongs to the exported investigation (or is flagged in the text when it does not);
  * the evidence table's document, platform, author, excerpt prefix, and SHA-256 prefix match the stored
    document the token points to (no silent repair: a tampered source shows as a hash MISMATCH);
  * a finding that cites a cross-case, fabricated, or unregistered token is visibly flagged, never presented
    as verified;
  * AI-origin findings are stored as unvalidated drafts and rendered under "require validation", never
    under "Analyst-validated findings", and AI text never creates an Evidence (primary-source) record;
  * synthetic data is explicitly labelled when it is in scope;
  * disclosed limitations include what could not be verified (missing source, unregistered documents).

No network, no real database: in-memory SQLite and synthetic text only.
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding, Base, Document, DocumentAppearance, Evidence, Investigation, Source,
)
from app.evidence.citations import CITATION_REGEX, validate_citations
from app.investigations.workflow import approve_and_validate_finding, save_synthesis_as_finding
from app.reporting.analyst_report import generate_analyst_report
from app.reporting.executive_summary import generate_executive_brief
from app.reporting.export import export_findings_to_csv, export_to_html, export_to_json, export_to_markdown

TEXT_A = "Port authorities report anomalous routing changes for vessels near the strait on Monday."
TEXT_B = "Customs officials announced new inspection rules for container terminals this week."
TEXT_OTHER = "Entirely different case document about satellite procurement and export licences."
FOREIGN_TOKEN = "EVID-000099"
FABRICATED_TOKEN = "EVID-777777"


@pytest.fixture
def world():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="Harbour Wire", platform="news", source_type="public_web", url="https://example.invalid/wire")
    s.add(src)
    s.add_all([Investigation(id=1, title="Harbour case", research_question="What changed at the strait?", status="OPEN"),
               Investigation(id=2, title="Other case", research_question="Unrelated.", status="OPEN")])
    s.flush()

    def doc(text, i, inv):
        d = Document(source_id=src.id, title=text[:40], text=text, author=f"author_{i}", platform="news",
                     url=f"https://example.invalid/{i}", content_hash=compute_sha256(text))
        s.add(d)
        s.flush()
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author=d.author, platform="news",
                                 raw_metadata=json.dumps({"investigation_id": inv})))
        return d

    da, db_, dother = doc(TEXT_A, 1, 1), doc(TEXT_B, 2, 1), doc(TEXT_OTHER, 3, 2)
    ev = lambda tok, inv, d, exc: Evidence(evidence_id=tok, investigation_id=inv, source_id=src.id, document_id=d.id,
                                           excerpt=exc, evidence_type="text_excerpt")
    s.add_all([ev("EVID-000001", 1, da, "anomalous routing changes for vessels"),
               ev("EVID-000002", 1, db_, "new inspection rules for container terminals"),
               ev(FOREIGN_TOKEN, 2, dother, "satellite procurement")])
    s.commit()
    s.docs = {"a": da.id, "b": db_.id, "other": dother.id}
    try:
        yield s
    finally:
        s.close()


def _add_finding(s, text, tokens, validated=False, methodology="Analyst-authored"):
    f = AnalyticFinding(investigation_id=1, finding=text, confidence="Moderate", methodology=methodology, analyst_validated=validated)
    f.set_evidence_ids(tokens)
    s.add(f)
    s.commit()
    return f


def _all_tokens(blob: str):
    return sorted(set(CITATION_REGEX.findall(blob)))


def _exports(s, rep_kind="analyst"):
    rep = generate_analyst_report(s, 1, system_context=True) if rep_kind == "analyst" else generate_executive_brief(s, 1, system_context=True)
    return rep, {
        "markdown": export_to_markdown(rep),
        "html": export_to_html(rep),
        "json": export_to_json(rep),
    }


# --------------------------------------------------------------------------------------------------
# Resolution of every exported token
# --------------------------------------------------------------------------------------------------

def test_every_token_in_every_export_format_resolves_to_exactly_one_record(world):
    _add_finding(world, "Routing changed near the strait [EVID-000001].", ["EVID-000001"])
    _add_finding(world, "New rules were announced [EVID-000002].", ["EVID-000002"], validated=True)
    _, exports = _exports(world)
    registry = {e.evidence_id: [x for x in world.query(Evidence).filter_by(evidence_id=e.evidence_id).all()] for e in world.query(Evidence).all()}
    for fmt, blob in exports.items():
        tokens = _all_tokens(blob)
        assert tokens, f"{fmt}: expected citations in the export"
        for tok in tokens:
            assert tok in registry, f"{fmt}: {tok} does not resolve"
            assert len(registry[tok]) == 1, f"{tok} is ambiguous"
            assert registry[tok][0].investigation_id == 1, f"{fmt}: {tok} belongs to another case but appears unflagged"


def test_evidence_table_rows_match_the_stored_documents(world):
    rep, _ = _exports(world)
    table = rep["sections"]["9. Evidence"] if "sections" in rep else None
    assert table, "analyst report must contain the evidence table"
    rows = {m.group(1): m.group(0) for m in re.finditer(r"^\| (EVID-\d{6,}) \|.*$", table, re.M)}
    assert set(rows) == {"EVID-000001", "EVID-000002"}, "table must list exactly this case's evidence"
    for tok, row in rows.items():
        ev = world.query(Evidence).filter_by(evidence_id=tok).one()
        doc = world.get(Document, ev.document_id)
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert cells[1] == doc.platform and cells[2] == doc.author
        assert doc.content_hash[:10] in cells[4], "SHA-256 prefix must be that of the cited document"
        assert ev.excerpt[:20] in cells[3], "excerpt must be the stored excerpt"
        assert "hash verified" in cells[5] and "excerpt found" in cells[5]


def test_other_cases_evidence_never_appears_in_the_evidence_table_or_text(world):
    _add_finding(world, "Satellite claim [EVID-000099].", [FOREIGN_TOKEN])
    rep, exports = _exports(world)
    assert FOREIGN_TOKEN not in rep["sections"]["9. Evidence"]
    for fmt, blob in exports.items():
        for m in re.finditer(rf"[^\n]*{FOREIGN_TOKEN}[^\n]*", blob):
            assert "not attached to this investigation" in m.group(0), f"{fmt}: cross-case token not flagged: {m.group(0)[:160]}"


# --------------------------------------------------------------------------------------------------
# No silent repair; visible flags
# --------------------------------------------------------------------------------------------------

def test_tampered_source_document_is_reported_as_hash_mismatch_not_repaired(world):
    d = world.get(Document, world.docs["a"])
    stored_hash = d.content_hash
    d.text = d.text + " [silently edited after ingestion]"
    world.commit()
    rep, exports = _exports(world)
    assert "HASH MISMATCH" in rep["sections"]["9. Evidence"]
    assert "hash mismatch" in rep["sections"]["12. Limitations"].lower()
    world.expire_all()
    assert world.get(Document, world.docs["a"]).content_hash == stored_hash, "the report must not rewrite the stored hash"


def test_missing_source_document_is_flagged_as_unavailable(world):
    ev = world.query(Evidence).filter_by(evidence_id="EVID-000002").one()
    ev.document_id = None
    world.commit()
    rep, _ = _exports(world)
    row = [r for r in rep["sections"]["9. Evidence"].splitlines() if r.startswith("| EVID-000002")][0]
    assert "hash unavailable" in row or "unavailable" in row.lower()
    assert "verified" not in row.split("|")[-2].replace("unverified", "")


def test_fabricated_and_foreign_citations_are_flagged_in_findings(world):
    _add_finding(world, f"Claim with a fabricated source [{FABRICATED_TOKEN}] and a foreign one [{FOREIGN_TOKEN}].",
                 [FABRICATED_TOKEN, FOREIGN_TOKEN])
    rep, _ = _exports(world)
    kf = rep["sections"]["5. Key Findings"]
    assert f"{FABRICATED_TOKEN} (NOT IN REGISTRY)" in kf
    assert f"{FOREIGN_TOKEN} (not attached to this investigation)" in kf


def test_citation_firewall_rejects_foreign_fabricated_and_lookalike_tokens(world):
    audit = validate_citations(world, f"[EVID-000001] [{FOREIGN_TOKEN}] [{FABRICATED_TOKEN}] and evid-000002 and EVID 000002", investigation_id=1)
    assert audit["valid_citations"] == ["EVID-000001"]
    assert FOREIGN_TOKEN in audit["cross_investigation_citations"]
    assert FABRICATED_TOKEN in audit["invented_citations"]
    assert audit["malformed_citations"], "look-alikes must be reported, not ignored"
    assert audit["is_fully_sourced"] is False


# --------------------------------------------------------------------------------------------------
# AI-origin text is never primary evidence and never a validated conclusion
# --------------------------------------------------------------------------------------------------

def test_ai_synthesis_is_stored_as_unvalidated_draft_and_creates_no_evidence(world):
    before = world.query(Evidence).count()
    synthesis = (f"OBSERVED: routing changed [EVID-000001]. INTERPRETED: possible congestion. "
                 f"ANALYST VALIDATED: confirmed [{FOREIGN_TOKEN}] [{FABRICATED_TOKEN}].")
    f, created, _ = save_synthesis_as_finding(world, 1, synthesis, system_context=True)
    assert created and f.analyst_validated is False
    assert f.get_evidence_ids() == ["EVID-000001"], "only the verified in-case token may be linked"
    assert FOREIGN_TOKEN not in f.finding and FABRICATED_TOKEN not in f.finding, "invalid tokens must be neutralized in the text"
    assert world.query(Evidence).count() == before, "AI text must never create a primary-evidence record"


def test_unvalidated_findings_are_never_rendered_as_analyst_validated(world):
    save_synthesis_as_finding(world, 1, "OBSERVED: a statement [EVID-000001].", system_context=True)
    rep, exports = _exports(world)
    kf = rep["sections"]["5. Key Findings"]
    assert "Analyst-validated findings (0)" in kf
    assert "[REQUIRES VALIDATION]" in kf and "[HUMAN VALIDATED]" not in kf
    for blob in exports.values():
        assert "HUMAN VALIDATED" not in blob


def test_only_an_administrator_promotes_a_draft_and_only_with_verified_evidence(world):
    f = _add_finding(world, "Draft with a foreign citation [EVID-000099].", [FOREIGN_TOKEN])
    from app.auth.models import Role, User

    admin = User(username="adm", role=Role.ADMIN, password_hash="x")
    analyst = User(username="ana", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1])
    _, ok, msg = approve_and_validate_finding(world, 1, f.id, user=analyst)
    assert not ok
    _, ok, msg = approve_and_validate_finding(world, 1, f.id, user=admin)
    assert not ok, "approval must be prevented while a cited token is not attached to the case"
    world.expire_all()
    assert world.get(AnalyticFinding, f.id).analyst_validated is False


def test_validated_finding_appears_under_validated_heading_with_marker(world):
    f = _add_finding(world, "Verified claim [EVID-000001].", ["EVID-000001"])
    from app.auth.models import Role, User

    _, ok, _ = approve_and_validate_finding(world, 1, f.id, user=User(username="adm", role=Role.ADMIN, password_hash="x"))
    assert ok
    rep, _ = _exports(world)
    kf = rep["sections"]["5. Key Findings"]
    assert "Analyst-validated findings (1)" in kf and "[HUMAN VALIDATED]" in kf


# --------------------------------------------------------------------------------------------------
# Labelling and uncertainty
# --------------------------------------------------------------------------------------------------

def test_synthetic_scope_is_explicitly_disclosed(world):
    s = world
    syn = Source(name="Synthetic feed (SYNTHETIC / DEMONSTRATION DATA)", platform="synth_social", source_type="synthetic_social")
    s.add(syn)
    s.flush()
    d = Document(source_id=syn.id, title="synthetic", text="[SYNTHETIC DATA] generated post about the strait", author="synth_actor_1",
                 platform="synth_social", url="https://x.synth/1", content_hash=compute_sha256("[SYNTHETIC DATA] generated post about the strait"))
    s.add(d)
    s.flush()
    s.add(Evidence(evidence_id="EVID-000050", investigation_id=1, source_id=syn.id, document_id=d.id, excerpt="generated post", evidence_type="text_excerpt"))
    s.add(DocumentAppearance(document_id=d.id, source_id=syn.id, url=d.url, author=d.author, platform="synth_social",
                             raw_metadata=json.dumps({"investigation_id": 1})))
    s.commit()
    rep, _ = _exports(s)
    blob = json.dumps(rep).lower()
    assert "synthetic" in rep["sections"]["12. Limitations"].lower() or "synthetic" in rep["sections"]["2. Scope"].lower(), blob[:300]


def test_unregistered_documents_are_disclosed_as_uncitable(world):
    world.query(Evidence).filter_by(evidence_id="EVID-000002").delete()
    world.commit()
    rep, _ = _exports(world)
    assert "not registered as evidence and cannot be cited" in rep["sections"]["12. Limitations"]


def test_report_without_findings_does_not_invent_conclusions(world):
    rep, _ = _exports(world)
    assert "preliminary findings pending analyst sign-off" in rep["sections"]["5. Key Findings"]


def test_csv_export_neutralizes_formula_injection_and_keeps_tokens(world):
    f = _add_finding(world, "=HYPERLINK(\"http://example.invalid\",\"x\") claim [EVID-000001]", ["EVID-000001"])
    csv_text = export_findings_to_csv([{"id": f.id, "finding": f.finding, "confidence": f.confidence, "evidence": f.get_evidence_ids()}])
    lines = csv_text.splitlines()
    assert all(not cell.startswith("=") for line in lines[1:] for cell in line.split(","))
    assert "EVID-000001" in csv_text


def test_html_export_escapes_hostile_text_in_findings(world):
    _add_finding(world, "<script>alert('x')</script> claim [EVID-000001]", ["EVID-000001"])
    _, exports = _exports(world)
    assert "<script>alert" not in exports["html"]


def test_executive_brief_citations_also_resolve_and_stay_in_case(world):
    _add_finding(world, "Brief claim [EVID-000001].", ["EVID-000001"], validated=True)
    _, exports = _exports(world, "executive")
    for fmt, blob in exports.items():
        for tok in _all_tokens(blob):
            ev = world.query(Evidence).filter_by(evidence_id=tok).one_or_none()
            assert ev is not None and ev.investigation_id == 1, f"{fmt}: {tok}"

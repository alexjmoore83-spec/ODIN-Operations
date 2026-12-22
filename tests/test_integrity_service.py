"""
Service-level tests for evidence-linked information-integrity analysis.

These tests exercise ``app.integrity.service`` against a disposable SQLite database. They encode the
analytical rules the platform must not break:

* derived analysis never rewrites original documents;
* a claim with no evidence is never ``contradicted``;
* automated suggestions are labelled ``origin='automated'`` and analyst decisions ``origin='analyst'``;
* evidence independence is respected (syndicated copies do not corroborate twice);
* a shared subject does not merge cross-language claims;
* the earliest observed record is never called the origin;
* attribution confidence is capped by evidence type/independence and an analyst can dispute it;
* audience analysis is aggregate only and keeps distribution, exposure and effect separate;
* access control is enforced at the service boundary.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.models import Role, User
from app.core import audit
from app.database.models import (
    AnalysisRevision,
    AttributionHypothesis,
    Base,
    Claim,
    ClaimCluster,
    Document,
    Evidence,
    Investigation,
    Narrative,
    NarrativeDocument,
    Source,
)
from app.integrity import service
from app.integrity.extraction import sha256_text
from app.investigations.access import InvestigationAccessDenied

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

CEASEFIRE_EN_1 = "Russia announced a ceasefire in Aleppo on 12 March 2020, according to the defence ministry."
CEASEFIRE_EN_2 = "The defence ministry said Russia announced a ceasefire in Aleppo on 12 March 2020, state media reported."
CEASEFIRE_REPEAT_EN = "Russia announced a ceasefire in Aleppo on 12 March 2020, according to the defence ministry report."
CEASEFIRE_AR = "موسكو تعلن وقف إطلاق النار في حلب في 12 مارس 2020 حسب وزارة الدفاع."
HOSPITAL_EN = "The mayor opened a new hospital in Aleppo on 5 May 2021."
THREAT_EN = "They are coming to destroy our country and our children unless we act now."
URL_REFERENCE_EN = "The original announcement is archived at https://example.test/original for reference."
ARCHIVE_EN = "Archive copy of the original announcement."


class World:
    pass


def _user(role=Role.ANALYST, scope=None, name="analyst_a"):
    return User(username=name, role=role, password_hash="x", is_active=True,
                authorized_investigation_ids=scope)


@pytest.fixture
def world(tmp_path):
    """Disposable file-backed SQLite DB (a file keeps audit's separate connection on the same data)."""
    engine = create_engine(f"sqlite:///{tmp_path / 'integrity.db'}")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()

    src = Source(name="Integrity Wire", platform="news_rss", source_type="public_web")
    s.add(src)
    s.flush()

    inv_a = Investigation(title="Case A: Aleppo ceasefire claims", research_question="What was claimed?")
    inv_b = Investigation(title="Case B: unrelated", research_question="Unrelated?")
    inv_empty = Investigation(title="Case Empty", research_question="Nothing collected?")
    s.add_all([inv_a, inv_b, inv_empty])
    s.flush()

    d_en1 = _doc(s, src, CEASEFIRE_EN_1, "wire_en", "news_rss", BASE)
    d_en2 = _doc(s, src, CEASEFIRE_EN_2, "wire_en_copy", "news_rss", BASE + timedelta(hours=2))
    d_ar = _doc(s, src, CEASEFIRE_AR, "arabic_desk", "news_rss", BASE + timedelta(hours=4))
    d_hospital = _doc(s, src, HOSPITAL_EN, "local_desk", "news_rss", BASE + timedelta(hours=6))
    d_repeat = _doc(s, src, CEASEFIRE_REPEAT_EN, "republisher", "aggregator", BASE + timedelta(days=1))
    d_threat = _doc(s, src, THREAT_EN, "campaign_desk", "telegram", BASE + timedelta(days=1, hours=1))
    d_url_src = _doc(s, src, URL_REFERENCE_EN, "referrer", "blog", BASE + timedelta(days=2))
    d_archive = _doc(s, src, ARCHIVE_EN, "archive", "web_archive", BASE - timedelta(days=1),
                     url="https://example.test/original")

    b1 = _doc(s, src, "A completely unrelated maritime dispute was reported elsewhere.", "other_desk",
              "news_rss", BASE)

    tokens = {}
    for i, doc in enumerate([d_en1, d_en2, d_ar, d_hospital, d_repeat, d_threat, d_url_src, d_archive], start=1):
        token = f"EVID-{i:06d}"
        s.add(Evidence(evidence_id=token, investigation_id=inv_a.id, source_id=src.id,
                       document_id=doc.id, excerpt=doc.text[:60]))
        tokens[doc.id] = token
    s.add(Evidence(evidence_id="EVID-000099", investigation_id=inv_b.id, source_id=src.id,
                   document_id=b1.id, excerpt=b1.text[:60]))
    s.commit()

    w = World()
    w.s = s
    w.src = src
    w.inv_a = inv_a
    w.inv_b = inv_b
    w.inv_empty = inv_empty
    w.docs = {
        "en1": d_en1, "en2": d_en2, "ar": d_ar, "hospital": d_hospital,
        "repeat": d_repeat, "threat": d_threat, "url_src": d_url_src, "archive": d_archive,
        "b1": b1,
    }
    w.tokens = tokens
    w.admin = _user(Role.ADMIN, None, "admin_a")
    w.scoped = _user(Role.ANALYST, [inv_a.id], "analyst_a")
    w.other = _user(Role.ANALYST, [inv_b.id], "analyst_b")
    w.unscoped = _user(Role.ANALYST, None, "analyst_all")
    yield w
    s.close()
    engine.dispose()


def _doc(session, src, text, author, platform, published, url=None):
    doc = Document(
        source_id=src.id,
        title=text[:60],
        text=text,
        author=author,
        platform=platform,
        url=url or f"https://example.test/{author}",
        publication_timestamp=published,
        collection_timestamp=published + timedelta(hours=1),
        content_hash=sha256_text(text),
    )
    session.add(doc)
    session.flush()
    return doc


def _analyze(world):
    return service.analyze_investigation(world.s, world.inv_a.id, world.admin, limit=200)


def _claim_by_doc(world, doc_key):
    claims = service.list_claims(world.s, world.inv_a.id, world.admin,
                                 document_id=world.docs[doc_key].id, system_context=False)
    assert claims, f"expected at least one claim for {doc_key}"
    return claims[0]


# ---------------------------------------------------------------------------
# Extraction: offsets, provenance of derived rows, idempotency
# ---------------------------------------------------------------------------


def test_claim_offsets_point_into_original_text(world):
    s = world.s
    doc = world.docs["en1"]
    result = service.analyze_document(s, world.inv_a.id, doc.id, world.admin)
    assert result["claims_created"] >= 1
    assert doc.text == CEASEFIRE_EN_1, "the source document must not be rewritten"

    claims = service.list_claims(s, world.inv_a.id, world.admin, document_id=doc.id)
    assert claims
    for claim in claims:
        assert doc.text[claim["passage_start"]:claim["passage_end"]] == claim["text"]
        s.expire_all()
        row = s.query(Claim).filter_by(id=claim["id"]).one()
        assert row.passage_sha256 == sha256_text(row.original_text)
        assert row.origin == "automated"
        assert row.review_status == "unreviewed"
        assert row.method and row.method_version
        assert row.verification_status in ("requires_review", "not_verifiable")
    # The DB stores the derived rows separately; the document hash is unchanged.
    assert doc.content_hash == sha256_text(CEASEFIRE_EN_1)


def test_reanalysis_is_idempotent_and_preserves_review(world):
    s = world.s
    doc = world.docs["en1"]
    first = service.analyze_document(s, world.inv_a.id, doc.id, world.admin)
    assert first["claims_created"] >= 1
    claim = _claim_by_doc(world, "en1")
    reviewed = service.review_claim(
        s, world.inv_a.id, claim["id"], world.admin,
        verification_status="unverified", confidence="insufficient", rationale="Not checked yet.",
    )
    assert reviewed["review_status"] == "reviewed"

    second = service.analyze_document(s, world.inv_a.id, doc.id, world.admin)
    assert second["claims_created"] == 0
    assert second["frames_created"] == 0
    after = service.get_claim(s, world.inv_a.id, claim["id"], world.admin)
    assert after["review_status"] == "reviewed"
    assert after["origin"] == "analyst"
    assert s.query(Claim).filter_by(investigation_id=world.inv_a.id, document_id=doc.id).count() == len(
        service.list_claims(s, world.inv_a.id, world.admin, document_id=doc.id)
    )


def test_non_factual_claims_are_not_verifiable(world):
    s = world.s
    doc = world.docs["hospital"]
    service.analyze_document(s, world.inv_a.id, doc.id, world.admin)
    for claim in service.list_claims(s, world.inv_a.id, world.admin, document_id=doc.id):
        if claim["statement_type"] in service.verification.NON_FACTUAL_TYPES:
            assert claim["verification_status"] == "not_verifiable"
            assert claim["confidence"] == "insufficient"


# ---------------------------------------------------------------------------
# Claim verification: no evidence is not contradiction; independence
# ---------------------------------------------------------------------------


def test_claim_without_evidence_is_never_contradicted(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    detail = service.get_claim(world.s, world.inv_a.id, claim["id"], world.admin)
    assert detail["verification_status"] in ("requires_review", "unverified")
    assert detail["suggested_assessment"]["status"] == "unverified"
    assert "not evidence of falsity" in detail["suggested_assessment"]["rationale"]

    # Context-only links do not support or contradict.
    service.link_claim_evidence(
        world.s, world.inv_a.id, claim["id"], world.admin,
        relation="context", document_id=world.docs["en2"].id, independence_key="background",
    )
    detail = service.get_claim(world.s, world.inv_a.id, claim["id"], world.admin)
    assert detail["verification_status"] == "insufficient_evidence"
    assert detail["verification_status"] != "contradicted"


def test_corroboration_counts_independent_origins_once(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    s = world.s

    # Two syndicated copies of the same wire item -> ONE independent origin.
    service.link_claim_evidence(s, world.inv_a.id, claim["id"], world.admin,
                                relation="supports", document_id=world.docs["en2"].id,
                                independence_key="same-wire-item")
    service.link_claim_evidence(s, world.inv_a.id, claim["id"], world.admin,
                                relation="supports", document_id=world.docs["repeat"].id,
                                independence_key="same-wire-item")
    detail = service.get_claim(s, world.inv_a.id, claim["id"], world.admin)
    assert detail["evidence_summary"]["supporting"] == 2
    assert detail["evidence_summary"]["independent_supporting"] == 1
    assert detail["verification_status"] == "supported"
    assert detail["confidence"] == "low"
    assert detail["evidence_summary"]["duplicate_groups"]

    # A genuinely separate origin raises the suggestion to moderate.
    service.link_claim_evidence(s, world.inv_a.id, claim["id"], world.admin,
                                relation="supports", evidence_token=world.tokens[world.docs["ar"].id],
                                independence_key="arabic-desk")
    detail = service.get_claim(s, world.inv_a.id, claim["id"], world.admin)
    assert detail["evidence_summary"]["independent_supporting"] == 2
    assert detail["verification_status"] == "supported"
    assert detail["confidence"] == "moderate"


def test_analyst_review_requires_rationale_and_is_audited(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    s = world.s

    with pytest.raises(ValueError, match="rationale"):
        service.review_claim(s, world.inv_a.id, claim["id"], world.admin,
                             verification_status="supported", confidence="moderate", rationale="  ")

    with pytest.raises(ValueError):
        service.review_claim(s, world.inv_a.id, claim["id"], world.admin,
                             verification_status="definitely_true", confidence="moderate",
                             rationale="Not a documented status.")

    reviewed = service.review_claim(
        s, world.inv_a.id, claim["id"], world.admin,
        verification_status="disputed", confidence="low",
        rationale="Two independent reports disagree; the primary record must be checked.",
    )
    assert reviewed["origin"] == "analyst"
    assert reviewed["review_status"] == "reviewed"
    assert reviewed["reviewed_by"] == "admin_a"

    revisions = service.list_revisions(s, world.inv_a.id, world.admin, object_type="claim")
    assert any(r["object_id"] == claim["id"] and r["version"] >= 2 for r in revisions)
    events = audit.events(s, limit=200, action="integrity.claim_review")
    assert any(e["target"] == f"claim:{claim['id']}" and e["actor"] == "admin_a" for e in events)


def test_evidence_candidates_are_leads_not_facts(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    candidates = service.suggest_evidence_candidates(world.s, world.inv_a.id, claim["id"], world.admin, limit=5)
    assert candidates
    for candidate in candidates:
        assert candidate["document_id"] != claim["document_id"]
        assert candidate["status"] == "lead_only"
        assert candidate["caveat"]
        assert "score" in candidate


def test_evidence_linking_rejects_unscoped_documents(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    with pytest.raises(ValueError, match="scope"):
        service.link_claim_evidence(world.s, world.inv_a.id, claim["id"], world.admin,
                                    relation="supports", document_id=world.docs["b1"].id)
    with pytest.raises(ValueError, match="relation"):
        service.link_claim_evidence(world.s, world.inv_a.id, claim["id"], world.admin,
                                    relation="proves", external_reference="https://example.test/x")


# ---------------------------------------------------------------------------
# Language annotation
# ---------------------------------------------------------------------------


def test_language_detection_and_analyst_correction_preserve_detected_value(world):
    s = world.s
    doc = world.docs["ar"]
    first = service.annotate_language(s, world.inv_a.id, doc.id, world.admin)
    assert first["created"] is True
    assert first["detected_language"] == "ar"
    assert first["profile"]["primary_language"] == "ar"

    again = service.annotate_language(s, world.inv_a.id, doc.id, world.admin)
    assert again["created"] is False

    corrected = service.correct_language(s, world.inv_a.id, doc.id, "ar-EG", world.admin,
                                         note="Regional variant per source desk")
    assert corrected["detected_language"] == "ar"
    assert corrected["corrected_language"] == "ar-EG"
    assert s.query(Claim).count() == 0  # annotating a language never extracts claims

    revisions = service.list_revisions(s, world.inv_a.id, world.admin, object_type="language_annotation")
    assert revisions and revisions[0]["reason"] == "Regional variant per source desk"
    assert doc.language is None or doc.language != "ar-EG"  # source document row is untouched

    distribution = service.language_distribution(s, world.inv_a.id, world.admin)
    assert distribution["languages"].get("ar-EG") == 1
    assert distribution["caveat"]


# ---------------------------------------------------------------------------
# Framing observations
# ---------------------------------------------------------------------------


def test_framing_is_a_reviewable_candidate_not_a_conclusion(world):
    s = world.s
    service.analyze_document(s, world.inv_a.id, world.docs["threat"].id, world.admin)
    frames = service.list_frames(s, world.inv_a.id, world.admin)
    assert frames
    frame = frames[0]
    assert frame["review_status"] == "unreviewed"
    assert frame["reason"]
    assert frame["alternatives"]
    assert frame["method"] and frame["method_version"]

    with pytest.raises(ValueError, match="note"):
        service.review_frame(s, world.inv_a.id, frame["id"], world.admin,
                             review_status="disputed", note="")

    reviewed = service.review_frame(s, world.inv_a.id, frame["id"], world.admin,
                                    review_status="disputed",
                                    note="The sentence may describe the adversary's rhetoric, not use it.")
    assert reviewed["review_status"] == "disputed"
    assert reviewed["analyst_note"]

    taxonomy = service.taxonomy()
    assert taxonomy
    assert all(cat.get("id") and cat.get("label") and cat.get("scope") for cat in taxonomy)


# ---------------------------------------------------------------------------
# Cross-language clusters
# ---------------------------------------------------------------------------


def test_cross_language_cluster_links_same_claim_but_not_shared_topic(world):
    result = _analyze(world)
    assert result["claims_created"] >= 5
    assert result["clusters_created"] >= 1

    clusters = service.list_clusters(world.s, world.inv_a.id, world.admin)
    ceasefire = [
        c for c in clusters
        if {world.docs["en1"].id, world.docs["ar"].id}
        <= {m["document_id"] for m in c["members"]}
    ]
    assert ceasefire, "English and Arabic statements of the same claim should cluster"
    cluster = ceasefire[0]
    assert {"en", "ar"} <= set(cluster["languages"])
    assert world.docs["hospital"].id not in {m["document_id"] for m in cluster["members"]}, (
        "sharing the subject (Aleppo) must not merge a different claim"
    )
    assert cluster["review_status"] == "unreviewed"
    assert cluster["pairwise"]
    assert all("score" in pair and "verdict" in pair for pair in cluster["pairwise"])


def test_reviewed_clusters_survive_rebuild_and_review_is_versioned(world):
    _analyze(world)
    cluster = service.list_clusters(world.s, world.inv_a.id, world.admin)[0]
    accepted = service.review_cluster(world.s, world.inv_a.id, cluster["id"], world.admin,
                                      review_status="accepted", note="Same claim confirmed by the desk.")
    assert accepted["review_status"] == "accepted"

    service.build_claim_clusters(world.s, world.inv_a.id, world.admin)
    ids = [c["id"] for c in service.list_clusters(world.s, world.inv_a.id, world.admin)]
    assert accepted["id"] in ids, "analyst-reviewed clusters must not be replaced by a rebuild"

    with pytest.raises(ValueError, match="Unknown cluster review status"):
        service.review_cluster(world.s, world.inv_a.id, cluster["id"], world.admin,
                               review_status="probably")


def test_promoting_a_cluster_creates_a_reviewable_narrative(world):
    _analyze(world)
    cluster = service.list_clusters(world.s, world.inv_a.id, world.admin)[0]
    s = world.s
    first = service.promote_cluster_to_narrative(s, world.inv_a.id, cluster["id"], world.admin)
    assert first["created"] is True

    narrative = s.query(Narrative).filter_by(id=first["narrative_id"]).one()
    assert narrative.confidence == 0.0, "a candidate cluster must not imply narrative confidence"
    assert "does not validate" in (narrative.description or "")
    linked = {link.document_id for link in s.query(NarrativeDocument).filter_by(narrative_id=narrative.id)}
    assert linked == {m["document_id"] for m in cluster["members"] if m["document_id"]}

    second = service.promote_cluster_to_narrative(s, world.inv_a.id, cluster["id"], world.admin)
    assert second["created"] is False
    assert second["narrative_id"] == narrative.id


# ---------------------------------------------------------------------------
# Provenance and origin
# ---------------------------------------------------------------------------


def test_provenance_states_direction_only_when_supported(world):
    s = world.s
    result = service.build_provenance_links(s, world.inv_a.id, world.admin, min_sources=2)
    assert result["created"] >= 2
    links = service.list_provenance(s, world.inv_a.id, world.admin)

    duplicate = [
        link for link in links
        if link["relation"] == "near_duplicate"
        and {link["from_document_id"], link["to_document_id"]}
        == {world.docs["en1"].id, world.docs["repeat"].id}
    ]
    assert duplicate, "identical text in two documents should produce an observed near-duplicate link"
    link = duplicate[0]
    assert link["basis"] == "observed"
    assert link["direction_basis"] == "timestamp"
    assert link["from_document_id"] == world.docs["en1"].id  # earlier publication
    assert link["to_document_id"] == world.docs["repeat"].id
    assert link["evidence"]["alternative_explanations"]

    hyperlink = [
        link for link in links
        if link["relation"] == "link"
        and link["from_document_id"] == world.docs["url_src"].id
        and link["to_document_id"] == world.docs["archive"].id
    ]
    assert hyperlink
    assert hyperlink[0]["direction_basis"] == "explicit"
    assert hyperlink[0]["basis"] == "observed"

    # Rebuilding does not duplicate rows.
    again = service.build_provenance_links(s, world.inv_a.id, world.admin, min_sources=2)
    assert again["created"] == 0
    assert len(service.list_provenance(s, world.inv_a.id, world.admin)) == len(links)


def test_origin_is_earliest_observed_not_asserted_origin(world):
    _analyze(world)
    cluster = service.list_clusters(world.s, world.inv_a.id, world.admin)[0]
    s = world.s
    origin = service.compute_origin(s, world.inv_a.id, "cluster", cluster["id"], world.admin)
    assert origin["status"] == "earliest_observed_only"
    assert origin["earliest_observed_document_id"] == world.docs["en1"].id
    assert "not the origin" in origin["caveat"]
    assert origin["original_publisher"] is None

    with pytest.raises(ValueError, match="reference"):
        service.record_origin_research(s, world.inv_a.id, "cluster", cluster["id"], world.admin,
                                       status="established", basis="An earlier post exists.")

    established = service.record_origin_research(
        s, world.inv_a.id, "cluster", cluster["id"], world.admin,
        earliest_known_reference="https://example.test/earlier-post",
        original_publisher="Example Desk",
        status="established",
        basis="The linked post predates every collected document.",
    )
    assert established["status"] == "established"
    assert established["original_publisher"] == "Example Desk"

    revisions = service.list_revisions(s, world.inv_a.id, world.admin, object_type="origin_assessment")
    assert revisions


def test_claim_origin_computation_is_available(world):
    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    origin = service.compute_origin(world.s, world.inv_a.id, "claim", claim["id"], world.admin)
    assert origin["subject_type"] == "claim"
    assert origin["earliest_observed_document_id"] == claim["document_id"]
    assert origin["status"] in ("earliest_observed_only", "unresolved")


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------


def _evidence(category, stance="supports", **kwargs):
    payload = {"category": category, "stance": stance, "description": f"{category} evidence",
               "independence_key": kwargs.pop("independence_key", None)}
    payload.update(kwargs)
    return payload


def test_attribution_confidence_is_capped_and_contradiction_lowers_it(world):
    s = world.s
    hypothesis = service.create_attribution_hypothesis(
        s, world.inv_a.id, world.admin,
        subject="Outlet X", actor="Actor Y", relationship_type="ownership",
        statement="Actor Y owns Outlet X.",
        evidence=[_evidence("content", independence_key="analysis-1",
                            external_reference="https://example.test/analysis")],
        methodology="Reviewed public records.",
    )
    assert hypothesis["confidence"] == "insufficient"
    assert hypothesis["assessment"]["max_confidence"] == "insufficient"
    assert hypothesis["relationship_definition"]

    # Content similarity alone cannot demonstrate ownership.
    with pytest.raises(ValueError, match="at most"):
        service.review_attribution(s, world.inv_a.id, hypothesis["id"], world.admin,
                                   status="accepted", confidence="moderate", rationale="Looks aligned.")

    after_documentary = service.add_attribution_evidence(
        s, world.inv_a.id, hypothesis["id"], world.admin,
        _evidence("documentary", independence_key="registry", external_reference="https://example.test/registry"),
    )
    assert after_documentary["assessment"]["max_confidence"] == "moderate"

    # 'high' still needs three independent items, a second category and a methodology.
    with pytest.raises(ValueError, match="high"):
        service.review_attribution(s, world.inv_a.id, hypothesis["id"], world.admin,
                                   status="accepted", confidence="high", rationale="Registry is authoritative.")

    after_financial = service.add_attribution_evidence(
        s, world.inv_a.id, hypothesis["id"], world.admin,
        _evidence("financial", independence_key="filing", external_reference="https://example.test/filing"),
    )
    assert after_financial["assessment"]["high_permitted_for_analyst"] is True

    accepted = service.review_attribution(
        s, world.inv_a.id, hypothesis["id"], world.admin,
        status="accepted", confidence="high",
        rationale="Registry plus financial filing plus independent analysis agree.",
    )
    assert accepted["status"] == "accepted"
    assert accepted["confidence"] == "high"
    assert accepted["version"] >= 3

    contradicted = service.add_attribution_evidence(
        s, world.inv_a.id, hypothesis["id"], world.admin,
        _evidence("documentary", stance="contradicts", independence_key="disclosure",
                  external_reference="https://example.test/disclosure"),
    )
    assert contradicted["assessment"]["contradicting_items"] == 1
    assert contradicted["assessment"]["max_confidence"] == "low"
    # An accepted hypothesis keeps the analyst's recorded confidence until the analyst changes it.
    assert contradicted["confidence"] == "high"

    with pytest.raises(ValueError, match="at most"):
        service.review_attribution(s, world.inv_a.id, hypothesis["id"], world.admin,
                                   status="modified", confidence="moderate",
                                   rationale="Disclosure weakens the ownership claim.")

    disputed = service.review_attribution(
        s, world.inv_a.id, hypothesis["id"], world.admin,
        status="disputed", confidence="low",
        rationale="The disclosure contradicts the registry account; resolve before use.",
    )
    assert disputed["status"] == "disputed"
    assert disputed["confidence"] == "low"
    assert any(r["object_type"] == "attribution_hypothesis" and r["object_id"] == hypothesis["id"]
               for r in service.list_revisions(s, world.inv_a.id, world.admin))


def test_attribution_validation_rejects_bad_input_and_unscoped_documents(world):
    s = world.s
    with pytest.raises(ValueError, match="relationship type"):
        service.create_attribution_hypothesis(
            s, world.inv_a.id, world.admin, subject="X", actor="Y", relationship_type="enemy",
            statement="X is an enemy.", evidence=[],
        )
    with pytest.raises(ValueError, match="category"):
        service.create_attribution_hypothesis(
            s, world.inv_a.id, world.admin, subject="X", actor="Y", relationship_type="publisher",
            statement="Y publishes X.", evidence=[_evidence("vibes")],
        )
    with pytest.raises(ValueError, match="scope"):
        service.create_attribution_hypothesis(
            s, world.inv_a.id, world.admin, subject="X", actor="Y", relationship_type="publisher",
            statement="Y publishes X.",
            evidence=[_evidence("documentary", document_id=world.docs["b1"].id)],
        )


# ---------------------------------------------------------------------------
# Audience (aggregate only)
# ---------------------------------------------------------------------------


def test_audience_kinds_are_separated_and_effects_need_method(world):
    s = world.s
    intended = service.create_audience_assessment(
        s, world.inv_a.id, world.admin,
        kind="intended_audience", subject_type="investigation",
        statement="Arabic-language references suggest an Arabic-reading audience (hypothesis).",
        confidence="low",
    )
    assert intended["origin"] == "analyst"
    with pytest.raises(ValueError, match="not available"):
        service.create_audience_assessment(
            s, world.inv_a.id, world.admin,
            kind="intended_audience", subject_type="investigation",
            statement="Certainly Arabic speakers.", confidence="high",
        )

    with pytest.raises(ValueError, match="research method"):
        service.create_audience_assessment(
            s, world.inv_a.id, world.admin,
            kind="demonstrated_effect", subject_type="investigation",
            statement="Public opinion shifted.", confidence="moderate",
        )
    effect = service.create_audience_assessment(
        s, world.inv_a.id, world.admin,
        kind="demonstrated_effect", subject_type="investigation",
        statement="A panel study found no measurable shift.", confidence="moderate",
        research_method="Two-wave panel survey of the target region.",
    )
    assert effect["research_method"]

    with pytest.raises(ValueError, match="metric"):
        service.create_audience_assessment(
            s, world.inv_a.id, world.admin,
            kind="measured_exposure", subject_type="investigation",
            statement="Widely seen.", confidence="low",
        )
    exposure = service.create_audience_assessment(
        s, world.inv_a.id, world.admin,
        kind="measured_exposure", subject_type="investigation",
        statement="Platform reported 12,000 views.", confidence="low",
        metric_name="views", metric_value=12000.0,
        metric_definition="Platform-defined view count.",
        metric_source="Platform analytics export (aggregate).",
    )
    assert exposure["metric_name"] == "views"

    with pytest.raises(ValueError, match="Metrics belong"):
        service.create_audience_assessment(
            s, world.inv_a.id, world.admin,
            kind="observed_distribution", subject_type="investigation",
            statement="Appeared on one platform.", confidence="low",
            metric_name="views", metric_value=10.0,
            metric_definition="views", metric_source="export",
        )

    with pytest.raises(ValueError, match="aggregate only"):
        service.create_audience_assessment(
            s, world.inv_a.id, world.admin,
            kind="intended_audience", subject_type="person",
            statement="This person is the target.", confidence="low",
        )

    kinds = {row["kind"] for row in service.list_audience(s, world.inv_a.id, world.admin)}
    assert kinds == {"intended_audience", "demonstrated_effect", "measured_exposure"}


def test_observed_distribution_is_availability_not_exposure(world):
    summary = service.observed_distribution_summary(world.s, world.inv_a.id, world.admin)
    assert summary["items"] == 8  # every in-scope document, including the archive
    assert summary["platforms"]
    assert summary["languages"]
    assert summary["first_seen"] and summary["last_seen"]
    assert "not exposure" in " ".join(summary["limitations"]).lower()
    assert summary["intended_audience_signals"]["status"] == "hypothesis_inputs_only"
    assert summary["intended_audience_signals"]["alternatives"]
    # No individual-level fields exist in the aggregate payload.
    assert "users" not in summary and "profiles" not in summary


# ---------------------------------------------------------------------------
# Coverage, revisions and access control
# ---------------------------------------------------------------------------


def test_overview_counts_stored_rows(world):
    result = _analyze(world)
    overview = service.overview(world.s, world.inv_a.id, world.admin)
    assert overview["documents_in_scope"] == 8
    assert overview["claims"] >= 5
    assert overview["verifiable_claims"] <= overview["claims"]
    assert sum(overview["claims_by_status"].values()) == overview["claims"]
    assert overview["frames"] >= 2
    assert overview["frames_by_category"]
    assert overview["claim_clusters"] >= 1
    assert overview["review_backlog"]["unreviewed_claims"] == sum(
        1 for c in service.list_claims(world.s, world.inv_a.id, world.admin) if c["review_status"] == "unreviewed"
    )
    assert "NOT empirically validated" in overview["validation_status"]
    assert overview["methods"]["extraction"] == "deterministic_extraction extract-v1"
    assert result["documents_analyzed"] == 8


def test_access_control_is_enforced_at_the_service_boundary(world):
    s = world.s
    # Scoped analyst: own case yes, other case no.
    assert service.overview(s, world.inv_a.id, world.scoped)["documents_in_scope"] == 8
    with pytest.raises(InvestigationAccessDenied):
        service.overview(s, world.inv_b.id, world.scoped)
    with pytest.raises(InvestigationAccessDenied):
        service.analyze_investigation(s, world.inv_b.id, world.scoped)

    # Other analyst has access only to case B.
    assert service.overview(s, world.inv_b.id, world.other)["documents_in_scope"] == 1
    with pytest.raises(InvestigationAccessDenied):
        service.overview(s, world.inv_a.id, world.other)

    # Admin and unscoped analyst can read both.
    assert service.overview(s, world.inv_b.id, world.admin)["documents_in_scope"] == 1

    # A document outside the investigation's authoritative scope is rejected even for an admin.
    with pytest.raises(ValueError, match="scope"):
        service.analyze_document(s, world.inv_a.id, world.docs["b1"].id, world.admin)
    with pytest.raises(ValueError, match="scope"):
        service.analyze_document(s, world.inv_b.id, world.docs["en1"].id, world.admin)

    # Empty case: every collection is empty and no exception is raised.
    empty = service.overview(s, world.inv_empty.id, world.admin)
    assert empty["documents_in_scope"] == 0
    assert empty["claims"] == 0
    assert service.list_claims(s, world.inv_empty.id, world.admin) == []
    assert service.list_frames(s, world.inv_empty.id, world.admin) == []
    assert service.observed_distribution_summary(s, world.inv_empty.id, world.admin)["items"] == 0


def test_system_context_read_path_works_for_report_generation(world):
    # Report generation uses the explicit, audited system-context path (no interactive user).
    overview = service.overview(world.s, world.inv_a.id, None, system_context=True)
    assert overview["documents_in_scope"] == 8
    # ... but an unauthenticated non-system read is still refused.
    from app.core.config import settings
    if getattr(settings, "AUTH_ENABLED", True):
        with pytest.raises(InvestigationAccessDenied):
            service.overview(world.s, world.inv_a.id, None)


# ---------------------------------------------------------------------------
# Report integration
# ---------------------------------------------------------------------------


def test_analyst_report_includes_evidence_linked_integrity_sections(world):
    from app.reporting.analyst_report import generate_analyst_report

    _analyze(world)
    claim = _claim_by_doc(world, "en1")
    service.link_claim_evidence(
        world.s, world.inv_a.id, claim["id"], world.admin,
        relation="supports", evidence_token=world.tokens[world.docs["ar"].id],
        independence_key="arabic-desk", note="Independent Arabic-language report.",
    )
    service.review_claim(
        world.s, world.inv_a.id, claim["id"], world.admin,
        verification_status="supported", confidence="low",
        rationale="One independent Arabic-language item names the same announcement.",
    )
    service.create_attribution_hypothesis(
        world.s, world.inv_a.id, world.admin,
        subject="Outlet X", actor="Actor Y", relationship_type="publisher",
        statement="Actor Y published the material.",
        evidence=[_evidence("documentary", independence_key="masthead",
                            external_reference="https://example.test/masthead")],
        methodology="Compared masthead and publication records.",
        unproven_links="Operational control is not established.",
        alternative_explanations="An independent outlet republished the item.",
    )
    service.create_audience_assessment(
        world.s, world.inv_a.id, world.admin,
        kind="intended_audience", subject_type="investigation",
        statement="Language mix suggests an Arabic-reading audience (hypothesis).",
        confidence="low",
    )

    report = generate_analyst_report(world.s, world.inv_a.id, system_context=True)
    assert len(report["sections"]) == 19
    assert "14. Claims and Verification" in report["sections"]
    assert "19. Audience, Distribution and Effects" in report["sections"]
    assert claim["text"] in report["sections"]["14. Claims and Verification"]
    assert "only rows marked `origin=analyst` are analyst decisions" in report["sections"]["14. Claims and Verification"]
    framing_section = report["sections"]["15. Framing Observations"]
    assert "candidate observation(s)" in framing_section or "No framing observations" in framing_section
    assert "does not establish falsity" in framing_section or "No framing observations" in framing_section
    assert "Outlet X" in report["sections"]["18. Attribution Assessment"]
    assert "Operational control is not established." in report["sections"]["18. Attribution Assessment"]
    assert "Availability, exposure and effects are reported separately" in \
           report["sections"]["19. Audience, Distribution and Effects"]
    assert "14. Claims and Verification" in report["markdown"]
    assert "19. Audience, Distribution and Effects" in report["markdown"]

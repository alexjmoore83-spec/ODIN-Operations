"""
Cross-case isolation on the REST catalog endpoints (release blocker per the mission brief).

A case-scoped analyst (authorized for investigation 2 only) must not receive documents, narrative
statistics, or analytics derived from documents that belong to OTHER investigations, whether by calling the
catalog endpoints directly, by changing identifiers, or by reading aggregate output. Administrators and
unscoped analysts keep full visibility.

POLICY NOTE (owner decision P2-2, unchanged): documents that belong to NO investigation (the unassigned
catalog) remain visible to every authenticated user. These tests therefore assert that no document
scoped to another case is exposed, not that the analyst sees only their own case.

Uses the hermetic fixture database built by tests/conftest.py and synthetic in-process users only.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.api_app import api_app
from app.api.security import get_api_auth_service
from app.auth.provider import LocalConfigAuthProvider
from app.auth.models import Role, User
from app.auth.password import hash_password
from app.auth.service import AuthService
from app.core.config import settings
from app.database.models import Document, Narrative, NarrativeDocument
from app.database.session import SessionLocal
from app.investigations.scoping import get_investigation_document_ids

SECRET = "catalog-isolation-test-signing-key-000000000000"
PW = "catalog-isolation-passphrase-test-only-1!"
OWN_CASE = 2


@pytest.fixture(scope="module")
def pw_hash():
    return hash_password(PW)


@pytest.fixture
def env(pw_hash, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    users = [
        User(username="cat_admin", role=Role.ADMIN, password_hash=pw_hash),
        User(username="cat_scoped", role=Role.ANALYST, password_hash=pw_hash, authorized_investigation_ids=[OWN_CASE]),
        User(username="cat_empty", role=Role.ANALYST, password_hash=pw_hash, authorized_investigation_ids=[]),
        User(username="cat_unscoped", role=Role.ANALYST, password_hash=pw_hash, authorized_investigation_ids=None),
    ]
    svc = AuthService(
        provider=LocalConfigAuthProvider(users_override=users), secret_key=SECRET,
        session_lifetime_minutes=60, max_failed_attempts=3, lockout_minutes=2,
    )
    api_app.dependency_overrides[get_api_auth_service] = lambda: svc
    try:
        yield {"svc": svc, "users": {u.username: u for u in users}}
    finally:
        api_app.dependency_overrides.pop(get_api_auth_service, None)


@pytest.fixture
def client():
    return TestClient(api_app)


def _h(env, name):
    return {"Authorization": f"Bearer {env['svc'].create_session(env['users'][name]).token}"}


@pytest.fixture
def scopes():
    s = SessionLocal()
    try:
        own = get_investigation_document_ids(s, OWN_CASE)
        others = set()
        for inv_id in (1, 3):
            others |= get_investigation_document_ids(s, inv_id)
        others -= own
        assert own, "fixture must give investigation 2 at least one document"
        assert others, "fixture must have documents that belong to other investigations"
        yield {"own": own, "others": others, "all_case_docs": own | others}
    finally:
        s.close()


def test_documents_endpoint_hides_other_cases_from_scoped_analyst(env, client, scopes):
    res = client.get("/api/documents?limit=500", headers=_h(env, "cat_scoped"))
    assert res.status_code == 200
    ids = {d["id"] for d in res.json()}
    assert ids, "scoped analyst must still see catalog / own-case documents"
    assert not (ids & scopes["others"]), f"leaked {len(ids & scopes['others'])} document(s) from other cases"


def test_scoped_analyst_still_reaches_own_case_documents(env, client, scopes):
    with SessionLocal() as s:
        mine = s.query(Document).filter(Document.id.in_(scopes["own"])).first()
        author = mine.author
    res = client.get("/api/documents", params={"author": author, "limit": 500}, headers=_h(env, "cat_scoped"))
    assert {d["id"] for d in res.json()} & scopes["own"]


def test_documents_endpoint_filters_cannot_be_used_to_reach_other_cases(env, client, scopes):
    with SessionLocal() as s:
        victim = s.query(Document).filter(Document.id.in_(scopes["others"])).first()
        author, platform = victim.author, victim.platform
    res = client.get("/api/documents", params={"author": author, "platform": platform, "limit": 500}, headers=_h(env, "cat_scoped"))
    assert res.status_code == 200
    assert not ({d["id"] for d in res.json()} & scopes["others"])


def test_analyst_with_no_authorized_cases_sees_no_case_documents(env, client, scopes):
    h = _h(env, "cat_empty")
    docs = client.get("/api/documents?limit=500", headers=h).json()
    assert not ({d["id"] for d in docs} & scopes["all_case_docs"])


def test_admin_and_unscoped_analyst_keep_full_visibility(env, client, scopes):
    """Look up a case-scoped document of another case by its author; privileged users must find it."""
    with SessionLocal() as s:
        victim = s.query(Document).filter(Document.id.in_(scopes["others"])).first()
        vid, author = victim.id, victim.author
    for name in ("cat_admin", "cat_unscoped"):
        ids = {d["id"] for d in client.get("/api/documents", params={"author": author, "limit": 500}, headers=_h(env, name)).json()}
        assert vid in ids, f"{name} must retain full visibility"
    scoped_ids = {d["id"] for d in client.get("/api/documents", params={"author": author, "limit": 500}, headers=_h(env, "cat_scoped")).json()}
    assert vid not in scoped_ids


def test_unauthenticated_requests_are_still_refused(client):
    for p in ("/api/documents", "/api/narratives", "/api/network", "/api/coordination", "/api/themes", "/api/propagation"):
        assert client.get(p).status_code == 401, p


def test_narratives_for_scoped_analyst_count_only_in_scope_documents(env, client, scopes):
    with SessionLocal() as s:
        rows = s.query(NarrativeDocument.narrative_id, NarrativeDocument.document_id).all()
    by_narr: dict[int, set[int]] = {}
    for nid, did in rows:
        by_narr.setdefault(nid, set()).add(did)
    res = client.get("/api/narratives", headers=_h(env, "cat_scoped"))
    assert res.status_code == 200
    returned = {n["id"]: n for n in res.json()}
    for nid, n in returned.items():
        visible = by_narr.get(nid, set()) - scopes["others"]
        assert n["document_count"] == len(visible), "document_count must not reveal documents from other cases"
    for nid, docs in by_narr.items():
        if docs and docs <= scopes["others"]:
            assert nid not in returned, f"narrative {nid} exists only through other cases' documents but was returned"


def test_analytics_endpoints_are_computed_only_from_in_scope_documents(env, client, scopes, monkeypatch):
    """Aggregate endpoints must not even *receive* other cases' documents."""
    import app.api.routes as routes

    seen: dict[str, set[int]] = {}

    def spy(name, real):
        def wrapper(docs, *a, **k):
            seen[name] = {d["id"] for d in docs if "id" in d}
            return real(docs, *a, **k)
        return wrapper

    monkeypatch.setattr(routes, "detect_coordination_patterns", spy("coordination", routes.detect_coordination_patterns))
    monkeypatch.setattr(routes, "detect_emerging_themes", spy("themes", routes.detect_emerging_themes))
    monkeypatch.setattr(routes, "build_network_graph", spy("network", routes.build_network_graph))
    monkeypatch.setattr(routes, "analyze_cross_platform_propagation", spy("propagation", routes.analyze_cross_platform_propagation))

    h = _h(env, "cat_scoped")
    for path in ("/api/coordination", "/api/themes", "/api/network", "/api/propagation"):
        assert client.get(path, headers=h).status_code == 200, path
    assert set(seen) == {"coordination", "themes", "network", "propagation"}
    for name, ids in seen.items():
        assert ids, f"{name}: expected documents to be analysed"
        assert not (ids & scopes["others"]), f"{name}: analysed {len(ids & scopes['others'])} document(s) from other cases"


def test_responses_do_not_contain_other_cases_content(env, client, scopes):
    with SessionLocal() as s:
        foreign_texts = [d.text[:60] for d in s.query(Document).filter(Document.id.in_(list(scopes["others"])[:25])).all()]
        own_texts = {d.text[:60] for d in s.query(Document).filter(Document.id.in_(scopes["own"])).all()}
    foreign_only = [t for t in foreign_texts if t not in own_texts]
    assert foreign_only
    h = _h(env, "cat_scoped")
    blob = json.dumps([client.get(p, headers=h).json() for p in ("/api/documents?limit=500", "/api/narratives", "/api/network", "/api/coordination", "/api/themes", "/api/propagation")])
    for t in foreign_only:
        assert t not in blob


# --------------------------------------------------------------------------------------------------
# Narrative / propagation paths on a PRIVATE database (the shared fixture has no narrative made only of
# another case's documents, so these paths would otherwise be skipped, not tested).
# --------------------------------------------------------------------------------------------------

@pytest.fixture
def private_db(tmp_path):
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.security import compute_sha256
    from app.database.models import Base, DocumentAppearance, Evidence, Investigation, Source
    from app.database.session import get_db

    engine = create_engine(f"sqlite:///{tmp_path / 'private.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    s = Session()
    base = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
    src = Source(name="Private wire", platform="news", source_type="public_web", url="https://example.invalid")
    s.add(src)
    s.flush()
    s.add_all([Investigation(id=1, title="Case one", research_question="q1", status="OPEN"),
               Investigation(id=2, title="Case two", research_question="q2", status="OPEN")])
    s.flush()

    def doc(i, text, inv):
        d = Document(source_id=src.id, title=text[:40], text=text, author=f"author_{i}", platform="news",
                     url=f"https://example.invalid/{i}", publication_timestamp=base + timedelta(hours=i),
                     collection_timestamp=base + timedelta(hours=i, minutes=5), content_hash=compute_sha256(text))
        s.add(d)
        s.flush()
        meta = {"investigation_id": inv} if inv else {}
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author=d.author, platform="news",
                                 publication_timestamp=d.publication_timestamp, collection_timestamp=d.collection_timestamp,
                                 raw_metadata=json.dumps(meta)))
        return d

    mine = doc(1, "Case two document about harbour logistics and customs delays at the border.", 2)
    theirs_a = doc(2, "Case one SECRET-ALPHA document about satellite procurement and export licences.", 1)
    theirs_b = doc(3, "Case one SECRET-BRAVO document about satellite procurement and export licences.", 1)
    shared_catalog = doc(4, "Unassigned catalog document about regional weather.", None)

    only_theirs = Narrative(name="Only case one narrative", description="d", status="ACTIVE")
    mixed = Narrative(name="Mixed narrative", description="d", status="ACTIVE")
    s.add_all([only_theirs, mixed])
    s.flush()
    s.add_all([NarrativeDocument(narrative_id=only_theirs.id, document_id=theirs_a.id),
               NarrativeDocument(narrative_id=only_theirs.id, document_id=theirs_b.id),
               NarrativeDocument(narrative_id=mixed.id, document_id=mine.id),
               NarrativeDocument(narrative_id=mixed.id, document_id=theirs_a.id),
               NarrativeDocument(narrative_id=mixed.id, document_id=shared_catalog.id)])
    s.commit()
    ids = {"mine": mine.id, "a": theirs_a.id, "b": theirs_b.id, "catalog": shared_catalog.id,
           "only_theirs": only_theirs.id, "mixed": mixed.id}
    s.close()

    def _override():
        sess = Session()
        try:
            yield sess
        finally:
            sess.close()

    api_app.dependency_overrides[get_db] = _override
    try:
        yield ids
    finally:
        api_app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_private_db_narrative_only_in_other_case_is_hidden_and_mixed_is_trimmed(env, client, private_db):
    h = _h(env, "cat_scoped")
    res = client.get("/api/narratives", headers=h)
    assert res.status_code == 200
    by_id = {n["id"]: n for n in res.json()}
    assert private_db["only_theirs"] not in by_id
    assert by_id[private_db["mixed"]]["document_count"] == 1  # own doc only: the case-one doc and the unassigned doc are not counted
    admin = {n["id"]: n for n in client.get("/api/narratives", headers=_h(env, "cat_admin")).json()}
    assert private_db["only_theirs"] in admin and admin[private_db["mixed"]]["document_count"] == 3


def test_private_db_propagation_by_narrative_id_is_404_for_other_cases_narrative(env, client, private_db):
    h = _h(env, "cat_scoped")
    hidden = client.get(f"/api/propagation?narrative_id={private_db['only_theirs']}", headers=h)
    missing = client.get("/api/propagation?narrative_id=987654", headers=h)
    assert hidden.status_code == 404 and missing.status_code == 404
    assert hidden.json() == missing.json(), "must be indistinguishable from a narrative that does not exist"
    assert client.get(f"/api/propagation?narrative_id={private_db['only_theirs']}", headers=_h(env, "cat_admin")).status_code == 200
    assert client.get(f"/api/propagation?narrative_id={private_db['mixed']}", headers=h).status_code == 200


def test_private_db_documents_and_text_never_include_other_cases_secret_markers(env, client, private_db):
    h = _h(env, "cat_scoped")
    blob = json.dumps([client.get(p, headers=h).json() for p in
                       ("/api/documents?limit=500", "/api/narratives", "/api/network", "/api/coordination", "/api/themes",
                        f"/api/propagation?narrative_id={private_db['mixed']}")])
    assert "SECRET-ALPHA" not in blob and "SECRET-BRAVO" not in blob
    ids = {d["id"] for d in client.get("/api/documents?limit=500", headers=h).json()}
    assert ids == {private_db["mine"]}, "option B: only the analyst's own case documents"
    admin_ids = {d["id"] for d in client.get("/api/documents?limit=500", headers=_h(env, "cat_admin")).json()}
    assert admin_ids == {private_db["mine"], private_db["a"], private_db["b"], private_db["catalog"]}


def test_private_db_unauthenticated_user_none_hides_all_case_documents():
    """Service-level fail-closed: with auth enforced, user=None hides every case-scoped document."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database.models import Base, DocumentAppearance, Investigation, Source
    from app.investigations.scoping import document_ids_hidden_from_user

    assert settings.AUTH_ENABLED
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="x", platform="news", source_type="public_web")
    s.add(src)
    s.add(Investigation(id=1, title="c", research_question="q", status="OPEN"))
    s.flush()
    d = Document(source_id=src.id, title="t", text="text body", author="a", platform="news", url="https://example.invalid/1",
                 content_hash="0" * 64)
    s.add(d)
    s.flush()
    s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author="a", platform="news",
                             raw_metadata=json.dumps({"investigation_id": 1})))
    s.commit()
    assert document_ids_hidden_from_user(s, None) == {d.id}


def test_policy_a_setting_restores_unassigned_catalog_visibility(env, client, private_db, monkeypatch):
    monkeypatch.setattr(settings, "UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED", True)
    ids = {d["id"] for d in client.get("/api/documents?limit=500", headers=_h(env, "cat_scoped")).json()}
    assert ids == {private_db["mine"], private_db["catalog"]}, "policy A: own case + unassigned, never another case"
    assert private_db["a"] not in ids and private_db["b"] not in ids


def test_unrestricted_analyst_and_admin_still_see_unassigned_documents(env, client, private_db):
    for name in ("cat_admin", "cat_unscoped"):
        ids = {d["id"] for d in client.get("/api/documents?limit=500", headers=_h(env, name)).json()}
        assert private_db["catalog"] in ids, name


def test_restricted_analyst_with_no_cases_sees_no_documents_at_all(env, client, private_db):
    assert client.get("/api/documents?limit=500", headers=_h(env, "cat_empty")).json() == []
    assert client.get("/api/narratives", headers=_h(env, "cat_empty")).json() == []
    coord = client.get("/api/coordination", headers=_h(env, "cat_empty")).json()
    assert coord["participating_accounts"] == []


def test_analytics_never_receive_unassigned_documents_for_a_restricted_analyst(env, client, private_db, monkeypatch):
    import app.api.routes as routes

    seen = {}
    for name, attr in (("coordination", "detect_coordination_patterns"), ("themes", "detect_emerging_themes"),
                       ("network", "build_network_graph"), ("propagation", "analyze_cross_platform_propagation")):
        real = getattr(routes, attr)
        monkeypatch.setattr(routes, attr, (lambda n, r: lambda docs, *a, **k: (seen.__setitem__(n, {d["id"] for d in docs}), r(docs, *a, **k))[1])(name, real))
    h = _h(env, "cat_scoped")
    for path in ("/api/coordination", "/api/themes", "/api/network", "/api/propagation"):
        assert client.get(path, headers=h).status_code == 200
    for name, ids in seen.items():
        assert private_db["catalog"] not in ids and private_db["a"] not in ids, name


def test_catalog_helpers_apply_the_policy():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database.models import Base, DocumentAppearance, Investigation, Source
    from app.investigations.scoping import catalog_restricted, document_visibility, get_operational_catalog_documents

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="x", platform="news", source_type="news")
    s.add_all([src, Investigation(id=1, title="c1", research_question="q"), Investigation(id=2, title="c2", research_question="q")])
    s.flush()

    def mk(i, inv):
        d = Document(source_id=src.id, title=f"t{i}", text=f"text body number {i}", author=f"a{i}", platform="news",
                     url=f"https://x.invalid/{i}", content_hash=f"{i:064d}")
        s.add(d); s.flush()
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author=d.author, platform="news",
                                 raw_metadata=json.dumps({"investigation_id": inv} if inv else {})))
        return d.id

    mine, other, free = mk(1, 1), mk(2, 2), mk(3, None)
    s.commit()
    restricted = User(username="r", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1])
    unrestricted = User(username="u", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=None)
    admin = User(username="a", role=Role.ADMIN, password_hash="x")
    inactive = User(username="i", role=Role.ANALYST, password_hash="x", is_active=False, authorized_investigation_ids=None)
    assert [catalog_restricted(u) for u in (restricted, unrestricted, admin, inactive, None)] == [True, False, False, True, True]
    ids = lambda u: {d.id for d in get_operational_catalog_documents(s, user=u, enforce_visibility=True)}
    assert ids(restricted) == {mine}
    assert ids(unrestricted) == {mine, other, free} and ids(admin) == {mine, other, free}
    assert ids(None) == set() and ids(inactive) == set()
    assert document_visibility(s, restricted).allows(free) is False


# --------------------------------------------------------------------------------------------------
# AI context (unscoped retrieval) honours the same policy
# --------------------------------------------------------------------------------------------------

def _ai_world():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.security import compute_sha256
    from app.database.models import Base, DocumentAppearance, Investigation, Source

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="Wire", platform="news", source_type="news")
    s.add(src)
    s.add_all([Investigation(id=1, title="Mine", research_question="q"), Investigation(id=2, title="Theirs", research_question="q")])
    s.flush()

    def mk(i, text, inv):
        d = Document(source_id=src.id, title=text[:30], text=text, author=f"a{i}", platform="news", url=f"https://x.invalid/{i}",
                     content_hash=compute_sha256(text))
        s.add(d)
        s.flush()
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author=d.author, platform="news",
                                 raw_metadata=json.dumps({"investigation_id": inv} if inv else {})))

    mk(1, "Harbour logistics customs delays at the border crossing this week", 1)
    mk(2, "SECRET-OTHERCASE satellite procurement licences harbour customs documents", 2)
    mk(3, "SECRET-UNASSIGNED harbour customs weather note", None)
    s.commit()
    return s


def _ctx_blob(s, user=None, system_context=False):
    from app.ai.context_builder import AnalyticalContextBuilder

    return json.dumps(AnalyticalContextBuilder(s).build_context("harbour customs", investigation_id=None, user=user,
                                                                system_context=system_context), default=str)


def test_ai_context_for_a_restricted_analyst_contains_only_their_case_documents():
    s = _ai_world()
    blob = _ctx_blob(s, User(username="r", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1]))
    assert "SECRET-OTHERCASE" not in blob and "SECRET-UNASSIGNED" not in blob


def test_ai_context_for_unrestricted_and_admin_includes_the_catalog():
    s = _ai_world()
    for u in (User(username="u", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=None),
              User(username="a", role=Role.ADMIN, password_hash="x")):
        blob = _ctx_blob(s, u)
        assert "SECRET-UNASSIGNED" in blob and "SECRET-OTHERCASE" in blob, u.username


def test_ai_context_without_identity_fails_closed_unless_system_context_is_explicit():
    s = _ai_world()
    anon = _ctx_blob(s)
    assert "SECRET-OTHERCASE" not in anon and "SECRET-UNASSIGNED" not in anon
    internal = _ctx_blob(s, system_context=True)
    assert "SECRET-UNASSIGNED" in internal


def test_ai_context_policy_a_setting_shows_unassigned_but_never_other_cases(monkeypatch):
    monkeypatch.setattr(settings, "UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED", True)
    s = _ai_world()
    blob = _ctx_blob(s, User(username="r", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1]))
    assert "SECRET-UNASSIGNED" in blob and "SECRET-OTHERCASE" not in blob


# --------------------------------------------------------------------------------------------------
# Object-level access and the remaining read paths (evidence minting, evidence search, counts)
# --------------------------------------------------------------------------------------------------

def _mint_world():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.security import compute_sha256
    from app.database.models import Base, DocumentAppearance, Evidence, Investigation, Source

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="Wire", platform="news", source_type="news")
    s.add(src)
    s.add_all([Investigation(id=1, title="Mine", research_question="q"), Investigation(id=2, title="Theirs", research_question="q")])
    s.flush()
    ids = {}
    for key, text, inv in (("mine", "Harbour logistics customs delays here", 1), ("other", "SECRET-OTHERCASE procurement licences", 2),
                           ("free", "SECRET-UNASSIGNED weather note for the region", None)):
        d = Document(source_id=src.id, title=text[:30], text=text, author=key, platform="news", url=f"https://x.invalid/{key}",
                     content_hash=compute_sha256(text))
        s.add(d)
        s.flush()
        s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author=key, platform="news",
                                 raw_metadata=json.dumps({"investigation_id": inv} if inv else {})))
        ids[key] = d.id
    s.add(Evidence(evidence_id="EVID-000001", investigation_id=None, source_id=src.id, document_id=ids["free"], excerpt="SECRET-UNASSIGNED weather",
                   evidence_type="text_excerpt"))
    s.commit()
    return s, ids


RESTRICTED = User(username="r", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=[1])
UNRESTRICTED = User(username="u", role=Role.ANALYST, password_hash="x", authorized_investigation_ids=None)


@pytest.mark.parametrize("target", ["other", "free"])
def test_restricted_analyst_cannot_mint_evidence_from_a_document_they_cannot_see(target):
    from app.database.models import Evidence
    from app.evidence.provenance import create_evidence_item

    s, ids = _mint_world()
    before = s.query(Evidence).count()
    with pytest.raises(ValueError, match="not found"):
        create_evidence_item(s, ids[target], "SECRET", investigation_id=1, user=RESTRICTED)
    assert s.query(Evidence).count() == before, "nothing may be created"


def test_refusal_is_indistinguishable_from_a_missing_document():
    from app.evidence.provenance import create_evidence_item

    s, ids = _mint_world()
    msgs = []
    for did in (ids["other"], 987654):
        with pytest.raises(ValueError) as e:
            create_evidence_item(s, did, "x", investigation_id=1, user=RESTRICTED)
        msgs.append(str(e.value).replace(str(did), "N"))
    assert msgs[0] == msgs[1]


def test_restricted_analyst_can_still_mint_from_their_own_case_document():
    from app.evidence.provenance import create_evidence_item

    s, ids = _mint_world()
    ev = create_evidence_item(s, ids["mine"], "Harbour logistics", investigation_id=1, user=RESTRICTED, require_excerpt_in_source=True)
    assert ev.investigation_id == 1


def test_unrestricted_analyst_can_mint_from_catalog_and_other_cases():
    from app.evidence.provenance import create_evidence_item

    s, ids = _mint_world()
    for key in ("free", "other"):
        create_evidence_item(s, ids[key], "SECRET", investigation_id=None, user=UNRESTRICTED)


def test_policy_a_lets_restricted_analyst_mint_from_unassigned_but_never_from_another_case(monkeypatch):
    from app.evidence.provenance import create_evidence_item

    monkeypatch.setattr(settings, "UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED", True)
    s, ids = _mint_world()
    create_evidence_item(s, ids["free"], "SECRET", investigation_id=1, user=RESTRICTED)
    with pytest.raises(ValueError):
        create_evidence_item(s, ids["other"], "SECRET", investigation_id=1, user=RESTRICTED)


def test_search_available_evidence_hides_the_unassigned_catalog_from_restricted_analysts(monkeypatch):
    from app.investigations.workflow import search_available_evidence

    s, ids = _mint_world()
    assert search_available_evidence(s, 1, user=RESTRICTED) == []
    assert [e.evidence_id for e in search_available_evidence(s, 1, user=UNRESTRICTED)] == ["EVID-000001"]
    assert search_available_evidence(s, 1) == [], "anonymous with auth enforced fails closed"
    assert [e.evidence_id for e in search_available_evidence(s, 1, system_context=True)] == ["EVID-000001"]
    monkeypatch.setattr(settings, "UNASSIGNED_CATALOG_VISIBLE_TO_SCOPED", True)
    assert [e.evidence_id for e in search_available_evidence(s, 1, user=RESTRICTED)] == ["EVID-000001"]


def test_ui_evidence_search_query_returns_nothing_unassigned_for_a_restricted_user(monkeypatch):
    from app.ui import case_widgets as cw
    import app.ui.context as ctx

    s, ids = _mint_world()
    monkeypatch.setattr(ctx, "get_ui_user", lambda: RESTRICTED)
    assert cw.evidence_search_query(s, None, None, eager=False).count() == 0
    monkeypatch.setattr(ctx, "get_ui_user", lambda: UNRESTRICTED)
    assert cw.evidence_search_query(s, None, None, eager=False).count() == 1

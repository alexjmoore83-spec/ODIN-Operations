"""
Service-boundary authorization (P2-1): a UI permission check is not sufficient, so every service function
that mutates case-scoped data must refuse a caller without a valid identity and authorization, even when
called directly (bypassing the UI and the REST API).

For each guarded operation the matrix checks:
  * anonymous caller (authentication enforced)        -> refused, no state change
  * inactive user                                      -> refused, no state change
  * case-scoped analyst for a DIFFERENT case           -> refused, no state change, no existence oracle
  * case-scoped analyst for the OWN case               -> permitted
  * explicit internal ``system_context``               -> permitted (and never inferred from user=None)
  * administrator                                      -> permitted everywhere

Everything runs against an in-memory SQLite database with synthetic users.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth.models import Role, User
from app.collection.orchestrator import SystemContext
from app.core.config import settings
from app.core.security import compute_sha256
from app.database.models import (
    AnalyticFinding, Base, Detection, Document, DocumentAppearance, Evidence, EvidenceHypothesisEvaluation,
    Hypothesis, Investigation, Source, Watchlist,
)
from app.change_detection.service import ChangeDetectionService
from app.investigations.access import authorize_case_action
from app.investigations.workflow import (
    attach_evidence_to_investigation, create_hypothesis, delete_evaluation, delete_hypothesis,
    detach_evidence_from_investigation, save_synthesis_as_finding, set_evidence_hypothesis_evaluation,
    update_hypothesis, validate_evaluation,
)
from app.watchlists.service import WatchlistService


def _user(name, role=Role.ANALYST, scoped=None, active=True):
    return User(username=name, role=role, password_hash="x", is_active=active, authorized_investigation_ids=scoped)


ADMIN = _user("svc_admin", Role.ADMIN)
OWN = _user("svc_own", scoped=[1])           # authorized for case 1 only
OTHER = _user("svc_other", scoped=[2])       # authorized for case 2 only (target data lives in case 1)
UNSCOPED = _user("svc_unscoped", scoped=None)
INACTIVE = _user("svc_inactive", scoped=[1], active=False)
VIEWER_NO_CASES = _user("svc_empty", scoped=[])


@pytest.fixture
def db():
    assert settings.AUTH_ENABLED, "these tests assert behaviour with authentication enforced"
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    src = Source(name="Wire", platform="news", source_type="public_web", url="https://example.invalid")
    s.add(src)
    s.add_all([Investigation(id=1, title="Case one", research_question="q", status="OPEN"),
               Investigation(id=2, title="Case two", research_question="q", status="OPEN")])
    s.flush()
    d = Document(source_id=src.id, title="t", text="Body of the document for evidence.", author="a", platform="news",
                 url="https://example.invalid/1", content_hash=compute_sha256("Body of the document for evidence."))
    s.add(d)
    s.flush()
    s.add(DocumentAppearance(document_id=d.id, source_id=src.id, url=d.url, author="a", platform="news",
                             raw_metadata=json.dumps({"investigation_id": 1})))
    ev1 = Evidence(evidence_id="EVID-000001", investigation_id=1, source_id=src.id, document_id=d.id, excerpt="Body of the document", evidence_type="text_excerpt")
    ev2 = Evidence(evidence_id="EVID-000002", investigation_id=None, source_id=src.id, document_id=d.id, excerpt="Body of the document", evidence_type="text_excerpt")
    s.add_all([ev1, ev2])
    s.flush()
    h = Hypothesis(investigation_id=1, title="H1", description="d", status="ACTIVE")
    s.add(h)
    s.flush()
    ev = EvidenceHypothesisEvaluation(hypothesis_id=h.id, evidence_id="EVID-000001", assessment="NEUTRAL", diagnostic_weight=1.0, analyst_validated=False)
    s.add(ev)
    wl = Watchlist(name="WL1", investigation_id=1, queries_json='["q"]', providers_json='["mock"]', enabled=False, status="DISABLED")
    gwl = Watchlist(name="GLOBAL", investigation_id=None, queries_json='["q"]', providers_json='["mock"]', enabled=False, status="DISABLED")
    s.add_all([wl, gwl])
    s.flush()
    det = Detection(watchlist_id=wl.id, investigation_id=1, detection_type="VOLUME_SPIKE", title="T", description="D",
                    baseline_value="1", current_value="2", change_value="1", status="NEW")
    s.add(det)
    s.commit()
    s.info_ids = {"hyp": h.id, "eval": ev.id, "wl": wl.id, "gwl": gwl.id, "det": det.id}
    try:
        yield s
    finally:
        s.close()


def _snapshot(s):
    s.expire_all()
    return {
        "ev_inv": {e.evidence_id: e.investigation_id for e in s.query(Evidence).all()},
        "hyps": [(h.id, h.title, h.status) for h in s.query(Hypothesis).order_by(Hypothesis.id)],
        "evals": [(e.id, e.analyst_validated) for e in s.query(EvidenceHypothesisEvaluation).order_by(EvidenceHypothesisEvaluation.id)],
        "findings": s.query(AnalyticFinding).count(),
        "wls": [(w.id, w.enabled, w.status) for w in s.query(Watchlist).order_by(Watchlist.id)],
        "dets": [(d.id, d.status) for d in s.query(Detection).order_by(Detection.id)],
    }


# --- operations: (label, callable(session, ids, **identity) -> result) -------------------------------------
def _op_attach(s, ids, **idn):
    return attach_evidence_to_investigation(s, 1, "EVID-000002", **idn)


def _op_detach(s, ids, **idn):
    return detach_evidence_from_investigation(s, 1, "EVID-000001", **idn)


def _op_create_hyp(s, ids, **idn):
    return create_hypothesis(s, 1, "New hypothesis", "Description text", **idn)


def _op_update_hyp(s, ids, **idn):
    return update_hypothesis(s, 1, ids["hyp"], title="Renamed", **idn)


def _op_delete_hyp(s, ids, **idn):
    return delete_hypothesis(s, 1, ids["hyp"], **idn)


def _op_eval(s, ids, **idn):
    return set_evidence_hypothesis_evaluation(s, 1, ids["hyp"], "EVID-000001", "CONSISTENT", **idn)


def _op_del_eval(s, ids, **idn):
    return delete_evaluation(s, 1, ids["hyp"], "EVID-000001", **idn)


def _op_validate_eval(s, ids, **idn):
    return validate_evaluation(s, 1, ids["eval"], True, **idn)


def _op_save_finding(s, ids, **idn):
    return save_synthesis_as_finding(s, 1, "OBSERVED: a plain statement without citations.", **idn)


def _wl(s):
    return WatchlistService(s)


def _op_wl_create(s, ids, **idn):
    return _wl(s).create_watchlist(name="New WL", investigation_id=1, queries=["q"], providers=["rss"], **idn)


def _op_wl_enable(s, ids, **idn):
    return _wl(s).enable_watchlist(ids["wl"], schedule="hourly", **idn)


def _op_wl_disable(s, ids, **idn):
    return _wl(s).disable_watchlist(ids["wl"], **idn)


def _op_wl_delete(s, ids, **idn):
    return _wl(s).delete_watchlist(ids["wl"], **idn)


def _op_cd_status(s, ids, **idn):
    return ChangeDetectionService(s).update_status(ids["det"], "REVIEWED", **idn)


def _op_cd_explain(s, ids, **idn):
    return ChangeDetectionService(s).explain_detection(ids["det"], **idn)


def _op_cd_eval(s, ids, **idn):
    class _Engine:
        def evaluate_watchlist(self, wid):
            return []

    return ChangeDetectionService(s, engine=_Engine()).evaluate_watchlist(ids["wl"], **idn)


OPS = {
    "attach_evidence": _op_attach, "detach_evidence": _op_detach, "create_hypothesis": _op_create_hyp,
    "update_hypothesis": _op_update_hyp, "delete_hypothesis": _op_delete_hyp, "set_evaluation": _op_eval,
    "delete_evaluation": _op_del_eval, "validate_evaluation": _op_validate_eval, "save_finding": _op_save_finding,
    "watchlist_create": _op_wl_create, "watchlist_enable": _op_wl_enable, "watchlist_disable": _op_wl_disable,
    "watchlist_delete": _op_wl_delete, "detection_status": _op_cd_status, "detection_explain": _op_cd_explain,
    "detection_evaluate": _op_cd_eval,
}
WATCHLIST_OPS = {k for k in OPS if k.startswith("watchlist")} | {"detection_evaluate"}


def _identity(kind, who=None, op=None):
    """Keyword identity for the call. Watchlist/detection services take SystemContext or bool respectively."""
    if kind == "anon":
        return {}
    if kind == "system":
        if op in {k for k in OPS if k.startswith("watchlist")}:
            return {"system_context": SystemContext("pytest")}
        return {"system_context": True}
    return {"user": who}


def _refused(op, result_or_exc):
    """Normalise: tuple-style services return (.., False, msg); raising services raise PermissionError."""
    if isinstance(result_or_exc, PermissionError):
        return True, str(result_or_exc)
    r = result_or_exc
    if isinstance(r, tuple):
        if r and r[-2:-1] == (False,):
            return True, str(r[-1])
        if len(r) == 2 and r[0] is False:
            return True, str(r[1])
        return False, ""
    if r is False:
        return True, ""
    return False, ""


def _call(op, s, ids, **idn):
    try:
        return OPS[op](s, ids, **idn)
    except PermissionError as exc:
        return exc
    except ValueError as exc:  # services that raise for missing records
        return exc


DENIED = [("anon", None), ("inactive", INACTIVE), ("other_case", OTHER), ("empty_scope", VIEWER_NO_CASES)]


@pytest.mark.parametrize("op", sorted(OPS))
@pytest.mark.parametrize("label,who", DENIED, ids=[d[0] for d in DENIED])
def test_unauthorized_callers_are_refused_and_change_nothing(db, op, label, who):
    before = _snapshot(db)
    idn = {} if who is None else {"user": who}
    res = _call(op, db, db.info_ids, **idn)
    refused, _msg = _refused(op, res)
    assert refused, f"{op} as {label} must be refused, got {res!r}"
    assert _snapshot(db) == before, f"{op} as {label} changed state despite refusal"


@pytest.mark.parametrize("op", sorted(OPS))
def test_refusals_do_not_leak_other_cases_or_internal_details(db, op):
    res = _call(op, db, db.info_ids, user=OTHER)
    _, msg = _refused(op, res)
    assert "Traceback" not in msg and "sqlite" not in msg.lower() and "EVID-" not in msg
    assert "Case one" not in msg, "refusal must not reveal the target case's title"


@pytest.mark.parametrize("op", sorted(set(OPS) - {"watchlist_delete", "detection_explain"}))
def test_authorized_own_case_analyst_is_permitted(db, op):
    res = _call(op, db, db.info_ids, user=OWN)
    refused, msg = _refused(op, res)
    assert not refused, f"{op} must be permitted for the case's analyst: {res!r}"


@pytest.mark.parametrize("op", sorted(set(OPS) - {"detection_explain"}))
@pytest.mark.parametrize("who", [ADMIN, UNSCOPED], ids=["admin", "unscoped_analyst"])
def test_admin_and_unscoped_analyst_are_permitted(db, op, who):
    """One identity per fresh database: destructive operations must not be replayed on the same data."""
    res = _call(op, db, db.info_ids, user=who)
    refused, _ = _refused(op, res)
    assert not refused, f"{op} as {who.username}: {res!r}"


@pytest.mark.parametrize("op", sorted(set(OPS) - {"detection_explain"}))
def test_explicit_system_context_is_the_only_anonymous_path(db, op):
    res = _call(op, db, db.info_ids, **_identity("system", op=op))
    refused, _ = _refused(op, res)
    assert not refused, f"{op} with explicit system_context must be permitted: {res!r}"


def test_user_none_is_never_treated_as_system_context(db):
    before = _snapshot(db)
    for op in OPS:
        refused, _ = _refused(op, _call(op, db, db.info_ids))
        assert refused, f"{op}: anonymous call must fail closed"
    assert _snapshot(db) == before


def test_scoped_analyst_cannot_modify_global_watchlist_but_unscoped_can(db):
    ids = db.info_ids
    svc = WatchlistService(db)
    with pytest.raises(PermissionError):
        svc.disable_watchlist(ids["gwl"], user=OWN)
    with pytest.raises(PermissionError):
        svc.delete_watchlist(ids["gwl"], user=OWN)
    assert svc.disable_watchlist(ids["gwl"], user=UNSCOPED).enabled is False
    assert svc.delete_watchlist(ids["gwl"], user=ADMIN) is True


def test_changing_an_identifier_cannot_reach_another_cases_record(db):
    """Authorization follows the stored record's case, not an id the caller chooses."""
    ids = db.info_ids
    # OTHER is authorized for case 2 only. Passing investigation_id=2 with a case-1 hypothesis must not work.
    h, ok, msg = update_hypothesis(db, 2, ids["hyp"], title="hijack", user=OTHER)
    assert not ok
    assert db.query(Hypothesis).filter_by(id=ids["hyp"]).one().title == "H1"
    # A watchlist's case comes from the row itself.
    with pytest.raises(PermissionError):
        WatchlistService(db).delete_watchlist(ids["wl"], user=OTHER)
    assert db.query(Watchlist).filter_by(id=ids["wl"]).count() == 1
    # A detection's case comes from the row itself.
    with pytest.raises(PermissionError):
        ChangeDetectionService(db).update_status(ids["det"], "DISMISSED", user=OTHER)
    assert db.query(Detection).filter_by(id=ids["det"]).one().status == "NEW"


def test_auth_disabled_local_dev_still_allows_anonymous_operator(db, monkeypatch):
    """Documented exception: with AUTH_ENABLED=false (isolated local dev) user=None is the local operator."""
    monkeypatch.setattr(settings, "AUTH_ENABLED", False)
    res = _call("create_hypothesis", db, db.info_ids)
    assert not _refused("create_hypothesis", res)[0]


def test_authorize_case_action_contract():
    assert authorize_case_action(None, 1, "x") is not None
    assert authorize_case_action(None, 1, "x", system_context=True) is None
    assert authorize_case_action(OWN, 1, "x") is None
    assert authorize_case_action(OWN, 2, "x") is not None
    assert authorize_case_action(INACTIVE, 1, "x") is not None
    assert authorize_case_action(OWN, None, "x") is not None, "case-scoped analyst may not write global items"
    assert authorize_case_action(UNSCOPED, None, "x") is None
    assert authorize_case_action(OWN, 1, "x", require_admin=True) is not None
    assert authorize_case_action(ADMIN, 99, "x", require_admin=True) is None


# --------------------------------------------------------------------------------------------------
# Report generation (an export path) is also a privileged read of case data.
# --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("gen_name", ["generate_analyst_report", "generate_executive_brief"])
def test_report_generators_fail_closed_without_identity(db, gen_name):
    import app.reporting.analyst_report as ar
    import app.reporting.executive_summary as es

    gen = getattr(ar, gen_name, None) or getattr(es, gen_name)
    for who in (None, INACTIVE, OTHER, VIEWER_NO_CASES):
        kwargs = {} if who is None else {"user": who}
        with pytest.raises(PermissionError):
            gen(db, 1, **kwargs)


@pytest.mark.parametrize("gen_name", ["generate_analyst_report", "generate_executive_brief"])
def test_report_generators_permit_case_analyst_admin_and_explicit_system_context(db, gen_name):
    import app.reporting.analyst_report as ar
    import app.reporting.executive_summary as es

    gen = getattr(ar, gen_name, None) or getattr(es, gen_name)
    for kwargs in ({"user": OWN}, {"user": ADMIN}, {"user": UNSCOPED}, {"system_context": True}):
        out = gen(db, 1, **kwargs)
        assert isinstance(out, dict) and out


def test_report_refusal_message_does_not_reveal_case_details(db):
    from app.reporting.analyst_report import generate_analyst_report

    with pytest.raises(PermissionError) as exc:
        generate_analyst_report(db, 1, user=OTHER)
    assert "Case one" not in str(exc.value)

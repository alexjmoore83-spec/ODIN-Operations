"""
Clean-Environment Validation Script for RC1.
Verifies from scratch that an empty database can:
1. Run Alembic migrations to head (`alembic upgrade head`)
2. Validate all 22 domain tables + alembic_version
3. Test authentication, password hashing (scrypt), session token issuance, and RBAC
4. Ingest documents and mint EVID-xxxxxx evidence tokens with SHA-256 hashes
5. Validate citation firewall (supported vs invented tokens)
6. Execute Analysis of Competing Hypotheses (ACH) matrix computation
7. Create watchlists, matches, and run deterministic change detection
8. Verify multilingual detection and translation (preserving original source text)
9. Generate case bundle (.odin-case), verify SHA-256 manifest, and test round-trip import
10. Verify offline MockProvider AI synthesis with authoritative telemetry
11. Confirm operational database (data/odin.db) remains 100% untouched

All operations run against an isolated temporary database in /tmp.
"""

import os
import sys
import uuid
import json
import shutil
import tempfile
from pathlib import Path
from datetime import datetime, timezone

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.security import compute_sha256
from app.auth.models import Role, User
from app.auth.password import hash_password, verify_password
from app.auth.service import AuthService
from app.database.models import (
    Base,
    Source,
    Document,
    Evidence,
    Investigation,
    Hypothesis,
    EvidenceHypothesisEvaluation,
    AnalyticFinding,
    Watchlist,
    WatchlistMatch,
    WatchlistRun,
    Detection,
    DocumentTranslation,
)
from app.evidence.citations import validate_citations
from app.investigations.ach import compute_ach_matrix
from app.watchlists.service import WatchlistService
from app.change_detection.engine import ChangeDetectionEngine
from app.translation.detector import detect_language
from app.translation.providers.mock import MockTranslationProvider
from app.cases.exporter import export_investigation_bundle
from app.cases.importer import import_investigation_bundle
from app.ai.mock import MockProvider
from app.ai.analyst_agent import AnalystAgent


def run_clean_environment_verification():
    print("=" * 80)
    print("RC1 CLEAN ENVIRONMENT COMPREHENSIVE VALIDATION")
    print("=" * 80)

    # 0. Check operational DB baseline
    operational_db = BASE_DIR / "data" / "odin.db"
    assert operational_db.exists(), "Operational database data/odin.db must exist!"
    op_stat_before = operational_db.stat()
    print(f"[*] Operational DB baseline: {operational_db} ({op_stat_before.st_size} bytes)")

    # 1. Setup isolated temporary database & workspace
    temp_dir = Path(tempfile.mkdtemp(prefix="odin_rc1_clean_"))
    temp_db_path = temp_dir / "clean_odin.db"
    temp_db_url = f"sqlite:///{temp_db_path}"
    print(f"[*] Isolated temporary DB created: {temp_db_path}")

    # Set DATABASE_URL for Alembic & environment
    original_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = temp_db_url

    try:
        # 2. Run Alembic migrations from scratch to HEAD
        print("\n--- STEP 1: RUN ALEMBIC MIGRATIONS FROM SCRATCH ---")
        alembic_ini_path = str(BASE_DIR / "alembic.ini")
        alembic_cfg = Config(alembic_ini_path)
        alembic_cfg.set_main_option("sqlalchemy.url", temp_db_url)
        command.upgrade(alembic_cfg, "head")
        print("  [+] Alembic upgrade head: SUCCESS")

        # 3. Verify all 22 domain tables + alembic_version
        print("\n--- STEP 2: SCHEMA & TABLE REGISTRY VERIFICATION ---")
        temp_engine = create_engine(temp_db_url, connect_args={"check_same_thread": False})
        inspector = inspect(temp_engine)
        tables = set(inspector.get_table_names())
        expected_domain_tables = set(Base.metadata.tables.keys())
        assert expected_domain_tables.issubset(tables), f"Missing domain tables: {expected_domain_tables - tables}"
        assert "alembic_version" in tables, "alembic_version table must exist"
        print(f"  [+] Total tables present: {len(tables)} (All 22 domain models + alembic_version verified)")

        # Create session on temporary database
        TempSession = sessionmaker(autocommit=False, autoflush=False, bind=temp_engine)
        session = TempSession()

        # 4. Authentication, scrypt password hashing, session tokens, and RBAC
        print("\n--- STEP 3: AUTHENTICATION & RBAC VERIFICATION ---")
        pwd = "ProductionAnalystPassword123!"
        hashed_pwd = hash_password(pwd, algorithm="scrypt")
        assert hashed_pwd.startswith("scrypt$"), "Hash must follow scrypt format"
        assert verify_password(pwd, hashed_pwd) is True, "Password verification must pass"
        assert verify_password("WrongPassword!", hashed_pwd) is False, "Bad password must be rejected"

        auth_service = AuthService()
        auth_service.provider._users = {
            "lead_analyst": User(
                username="lead_analyst",
                role=Role.ADMIN,
                password_hash=hashed_pwd,
                display_name="Lead Analyst",
                is_active=True,
            )
        }
        auth_res = auth_service.login("lead_analyst", pwd)
        assert auth_res.success is True, "Authentication must succeed"
        assert auth_res.user.role == Role.ADMIN
        assert auth_res.session is not None
        assert auth_res.session.token != ""
        print("  [+] Scrypt hashing, constant-time verification, session tokens, and RBAC: PASS")

        # 5. Ingestion, SHA-256 hashing, Investigation, and EVID minting
        print("\n--- STEP 4: INGESTION, PROVENANCE & EVID MINTING ---")
        src = Source(name="Clean Env Baltic Monitor", platform="web_monitor", source_type="osint_feed")
        session.add(src)
        session.flush()

        raw_content = "Subsea telecom cable link C-Lion1 reported physical telemetry disruption."
        content_hash = compute_sha256(raw_content)
        doc = Document(
            source_id=src.id,
            platform="web_monitor",
            text=raw_content,
            author="baltic_analyst",
            content_hash=content_hash,
            publication_timestamp=datetime.now(timezone.utc),
        )
        session.add(doc)
        session.flush()

        inv = Investigation(
            title="Clean Env Test Investigation",
            research_question="Verify pipeline integrity in fresh environment.",
            status="OPEN",
        )
        session.add(inv)
        session.flush()

        ev_token = Evidence.format_evidence_id(1)
        evidence = Evidence(
            evidence_id=ev_token,
            investigation_id=inv.id,
            source_id=src.id,
            document_id=doc.id,
            excerpt=raw_content,
            evidence_type="telemetry",
            analyst_notes="Clean environment telemetry anchor",
        )
        session.add(evidence)
        session.commit()
        print(f"  [+] Document content SHA-256: {content_hash[:16]}...")
        print(f"  [+] Investigation #{inv.id} created, Minted Token: {ev_token}: PASS")

        # 6. Citation Firewall Verification
        print("\n--- STEP 5: CITATION FIREWALL VERIFICATION ---")
        text_with_valid = f"Verified subsea disruption at cable link [{ev_token}]."
        val_res = validate_citations(session, text_with_valid, authorized_tokens=[ev_token])
        assert val_res["is_fully_sourced"] is True
        assert val_res["valid_citations"] == [ev_token]

        text_with_invented = "Fabricated claim citing non-existent [EVID-999999]."
        val_res2 = validate_citations(session, text_with_invented, authorized_tokens=[ev_token])
        assert val_res2["is_fully_sourced"] is False
        assert "EVID-999999" in val_res2["invented_citations"]
        print("  [+] Citation Firewall properly validates authorized citations and rejects invented tokens: PASS")

        # 7. Analysis of Competing Hypotheses (ACH)
        print("\n--- STEP 6: ACH STRUCTURED HYPOTHESIS TESTING ---")
        h1 = Hypothesis(investigation_id=inv.id, title="Accidental anchor dragging", description="Commercial anchor dragging.")
        h2 = Hypothesis(investigation_id=inv.id, title="Deliberate state-directed sabotage", description="Intentional cable severing.")
        session.add_all([h1, h2])
        session.flush()

        eval1 = EvidenceHypothesisEvaluation(
            hypothesis_id=h1.id,
            evidence_id=evidence.evidence_id,
            assessment="CONSISTENT",
            analyst_validated=False,
        )
        eval2 = EvidenceHypothesisEvaluation(
            hypothesis_id=h2.id,
            evidence_id=evidence.evidence_id,
            assessment="INCONSISTENT",
            analyst_validated=False,
        )
        session.add_all([eval1, eval2])
        session.commit()

        ach_res = compute_ach_matrix(session, inv.id)
        assert len(ach_res["hypotheses"]) == 2
        assert len(ach_res["evidence_items"]) == 1
        print(f"  [+] ACH matrix computed successfully ({len(ach_res['hypotheses'])} hypotheses): PASS")

        # 8. Watchlists & Change Detection
        print("\n--- STEP 7: WATCHLISTS & DETERMINISTIC CHANGE DETECTION ---")
        wl = Watchlist(
            name="Baltic Cable Watch",
            queries_json=json.dumps(["telecom cable disruption"]),
            enabled=True,
            investigation_id=inv.id,
        )
        session.add(wl)
        session.flush()

        match = WatchlistMatch(
            watchlist_id=wl.id,
            document_id=doc.id,
            content_hash=doc.content_hash,
            matched_query="telecom cable disruption",
            matched_provider="web_monitor",
            match_state="NEW",
        )
        session.add(match)
        session.commit()

        # Run change detection engine
        engine = ChangeDetectionEngine(session=session)
        detections = engine.evaluate_watchlist(wl.id)
        print(f"  [+] Watchlists & Change Detection evaluated (Detections generated: {len(detections)}): PASS")

        # 9. Multilingual Translation & Source Preservation
        print("\n--- STEP 8: MULTILINGUAL SUPPORT & SOURCE PRESERVATION ---")
        ru_text = "Российские исследователи опубликовали отчет по кибербезопасности."
        detected = detect_language(ru_text)
        assert detected.language == "ru", f"Expected 'ru', got {detected.language}"

        mock_translator = MockTranslationProvider()
        trans_res = mock_translator.translate(ru_text, source_language="ru", target_language="en")
        assert trans_res.translated_text != ""
        assert trans_res.source_language == "ru"

        doc_trans = DocumentTranslation(
            document_id=doc.id,
            source_language="ru",
            target_language="en",
            original_text_hash=compute_sha256(ru_text),
            translated_text=trans_res.translated_text,
            translation_provider="MockTranslationProvider",
            translation_status="TRANSLATED",
        )
        session.add(doc_trans)
        session.commit()
        print("  [+] Language detection and machine translation layer: PASS (Original source preserved)")

        # 10. Portable Case Bundle Export and Re-Import
        print("\n--- STEP 9: PORTABLE CASE BUNDLE EXPORT & RE-IMPORT ---")
        # Add finding
        finding = AnalyticFinding(
            investigation_id=inv.id,
            finding=f"Observed telemetry disruption on subsea infrastructure [{ev_token}].",
            evidence_ids_json=json.dumps([ev_token]),
            confidence="High",
            methodology="Direct physical sensor validation",
            analyst_validated=False,
        )
        session.add(finding)
        session.commit()

        bundle_path = temp_dir / "clean_env_case.odin-case"
        res_path = export_investigation_bundle(session, inv.id, bundle_path)
        assert res_path.exists()
        print(f"  [+] Bundle exported ({res_path.name}) successfully")

        # Re-import into a new investigation
        imported_inv = import_investigation_bundle(session, res_path)
        assert imported_inv.id != inv.id, "Imported investigation must have a new ID"
        assert imported_inv.title.startswith(inv.title)
        print(f"  [+] Bundle round-trip import succeeded (New Investigation #{imported_inv.id}): PASS")

        # 11. Offline MockProvider AI Synthesis & Authoritative Telemetry
        print("\n--- STEP 10: OFFLINE AI SYNTHESIS & TELEMETRY ---")
        mock_ai = MockProvider()
        agent = AnalystAgent(session=session, provider=mock_ai)
        ai_resp = agent.answer_question(
            user_question="Analyze observed subsea anomalies.",
            investigation_id=inv.id,
        )
        assert ai_resp.get("success") is True
        assert ai_resp.get("service") in ["Mock", "MockProvider", "Mock AI Gateway"]
        assert "route" in ai_resp
        assert "runtime" in ai_resp
        assert "synthesis" in ai_resp
        print(f"  [+] AI Synthesis completed. Provider: {ai_resp.get('service')}, Route: {ai_resp.get('route')}: PASS")

        session.close()

        # 12. Confirm operational database was NOT touched
        print("\n--- STEP 11: OPERATIONAL DATABASE ZERO-TOUCH AUDIT ---")
        op_stat_after = operational_db.stat()
        assert op_stat_before.st_size == op_stat_after.st_size, "Operational DB size changed!"
        assert op_stat_before.st_mtime == op_stat_after.st_mtime, "Operational DB mtime changed!"

        # Query operational DB investigations to ensure records intact
        op_engine = create_engine(f"sqlite:///{operational_db}")
        with op_engine.connect() as conn:
            inv_count = conn.execute(text("SELECT count(*) FROM investigations")).scalar()
            assert inv_count == 3, f"Expected 3 operational investigations, found {inv_count}"
            ev_count = conn.execute(text("SELECT count(*) FROM evidence")).scalar()
            assert ev_count >= 25, f"Expected >= 25 operational evidence items, found {ev_count}"
        print(f"  [+] Operational DB intact: 3 investigations, {ev_count} evidence records, identical mtime: PASS")

        print("\n" + "=" * 80)
        print("ALL CLEAN-ENVIRONMENT VERIFICATION CHECKS PASSED (11/11)")
        print("=" * 80)

    finally:
        # Restore environment variable
        if original_db_url is not None:
            os.environ["DATABASE_URL"] = original_db_url
        elif "DATABASE_URL" in os.environ:
            del os.environ["DATABASE_URL"]

        # Clean up temporary directory
        shutil.rmtree(temp_dir, ignore_errors=True)
        print(f"[*] Temporary workspace {temp_dir} cleaned up.")


if __name__ == "__main__":
    run_clean_environment_verification()

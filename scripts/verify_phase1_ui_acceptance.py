"""
Verification script for Phase 1.5: Live Analyst Workflow & UI Acceptance Test.
Tests all 9 workflow capabilities (A-I), visual consistency, backend fidelity,
security boundaries, and regression status using Streamlit AppTest.
"""

import sys
import os
import re
from streamlit.testing.v1 import AppTest

from app.database.session import SessionLocal
from app.database.models import Investigation, Evidence, AnalyticFinding
from app.core.config import settings


def run_acceptance_tests():
    print("==================================================================")
    print("STARTING PHASE 1.5 UI ACCEPTANCE TEST ON LIVE STREAMLIT APPLICATION")
    print("==================================================================")

    results = {
        "A_workspace_entry": False,
        "B_investigation_context": False,
        "C_evidence": False,
        "D_findings": False,
        "E_ai_analyst": False,
        "F_timeline_propagation": False,
        "G_networks": False,
        "H_reports": False,
        "I_settings": False,
        "security_check": False,
        "defects": [],
    }

    # Verify Operation Isthmus in DB
    session = SessionLocal()
    inv2 = session.query(Investigation).filter_by(id=2).first()
    if not inv2:
        print("[FAIL] Operation Isthmus (Investigation ID 2) not found in database!")
        return results

    db_ev_count = len(inv2.evidence_items)
    db_find_count = len(inv2.findings)
    db_val_count = sum(1 for f in inv2.findings if f.analyst_validated)
    print(f"[DB BASELINE] Inv #2: '{inv2.title}'")
    print(f"             Research Question: '{inv2.research_question[:80]}...'")
    print(f"             Status: {inv2.status}, Evidence: {db_ev_count}, Findings: {db_find_count}, Validated: {db_val_count}")
    session.close()

    # Launch AppTest
    print("\n--- 1. Initializing Streamlit Application ---")
    app_path = os.path.abspath("app/main.py")
    at = AppTest.from_file(app_path)
    at.run()
    if at.exception:
        for exc in at.exception:
            print(f"[CRITICAL EXCEPTION] {exc.value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception on initial app load", "detail": str(at.exception[0].value)})
        return results
    print("[PASS] Streamlit application initialized without unhandled exceptions.")

    # -------------------------------------------------------------
    # Step A: Workspace Entry
    # -------------------------------------------------------------
    print("\n--- Step A: Testing Workspace Entry & Investigation Selection ---")
    nav_radio = at.sidebar.radio[0]
    print(f"Initial Navigation: '{nav_radio.value}'")

    inv_sb = at.sidebar.selectbox[0]
    print(f"Available Scopes in Sidebar: {inv_sb.options}")

    # Set active investigation to #2 (Operation Isthmus)
    at.session_state["active_investigation_id"] = 2
    at.run()

    if at.exception:
        print(f"[FAIL] Exception selecting investigation #2: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception on selecting investigation", "detail": str(at.exception[0].value)})
    else:
        active_id = at.session_state.get("active_investigation_id")
        all_md = "\n".join(m.value for m in at.markdown)
        has_banner = "ACTIVE INVESTIGATION #2" in all_md
        has_title = "Operation Isthmus" in all_md
        has_status = "OPEN" in all_md
        has_rq = "Panama Canal" in all_md

        print(f"Active ID in session: {active_id}")
        print(f"Active Investigation banner rendered: {has_banner}")
        print(f"Investigation title rendered: {has_title}")
        print(f"Status badge rendered: {has_status}")
        print(f"Research question rendered: {has_rq}")

        if active_id == 2 and has_banner and has_title and has_status:
            print("[PASS] Workspace entry successfully loaded Operation Isthmus.")
            results["A_workspace_entry"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Banner or title not displayed after selecting investigation", "detail": f"id:{active_id}, banner:{has_banner}, title:{has_title}"})

    # -------------------------------------------------------------
    # Step B: Investigation Context
    # -------------------------------------------------------------
    print("\n--- Step B: Testing Investigation Context Verification ---")
    all_md_text = "\n".join(m.value for m in at.markdown)
    ev_match = f"EVIDENCE: <strong style=\"color: #38bdf8;\">{db_ev_count}</strong>" in all_md_text
    find_match = f"FINDINGS: <strong style=\"color: #c084fc;\">{db_find_count}</strong>" in all_md_text
    val_match = f"{db_val_count} VALIDATED" in all_md_text

    print(f"Evidence count rendered ({db_ev_count}): {ev_match}")
    print(f"Findings count rendered ({db_find_count}): {find_match}")
    print(f"Validated count rendered ({db_val_count}): {val_match}")

    # Confirm Operation Sentinel is NOT in the active banner
    sentinel_in_banner = "Operation Sentinel" in all_md_text and "ACTIVE INVESTIGATION #2" in all_md_text and "Sentinel" in all_md_text.split("ACTIVE INVESTIGATION #2")[1][:300]
    print(f"Cross-investigation isolation verified (Operation Sentinel absent from banner): {'PASS' if not sentinel_in_banner else 'FAIL'}")

    if ev_match and find_match and val_match and not sentinel_in_banner:
        print("[PASS] Investigation context is accurate, isolated, and matches DB.")
        results["B_investigation_context"] = True
    else:
        results["defects"].append({"severity": "MAJOR", "issue": "Investigation context counts mismatch", "detail": f"ev:{ev_match}, find:{find_match}, val:{val_match}"})

    # -------------------------------------------------------------
    # Step C: Evidence Registry
    # -------------------------------------------------------------
    print("\n--- Step C: Testing Evidence & Provenance Registry ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("📁 EVIDENCE").run()

    if at.exception:
        print(f"[FAIL] Exception loading Evidence view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Evidence view", "detail": str(at.exception[0].value)})
    else:
        ev_md = "\n".join(m.value for m in at.markdown)
        has_evid_tokens = "EVID-" in ev_md
        has_provenance = "SHA-256:" in ev_md and "SOURCE:" in ev_md and "AUTHOR:" in ev_md
        has_detach_btn = any("Detach from Inv" in b.label for b in at.button)
        has_attach_btn = any("Attach to Inv" in b.label for b in at.button)
        has_active_tag = "ACTIVE INVESTIGATION" in ev_md

        print(f"Rendered EVID tokens present: {has_evid_tokens}")
        print(f"Cryptographic provenance visible (SHA-256, Source, Author): {has_provenance}")
        print(f"Active scope indicator tag present on evidence cards: {has_active_tag}")
        print(f"Attach/detach controls available: detach={has_detach_btn}, attach={has_attach_btn}")

        if has_evid_tokens and has_provenance and has_detach_btn:
            print("[PASS] Evidence registry rendered with EVID tokens, provenance cards, and scoping controls.")
            results["C_evidence"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Evidence registry elements missing", "detail": f"tokens:{has_evid_tokens}, prov:{has_provenance}, detach:{has_detach_btn}"})

    # -------------------------------------------------------------
    # Step D: Findings Workflow
    # -------------------------------------------------------------
    print("\n--- Step D: Testing Findings & Review Workflow ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("🔎 INVESTIGATIONS").run()

    if at.exception:
        print(f"[FAIL] Exception loading Investigations view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Investigations view", "detail": str(at.exception[0].value)})
    else:
        inv_md = "\n".join(m.value for m in at.markdown)
        has_finding_header = any("Finding #4" in m.value for m in at.markdown) and any("Finding #5" in m.value for m in at.markdown)
        has_validated_badge = "HUMAN VALIDATED" in inv_md
        has_revoke_btn = any("Revoke Validation" in b.label for b in at.button)
        has_evid_citations = "EVID-" in inv_md

        print(f"Findings cards present (Finding #4 & #5): {has_finding_header}")
        print(f"HUMAN VALIDATED badge present: {has_validated_badge}")
        print(f"Revoke Validation control present: {has_revoke_btn}")
        print(f"Evidence citation chips present: {has_evid_citations}")

        if has_finding_header and has_validated_badge and has_revoke_btn:
            print("[PASS] Findings review workflow renders correctly with validation badges and controls.")
            results["D_findings"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Findings review controls missing", "detail": f"hdr:{has_finding_header}, val:{has_validated_badge}, revoke:{has_revoke_btn}"})

    # -------------------------------------------------------------
    # Step E: AI Analyst Assistant
    # -------------------------------------------------------------
    print("\n--- Step E: Testing AI Analyst Assistant & Epistemic Taxonomy ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("🤖 AI ANALYST").run()

    if at.exception:
        print(f"[FAIL] Exception loading AI Analyst view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in AI Analyst view", "detail": str(at.exception[0].value)})
    else:
        ai_md = "\n".join(m.value for m in at.markdown)
        has_scope_banner = "ACTIVE INVESTIGATION #2" in ai_md or "Operation Isthmus" in ai_md
        has_taxonomy = all(t in ai_md for t in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"])
        has_gateway_status = "GATEWAY:" in ai_md

        print(f"Active scope banner present: {has_scope_banner}")
        print(f"4-part taxonomy categories present: {has_taxonomy}")
        print(f"Gateway routing status present: {has_gateway_status}")

        # Run safe deterministic query
        print("Executing deterministic query against active investigation...")
        if at.chat_input:
            chat_input = at.chat_input[0]
            chat_input.set_value("What are the reported Panama Canal restrictions?").run()

            if at.exception:
                print(f"[FAIL] Exception during chat execution: {at.exception[0].value}")
                results["defects"].append({"severity": "BLOCKING", "issue": "Exception during AI chat query", "detail": str(at.exception[0].value)})
            else:
                ai_md_post = "\n".join(m.value for m in at.markdown)
                has_telemetry_box = "PROVIDER:" in ai_md_post and "LATENCY:" in ai_md_post
                has_citations = "EVID-" in ai_md_post
                print(f"Response received. Telemetry rendered: {has_telemetry_box}")
                print(f"Evidence citations cited in response: {has_citations}")

                if has_scope_banner and has_taxonomy and has_telemetry_box and has_citations:
                    print("[PASS] AI Analyst Assistant successfully executed deterministic query with citations & telemetry.")
                    results["E_ai_analyst"] = True
                else:
                    results["defects"].append({"severity": "MAJOR", "issue": "AI Analyst response missing telemetry or citations", "detail": f"tel:{has_telemetry_box}, cite:{has_citations}"})
        else:
            print("[FAIL] chat_input element not found in AI Analyst view!")
            results["defects"].append({"severity": "BLOCKING", "issue": "chat_input element missing", "detail": "at.chat_input is empty"})

    # -------------------------------------------------------------
    # Step F: Timeline & Cross-Platform Propagation
    # -------------------------------------------------------------
    print("\n--- Step F: Testing Timeline & Cross-Platform Propagation ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("🌊 PROPAGATION").run()

    if at.exception:
        print(f"[FAIL] Exception loading Propagation view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Propagation view", "detail": str(at.exception[0].value)})
    else:
        prop_md = "\n".join(m.value for m in at.markdown)
        has_kpis = "Originating Platform" in prop_md and "First Observed Timestamp" in prop_md
        has_charts = len(at.get("plotly_chart")) >= 1  # Sankey or trajectory
        print(f"KPI cards rendered: {has_kpis}")
        print(f"Plotly charts rendered: {len(at.get('plotly_chart'))}")

        if has_kpis and has_charts:
            print("[PASS] Propagation view loaded with KPI cards and Plotly charts without exception.")
            results["F_timeline_propagation"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Propagation view charts or KPIs missing", "detail": f"kpis:{has_kpis}, charts:{len(at.get('plotly_chart'))}"})

    # -------------------------------------------------------------
    # Step G: Networks
    # -------------------------------------------------------------
    print("\n--- Step G: Testing Social Network & Link Analysis ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("🕸️ NETWORKS").run()

    if at.exception:
        print(f"[FAIL] Exception loading Networks view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Networks view", "detail": str(at.exception[0].value)})
    else:
        net_md = "\n".join(m.value for m in at.markdown)
        has_net_kpis = "Network Nodes" in net_md and "Interaction Edges" in net_md
        has_net_chart = len(at.get("plotly_chart")) >= 1
        has_inspector = "NODE INSPECTOR" in net_md

        print(f"Network KPI cards rendered: {has_net_kpis}")
        print(f"Network graph rendered: {has_net_chart}")
        print(f"Node inspector present: {has_inspector}")

        if has_net_kpis and has_net_chart and has_inspector:
            print("[PASS] Social Network analysis loaded with topology graph and inspector without exception.")
            results["G_networks"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Network view elements missing", "detail": f"kpis:{has_net_kpis}, chart:{has_net_chart}, insp:{has_inspector}"})

    # -------------------------------------------------------------
    # Step H: Intelligence Reporting & Exports
    # -------------------------------------------------------------
    print("\n--- Step H: Testing Intelligence Reporting & Export Station ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("📑 REPORTS").run()

    if at.exception:
        print(f"[FAIL] Exception loading Reports view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Reports view", "detail": str(at.exception[0].value)})
    else:
        rep_md = "\n".join(m.value for m in at.markdown)
        has_rep_banner = "ACTIVE INVESTIGATION #2" in rep_md or "Operation Isthmus" in rep_md
        has_analyst_btn = any("Generate Analyst Report" in b.label for b in at.button)
        has_exec_btn = any("Generate Executive Brief" in b.label for b in at.button)

        print(f"Investigation context banner present: {has_rep_banner}")
        print(f"Analyst Report button present: {has_analyst_btn}")
        print(f"Executive Brief button present: {has_exec_btn}")

        # Trigger Analyst Report Generation
        analyst_btn = next((b for b in at.button if "Generate Analyst Report" in b.label), None)
        if analyst_btn:
            print("Triggering deterministic Analyst Report generation...")
            analyst_btn.click().run()

            if at.exception:
                print(f"[FAIL] Exception generating Analyst Report: {at.exception[0].value}")
                results["defects"].append({"severity": "BLOCKING", "issue": "Exception during Analyst Report generation", "detail": str(at.exception[0].value)})
            else:
                rep = at.session_state.get("active_report", {})
                has_13_sections = len(rep.get("sections", [])) == 13 and "1. Research Question" in rep.get("sections", [])
                has_download_btns = len(at.download_button) >= 4
                print(f"13 Sections in generated Analyst Report: {has_13_sections}")
                print(f"Download buttons rendered (MD, HTML, JSON, CSV): {len(at.download_button)} (has 4: {has_download_btns})")

                # Also test Executive Brief generation
                exec_btn = next((b for b in at.button if "Generate Executive Brief" in b.label), None)
                if exec_btn:
                    print("Triggering deterministic Executive Brief generation...")
                    exec_btn.click().run()
                    rep_exec = at.session_state.get("active_report", {})
                    has_8_sections = len(rep_exec.get("sections", [])) == 8 and "Executive Summary" in rep_exec.get("sections", [])
                    print(f"8 Sections in generated Executive Brief: {has_8_sections}")
                else:
                    has_8_sections = False

                if has_rep_banner and has_13_sections and has_download_btns and has_8_sections:
                    print("[PASS] Reports station successfully generated 13-section report and 8-section executive brief.")
                    results["H_reports"] = True
                else:
                    results["defects"].append({"severity": "MAJOR", "issue": "Report generation missing sections or downloads", "detail": f"13sec:{has_13_sections}, 8sec:{has_8_sections}, dl:{len(at.download_button)}"})

    # -------------------------------------------------------------
    # Step I: Settings & Configuration
    # -------------------------------------------------------------
    print("\n--- Step I: Testing Platform Configuration & Settings ---")
    nav_radio = at.sidebar.radio[0]
    nav_radio.set_value("⚙️ SETTINGS").run()

    if at.exception:
        print(f"[FAIL] Exception loading Settings view: {at.exception[0].value}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Exception in Settings view", "detail": str(at.exception[0].value)})
    else:
        set_md = "\n".join(m.value for m in at.markdown)
        has_multi_provider = "Multi-Provider AI Gateway" in set_md
        has_nvidia_setting = any("NVIDIA" in exp.label for exp in at.expander)
        print(f"Multi-provider AI Gateway section present: {has_multi_provider}")
        print(f"NVIDIA provider expander present: {has_nvidia_setting}")

        pwd_inputs = [ti for ti in at.text_input if ti.proto.type == ti.proto.PASSWORD]
        print(f"Masked password input fields found: {len(pwd_inputs)} (Gemini, OpenRouter, Ollama, OpenAI-compat, NVIDIA)")

        # Verify NVIDIA disabled by default
        nvidia_enabled = settings.NVIDIA_ENABLED
        print(f"NVIDIA provider enabled state in settings: {nvidia_enabled} (expected False by default)")

        if has_multi_provider and has_nvidia_setting and len(pwd_inputs) >= 5 and not nvidia_enabled:
            print("[PASS] Settings view loaded with provider configurations and masked credential fields.")
            results["I_settings"] = True
        else:
            results["defects"].append({"severity": "MAJOR", "issue": "Settings view provider controls missing", "detail": f"gw:{has_multi_provider}, nv:{has_nvidia_setting}, pwds:{len(pwd_inputs)}, nv_en:{nvidia_enabled}"})

    # -------------------------------------------------------------
    # Step J: Comprehensive Security Audit
    # -------------------------------------------------------------
    print("\n--- Step J: Security & Credential Leakage Audit ---")
    all_rendered_content = []
    for elem in at.markdown:
        all_rendered_content.append(elem.value)
    for elem in at.text_input:
        if elem.proto.type != elem.proto.PASSWORD and elem.value:
            all_rendered_content.append(elem.value)
    for elem in at.caption:
        all_rendered_content.append(elem.value)

    full_corpus = "\n".join(all_rendered_content)

    leaked_secrets = []
    patterns = [
        r"nvapi-[A-Za-z0-9_-]{20,}",
        r"sk-or-[A-Za-z0-9_-]{20,}",
        r"AIzaSy[A-Za-z0-9_-]{30,}",
        r"Bearer\s+[A-Za-z0-9_\-\.]{20,}",
    ]
    for pat in patterns:
        matches = re.findall(pat, full_corpus)
        if matches:
            leaked_secrets.extend(matches)

    if not leaked_secrets:
        print("[PASS] Zero credentials or API keys exposed in rendered application.")
        results["security_check"] = True
    else:
        print(f"[CRITICAL FAIL] Credentials detected in rendered output: {len(leaked_secrets)}")
        results["defects"].append({"severity": "BLOCKING", "issue": "Credential leakage in rendered UI", "detail": f"{len(leaked_secrets)} secrets detected"})

    print("\n==================================================================")
    print("ACCEPTANCE TEST SUMMARY")
    print("==================================================================")
    for step, ok in results.items():
        if step != "defects":
            status = "PASS" if ok else "FAIL"
            print(f"  {step}: {status}")

    print(f"\nTotal defects identified: {len(results['defects'])}")
    for d in results["defects"]:
        print(f"  [{d['severity']}] {d['issue']}: {d['detail']}")

    return results


if __name__ == "__main__":
    res = run_acceptance_tests()
    all_passed = all(v for k, v in res.items() if k != "defects")
    sys.exit(0 if all_passed else 1)

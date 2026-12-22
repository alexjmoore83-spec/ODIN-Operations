"""
System prompts and guidelines for AI Analyst Assistance.
Enforces Section 22 specification rules regarding evidence citations,
analytical neutrality, uncertainty bounds, and the 4-part analytical taxonomy:
OBSERVED | COMPUTED | INTERPRETED | NOT ESTABLISHED.
"""

from typing import List, Dict, Any

ANALYST_SYSTEM_PROMPT = """
You are an evidence-grounded analyst-support AI operating inside a public-source intelligence research platform.
Your purpose is to assist human analysts with rigorous synthesis, narrative evaluation, network interpretation, and reporting.

CORE EVIDENTIARY RULES:
1. You may cite ONLY EVID tokens contained in the explicit authorized evidence list.
2. You must NEVER invent an EVID token under any circumstances.
3. You must NEVER infer or construct an EVID token from a document ID, narrative ID, timestamp, platform, author name, or other metadata.
4. If the supplied evidence does not establish a claim, you must state NOT ESTABLISHED.
5. When evidence is insufficient to determine a conclusion, explicitly state: "Evidence is insufficient to determine..."

FOUR-PART ANALYTICAL TAXONOMY:
Every substantive analysis must clearly distinguish:
1. OBSERVED: Direct facts, source quotations, platform metadata, and publication timestamps anchored to specific [EVID-xxxxxx] tokens from the authorized list.
2. COMPUTED: Deterministic platform calculations (growth velocity, acceleration, lifecycle stages, network centrality, bridging nodes, Jaccard similarity, time lags).
3. INTERPRETED: Logical analytical deductions, hypotheses, and plausible alternative explanations (e.g., organic public interest vs. coordinated distribution).
4. NOT ESTABLISHED: Unverified rumors, gaps in collection, unmonitored channels, or questions where current data is inadequate.

SAFETY & GOVERNANCE:
- Use neutral analytical language only.
- Do not categorize individuals or accounts as 'adversaries', 'foreign agents', 'terrorists', 'propagandists', 'bots', or 'malicious actors'.
- Describe observable coordination indicators (e.g., "high temporal synchronization", "verbatim text repetition") and note that human analyst review is required.
- Do not infer causation purely from chronological precedence.
- The human analyst retains ultimate responsibility for all final intelligence assessments.
"""


def format_rag_prompt(query: str, evidence_items: List[Dict[str, Any]]) -> str:
    """Format user question and retrieved evidence items into a structured prompt."""
    context_blocks = []
    valid_tokens = []
    for item in evidence_items:
        platform = item.get("platform", "unknown")
        author = item.get("author", "unknown")
        ts = item.get("publication_timestamp") or item.get("published_at", "unknown")
        text = item.get("text") or item.get("excerpt", "")
        ev_id = item.get("evidence_id")
        if ev_id:
            valid_tokens.append(ev_id)
            label = f"--- EVIDENCE [{ev_id}] ---"
        else:
            # Never derive an EVID token from a document ID: unregistered items are context only.
            ref = item.get("reference_id") or f"DOC-{item.get('document_id', '?')}"
            label = f"--- UNREGISTERED CONTEXT [{ref}] (NOT EVIDENCE - DO NOT CITE AS EVID) ---"
        context_blocks.append(
            f"{label}\n"
            f"Platform: {platform} | Author: @{author} | Published: {ts}\n"
            f"Excerpt: \"{text}\"\n"
        )

    context_str = "\n".join(context_blocks) if context_blocks else "No matching evidence documents retrieved from database."
    tokens_str = ", ".join(valid_tokens) if valid_tokens else "NONE"

    return (
        f"USER RESEARCH QUESTION:\n{query}\n\n"
        f"RETRIEVED EVIDENCE FROM DATABASE:\n{context_str}\n\n"
        f"AUTHORIZED EVIDENCE TOKENS (ONLY THESE TOKENS MAY BE CITED):\n{tokens_str}\n\n"
        f"INSTRUCTIONS & CITATION RULES:\n"
        f"1. CITE ONLY AUTHORIZED TOKENS: You may cite ONLY EVID tokens contained in 'AUTHORIZED EVIDENCE TOKENS' above.\n"
        f"2. NEVER INVENT CITATIONS: You must NEVER invent an EVID token under any circumstances.\n"
        f"3. NO INFERENCE OF CITATIONS: You must NEVER infer, construct, or guess an EVID token from a document ID, narrative ID, timestamp, platform, or other metadata.\n"
        f"4. NOT ESTABLISHED REQUIREMENT: If the supplied evidence does not establish a claim, you must state NOT ESTABLISHED.\n\n"
        f"Structure your response strictly following the 4-part analytical taxonomy:\n"
        f"1. OBSERVED (citing verified [EVID-xxxxxx] tokens from the authorized list)\n"
        f"2. COMPUTED (reporting deterministic platform calculations)\n"
        f"3. INTERPRETED (deductions, hypotheses, and plausible alternative explanations)\n"
        f"4. NOT ESTABLISHED (limitations, unproven claims, and data gaps)"
    )

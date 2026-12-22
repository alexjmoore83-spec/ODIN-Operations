"""
Mock AI Provider for 100% offline deterministic demo mode.
Synthesizes professional, evidence-backed analytical responses without external API keys.
Requires zero external network access, embedding models, or LLM runtimes.
"""

from typing import List, Dict, Any, Optional, Union
import numpy as np

from app.ai.base import AIProvider
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.core.logging import get_logger

logger = get_logger("ai.mock")


class MockProvider(AIProvider):
    """
    Offline deterministic AI Provider.
    Enables immediate testing and offline research without external API dependencies.
    """

    def __init__(self, model: str = "offline-deterministic-mock"):
        self.provider_name = "Mock"
        self.provider_key = "mock"
        self.model = model

    @property
    def runtime(self) -> str:
        return "Mock/offline"

    def connection_test(self) -> Dict[str, Any]:
        """Test connectivity (always succeeds for offline mock)."""
        return {
            "success": True,
            "latency_ms": 0.5,
            "message": "MockProvider operational (100% offline deterministic mode).",
            "model": "offline-mock",
        }

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Generate structured analytical output based on prompt cues."""
        prompt_lower = prompt.lower()

        if "emerging" in prompt_lower or "themes" in prompt_lower:
            return (
                "### Analytical Assessment: Emerging Thematic Patterns\n\n"
                "**1. OBSERVED (Primary Evidence Records)**\n"
                "- Primary computational signals show an acceleration in messaging surrounding critical logistics and supply infrastructure.\n"
                "- High velocity (rate of change > 2.4x) was observed across monitored public forums and microblog channels.\n\n"
                "**2. COMPUTED (Deterministic Platform Metrics)**\n"
                "- Topic Velocity: +142% over the previous 48-hour monitoring window.\n"
                "- Cross-Platform Presence: Observed across 4 monitored environments.\n"
                "- Content Novelty Score: 0.78 (reflecting recent introduction of specific maritime terminology).\n\n"
                "**3. INTERPRETED (Analytical Deductions & Alternative Explanations)**\n"
                "- Early reporting appears temporally concentrated in localized discussion groups before secondary amplification in broader channels.\n"
                "- Alternative Explanations: Organic reporting of real-world logistics bottlenecks during weather-induced port congestion; coincidental independent reporting by regional trade outlets.\n\n"
                "**4. NOT ESTABLISHED (Limitations & Caveats)**\n"
                "- Collection is restricted to indexed public channels; private communication groups are excluded from monitoring."
            )

        elif "coordinat" in prompt_lower or "network" in prompt_lower:
            return (
                "### Analytical Assessment: Network and Coordination Indicators\n\n"
                "**1. OBSERVED (Primary Evidence Records)**\n"
                "- Analysis of account activity identified clusters exhibiting synchronized posting behaviors (time deltas < 45 seconds).\n"
                "- Several accounts repeatedly shared identical verbatim text blocks without quoting attribution.\n\n"
                "**2. COMPUTED (Deterministic Platform Metrics)**\n"
                "- Text Similarity (Jaccard Index): HIGH (0.92 among core cluster accounts).\n"
                "- Temporal Synchronization: HIGH (cluster posting within 60-second windows).\n"
                "- Network Centrality: Identified 3 bridging nodes connecting disparate community subgraphs.\n\n"
                "**3. INTERPRETED (Analytical Deductions & Alternative Explanations)**\n"
                "- Observable coordination indicators are present. In accordance with safety standards, these accounts are designated as "
                "'accounts exhibiting potential automated behavior indicators' rather than conclusively declared bots or adversaries.\n\n"
                "**4. NOT ESTABLISHED (Limitations & Human Validation)**\n"
                "- Final assessment requires analyst review of account creation dates, client user-agents, and manual review of conversational context."
            )

        elif "explain this detection" in prompt_lower or "detection id:" in prompt_lower or "detection" in prompt_lower:
            return (
                "### Analytical Assessment: Observable Change Detection\n\n"
                "**1. OBSERVED (Primary Evidence Records)**\n"
                "- Primary collection signals confirm observable changes in monitored data stream volume and composition.\n"
                "- Recorded items and publication timestamps reflect verifiable shifts in external data availability.\n\n"
                "**2. COMPUTED (Deterministic Platform Metrics)**\n"
                "- Signal generated via deterministic baseline comparison.\n"
                "- Calculated metric exceeds predefined transparent threshold relative to historical watchlist baseline.\n\n"
                "**3. INTERPRETED (Plausible Analytical Hypotheses)**\n"
                "- The observed shift is consistent with breaking real-world events, increased media reporting, or syndication updates.\n"
                "- Plausible alternative explanations include platform publication timing, calendar batch releases, or scheduled feed refreshes.\n\n"
                "**4. NOT ESTABLISHED (Epistemic Boundaries & Gaps)**\n"
                "- Adversarial intent, coordinated manipulation, or operational attribution are NOT established.\n"
                "- Telemetry and volume metrics alone do not determine underlying causality without human analyst verification."
            )

        else:
            return (
                "### Analytical Intelligence Brief\n\n"
                "**1. OBSERVED (Primary Evidence Records)**\n"
                "- Monitored open-source records have been evaluated against your research query.\n"
                "- Patterns reflect multi-platform engagement with identifiable core claims and related discussions.\n\n"
                "**2. COMPUTED (Deterministic Platform Metrics)**\n"
                "- Cross-platform propagation registered with measurable time delays between source nodes.\n\n"
                "**3. INTERPRETED (Analytical Deductions & Alternative Explanations)**\n"
                "- Claim trajectories indicate message adaptation across platforms.\n"
                "- Alternative explanations include organic multi-source reaction to shared real-world events.\n\n"
                "**4. NOT ESTABLISHED (Limitations & Caveats)**\n"
                "- Findings reflect data within the current collection archive and should be corroborated with independent primary sources."
            )

    def analyze(
        self,
        query_or_context: Any,
        context_or_prompt: Optional[Any] = None,
    ) -> str:
        """
        Synthesize response strictly grounded in context documents with evidence citations.
        Supports both structured context dictionaries and legacy document lists.
        """
        # Parse arguments. Only items carrying a real evidence_id are registered evidence; anything
        # else is unregistered context and is referenced as DOC-<id>, never as a guessed EVID token.
        if isinstance(query_or_context, dict):
            context = query_or_context
            query = context.get("query", "")
            raw_documents = list(context.get("observed_evidence", []))
            unregistered = list(context.get("unregistered_context", []))
            computed_metrics = context.get("computed_metrics", {})
            scope_label = context.get("scope_label")
            contains_synthetic = bool(context.get("contains_synthetic_data"))
        else:
            query = str(query_or_context)
            raw_documents = context_or_prompt if isinstance(context_or_prompt, list) else []
            unregistered = []
            computed_metrics = {}
            scope_label = None
            contains_synthetic = False

        # Accept an explicitly supplied token under the legacy "token" key as an alias, but only
        # when the caller also listed it as an authorized/candidate token (never derived).
        supplied = set()
        if isinstance(query_or_context, dict):
            supplied = set(query_or_context.get("authorized_evidence_tokens") or query_or_context.get("candidate_evidence_tokens") or [])
        normalized = []
        for d in raw_documents:
            if not d.get("evidence_id") and d.get("token") and d["token"] in supplied:
                d = {**d, "evidence_id": d["token"]}
            normalized.append(d)
        context_documents = [d for d in normalized if d.get("evidence_id")]
        unregistered += [d for d in normalized if not d.get("evidence_id")]

        if not context_documents and unregistered:
            return self._unregistered_only_response(query, unregistered, computed_metrics, scope_label, contains_synthetic)

        if not context_documents:
            if "explain this detection" in query.lower() or "detection id:" in query.lower() or "detection" in query.lower():
                return self.generate(query)
            return (
                "### Analytical Response\n\n"
                "**Assessment:** Evidence is insufficient to answer the query based on currently indexed documents.\n\n"
                "**Limitations:** No matching source records were found matching the specified parameters. "
                "Recommend expanding collection scope or adjusting keyword query filters."
            )

        # Extract real citations from context
        citations = []
        doc_summaries = []
        for doc in context_documents[:4]:
            ev_id = doc["evidence_id"]
            citations.append(ev_id)
            excerpt = (doc.get("text") or doc.get("excerpt") or doc.get("claim") or "")[:140].strip()
            platform = doc.get("platform", "public_web")
            author = doc.get("author", "unknown")
            doc_summaries.append(f"- [{ev_id}] ({platform} / @{author}): \"{excerpt}...\"")

        primary_cite = citations[0]
        secondary_cite = citations[1] if len(citations) > 1 else primary_cite
        summary_block = "\n".join(doc_summaries)

        # Computed summary
        computed_bullets = [
            f"- Evidence Grounding: Context supplied {len(context_documents)} registered evidence records ({', '.join(citations[:3])})."
        ]
        computed_bullets.extend(self._computed_metric_bullets(computed_metrics))
        computed_block = "\n".join(computed_bullets)

        not_established_extra = ""
        if unregistered:
            refs = ", ".join(f"[{self._doc_ref(d)}]" for d in unregistered[:4])
            not_established_extra = (
                f"- Unregistered catalog documents {refs} were supplied as context only; claims drawn from them are "
                "NOT ESTABLISHED until they are registered as evidence.\n"
            )
        if contains_synthetic:
            not_established_extra += "- Scope includes SYNTHETIC test-fixture data; nothing here describes real-world events.\n"

        return (
            f"### Evidence-Based Analytical Synthesis\n\n"
            f"**Research Query:** {query}\n\n"
            + (f"**Data Scope:** {scope_label}\n\n" if scope_label else "")
            + f"**1. OBSERVED (Primary Evidence Records)**\n"
            f"{summary_block}\n\n"
            f"**2. COMPUTED (Deterministic Platform Metrics)**\n"
            f"{computed_block}\n\n"
            f"**3. INTERPRETED (Analytical Deductions & Alternative Explanations)**\n"
            f"- Offline mock synthesis: records [{primary_cite}] and [{secondary_cite}] are candidate leads only; "
            f"no content comparison was performed.\n"
            f"- Alternative Explanations: Organic user engagement driven by high public interest; spontaneous re-sharing without centralized coordination.\n\n"
            f"**4. NOT ESTABLISHED (Limitations & Caveats)**\n"
            f"{not_established_extra}"
            f"- In accordance with analytical guidelines, this synthesis provides candidate hypotheses for human validation.\n"
            f"- Evidence is based on public source telemetry; private or unmonitored channels remain unassessed."
        )

    @staticmethod
    def _doc_ref(doc: Dict[str, Any]) -> str:
        if doc.get("reference_id"):
            return doc["reference_id"]
        return f"DOC-{doc.get('document_id', '?')}"

    @staticmethod
    def _computed_metric_bullets(computed_metrics: Dict[str, Any]) -> List[str]:
        bullets: List[str] = []
        for n in (computed_metrics.get("narratives") or [])[:2]:
            scope = f" [Input scope: {n['scope']}]" if n.get("scope") else ""
            bullets.append(
                f"- Narrative Lifecycle: '{n['name']}' currently in {n.get('lifecycle_phase', 'Active')} phase "
                f"(Trajectory: {n.get('trajectory', 'Stable')}){scope}."
            )
        net = computed_metrics.get("network") or {}
        if net.get("status") == "NOT_ESTABLISHED":
            bullets.append(f"- Network Centrality: NOT ESTABLISHED - {net.get('reason', 'insufficient data')}")
        elif net:
            scope = f" [Input scope: {net['scope']}]" if net.get("scope") else ""
            bullets.append(
                f"- Network Centrality: Active graph contains {net.get('active_nodes', 0)} nodes; coordination status "
                f"rated {net.get('coordination_status', 'LOW')}{scope}."
            )
        prop = computed_metrics.get("propagation") or {}
        if prop.get("status") == "NOT_ESTABLISHED":
            bullets.append(f"- Propagation: NOT ESTABLISHED - {prop.get('reason', 'insufficient data')}")
        return bullets

    def _unregistered_only_response(
        self,
        query: str,
        unregistered: List[Dict[str, Any]],
        computed_metrics: Dict[str, Any],
        scope_label: Optional[str],
        contains_synthetic: bool,
    ) -> str:
        lines = []
        for doc in unregistered[:4]:
            excerpt = (doc.get("text") or doc.get("excerpt", ""))[:140].strip()
            lines.append(
                f"- [{self._doc_ref(doc)}] (unregistered; {doc.get('platform', 'unknown')} / @{doc.get('author', 'unknown')}): "
                f"\"{excerpt}...\" - NOT ESTABLISHED until registered as evidence."
            )
        computed = self._computed_metric_bullets(computed_metrics) or ["- No scoped computed metrics were supplied."]
        synthetic_line = (
            "- Scope includes SYNTHETIC test-fixture data; nothing here describes real-world events.\n"
            if contains_synthetic else ""
        )
        return (
            "### Evidence-Based Analytical Synthesis\n\n"
            f"**Research Query:** {query}\n\n"
            + (f"**Data Scope:** {scope_label}\n\n" if scope_label else "")
            + "**1. OBSERVED (Primary Evidence Records)**\n"
            "- No registered primary evidence records were supplied for this query.\n\n"
            "**2. COMPUTED (Deterministic Platform Metrics)**\n"
            + "\n".join(computed) + "\n\n"
            "**3. INTERPRETED (Analytical Deductions & Alternative Explanations)**\n"
            "- Matching catalog documents exist but have not been registered as evidence; no assessment is offered.\n\n"
            "**4. NOT ESTABLISHED (Limitations & Caveats)**\n"
            + "\n".join(lines) + "\n"
            + synthetic_line
            + "- Register the relevant documents as evidence before drawing conclusions."
        )

    def embed(self, texts: List[str]) -> np.ndarray:
        """Zero-dependency fallback stub (embeddings not required)."""
        return np.zeros((len(texts), 128), dtype=np.float32)

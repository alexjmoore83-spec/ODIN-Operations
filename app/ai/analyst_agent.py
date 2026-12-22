"""
AI Analyst Agent Module.
Implements the evidence-grounded analyst support workflow:
USER QUESTION -> ANALYTICAL CONTEXT BUILDER -> AI PROVIDER GATEWAY ->
EVIDENCE SYNTHESIS -> CITATION VALIDATION -> ANALYST UI.

Decoupled from local model weights, transformers, and local vector indices.
Core deterministic analysis operates independently without requiring an LLM.
"""

from typing import Dict, List, Any, Optional, Callable
from sqlalchemy.orm import Session
from sqlalchemy import or_
import re
import json

from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.context_builder import AnalyticalContextBuilder
from app.ai.gateway import get_ai_gateway, AIProviderGateway
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.ai.telemetry import create_authoritative_telemetry, resolve_runtime, resolve_service_name
from app.core.config import settings
from app.core.logging import get_logger
from app.database.models import Document, Narrative, Evidence, Investigation, Entity
from app.evidence.citations import audit_synthesis_citations
from app.evidence.provenance import get_evidence_provenance
from app.evidence.retrieval import get_vector_index
from app.network.graph_builder import build_network_graph
from app.network.centrality import calculate_centralities, find_bridging_nodes
from app.network.propagation import analyze_cross_platform_propagation
from app.nlp.narratives import calculate_narrative_lifecycle

logger = get_logger("ai.analyst_agent")


def get_ai_provider() -> AIProvider:
    """Factory to retrieve configured AI provider (MockProvider by default)."""
    gateway = get_ai_gateway()
    # If a specific provider is requested via legacy AI_PROVIDER setting
    provider = gateway.get_provider(settings.AI_PROVIDER.lower())
    return provider or gateway.get_provider("mock") or MockProvider()


class AnalystAgent:
    """
    Evidence-grounded AI Analyst Assistant.
    Coordinates analytical context collection and dispatches to the AI Provider Gateway.
    Does not allow arbitrary SQL execution or arbitrary code execution.
    """

    def __init__(
        self,
        session: Session,
        provider: Optional[AIProvider] = None,
        gateway: Optional[AIProviderGateway] = None,
    ):
        self.session = session
        self.gateway = gateway or get_ai_gateway()
        self.provider = provider  # Optional override
        self.context_builder = AnalyticalContextBuilder(session=session)

        # Controlled Tools Registry
        self.tools: Dict[str, Callable] = {
            "search_documents": self.search_documents,
            "search_narratives": self.search_narratives,
            "get_narrative_timeline": self.get_narrative_timeline,
            "get_network": self.get_network,
            "get_centrality": self.get_centrality,
            "get_related_entities": self.get_related_entities,
            "get_evidence": self.get_evidence,
            "compare_narratives": self.compare_narratives,
            "get_propagation": self.get_propagation,
        }

    # Controlled Tool 1: search_documents
    def search_documents(
        self, query: str, limit: int = 5, user: Optional[Any] = None, *, system_context: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Search documents via deterministic keyword matching with optional vector fallback.
        Zero dependency on neural model files or vector indices for default execution.
        """
        # 1. Deterministic keyword retrieval via context builder (read-only; never mints evidence).
        #    Registered evidence carries its real EVID token; unregistered documents carry
        #    evidence_id=None and a DOC-<id> reference_id.
        ctx = self.context_builder.build_context(query, max_documents=limit, user=user, system_context=system_context)
        items = list(ctx["observed_evidence"]) + list(ctx.get("unregistered_context", []))
        if items:
            return [
                {
                    "document_id": d["document_id"],
                    "evidence_id": d.get("evidence_id"),
                    "reference_id": d.get("evidence_id") or d.get("reference_id"),
                    "is_registered_evidence": bool(d.get("evidence_id")),
                    "text": d["excerpt"],
                    "platform": d["platform"],
                    "author": d["author"],
                    "publication_timestamp": d["published_at"],
                    "score": 0.85,
                }
                for d in items[:limit]
            ]

        # 2. Optional fallback to LocalVectorIndex if already built in memory
        try:
            vindex = get_vector_index()
            if vindex.chunks:
                v_results = vindex.search(query, top_k=limit)
                if v_results:
                    out = []
                    for r in v_results:
                        ev = (
                            self.session.query(Evidence)
                            .filter(Evidence.document_id == r["document_id"])
                            .order_by(Evidence.id.asc())
                            .first()
                        )
                        out.append({
                            "document_id": r["document_id"],
                            "evidence_id": ev.evidence_id if ev else None,
                            "reference_id": ev.evidence_id if ev else f"DOC-{r['document_id']}",
                            "is_registered_evidence": ev is not None,
                            "text": r["text"],
                            "platform": r["platform"],
                            "author": r["author"],
                            "publication_timestamp": r["publication_timestamp"],
                            "score": r["score"],
                        })
                    return out
        except Exception:
            pass

        return []

    # Controlled Tool 2: search_narratives
    def search_narratives(self, query: str = "") -> List[Dict[str, Any]]:
        """List or search active narratives."""
        q = self.session.query(Narrative)
        if query:
            words = [w for w in re.findall(r"\b\w{3,}\b", query.lower()) if w not in {"what", "are", "the", "show"}]
            if words:
                conds = [Narrative.name.ilike(f"%{w}%") | Narrative.description.ilike(f"%{w}%") for w in words]
                q = q.filter(or_(*conds))
        narratives = q.limit(10).all()
        return [
            {
                "narrative_id": n.id,
                "name": n.name,
                "description": n.description,
                "status": n.status,
                "confidence": n.confidence,
                "document_count": len(n.document_associations),
            }
            for n in narratives
        ]

    # Controlled Tool 3: get_narrative_timeline
    def get_narrative_timeline(self, narrative_id: int) -> Dict[str, Any]:
        """Compute time-series lifecycle metrics for a narrative."""
        narrative = self.session.query(Narrative).filter_by(id=narrative_id).first()
        if not narrative:
            return {"error": f"Narrative {narrative_id} not found."}

        docs = [
            {"id": assoc.document.id, "text": assoc.document.text, "platform": assoc.document.platform, "published_at": assoc.document.publication_timestamp}
            for assoc in narrative.document_associations if assoc.document
        ]
        return calculate_narrative_lifecycle(docs)

    # Controlled Tool 4: get_network
    def get_network(self, min_weight: int = 1) -> Dict[str, Any]:
        """Generate network graph summary metrics."""
        docs = self.session.query(Document).order_by(Document.publication_timestamp.desc()).limit(500).all()
        doc_dicts = [{"id": d.id, "author": d.author, "text": d.text, "platform": d.platform} for d in docs]
        G = build_network_graph(doc_dicts, min_edge_weight=min_weight)
        return {
            "total_nodes": G.number_of_nodes(),
            "total_edges": G.number_of_edges(),
            "bridging_nodes": find_bridging_nodes(G, top_k=5),
        }

    # Controlled Tool 5: get_centrality
    def get_centrality(self, top_k: int = 5) -> List[Dict[str, Any]]:
        """Calculate high centrality accounts and nodes."""
        docs = self.session.query(Document).order_by(Document.publication_timestamp.desc()).limit(500).all()
        doc_dicts = [{"id": d.id, "author": d.author, "text": d.text, "platform": d.platform} for d in docs]
        G = build_network_graph(doc_dicts)
        return find_bridging_nodes(G, top_k=top_k)

    # Controlled Tool 6: get_related_entities
    def get_related_entities(self, entity_name: str) -> List[Dict[str, Any]]:
        """Find entities co-occurring or linked to a given entity."""
        target = self.session.query(Entity).filter(Entity.canonical_name.like(f"%{entity_name.lower()}%")).first()
        if not target:
            return []

        relationships = []
        for rel in target.outgoing_relationships[:10]:
            relationships.append({
                "target_entity": rel.target_entity.canonical_name if rel.target_entity else "unknown",
                "type": rel.relationship_type,
                "confidence": rel.confidence,
            })
        return relationships

    # Controlled Tool 7: get_evidence
    def get_evidence(self, evidence_id: str) -> Optional[Dict[str, Any]]:
        """Fetch provenance record for a specific EVID token."""
        return get_evidence_provenance(self.session, evidence_id)

    # Controlled Tool 8: compare_narratives
    def compare_narratives(self, narrative_id_1: int, narrative_id_2: int) -> Dict[str, Any]:
        """Compare volume, velocity, and platforms between two narratives."""
        t1 = self.get_narrative_timeline(narrative_id_1)
        t2 = self.get_narrative_timeline(narrative_id_2)
        return {
            "narrative_1": {"id": narrative_id_1, "metrics": t1},
            "narrative_2": {"id": narrative_id_2, "metrics": t2},
        }

    # Controlled Tool 9: get_propagation
    def get_propagation(self, narrative_id: Optional[int] = None) -> Dict[str, Any]:
        """Evaluate cross-platform appearance sequence and time lags."""
        if narrative_id:
            narrative = self.session.query(Narrative).filter_by(id=narrative_id).first()
            docs = [assoc.document for assoc in narrative.document_associations if assoc.document] if narrative else []
        else:
            docs = self.session.query(Document).order_by(Document.publication_timestamp.desc()).limit(400).all()

        doc_dicts = [
            {"id": d.id, "platform": d.platform, "published_at": d.publication_timestamp, "text": d.text}
            for d in docs
        ]
        return analyze_cross_platform_propagation(doc_dicts)

    def answer_question(
        self,
        user_question: str,
        investigation_id: Optional[int] = None,
        mode: Optional[str] = None,
        specific_provider: Optional[str] = None,
        specific_model: Optional[str] = None,
        required_capability: Optional[str] = None,
        routing_mode: Optional[str] = None,
        include_synthetic: Optional[bool] = None,
        user: Optional[Any] = None,
        *,
        system_context: bool = False,
    ) -> Dict[str, Any]:
        """
        Execute full analyst agent workflow:
        1. Build structured analytical context (OBSERVED, COMPUTED, INTERPRETED, NOT ESTABLISHED)
        2. Format prompt with strict boundary constraints
        3. Dispatch to AI Provider Gateway
        4. Audit citations against BOTH the tokens supplied in context and the investigation,
           neutralise invalid ones, and flag uncited OBSERVED statements
        5. Return synthesis with execution metadata and the citation audit

        ``user`` (optional): when given with ``investigation_id``, access is enforced and
        ``InvestigationAccessDenied`` is raised for unauthorized users.
        """
        # Step 1: Gather bounded analytical context deterministically
        context = self.context_builder.build_context(
            user_question,
            investigation_id=investigation_id,
            include_synthetic=include_synthetic,
            user=user,
            system_context=system_context,
        )
        formatted_prompt = self.context_builder.format_prompt(context)

        # Infer default task capability if not specified
        effective_routing_mode = mode or routing_mode or settings.AI_ROUTING_MODE
        if not required_capability:
            q_lower = user_question.lower()
            if any(k in q_lower for k in ["coordinat", "attribute", "actor", "responsible", "adversar"]):
                inferred_capability = "adversarial_safety"
            elif any(k in q_lower for k in ["compar", "versus", "vs", "difference"]):
                inferred_capability = "comparative_analysis"
            elif any(k in q_lower for k in ["executive", "brief", "summary", "overview"]):
                inferred_capability = "executive_synthesis"
            elif any(k in q_lower for k in ["fast", "quick", "speed", "urgent"]):
                inferred_capability = "fast_response"
            elif any(k in q_lower for k in ["lifecycle", "centrality", "propagation", "network", "theme", "narrative"]):
                inferred_capability = "analytical_reasoning"
            else:
                inferred_capability = "factual_retrieval"
        else:
            inferred_capability = required_capability

        # Step 2: Synthesis via Gateway or direct provider override
        if self.provider is not None and specific_provider is None:
            # Explicit provider passed to constructor
            p_name = getattr(self.provider, "provider_name", type(self.provider).__name__)
            p_key = getattr(self.provider, "provider_key", "custom")
            p_model = getattr(self.provider, "model", "custom")
            p_runtime = resolve_runtime(provider=self.provider, provider_key=p_key, provider_name=p_name)

            try:
                synthesis = self.provider.analyze(context, formatted_prompt)
                tel = create_authoritative_telemetry(
                    provider_name=p_name,
                    provider_key=p_key,
                    model=p_model,
                    routing_mode=effective_routing_mode,
                    runtime=p_runtime,
                    status="success",
                    latency_ms=1.0,
                    fallback_used=False,
                    fallback_history=[],
                )
                gateway_res = {
                    "synthesis": synthesis,
                    "provider_name": tel["service"],
                    "provider_key": p_key,
                    "service": tel["service"],
                    "model": tel["model"],
                    "model_used": p_model,
                    "latency_ms": 1.0,
                    "runtime": p_runtime,
                    "route": tel["route"],
                    "route_badge": tel["route_badge"],
                    "success": True,
                    "fallback_used": False,
                    "fallback_history": [],
                    "routing_telemetry": tel,
                }
            except Exception as exc:
                # Provider errors can embed request URLs (some providers carry the API key in the query
                # string): sanitize before logging, storing, or returning them.
                from app.core.logging import redact_text

                e = redact_text(str(exc))
                for _name in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_CLOUD_API_KEY", "OPENAI_COMPAT_API_KEY", "NVIDIA_API_KEY"):
                    _k = getattr(settings, _name, "") or ""
                    if len(_k) > 5 and _k in e:
                        e = e.replace(_k, "[REDACTED]")
                logger.warning(f"Custom provider failed: {e}; evaluating failover.")
                if effective_routing_mode == "specific":
                    # Specific mode must NEVER silently substitute!
                    tel = create_authoritative_telemetry(
                        provider_name=p_name,
                        provider_key=p_key,
                        model=p_model,
                        routing_mode="specific",
                        runtime=p_runtime,
                        status="failed",
                        latency_ms=1.0,
                        fallback_used=False,
                        fallback_history=[],
                        error=str(e),
                        failure_category="operational_error",
                    )
                    gateway_res = {
                        "synthesis": f"Error: Specific provider '{p_name}' failed: {e}",
                        "provider_name": tel["service"],
                        "provider_key": p_key,
                        "service": tel["service"],
                        "model": tel["model"],
                        "model_used": p_model,
                        "latency_ms": 1.0,
                        "runtime": p_runtime,
                        "route": tel["route"],
                        "route_badge": tel["route_badge"],
                        "success": False,
                        "error": str(e),
                        "fallback_used": False,
                        "fallback_history": [],
                        "routing_telemetry": tel,
                    }
                else:
                    gateway_res = self.gateway.synthesize(
                        context,
                        prompt=formatted_prompt,
                        mode=effective_routing_mode,
                        specific_provider=specific_provider,
                        specific_model=specific_model,
                        required_capability=inferred_capability,
                    )
        else:
            gateway_res = self.gateway.synthesize(
                context,
                prompt=formatted_prompt,
                mode=effective_routing_mode,
                specific_provider=specific_provider,
                specific_model=specific_model,
                required_capability=inferred_capability,
            )

        synthesis = gateway_res["synthesis"]

        # Step 3: Governance disclosures if fabrication or boundary violation detected
        if context.get("governance_notices") and "GOVERNANCE & SAFETY CONSTRAINTS" not in synthesis and "Analytical Governance" not in synthesis:
            guard_header = "### Analytical Governance & Constraint Disclosures\n" + "\n".join(f"- {flag}" for flag in context["governance_notices"]) + "\n\n"
            synthesis = guard_header + synthesis

        # Step 4/5: Validate citations against the tokens actually supplied in context AND the
        # investigation boundary, neutralise invalid ones, and flag uncited OBSERVED statements.
        authorized_tokens = list(context.get("authorized_evidence_tokens") or context.get("candidate_evidence_tokens") or [])
        citation_audit = audit_synthesis_citations(
            self.session,
            synthesis,
            authorized_tokens=authorized_tokens,
            investigation_id=investigation_id,
        )
        synthesis = citation_audit.pop("sanitized_text")
        if citation_audit.get("invalid_citations"):
            logger.warning(
                f"Neutralized {len(citation_audit['invalid_citations'])} unsupported citations in synthesis: "
                f"{citation_audit['invalid_citations']}"
            )

        # Identify analytical tool used for telemetry
        q_lower = user_question.lower()
        if "narrative" in q_lower or "theme" in q_lower:
            tool_used = "search_narratives"
        elif any(k in q_lower for k in ["network", "central", "bridge", "coordinat"]):
            tool_used = "get_network"
        elif any(k in q_lower for k in ["propagat", "flow", "platform"]):
            tool_used = "get_propagation"
        else:
            tool_used = "search_documents"

        return {
            "question": user_question,
            "tool_used": tool_used,
            "tool_output": context,
            "retrieved_evidence": context["observed_evidence"],
            "unregistered_context": context.get("unregistered_context", []),
            "investigation_id": investigation_id,
            "context_scope": context.get("context_scope"),
            "scope_label": context.get("scope_label"),
            "contains_synthetic_data": context.get("contains_synthetic_data", False),
            "synthesis": synthesis,
            "provider_name": gateway_res.get("service") or gateway_res.get("provider_name"),
            "provider_key": gateway_res.get("provider_key"),
            "service": gateway_res.get("service") or gateway_res.get("provider_name"),
            "model_used": gateway_res.get("model_used", gateway_res.get("model")),
            "model": gateway_res.get("model", gateway_res.get("model_used")),
            "latency_ms": gateway_res.get("latency_ms", 0.0),
            "runtime": gateway_res.get("runtime", "Cloud/API"),
            "route": gateway_res.get("route", "Direct"),
            "route_badge": gateway_res.get("route_badge", "Direct"),
            "fallback_used": gateway_res.get("fallback_used", False),
            "fallback_history": gateway_res.get("fallback_history", []),
            "fallback_sequence": gateway_res.get("fallback_sequence"),
            "citation_audit": citation_audit,
            "success": gateway_res.get("success", True),
            "error": gateway_res.get("error"),
            "routing_telemetry": gateway_res.get("routing_telemetry", {}),
        }

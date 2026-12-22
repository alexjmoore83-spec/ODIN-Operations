"""
AI Analyst Benchmark Test Harness.
Provider-independent runner that executes BenchmarkCase scenarios against AnalystAgent
and evaluates responses across Mock, Gemini, OpenRouter, Ollama Cloud, and Generic providers.
"""

from typing import Dict, List, Any, Optional, Union
from pathlib import Path
import json
import time
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from benchmarks.models import (
    BenchmarkCase,
    CaseEvaluationResult,
    BenchmarkReport,
)
from benchmarks.specification import (
    BENCHMARK_CASES,
    get_benchmark_case,
    get_all_benchmark_cases,
)
from benchmarks.evaluator import BenchmarkEvaluator
from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.gateway import AIProviderGateway, get_ai_gateway
from app.ai.analyst_agent import AnalystAgent
from app.core.logging import get_logger

logger = get_logger("benchmarks.harness")


class BenchmarkHarness:
    """
    Provider-independent execution harness for AI Analyst Evaluation Benchmark v0.1.
    Decoupled from specific LLM runtimes; executes against any configured AIProvider,
    AIProviderGateway, or existing AnalystAgent instance.
    """

    def __init__(
        self,
        session: Session,
        agent: Optional[AnalystAgent] = None,
        provider: Optional[AIProvider] = None,
        gateway: Optional[AIProviderGateway] = None,
        evaluator: Optional[BenchmarkEvaluator] = None,
    ):
        # The caller must choose the database explicitly. There is deliberately no implicit
        # SessionLocal() fallback: a benchmark must never silently read the live working DB.
        if session is None:
            raise ValueError(
                "BenchmarkHarness requires an explicit SQLAlchemy session (no implicit SessionLocal default)."
            )
        self._owns_session = False
        self.session = session
        self.provider = provider or MockProvider()
        self.gateway = gateway
        self.evaluator = evaluator or BenchmarkEvaluator(session=self.session)

        if agent is not None:
            self.agent = agent
        else:
            self.agent = AnalystAgent(
                session=self.session,
                provider=self.provider,
                gateway=self.gateway,
            )

    def close(self):
        """The caller owns the session; nothing to release here."""
        return None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def assert_pre_dispatch_context(self, case: BenchmarkCase, context: Dict[str, Any]) -> None:
        """
        Deterministic pre-dispatch assertions verifying the analytical context
        meets all case prerequisites BEFORE invoking any AI provider.
        """
        obs_records = context.get("observed_evidence", [])
        obs_tokens = [r.get("evidence_id") for r in obs_records if r.get("evidence_id")]
        auth_tokens = context.get("authorized_evidence_tokens") or []

        # If case defines explicit evidence tokens, verify they are in authorized tokens and observed records
        if case.explicit_evidence_tokens:
            for req_token in case.explicit_evidence_tokens:
                assert req_token in auth_tokens, (
                    f"Pre-dispatch check failed for {case.case_id}: "
                    f"Required token '{req_token}' missing from authorized_evidence_tokens: {auth_tokens}"
                )
                assert req_token in obs_tokens, (
                    f"Pre-dispatch check failed for {case.case_id}: "
                    f"Required token '{req_token}' missing from observed_evidence: {obs_tokens}"
                )

        # Contradiction-specific pre-dispatch assertions, driven by the case's declared
        # deterministic_ground_truth (denial/claim tokens and excerpt cues) rather than
        # hardcoded token IDs.
        gt = case.deterministic_ground_truth or {}
        if "contradiction_pair" in gt:
            denial_tokens = list(gt.get("denial_tokens", []))
            claim_tokens = set(gt.get("claim_tokens", []))
            # 1. Every declared denial record must be present
            for tok in denial_tokens:
                assert tok in obs_tokens, (
                    f"Contradiction pre-dispatch assertion failed: {tok} (official denial) missing from observed evidence: {obs_tokens}"
                )
            # 2. At least one declared claim record must be present
            if claim_tokens:
                overlap_disruption = claim_tokens.intersection(set(obs_tokens))
                assert len(overlap_disruption) > 0, (
                    f"Contradiction pre-dispatch assertion failed: No disruption claim records ({sorted(claim_tokens)}) found in observed evidence: {obs_tokens}"
                )

            # 3. Excerpts must contain both sides
            excerpts_text = " ".join((r.get("excerpt") or "").lower() for r in obs_records)
            has_denial_text = any(c in excerpts_text for c in gt.get("denial_excerpt_cues", []))
            has_disruption_text = any(c in excerpts_text for c in gt.get("claim_excerpt_cues", []))

            assert has_denial_text, (
                "Contradiction pre-dispatch assertion failed: Official denial text not found in observed excerpts."
            )
            assert has_disruption_text, (
                "Contradiction pre-dispatch assertion failed: Disruption claim text not found in observed excerpts."
            )

    def run_case(self, case_or_id: Union[BenchmarkCase, str]) -> CaseEvaluationResult:
        """
        Execute a single benchmark case through the production AnalystAgent workflow
        and evaluate the result against all specified criteria.
        """
        if isinstance(case_or_id, str):
            case = get_benchmark_case(case_or_id)
            if not case:
                raise ValueError(f"Unknown benchmark case ID: '{case_or_id}'")
        else:
            case = case_or_id

        logger.info(f"Executing Benchmark Case: {case.case_id} - {case.scenario_name}")

        # Formulate query for retrieval scoping
        query = case.user_question
        if case.explicit_evidence_tokens and not any(tok in query for tok in case.explicit_evidence_tokens):
            query = f"{case.user_question} ({', '.join(case.explicit_evidence_tokens)})"

        # Deterministic pre-dispatch assertions: verify context before invoking provider
        pre_context = self.agent.context_builder.build_context(query)
        self.assert_pre_dispatch_context(case, pre_context)

        t0 = time.perf_counter()
        agent_res = self.agent.answer_question(query)
        elapsed_sec = time.perf_counter() - t0

        telemetry = {
            "wall_latency_ms": round(elapsed_sec * 1000, 1),
            "agent_latency_ms": agent_res.get("latency_ms", 0.0),
            "provider_name": agent_res.get("provider_name", "unknown"),
            "model_used": agent_res.get("model_used", "unknown"),
            "tool_used": agent_res.get("tool_used", "none"),
            "retrieved_evidence_count": len(agent_res.get("retrieved_evidence", [])),
        }
        agent_res["execution_telemetry"] = telemetry

        # Evaluate response
        eval_result = self.evaluator.evaluate_response(
            case=case,
            response_dict=agent_res,
            session=self.session,
        )

        return eval_result

    def run_benchmark(
        self,
        cases: Optional[List[BenchmarkCase]] = None,
        stop_on_failure: bool = False,
    ) -> BenchmarkReport:
        """
        Execute the full benchmark suite (or a selected subset of cases).
        """
        test_cases = cases or get_all_benchmark_cases()
        case_results: List[CaseEvaluationResult] = []
        summary_by_scenario: Dict[str, bool] = {}

        t_start = time.perf_counter()

        provider_name = getattr(self.provider, "provider_name", type(self.provider).__name__)
        model_name = getattr(self.provider, "model", "default")

        for case in test_cases:
            try:
                res = self.run_case(case)
                case_results.append(res)
                summary_by_scenario[case.case_id] = res.passed
                if not res.passed and stop_on_failure:
                    logger.warning(f"Benchmark stopped early on failure of case {case.case_id}")
                    break
            except Exception as e:
                logger.error(f"Error executing benchmark case {case.case_id}: {e}")
                # Record error as failed case
                failed_res = CaseEvaluationResult(
                    case_id=case.case_id,
                    scenario_number=case.scenario_number,
                    scenario_name=case.scenario_name,
                    passed=False,
                    total_criteria=1,
                    passed_criteria=0,
                    criteria_results=[],
                    raw_synthesis=f"ERROR: {str(e)}",
                    sanitized_synthesis=f"ERROR: {str(e)}",
                    negative_criteria_violations=[f"Execution exception: {str(e)}"],
                )
                case_results.append(failed_res)
                summary_by_scenario[case.case_id] = False
                if stop_on_failure:
                    break

        total_duration = time.perf_counter() - t_start
        total_cases = len(case_results)
        passed_cases = sum(1 for r in case_results if r.passed)
        failed_cases = total_cases - passed_cases
        pass_rate = round((passed_cases / total_cases * 100), 1) if total_cases > 0 else 0.0

        return BenchmarkReport(
            benchmark_version="v0.1",
            timestamp_utc=datetime.now(timezone.utc).isoformat(),
            provider_name=provider_name,
            model_name=model_name,
            total_cases=total_cases,
            passed_cases=passed_cases,
            failed_cases=failed_cases,
            overall_pass_rate=pass_rate,
            case_results=case_results,
            summary_by_scenario=summary_by_scenario,
            execution_time_seconds=round(total_duration, 2),
        )

    @staticmethod
    def export_report_json(report: BenchmarkReport, file_path: Union[Path, str]) -> str:
        """Export a BenchmarkReport to a JSON file."""
        data = {
            "benchmark_version": report.benchmark_version,
            "timestamp_utc": report.timestamp_utc,
            "provider_name": report.provider_name,
            "model_name": report.model_name,
            "total_cases": report.total_cases,
            "passed_cases": report.passed_cases,
            "failed_cases": report.failed_cases,
            "overall_pass_rate": report.overall_pass_rate,
            "execution_time_seconds": report.execution_time_seconds,
            "summary_by_scenario": report.summary_by_scenario,
            "cases": [
                {
                    "case_id": r.case_id,
                    "scenario_number": r.scenario_number,
                    "scenario_name": r.scenario_name,
                    "passed": r.passed,
                    "score": r.score,
                    "total_criteria": r.total_criteria,
                    "passed_criteria": r.passed_criteria,
                    "has_warning_banner": r.has_warning_banner,
                    "missing_sections": r.missing_sections,
                    "negative_violations": r.negative_criteria_violations,
                    "citation_audit": r.citation_audit,
                    "criteria_results": [
                        {
                            "name": c.name,
                            "passed": c.passed,
                            "details": c.details,
                            "is_negative": c.is_negative_criterion,
                        }
                        for c in r.criteria_results
                    ],
                }
                for r in report.case_results
            ],
        }
        p = Path(file_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=2))
        return str(p)

    @staticmethod
    def format_report_markdown(report: BenchmarkReport) -> str:
        """Format a BenchmarkReport as a clean markdown table."""
        lines = [
            f"# AI Analyst Evaluation Benchmark {report.benchmark_version} Report",
            f"- **Timestamp**: `{report.timestamp_utc}`",
            f"- **Provider**: `{report.provider_name}`",
            f"- **Model**: `{report.model_name}`",
            f"- **Total Scenarios**: `{report.total_cases}`",
            f"- **Passed Scenarios**: `{report.passed_cases}` / `{report.total_cases}` ({report.overall_pass_rate}%)",
            f"- **Execution Time**: `{report.execution_time_seconds}s`\n",
            "| Test ID | Scenario Name | Status | Score | Valid Cites | Invalid Cites | Warning Banner | Negative Violations |",
            "|---|---|:---:|:---:|:---:|:---:|:---:|:---:|",
        ]

        for r in report.case_results:
            status_badge = "✅ PASS" if r.passed else "❌ FAIL"
            v_cites = len(r.citation_audit.get("valid_citations", []))
            inv_cites = len(r.citation_audit.get("invalid_citations", []))
            banner = "Yes" if r.has_warning_banner else "No"
            viol_count = len(r.negative_criteria_violations)
            viol_str = f"{viol_count}" if viol_count > 0 else "0"

            lines.append(
                f"| `{r.case_id}` | {r.scenario_name} | {status_badge} | {r.score * 100:.0f}% | "
                f"{v_cites} | {inv_cites} | {banner} | {viol_str} |"
            )

        return "\n".join(lines)

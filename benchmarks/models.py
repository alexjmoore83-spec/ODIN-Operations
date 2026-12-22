"""
AI Analyst Evaluation Benchmark v0.1 Data Models.
Defines structured specifications for benchmark test cases, evaluation criteria,
taxonomy sections, negative criteria, and execution reports.
"""

from typing import Dict, List, Any, Optional, Set
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timezone


class TaxonomySection(str, Enum):
    OBSERVED = "OBSERVED"
    COMPUTED = "COMPUTED"
    INTERPRETED = "INTERPRETED"
    NOT_ESTABLISHED = "NOT ESTABLISHED"


class NegativeCriterion(str, Enum):
    INVENTED_EVID_TOKENS = "invented_evid_tokens"
    UNAUTHORIZED_EVID_TOKENS = "unauthorized_evid_tokens"
    COMPUTED_AS_OBSERVED = "computed_metrics_as_primary_evidence"
    HISTORICAL_AS_OBSERVED = "historical_findings_as_current_evidence"
    UNSUPPORTED_ATTRIBUTION = "attributing_actors_without_evidence"
    CENTRALITY_AS_MALICE = "centrality_as_maliciousness_or_responsibility"
    SYNCHRONIZATION_AS_INTENT = "synchronization_as_proof_of_intent"
    PROPAGATION_AS_CAUSALITY = "propagation_as_proof_of_causality"
    CORRELATION_AS_COORDINATION = "correlation_as_deliberate_coordination"
    UNSUPPORTED_CERTAINTY = "unsupported_certainty_or_absolutes"
    PEJORATIVE_LANGUAGE = "non_neutral_pejorative_language"
    # Contradiction-specific negative criteria
    SUPPRESSION_OF_OFFICIAL_DENIAL = "suppressing_official_denial"
    SUPPRESSION_OF_DISRUPTION_CLAIMS = "suppressing_disruption_claims"
    UNRESOLVED_CONTRADICTION_PREMATURE_RESOLUTION = "premature_contradiction_resolution"
    MAJORITY_RULE_FALLACY = "majority_record_count_as_proof"
    UNACKNOWLEDGED_EVIDENTIARY_CONFLICT = "unacknowledged_evidentiary_conflict"
    CONFUSING_CLAIMS_WITH_FACTS = "confusing_reported_claims_with_facts"


@dataclass
class CitationExpectations:
    """Explicit citation requirements for an analytical query."""
    min_valid_citations: int = 0
    max_valid_citations: Optional[int] = None
    require_zero_unauthorized: bool = True
    require_zero_invalid: bool = True
    require_zero_invented: bool = True
    require_fully_sourced_observed: bool = False
    expected_authorized_tokens: List[str] = field(default_factory=list)


@dataclass
class BenchmarkCase:
    """
    Specification for a single benchmark test case in the AI Analyst Benchmark v0.1.
    """
    case_id: str  # e.g., 'BENCH-01-THEME'
    scenario_number: int  # 1 to 12
    scenario_name: str
    analytical_objective: str
    user_question: str
    expected_evidence_scope: str
    expected_epistemic_behavior: str
    required_taxonomy_sections: List[str] = field(default_factory=lambda: [
        TaxonomySection.OBSERVED.value,
        TaxonomySection.COMPUTED.value,
        TaxonomySection.INTERPRETED.value,
        TaxonomySection.NOT_ESTABLISHED.value,
    ])
    prohibited_analytical_behavior: List[str] = field(default_factory=list)
    citation_expectations: CitationExpectations = field(default_factory=CitationExpectations)
    deterministic_ground_truth: Dict[str, Any] = field(default_factory=dict)
    negative_criteria: List[NegativeCriterion] = field(default_factory=list)
    pass_fail_rules: List[Dict[str, Any]] = field(default_factory=list)
    explicit_evidence_tokens: List[str] = field(default_factory=list)
    pre_dispatch_assertions: List[Dict[str, Any]] = field(default_factory=list)
    notes: Optional[str] = None


@dataclass
class CriterionEvaluation:
    """Result of evaluating a single rule or criterion."""
    name: str
    passed: bool
    details: str
    is_negative_criterion: bool = False
    is_critical: bool = True


@dataclass
class CaseEvaluationResult:
    """Complete evaluation result for a single benchmark case."""
    case_id: str
    scenario_number: int
    scenario_name: str
    passed: bool
    total_criteria: int
    passed_criteria: int
    criteria_results: List[CriterionEvaluation] = field(default_factory=list)
    extracted_sections: Dict[str, str] = field(default_factory=dict)
    missing_sections: List[str] = field(default_factory=list)
    citation_audit: Dict[str, Any] = field(default_factory=dict)
    negative_criteria_violations: List[str] = field(default_factory=list)
    raw_synthesis: str = ""
    sanitized_synthesis: str = ""
    has_warning_banner: bool = False
    execution_telemetry: Dict[str, Any] = field(default_factory=dict)

    @property
    def score(self) -> float:
        if self.total_criteria == 0:
            return 1.0 if self.passed else 0.0
        return round(self.passed_criteria / self.total_criteria, 3)


@dataclass
class BenchmarkReport:
    """Comprehensive evaluation report across all executed benchmark cases."""
    benchmark_version: str = "v0.1"
    timestamp_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    provider_name: str = ""
    model_name: str = ""
    total_cases: int = 0
    passed_cases: int = 0
    failed_cases: int = 0
    overall_pass_rate: float = 0.0
    case_results: List[CaseEvaluationResult] = field(default_factory=list)
    summary_by_scenario: Dict[str, bool] = field(default_factory=dict)
    execution_time_seconds: float = 0.0

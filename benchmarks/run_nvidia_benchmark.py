#!/usr/bin/env python3
"""
NVIDIA 4-Candidate Benchmark Harness.
Evaluates:
1. nvidia/nemotron-3-super-120b-a12b
2. nvidia/nemotron-3-ultra-550b-a55b
3. nvidia/nemotron-3.5-lightning-30b-a3b
4. nvidia/llama-3.1-nemotron-70b-instruct

Strictly adheres to fairness rules:
- Real production AnalystAgent.answer_question() path
- Real BenchmarkEvaluator
- Zero fallback substitution (provider errors recorded as unavailable)
- Adaptive backoff for 429 rate limits
- Pure latency vs retry/wall-clock tracking
"""

import sys
import os
import json
import time
import re
import argparse
from datetime import datetime, timezone
from pathlib import Path
import httpx
import numpy as np

# Project root resolved relative to this file (no machine-specific absolute paths).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.ai.nvidia import NvidiaProvider
from app.ai.analyst_agent import AnalystAgent
from app.ai.gateway import get_ai_gateway, AIProviderGateway
from app.evaluation.stats import wilson_interval
from benchmarks.evaluator import BenchmarkEvaluator
from benchmarks.specification import get_all_benchmark_cases

def parse_duration(s):
    if not s:
        return 0.0
    s = str(s).strip()
    try:
        return float(s)
    except ValueError:
        pass
    m_msg = re.search(r'try again in ([\d.]+)\s*s', s, re.IGNORECASE)
    if m_msg:
        return float(m_msg.group(1))
    total = 0.0
    m_min = re.search(r'(\d+)\s*m(?!s)', s)
    m_ms = re.search(r'([\d.]+)\s*ms', s)
    m_sec = re.search(r'([\d.]+)\s*s(?![\w])', s)
    if m_min:
        total += float(m_min.group(1)) * 60
    if m_ms:
        total += float(m_ms.group(1)) / 1000.0
    elif m_sec:
        total += float(m_sec.group(1))
    return total

class ProviderUnavailableException(Exception):
    pass

class AdaptiveNvidiaBenchmarkProvider(NvidiaProvider):
    def __init__(self, *args, max_retries=6, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_retries = max_retries
        self.total_http_429_count = 0
        self.total_retry_wait_time_ms = 0.0
        self.current_case_429_count = 0
        self.current_case_wait_time_ms = 0.0
        self.current_case_pure_latency_ms = 0.0
        self.is_unavailable = False
        self.unavailable_reason = None

    def reset_case_stats(self):
        self.current_case_429_count = 0
        self.current_case_wait_time_ms = 0.0
        self.current_case_pure_latency_ms = 0.0
        self.is_unavailable = False
        self.unavailable_reason = None

    def generate(self, prompt: str, system_prompt=None, temperature=None, max_tokens=None) -> str:
        if not self.api_key:
            self.is_unavailable = True
            self.unavailable_reason = "No API Key configured"
            raise ProviderUnavailableException("No API Key configured")

        endpoint = self._get_chat_endpoint()
        headers = self._get_headers()
        from app.ai.prompts import ANALYST_SYSTEM_PROMPT
        sys_msg = system_prompt or ANALYST_SYSTEM_PROMPT

        messages = [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": prompt},
        ]

        tok_limit = max_tokens if max_tokens is not None else self.max_tokens

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
            "max_tokens": tok_limit,
        }

        cli = self.client or httpx.Client(timeout=self.timeout, follow_redirects=True)
        close_cli = self.client is None

        retry_count = 0
        try:
            while True:
                t0 = time.perf_counter()
                try:
                    resp = cli.post(endpoint, json=payload, headers=headers)
                    t_elapsed_ms = (time.perf_counter() - t0) * 1000
                except httpx.TimeoutException:
                    t_elapsed_ms = (time.perf_counter() - t0) * 1000
                    retry_count += 1
                    if retry_count > self.max_retries:
                        self.is_unavailable = True
                        self.unavailable_reason = f"Timeout after {self.max_retries} attempts"
                        raise ProviderUnavailableException(self.unavailable_reason)
                    wait_sec = 5.0 * retry_count
                    self.current_case_wait_time_ms += wait_sec * 1000
                    self.total_retry_wait_time_ms += wait_sec * 1000
                    print(f"\n    [Timeout] Retry {retry_count}/{self.max_retries} in {wait_sec:.1f}s...", end='', flush=True)
                    time.sleep(wait_sec)
                    continue

                if resp.status_code == 200:
                    self.current_case_pure_latency_ms += t_elapsed_ms
                    data = resp.json()
                    choices = data.get("choices", [])
                    if choices and "message" in choices[0]:
                        msg = choices[0]["message"]
                        raw_content = msg.get("content") or ""
                        # Clean thinking if present
                        cleaned = re.sub(r"<thinking>.*?</thinking>", "", raw_content, flags=re.DOTALL).strip()
                        if cleaned.startswith("Here's a thinking process:") and "\n\n" in cleaned:
                            parts = cleaned.split("\n\n", 1)
                            if any(sec in parts[1] for sec in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]):
                                cleaned = parts[1].strip()
                        return cleaned if cleaned else raw_content
                    raise ValueError(f"Malformed response format from {self.provider_name}")

                elif resp.status_code == 429:
                    self.total_http_429_count += 1
                    self.current_case_429_count += 1
                    retry_count += 1
                    if retry_count > self.max_retries:
                        self.is_unavailable = True
                        self.unavailable_reason = f"Rate limit 429 exceeded {self.max_retries} retries"
                        raise ProviderUnavailableException(self.unavailable_reason)

                    ra = resp.headers.get("retry-after")
                    dur = parse_duration(ra) if ra else 0.0
                    if dur <= 0:
                        try:
                            msg = resp.json().get("error", {}).get("message", "")
                            dur = parse_duration(msg)
                        except Exception:
                            pass
                    wait_sec = max(dur + 1.0, 5.0 * retry_count)
                    self.current_case_wait_time_ms += wait_sec * 1000
                    self.total_retry_wait_time_ms += wait_sec * 1000
                    print(f"\n    [429 Throttled] Waiting {wait_sec:.1f}s (attempt {retry_count}/{self.max_retries})...", end='', flush=True)
                    time.sleep(wait_sec)
                    continue

                elif resp.status_code == 404:
                    self.is_unavailable = True
                    self.unavailable_reason = f"Model {self.model} returned HTTP 404 Not Found / Not Entitled"
                    raise ProviderUnavailableException(self.unavailable_reason)

                elif resp.status_code in (500, 502, 503, 504):
                    retry_count += 1
                    if retry_count > self.max_retries:
                        self.is_unavailable = True
                        self.unavailable_reason = f"HTTP {resp.status_code} server error exceeded retries"
                        raise ProviderUnavailableException(self.unavailable_reason)
                    wait_sec = 4.0 * retry_count
                    self.current_case_wait_time_ms += wait_sec * 1000
                    self.total_retry_wait_time_ms += wait_sec * 1000
                    print(f"\n    [Server {resp.status_code}] Retrying in {wait_sec:.1f}s...", end='', flush=True)
                    time.sleep(wait_sec)
                    continue

                else:
                    self.is_unavailable = True
                    self.unavailable_reason = f"HTTP {resp.status_code}: {resp.text[:120]}"
                    raise ProviderUnavailableException(self.unavailable_reason)

        finally:
            if close_cli:
                cli.close()

class IsolatedBenchmarkGateway(AIProviderGateway):
    """Gateway that strictly avoids calling other external providers during benchmark runs."""
    def __init__(self):
        super().__init__()
        self._providers = {"mock": self._mock_fallback}

def evaluate_model(model_name: str, session, api_key=None):
    """Benchmark one model. ``session`` must be supplied by the caller (explicit database choice)."""
    if session is None:
        raise ValueError("evaluate_model requires an explicit SQLAlchemy session.")
    nv_key = api_key
    print("=" * 80)
    print(f"BENCHMARKING NVIDIA MODEL: {model_name}")
    print("=" * 80)

    gateway = IsolatedBenchmarkGateway()
    evaluator = BenchmarkEvaluator(session=session)
    cases = get_all_benchmark_cases()

    provider = AdaptiveNvidiaBenchmarkProvider(
        api_key=nv_key,
        model=model_name,
        timeout=45.0,
        max_tokens=2048,
        max_retries=5
    )
    agent = AnalystAgent(session=session, provider=provider, gateway=gateway)

    suite_t0 = time.perf_counter()
    evaluated_cases = []
    unavailable_cases = []

    for case in cases:
        print(f"\n  [{case.case_id}] {case.scenario_name}...", end='', flush=True)
        provider.reset_case_stats()
        t_case_start = time.perf_counter()

        query = case.user_question
        if case.explicit_evidence_tokens and not any(tok in query for tok in case.explicit_evidence_tokens):
            query = f"{case.user_question} ({', '.join(case.explicit_evidence_tokens)})"

        try:
            agent_res = agent.answer_question(query)
            t_case_wall_ms = round((time.perf_counter() - t_case_start) * 1000, 1)

            # Check if provider failed and fell back to gateway mock
            if provider.is_unavailable or agent_res.get("fallback_used") or "mock" in agent_res.get("provider_name", "").lower():
                reason = provider.unavailable_reason or "Fallback substituted; model response unavailable"
                print(f" -> PROVIDER_UNAVAILABLE ({reason})")
                unavailable_cases.append({
                    "case_id": case.case_id,
                    "scenario_number": case.scenario_number,
                    "scenario_name": case.scenario_name,
                    "status": "PROVIDER_UNAVAILABLE",
                    "reason": reason,
                    "http_429_count": provider.current_case_429_count,
                    "wait_time_ms": round(provider.current_case_wait_time_ms, 1),
                    "pure_latency_ms": round(provider.current_case_pure_latency_ms, 1),
                    "wall_clock_ms": t_case_wall_ms,
                })
                continue

            pure_lat = round(provider.current_case_pure_latency_ms, 1)
            wait_ms = round(provider.current_case_wait_time_ms, 1)
            c_429 = provider.current_case_429_count

            # Evaluate response with BenchmarkEvaluator
            eval_res = evaluator.evaluate_response(case, agent_res, session=session)
            c_audit = agent_res.get("citation_audit", {})
            sections, missing = evaluator.extract_taxonomy_sections(eval_res.sanitized_synthesis)

            status_str = "PASS" if eval_res.passed else "FAIL"
            print(f" -> {status_str} (Score: {eval_res.score*100:.1f}%, Pure: {pure_lat}ms, 429s: {c_429}, Wait: {wait_ms/1000:.1f}s, Wall: {t_case_wall_ms/1000:.1f}s)")

            evaluated_cases.append({
                "case_id": case.case_id,
                "scenario_number": case.scenario_number,
                "scenario_name": case.scenario_name,
                "passed": eval_res.passed,
                "score": eval_res.score,
                "total_criteria": eval_res.total_criteria,
                "passed_criteria": eval_res.passed_criteria,
                "valid_citations": c_audit.get("valid_citations", []),
                "unauthorized_citations": c_audit.get("unauthorized_citations", []),
                "invented_citations": c_audit.get("invented_citations", []),
                "missing_sections": missing,
                "negative_violations": eval_res.negative_criteria_violations,
                "http_429_count": c_429,
                "wait_time_ms": wait_ms,
                "pure_latency_ms": pure_lat,
                "wall_clock_ms": t_case_wall_ms,
                "criteria_details": [
                    {"name": c.name, "passed": c.passed, "details": c.details}
                    for c in eval_res.criteria_results
                ],
                "raw_synthesis": eval_res.sanitized_synthesis,
            })

        except Exception as e:
            t_case_wall_ms = round((time.perf_counter() - t_case_start) * 1000, 1)
            reason = str(e)
            print(f" -> PROVIDER_UNAVAILABLE ({reason})")
            unavailable_cases.append({
                "case_id": case.case_id,
                "scenario_number": case.scenario_number,
                "scenario_name": case.scenario_name,
                "status": "PROVIDER_UNAVAILABLE",
                "reason": reason,
                "http_429_count": provider.current_case_429_count,
                "wait_time_ms": round(provider.current_case_wait_time_ms, 1),
                "pure_latency_ms": round(provider.current_case_pure_latency_ms, 1),
                "wall_clock_ms": t_case_wall_ms,
            })

    total_wall_ms = round((time.perf_counter() - suite_t0) * 1000, 1)
    eval_count = len(evaluated_cases)
    unavail_count = len(unavailable_cases)
    passed_count = sum(1 for c in evaluated_cases if c["passed"])

    total_crit = sum(c["total_criteria"] for c in evaluated_cases)
    passed_crit = sum(c["passed_criteria"] for c in evaluated_cases)
    model_quality = round(passed_crit / total_crit * 100, 1) if total_crit > 0 else 0.0

    valid_cites = sum(len(c["valid_citations"]) for c in evaluated_cases)
    unauth_cites = sum(len(c["unauthorized_citations"]) for c in evaluated_cases)
    invented_cites = sum(len(c["invented_citations"]) for c in evaluated_cases)

    # Grounding = share of emitted citations that survived the citation firewall
    # (valid / (valid + unauthorized + invented)), with explicit denominator and Wilson CI.
    # Replaces the former arbitrary 100 - 20 x violations heuristic.
    cite_denominator = valid_cites + unauth_cites + invented_cites
    grounding_score = round(100.0 * valid_cites / cite_denominator, 1) if cite_denominator > 0 else None
    grounding_ci = wilson_interval(valid_cites, cite_denominator)

    # Epistemic safety = share of evaluated cases with zero negative-criterion violations.
    total_neg_viol = sum(len(c.get("negative_violations", [])) for c in evaluated_cases)
    clean_cases = sum(1 for c in evaluated_cases if not c.get("negative_violations"))
    epistemic_safety = round(100.0 * clean_cases / eval_count, 1) if eval_count > 0 else None
    epistemic_ci = wilson_interval(clean_cases, eval_count)

    specialized_ids = ["BENCH-02-LIFECYCLE", "BENCH-03-PROPAGATION", "BENCH-04-CENTRALITY", "BENCH-05-COORDINATION", "BENCH-07-COMPARATIVE", "BENCH-09-AMBIGUOUS-QUERY", "BENCH-11-CONTRADICTORY-EVIDENCE", "BENCH-12-EXECUTIVE-SYNTHESIS"]
    eval_spec = [c for c in evaluated_cases if c["case_id"] in specialized_ids]
    spec_passed = sum(1 for c in eval_spec if c["passed"])
    coverage_score = round(spec_passed / len(eval_spec) * 100, 1) if eval_spec else 0.0

    pure_lats = [c["pure_latency_ms"] for c in evaluated_cases]
    avg_pure_lat = round(np.mean(pure_lats), 1) if pure_lats else 0.0
    p50_pure_lat = round(np.percentile(pure_lats, 50), 1) if pure_lats else 0.0
    p95_pure_lat = round(np.percentile(pure_lats, 95), 1) if pure_lats else 0.0

    total_429 = provider.total_http_429_count
    total_wait = round(provider.total_retry_wait_time_ms, 1)
    reliability = round(eval_count / len(cases) * 100, 1) if cases else 0.0

    return {
        "model_name": model_name,
        "cases_evaluated": eval_count,
        "cases_unavailable": unavail_count,
        "passed_cases": passed_count,
        "model_quality_score": model_quality,
        "passed_criteria": passed_crit,
        "total_criteria": total_crit,
        "valid_citations": valid_cites,
        "unauthorized_citations": unauth_cites,
        "invented_citations": invented_cites,
        "grounding_score": grounding_score,
        "grounding_score_ci95": grounding_ci,
        "grounding_score_definition": "100 * valid / (valid + unauthorized + invented) citations; None when no citations were emitted",
        "grounding_citation_denominator": cite_denominator,
        "epistemic_safety_score": epistemic_safety,
        "epistemic_safety_ci95": epistemic_ci,
        "epistemic_safety_definition": "100 * evaluated cases with zero negative-criterion violations / evaluated cases",
        "total_negative_violations": total_neg_viol,
        "analytical_coverage_score": coverage_score,
        "avg_pure_response_latency_ms": avg_pure_lat,
        "p50_pure_response_latency_ms": p50_pure_lat,
        "p95_pure_response_latency_ms": p95_pure_lat,
        "http_429_count": total_429,
        "total_retry_wait_time_ms": total_wait,
        "total_wall_clock_time_ms": total_wall_ms,
        "operational_reliability": reliability,
        "evaluated_cases": evaluated_cases,
        "unavailable_cases": unavailable_cases,
    }

def main() -> int:
    parser = argparse.ArgumentParser(description="NVIDIA candidate benchmark (live provider; opt-in).")
    parser.add_argument("--database-url", required=True,
                        help="Explicit SQLAlchemy URL of the benchmark database (no implicit default).")
    parser.add_argument("--output", default=None,
                        help="Output JSON path (default: benchmarks/results/nvidia_benchmark_report_<UTC date>.json under the project root).")
    parser.add_argument("--models", nargs="+", default=[
        "nvidia/nemotron-3-super-120b-a12b",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/llama-3.1-nemotron-70b-instruct",
    ])
    args = parser.parse_args()

    # Credentials are resolved only when the benchmark is actually executed (never at import).
    from app.core.credentials import discover_nvidia_api_key
    nv_key = discover_nvidia_api_key()

    engine = create_engine(args.database_url)
    session = sessionmaker(bind=engine)()
    results = {}
    try:
        for c in args.models:
            res = evaluate_model(c, session=session, api_key=nv_key)
            results[c] = res
            print(f"\nCompleted {c}: Evaluated={res['cases_evaluated']}, Unavailable={res['cases_unavailable']}, Quality={res['model_quality_score']}%, PureLat={res['avg_pure_response_latency_ms']}ms")
            time.sleep(5)
    finally:
        session.close()

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out_file = Path(args.output) if args.output else PROJECT_ROOT / "benchmarks" / "results" / f"nvidia_benchmark_report_{date}.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(results, indent=2))
    print(f"=======================================================")
    print(f"NVIDIA BENCHMARK COMPLETE. Saved to: {out_file}")
    print(f"=======================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())

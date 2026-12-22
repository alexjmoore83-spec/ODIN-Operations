"""
Multi-Provider Routing Layer.
Provides health tracking, capability matching, and resilient multi-provider routing
across Specific, Automatic, and Fallback policies.
"""

from app.ai.routing.health import (
    ProviderHealthRegistry,
    TargetHealthState,
    categorize_error,
)
from app.ai.routing.capabilities import (
    CapabilityRegistry,
    ModelCapabilityProfile,
    ANALYTICAL_REASONING,
    FACTUAL_RETRIEVAL,
    COMPARATIVE_ANALYSIS,
    EXECUTIVE_SYNTHESIS,
    ADVERSARIAL_SAFETY,
    FAST_RESPONSE,
)
from app.ai.routing.router import MultiProviderRouter

__all__ = [
    "ProviderHealthRegistry",
    "TargetHealthState",
    "categorize_error",
    "CapabilityRegistry",
    "ModelCapabilityProfile",
    "ANALYTICAL_REASONING",
    "FACTUAL_RETRIEVAL",
    "COMPARATIVE_ANALYSIS",
    "EXECUTIVE_SYNTHESIS",
    "ADVERSARIAL_SAFETY",
    "FAST_RESPONSE",
    "MultiProviderRouter",
]

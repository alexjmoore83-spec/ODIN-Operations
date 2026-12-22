"""
Task Capabilities and Model Profiles for Multi-Provider AI Gateway.
Defines task capability categories and maps provider/model profiles
for capability-aware automatic routing without inventing benchmark numbers.
"""

from typing import Dict, List, Set, Any, Optional, Tuple
from dataclasses import dataclass, field

# Canonical Task Capability Categories
ANALYTICAL_REASONING = "analytical_reasoning"
FACTUAL_RETRIEVAL = "factual_retrieval"
COMPARATIVE_ANALYSIS = "comparative_analysis"
EXECUTIVE_SYNTHESIS = "executive_synthesis"
ADVERSARIAL_SAFETY = "adversarial_safety"
FAST_RESPONSE = "fast_response"

ALL_CAPABILITIES = {
    ANALYTICAL_REASONING,
    FACTUAL_RETRIEVAL,
    COMPARATIVE_ANALYSIS,
    EXECUTIVE_SYNTHESIS,
    ADVERSARIAL_SAFETY,
    FAST_RESPONSE,
}


@dataclass
class ModelCapabilityProfile:
    """Configurable capability profile for a provider and model target."""
    provider_key: str
    model: str
    capabilities: Set[str] = field(default_factory=set)
    speed_tier: str = "balanced"  # "fast", "balanced", "deep"
    priority_bias: float = 1.0  # multiplier for ranking (1.0 = neutral)
    description: str = ""

    def supports(self, capability: str) -> bool:
        return capability.lower().strip() in self.capabilities

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_key": self.provider_key,
            "model": self.model,
            "capabilities": sorted(list(self.capabilities)),
            "speed_tier": self.speed_tier,
            "priority_bias": self.priority_bias,
            "description": self.description,
        }


# Default evidence-based baseline profiles
DEFAULT_CAPABILITY_PROFILES: List[ModelCapabilityProfile] = [
    # 1. MockProvider: Full offline baseline
    ModelCapabilityProfile(
        provider_key="mock",
        model="offline-deterministic-mock",
        capabilities=ALL_CAPABILITIES.copy(),
        speed_tier="fast",
        priority_bias=1.0,
        description="Air-gapped deterministic baseline",
    ),
    # 2. NVIDIA Nemotron Super: High analytical depth & safety
    ModelCapabilityProfile(
        provider_key="nvidia",
        model="nvidia/nemotron-3-super-120b-a12b",
        capabilities={
            ANALYTICAL_REASONING,
            FACTUAL_RETRIEVAL,
            COMPARATIVE_ANALYSIS,
            EXECUTIVE_SYNTHESIS,
            ADVERSARIAL_SAFETY,
        },
        speed_tier="balanced",
        priority_bias=1.2,
        description="Preferred analytical reasoning and safety candidate",
    ),
    # 3. NVIDIA Nemotron Ultra: Deep reasoning
    ModelCapabilityProfile(
        provider_key="nvidia",
        model="nvidia/nemotron-3-ultra-550b-a55b",
        capabilities={
            ANALYTICAL_REASONING,
            COMPARATIVE_ANALYSIS,
            EXECUTIVE_SYNTHESIS,
            ADVERSARIAL_SAFETY,
        },
        speed_tier="deep",
        priority_bias=1.1,
        description="Deep reasoning and synthesis model",
    ),
    # 4. Groq / OpenAI-Compatible gpt-oss-120b: High speed + analytical
    ModelCapabilityProfile(
        provider_key="openai_compatible",
        model="openai/gpt-oss-120b",
        capabilities={
            FAST_RESPONSE,
            ANALYTICAL_REASONING,
            FACTUAL_RETRIEVAL,
        },
        speed_tier="fast",
        priority_bias=1.15,
        description="Fast analytical model for interactive workflows",
    ),
    # 5. Groq / OpenAI-Compatible qwen: Fast response
    ModelCapabilityProfile(
        provider_key="openai_compatible",
        model="qwen/qwen3.8-27b",
        capabilities={
            FAST_RESPONSE,
            ANALYTICAL_REASONING,
        },
        speed_tier="fast",
        priority_bias=1.1,
        description="Low-latency conversational and analytical model",
    ),
    # 6. OpenRouter default
    ModelCapabilityProfile(
        provider_key="openrouter",
        model="meta-llama/llama-3.1-8b-instruct",
        capabilities={
            ANALYTICAL_REASONING,
            FACTUAL_RETRIEVAL,
        },
        speed_tier="balanced",
        priority_bias=1.0,
        description="Standard external general analyst",
    ),
    # 7. Google Gemini default
    ModelCapabilityProfile(
        provider_key="gemini",
        model="gemini-2.5-flash",
        capabilities={
            FAST_RESPONSE,
            FACTUAL_RETRIEVAL,
            ANALYTICAL_REASONING,
        },
        speed_tier="fast",
        priority_bias=1.0,
        description="Fast multimodal factual retrieval",
    ),
    # 8. Ollama Cloud default
    ModelCapabilityProfile(
        provider_key="ollama_cloud",
        model="llama3:latest",
        capabilities={
            ANALYTICAL_REASONING,
            FACTUAL_RETRIEVAL,
        },
        speed_tier="balanced",
        priority_bias=1.0,
        description="Self-hosted/cloud Ollama reasoning model",
    ),
]


class CapabilityRegistry:
    """Registry maintaining capability metadata and scoring candidates for task types."""

    def __init__(self):
        self._profiles: Dict[Tuple[str, str], ModelCapabilityProfile] = {}
        for p in DEFAULT_CAPABILITY_PROFILES:
            self.register(p)

    def _get_key(self, provider_key: str, model: Optional[str]) -> Tuple[str, str]:
        return (provider_key.lower().strip(), (model or "default").strip())

    def register(self, profile: ModelCapabilityProfile) -> None:
        k = self._get_key(profile.provider_key, profile.model)
        self._profiles[k] = profile

    def get_profile(self, provider_key: str, model: Optional[str] = None) -> ModelCapabilityProfile:
        k = self._get_key(provider_key, model)
        if k in self._profiles:
            return self._profiles[k]
        # Return sensible fallback profile
        return ModelCapabilityProfile(
            provider_key=provider_key,
            model=model or "default",
            capabilities={ANALYTICAL_REASONING, FACTUAL_RETRIEVAL},
            speed_tier="balanced",
            priority_bias=1.0,
            description="Default capability profile",
        )

    def matches_capability(self, provider_key: str, model: Optional[str], capability: str) -> bool:
        prof = self.get_profile(provider_key, model)
        return prof.supports(capability)

    def score_capability(
        self,
        provider_key: str,
        model: Optional[str],
        required_capability: Optional[str] = None,
    ) -> float:
        """Calculate capability suitability bonus for candidate ranking."""
        if not required_capability:
            return 0.0
        prof = self.get_profile(provider_key, model)
        if prof.supports(required_capability):
            bonus = 15.0 * prof.priority_bias
            if required_capability == FAST_RESPONSE and prof.speed_tier == "fast":
                bonus += 10.0
            return bonus
        return -10.0

"""
Abstract Base Class for AI Providers.
Defines interfaces for text generation, evidence-grounded synthesis, and connectivity verification.
Decoupled from local model weights, transformers, and embedding runtimes.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
import numpy as np


class AIProvider(ABC):
    """
    Abstract interface for AI synthesis providers.
    Supports Mock, Gemini, OpenRouter, Ollama Cloud, and Generic OpenAI-compatible endpoints.
    """

    @abstractmethod
    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Generate text completion given a prompt and optional system prompt."""
        pass

    @abstractmethod
    def analyze(
        self,
        query_or_context: Any,
        context_or_prompt: Optional[Any] = None,
    ) -> str:
        """
        Synthesize an evidence-grounded analytical response.
        Supports both structured context dictionaries and legacy document lists.
        """
        pass

    @abstractmethod
    def connection_test(self) -> Dict[str, Any]:
        """
        Verify connection and authentication to the provider endpoint.
        Returns:
            {
                "success": bool,
                "latency_ms": float,
                "message": str,
                "model": Optional[str],
            }
        """
        pass

    def embed(self, texts: List[str]) -> np.ndarray:
        """
        Optional embedding method for backward compatibility.
        Not required for external LLM synthesis deployment.
        """
        return np.zeros((len(texts), 128), dtype=np.float32)

    @property
    def runtime(self) -> str:
        """Report actual inference runtime execution environment (e.g. 'Cloud/API', 'M4 / Metal', 'Mock/offline')."""
        return "Cloud/API"


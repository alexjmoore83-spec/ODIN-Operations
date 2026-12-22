"""
Local Gemma / Open LLM Provider.
Enables execution of local open-weights models on Apple Silicon with fallback to MockProvider.
"""

from typing import List, Dict, Any, Optional
from pathlib import Path
import numpy as np

from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.prompts import ANALYST_SYSTEM_PROMPT, format_rag_prompt
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("ai.local_gemma")


class LocalGemmaProvider(AIProvider):
    """Local Gemma / open-weights provider utilizing HuggingFace or fallback."""

    def __init__(self, model_path: Optional[str] = None):
        self.model_path = model_path or settings.LOCAL_MODEL_PATH
        self.fallback = MockProvider()
        self.pipeline = None
        self._initialize_pipeline()

    def _initialize_pipeline(self) -> None:
        if not self.model_path or not Path(self.model_path).exists():
            logger.info("Local model path not found or unconfigured; using MockProvider.")
            return

        try:
            from transformers import pipeline
            self.pipeline = pipeline(
                "text-generation",
                model=self.model_path,
                device="mps",  # Apple Silicon Metal Performance Shaders
            )
            logger.info(f"Loaded local model from {self.model_path} on Apple Silicon MPS.")
        except Exception as e:
            logger.warning(f"Could not load local model: {e}; falling back to MockProvider.")
            self.pipeline = None

    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        if self.pipeline is None:
            return self.fallback.generate(prompt, system_prompt)

        sys_inst = system_prompt or ANALYST_SYSTEM_PROMPT
        full_prompt = f"<system>\n{sys_inst}\n</system>\n<user>\n{prompt}\n</user>\n<assistant>\n"
        try:
            outputs = self.pipeline(full_prompt, max_new_tokens=1024, do_sample=False)
            return outputs[0]["generated_text"].replace(full_prompt, "").strip()
        except Exception as e:
            logger.error(f"Local model generation failed: {e}")
            return self.fallback.generate(prompt, system_prompt)

    def embed(self, texts: List[str]) -> np.ndarray:
        return self.fallback.embed(texts)

    def analyze(self, query: str, context_documents: List[Dict[str, Any]]) -> str:
        if self.pipeline is None:
            return self.fallback.analyze(query, context_documents)

        prompt = format_rag_prompt(query, context_documents)
        return self.generate(prompt, ANALYST_SYSTEM_PROMPT)

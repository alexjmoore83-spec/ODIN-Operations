"""
NVIDIA NIM / API AI Provider.
Supports NVIDIA Integrate API (https://integrate.api.nvidia.com/v1) using OpenAI-compatible endpoints.
Provides dynamic model catalog discovery, specialized filtering for analytical text models,
and connection testing without leaking credentials.
"""

from typing import List, Dict, Any, Optional
import time
import re
import httpx

from app.ai.openai_compatible import OpenAICompatibleProvider
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("ai.nvidia")


class NvidiaProvider(OpenAICompatibleProvider):
    """
    Dedicated NVIDIA NIM / API Provider.
    Inherits from OpenAICompatibleProvider, utilizing the official NVIDIA API:
    Base URL: https://integrate.api.nvidia.com/v1
    Endpoint: /chat/completions
    """

    def __init__(
        self,
        base_url: str = "https://integrate.api.nvidia.com/v1",
        api_key: Optional[str] = None,
        model: str = "nvidia/nemotron-3-super-120b-a12b",
        temperature: float = 0.2,
        max_tokens: int = 2048,
        timeout: float = 30.0,
        extra_headers: Optional[Dict[str, str]] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        provider_name: str = "NVIDIA",
        provider_key: str = "nvidia",
        client: Optional[httpx.Client] = None,
    ):
        super().__init__(
            base_url=base_url,
            api_key=api_key if api_key is not None else settings.NVIDIA_API_KEY,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            extra_headers=extra_headers,
            custom_headers=custom_headers,
            provider_name=provider_name,
            provider_key=provider_key,
            client=client,
        )

    @staticmethod
    def is_compatible_analytical_model(model_id: str) -> bool:
        """
        Filter for text-generation/chat models suitable for analytical work.
        Excludes:
        - embedding models
        - rerankers
        - moderation / content-safety-only models
        - image-only / vision-only / video detector models
        - audio-only / translation-only models
        - parser-only models
        - reward and calibration models
        - specialized code-only models
        """
        if not model_id or not isinstance(model_id, str):
            return False

        mid = model_id.lower()

        # 1. Exclude embedding models
        if any(x in mid for x in ["embed", "embedding", "embedqa", "arctic-embed", "nv-embed"]):
            return False

        # 2. Exclude rerankers
        if any(x in mid for x in ["rerank", "ranking"]):
            return False

        # 3. Exclude moderation / content-safety-only models
        if any(x in mid for x in ["content-safety", "safety-guard", "guard", "topic-control", "nemoguard", "llama-guard", "shield", "toxic"]):
            return False

        # 4. Exclude image-only / video-detector / vision-only models
        if any(x in mid for x in ["diffusion", "deplot", "fuyu", "ocr", "video-detector", "vila", "neva", "nvclip", "kosmos"]):
            return False

        # 5. Exclude audio-only / translation-only models
        if any(x in mid for x in ["whisper", "audio", "riva-translate", "tts", "stt", "parakeet", "canary"]):
            return False

        # 6. Exclude parser-only models
        if any(x in mid for x in ["nemotron-parse", "parse-2", "parser"]):
            return False

        # 7. Exclude reward, calibration, and code-only models unsuitable for general OSINT analysis
        if any(x in mid for x in ["-reward", "ising-calibration", "starcoder", "codegemma", "deepseek-coder"]):
            return False

        return True

    def parse_model_catalog(self, raw_data: Any) -> List[Dict[str, Any]]:
        """
        Parse raw models JSON from NVIDIA API endpoint GET /models.
        Applies strict filtering for analytical text-generation models.
        Sorts Nemotron models at the top.
        """
        if isinstance(raw_data, dict):
            raw_models = raw_data.get("data")
            if raw_models is None:
                raw_models = raw_data.get("models")
            if raw_models is None:
                raw_models = []
        elif isinstance(raw_data, list):
            raw_models = raw_data
        else:
            return []

        if not isinstance(raw_models, list):
            return []

        parsed = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id") or item.get("name") or item.get("model")
            if not model_id or not isinstance(model_id, str):
                continue

            if not self.is_compatible_analytical_model(model_id):
                continue

            owned_by = item.get("owned_by") or "nvidia"
            display_name = model_id
            # Clean up display label
            if "/" in model_id:
                vendor, m_name = model_id.split("/", 1)
                display_name = f"{m_name.replace('-', ' ').title()} ({vendor.upper()})"

            context_length = item.get("context_length") or item.get("max_model_len") or 32768

            parsed.append({
                "id": model_id,
                "name": model_id,
                "display_name": display_name,
                "owned_by": owned_by,
                "context_length": context_length,
                "pricing": {"prompt": "0.0", "completion": "0.0"},
                "pricing_summary": "NVIDIA API",
                "is_free": False,
                "details": {
                    "family": "nemotron" if "nemotron" in model_id.lower() else owned_by,
                    "owned_by": owned_by,
                },
                "capabilities": ["chat", "completion", "text"],
                "cloud_status": "active",
                "is_nemotron": "nemotron" in model_id.lower(),
            })

        # Sort: Nemotron models first, then alphabetical
        parsed.sort(key=lambda x: (not x.get("is_nemotron", False), x["id"]))
        return parsed

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """
        Execute chat completion on NVIDIA API.
        Sanitizes reasoning scratchpad leakage if generated by reasoning models.
        """
        raw_output = super().generate(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        # Sanitize <thinking>...</thinking> tags if emitted in content
        cleaned = re.sub(r"<thinking>.*?</thinking>", "", raw_output, flags=re.DOTALL).strip()
        # Also clean markdown block thinking if emitted as a header before synthesis
        if cleaned.startswith("Here's a thinking process:") and "\n\n" in cleaned:
            parts = cleaned.split("\n\n", 1)
            # Check if second part has analytical section headers
            if any(sec in parts[1] for sec in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]):
                cleaned = parts[1].strip()

        return cleaned if cleaned else raw_output

    def connection_test(self) -> Dict[str, Any]:
        """
        Test connection to NVIDIA API using a minimal safe completion request.
        Never reveals credentials in output.
        """
        if not self.api_key:
            return {
                "success": False,
                "latency_ms": 0.0,
                "message": "NVIDIA: API Key is not configured.",
                "model": self.model,
                "provider": self.provider_name,
            }

        t0 = time.perf_counter()
        try:
            # Minimal probe prompt
            resp = self.generate(
                prompt="In 1 word, say hello.",
                system_prompt="You are a helpful assistant.",
                temperature=0.1,
                max_tokens=150,
            )
            latency = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "success": True,
                "latency_ms": latency,
                "message": f"Successfully connected to NVIDIA API. Model: {self.model}",
                "model": self.model,
                "provider": self.provider_name,
            }
        except Exception as e:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            err_msg = str(e)
            # Redact key if somehow in error string
            if self.api_key and self.api_key in err_msg:
                err_msg = err_msg.replace(self.api_key, "[REDACTED]")
            return {
                "success": False,
                "latency_ms": latency,
                "message": f"NVIDIA Connection Failed: {err_msg[:180]}",
                "model": self.model,
                "provider": self.provider_name,
            }
